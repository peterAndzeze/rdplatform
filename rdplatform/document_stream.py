"""Process-local invalidations for the loopback server. SQLite remains authoritative."""
import json
import logging
import select
import socket
import threading
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from . import access, document_catalog, document_collaboration as collaboration, document_library as library
from . import document_mentions as mentions, document_review, documents, maintenance
from .domain import Actor, PlatformError, seed


HEARTBEAT = 9
MAX_STREAMS = 64
MAX_PER_ACTOR = 8
LOGGER = logging.getLogger(__name__)
WORKSPACE = (library.TREE | (document_catalog.ACTIONS - {document_catalog.GET, document_catalog.PREVIEW}) | access.ACTIONS
             | maintenance.ACTIONS | {documents.SAVE, "confirm"})


def _document(query):
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
    except ValueError as error:
        raise PlatformError("文档订阅参数无效", 400) from error
    if not pairs or pairs[0][0] != "document":
        raise PlatformError("请指定订阅文档", 400)
    return pairs[0][1]


def _send(handler, kind):
    # No names, IDs, sequence numbers, unread counts or document data on the wire.
    handler.wfile.write(b"data: " + json.dumps({"kind": kind}).encode() + b"\n\n")
    handler.wfile.flush()


def _snapshot(store, actor, identifier, previous=None, *, presence_only=False, heartbeat=False):
    # Never wait for a client, or write to a socket, while holding a transaction.
    with store.transaction(write=heartbeat) as db:
        actor = maintenance.refresh_actor(db, actor, registered=True)
        state = store.load(db, actor.workspace) or seed(actor.workspace)
        head = documents._head(db, state, actor, identifier)
        token = library.edit_token(db, state, actor, head)
        if previous and previous["token"] != token:
            raise PlatformError("文档或授权已变化", 409)
        stamp = int(collaboration.time())
        key = actor.workspace, identifier
        if heartbeat:
            # Renew only the lease established by sync_document. A GET alone
            # neither joins a document nor overwrites another tab's selection.
            subject = access.subject(db, state, actor, head["project"])
            db.execute("""UPDATE document_presence SET seen=? WHERE workspace=? AND id=? AND principal=?
                          AND membership=? AND generation=?""",
                       (stamp, *key, actor.identity, subject["membership_revision"], subject["generation"]))
        peers = collaboration.peers(db, state, actor, head, stamp)
        if presence_only:
            return {**previous, "peers": peers}

        revision, = db.execute("SELECT coalesce(max(seq),0) FROM document_comment_events WHERE workspace=? AND id=?",
                               key).fetchone()
        review = collaboration.current_review(db, state, actor, head, revision)
        review.pop("analysis", None)  # its digest is sufficient
        change = head["version"], revision, review, mentions.unread(db, state, actor)
        workspace = (library.proof(db, state, actor), document_catalog._directory(db, state, actor)["proof"],
                     access.public(state, actor)["effective"])
        return {"token": token, "peers": peers, "change": change, "workspace": workspace}


@dataclass
class _Subscriber:
    actor: Actor
    document: str
    pending: str | None = None
    cursors: dict | None = None

    def matches(self, actor):
        return self.actor.workspace == actor.workspace and self.actor.identity == actor.identity


class Hub:
    """One bounded wakeup per subscriber. Coalesce bursts, then compare authorized views."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.clients = {}
        self.closed = False

    def _wake(self, writer, *, presence_only=False):
        client = self.clients[writer]
        if client.pending is None:
            # One byte only, written under lock and consumed before clearing pending.
            writer.send(b"!")
            client.pending = "presence"
        if not presence_only:
            client.pending = "full"

    def invalidate(self, actor=None):
        with self.lock:
            for writer, client in self.clients.items():
                if actor is None or client.matches(actor):
                    self._wake(writer)

    def committed(self, actor, action, payload, result):
        """Called only after successful commit. Failed writes produce no events."""
        presence = action == collaboration.SYNC
        workspace = action in WORKSPACE
        if action == mentions.READ:
            return self.invalidate(actor)
        if not workspace and action not in collaboration.ACTIONS and action not in document_review.ACTIONS:
            return
        recipients = payload.get("mentions", ()) if action in (collaboration.ADD, collaboration.REPLY) else ()
        with self.lock:
            for writer, client in self.clients.items():
                member = client.actor
                if member.workspace != actor.workspace:
                    continue
                if not (workspace or client.document == payload.get("document") or member.identity in recipients):
                    continue
                if presence:
                    if member.identity == actor.identity:
                        continue
                    cursor = payload.get("cursor") if payload["version"] == result["version"] else None
                    if client.cursors is not None and actor.identity in client.cursors:
                        if collaboration.keeps_cursor(payload) or client.cursors[actor.identity] == cursor:
                            continue  # Unchanged sync acknowledgments need no peer work.
                self._wake(writer, presence_only=presence)

    def close(self):
        with self.lock:
            self.closed = True
            for writer in self.clients:
                self._wake(writer)

    def serve(self, handler, query):
        actor = handler._session()
        identifier = _document(query)
        reader, writer = socket.socketpair()
        with reader, writer:
            with self.lock:
                count = sum(client.matches(actor) for client in self.clients.values())
                if self.closed or len(self.clients) >= MAX_STREAMS or count >= MAX_PER_ACTOR:
                    raise PlatformError("文档订阅已满，请稍后重试", 429)
                # Register before reading the baseline so a concurrent commit cannot be lost.
                self.clients[writer] = _Subscriber(actor, identifier)
            try:
                initial = _snapshot(self.store, handler._session(), identifier)
                self._stream(handler, reader, writer, identifier, initial)
            finally:
                with self.lock:
                    self.clients.pop(writer)

    def _stream(self, handler, reader, writer, identifier, before):
        try:
            handler.close_connection = True
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
            handler.send_header("Cache-Control", "no-store, no-transform")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("X-Accel-Buffering", "no")
            handler.send_header("Connection", "close")
            handler.end_headers()
            _send(handler, "ready")
            deadline = time.monotonic() + HEARTBEAT
            while True:
                with self.lock:
                    self.clients[writer].cursors = {p["id"]: p.get("cursor") for p in before["peers"]}
                # A tab close or document switch releases its slot immediately, even
                # when there are no changes and the heartbeat deadline is far away.
                ready, _, _ = select.select([reader, handler.connection], [], [], max(0, deadline - time.monotonic()))
                if handler.connection in ready:
                    return
                with self.lock:
                    if self.closed:
                        return
                    client = self.clients[writer]
                    pending = client.pending
                    if pending is not None:
                        reader.recv(1)
                        client.pending = None
                    # A second cursor change during the read must queue another
                    # check, even if it returns to the previous position.
                    client.cursors = None
                heartbeat = time.monotonic() >= deadline
                try:
                    after = _snapshot(self.store, handler._session(), identifier, before,
                                      presence_only=pending == "presence" and not heartbeat, heartbeat=heartbeat)
                except PlatformError as error:
                    _send(handler, "session" if error.status == 401 else "revoked")
                    return
                if after["change"] != before["change"]:
                    _send(handler, "change")
                elif after["peers"] != before["peers"]:
                    _send(handler, "presence")
                if after["workspace"] != before["workspace"]:
                    _send(handler, "workspace")
                if heartbeat:
                    _send(handler, "heartbeat")
                    deadline = time.monotonic() + HEARTBEAT
                before = after
        except (ConnectionError, TimeoutError):
            pass
        except Exception:
            # The response has started. Closing lets EventSource reconnect and
            # reconcile via ready, without writing a second set of HTTP headers.
            LOGGER.exception("Document subscription failed")
