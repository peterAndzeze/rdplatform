"""Real loopback EventSource frames against an isolated store and independent identities."""
import json
import tempfile
import time
import unittest
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rdplatform import document_stream
from rdplatform.domain import Actor, REPOS, project
from rdplatform.platform import Platform
from rdplatform.server import build_server


class DocumentStreamTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.platform = Platform(temp.name, tracked_repos={})
        self.owner = Actor("甲", "store-demo", "owner", "owner")
        self.editor = Actor("乙", "store-demo", "editor", "editor")
        self.other = Actor("丙", "elsewhere", "owner", "editor")
        server = build_server(self.platform, 0, {"owner": self.owner, "editor": self.editor, "other": self.other},
                              demo_token="owner")
        self.origin = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.grant = dict(project="P-01", kind="member", subject="editor", repos=list(REPOS))
        self.platform.apply(self.owner, "set_access_grant", self.grant)
        self.body = dict(project="P-01", expected_version=0, title="私有标题",
                         blocks=[{"type": "paragraph", "text": "正文"}])
        self.doc = self.platform.apply(self.owner, "save_document", self.body)
        self.key = self.doc["id"]
        self.path = "/api/document-events?document=" + self.key
        self.cookie = self.login("editor")

    def request(self, path, cookie="", data=None, **headers):
        request = Request(self.origin + path, data=json.dumps(data).encode() if data is not None else None,
                          headers={"Origin": self.origin, "Cookie": cookie, "Content-Type": "application/json",
                                   **headers})
        return urlopen(request, timeout=3)

    def login(self, token):
        with self.request("/api/session", data={"token": token}) as response:
            return response.headers["Set-Cookie"].split(";", 1)[0]

    def action(self, name, cookie="", **payload):
        auth = {} if cookie else {"Authorization": "Bearer owner"}
        with self.request("/api/actions", cookie, {"action": name, "payload": payload}, **auth) as response:
            return json.load(response)["result"]

    def event(self, stream, kind):
        frame = stream.readline()
        self.assertTrue(frame.startswith(b"data: "), frame)
        self.assertEqual(json.loads(frame[6:]), {"kind": kind})
        self.assertEqual(stream.readline(), b"\n")

    def subscribe(self, cookie=None, **headers):
        stream = self.request(self.path, cookie or self.cookie, **headers)
        self.addCleanup(stream.close)
        self.assertEqual(stream.headers.get_content_type(), "text/event-stream")
        self.assertIn("no-store", stream.headers["Cache-Control"])
        self.event(stream, "ready")
        return stream

    def denied(self, code, *args, **kwargs):
        with self.assertRaises(HTTPError) as caught:
            self.request(*args, **kwargs).close()
        with caught.exception:
            self.assertEqual(caught.exception.code, code)

    def test_scope_origin_and_query_checked_before_opening_stream(self):
        self.denied(401, self.path)
        self.denied(404, self.path, self.login("other"))
        self.denied(403, self.path, self.cookie, Origin="http://localhost:1")
        for path in (self.path + "&token=x", self.path + "&document=" + self.key,
                     "/api/document-events", "/api/document-events?document=broken"):
            self.denied(400, path, self.cookie)
        with self.request("/doc-shell.html") as shell:
            self.assertIsNone(shell.headers.get("Set-Cookie"))
        self.action("set_access_grant", **{**self.grant, "repos": []})
        self.denied(403, self.path, self.cookie)

    def test_only_committed_changes_and_reconnect_from_old_revision(self):
        stream = self.subscribe()
        with self.assertRaises(HTTPError) as failed:
            self.action("add_document_comment", document=self.key, version=0, text="被拒绝的评论")
        with failed.exception:
            self.assertEqual(failed.exception.code, 409)
        self.action("save_document", **{**self.body, "expected_version": 1}, document=self.key,
                    block_ids=self.doc["block_ids"])  # no-op
        self.action("sync_document", document=self.key, version=1)
        self.event(stream, "presence")
        self.action("add_document_comment", document=self.key, version=1, text="评论")
        self.event(stream, "change")
        update = {**self.body, "expected_version": 1, "title": "第二版", "document": self.key}
        self.action("save_document", **update)
        self.event(stream, "change")
        self.event(stream, "workspace")
        stream.close()
        self.action("save_document", **{**update, "expected_version": 2, "title": "第三版"})
        self.subscribe(**{"Last-Event-ID": "stale"})
        delta = self.action("sync_document", self.cookie, document=self.key, version=1)
        self.assertEqual(delta["document"]["title"], "第三版")
        self.assertEqual(delta["comments"][0]["text"], "评论")

    def test_peer_events_exclude_self_and_ignore_unchanged_cursor(self):
        a = self.subscribe(self.login("owner"))
        b = self.subscribe()
        cursor = dict(block_id=self.doc["block_ids"][0], start=1, end=2)
        sync = dict(document=self.key, version=1)
        self.action("sync_document", self.cookie, **sync, cursor=cursor)
        self.event(a, "presence")
        response = self.action("sync_document", **sync)
        self.assertEqual(response["online"][1]["cursor"], cursor)
        self.event(b, "presence")
        for _ in range(3):
            self.action("sync_document", self.cookie, **sync, cursor=cursor)
            self.action("sync_document", **sync)
        # A different kind is a deterministic barrier against sync feedback.
        self.action("add_document_comment", document=self.key, version=1, text="审阅")
        self.event(a, "change")
        self.event(b, "change")
        self.action("sync_document", self.cookie, **sync)
        self.event(a, "presence")
        self.action("set_access_grant", **{**self.grant, "repos": []})
        self.event(a, "presence")
        self.event(b, "revoked")
        self.assertEqual(b.readline(), b"")

    def test_passive_refresh_keeps_another_tabs_selection_until_explicit_update(self):
        a = self.subscribe(self.login("owner"))
        b = self.subscribe()
        second_tab = self.login("editor")
        cursor = dict(block_id=self.doc["block_ids"][0], start=1, end=2)
        sync = dict(document=self.key, version=1)
        self.action("sync_document", self.cookie, **sync, cursor=cursor)
        self.event(a, "presence")
        self.action("sync_document", **sync, cursor=cursor)
        self.event(b, "presence")
        for _ in range(2):
            for cookie in (second_tab, ""):
                delta = self.action("sync_document", cookie, **sync, keep_cursor=True)
                self.assertEqual(delta["online"][1]["cursor"], cursor)
        self.action("add_document_comment", document=self.key, version=1, text="无光标回声")
        self.event(a, "change")
        self.event(b, "change")
        self.action("sync_document", self.cookie, **sync, keep_cursor=True, cursor=None)
        self.event(a, "presence")
        delta = self.action("sync_document", **sync, keep_cursor=True)
        self.assertNotIn("cursor", delta["online"][1])

    def test_passive_refresh_never_restores_an_old_grants_cursor(self):
        sync = dict(document=self.key, version=1)
        cursor = dict(block_id=self.doc["block_ids"][0], start=1, end=2)
        self.action("sync_document", self.cookie, **sync, cursor=cursor)
        self.action("revoke_access_grant", **self.grant)
        self.action("set_access_grant", **self.grant)
        self.action("sync_document", self.cookie, **sync, keep_cursor=True)
        delta = self.action("sync_document", **sync)
        self.assertNotIn("cursor", delta["online"][1])

    def test_cross_document_mentions_private_reminders_and_scoped_workspace(self):
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            state["projects"]["P-02"] = project("私有项目", "existing", REPOS, "P-02")
            self.platform.store.save(db, self.owner.workspace, state)
        stream = self.subscribe()
        # A write to an inaccessible project and an unrelated comment are silent.
        self.action("save_document", **{**self.body, "project": "P-02"})
        self.action("sync_document", document=self.key, version=1)
        self.event(stream, "presence")
        other = self.action("save_document", **self.body)["id"]
        self.event(stream, "workspace")
        owner = self.subscribe(self.login("owner"))
        self.action("add_document_comment", document=other, version=1, text="普通评论")
        self.action("add_document_comment", document=other, version=1, text="@乙 查看", mentions=["editor"])
        self.event(stream, "change")
        reminder = self.action("document_notifications", self.cookie)["notifications"][0]
        self.action("read_document_notification", self.cookie, notification=reminder["id"])
        self.event(stream, "change")
        self.action("sync_document", self.cookie, document=self.key, version=1)
        self.event(owner, "presence")

    def test_logout_terminates_stream_and_trash_revokes_subscribers(self):
        stream = self.subscribe()
        with self.request("/api/logout", self.cookie, {}):
            pass
        self.event(stream, "session")
        self.assertEqual(stream.readline(), b"")
        stream = self.subscribe(self.login("editor"))
        library = self.action("get_document_library")
        self.action("trash_document", document=self.key, proof=library["proof"])
        self.event(stream, "revoked")
        self.assertEqual(stream.readline(), b"")
        self.denied(404, self.path, self.login("editor"))

    def test_expired_session_rejected_before_sending_a_peer_event(self):
        stream = self.subscribe()
        with patch("rdplatform.server.time") as clock:
            clock.monotonic.return_value = time.monotonic() + 9 * 60 * 60
            self.action("sync_document", document=self.key, version=1)
            self.event(stream, "session")
            self.assertEqual(stream.readline(), b"")

    @patch.object(document_stream, "HEARTBEAT", 0.4)
    def test_heartbeat_renews_lease_expires_peers_and_rechecks_authorization(self):
        stream = self.subscribe()
        self.action("sync_document", self.cookie, document=self.key, version=1)
        self.action("sync_document", document=self.key, version=1)
        self.event(stream, "presence")
        with self.platform.store.transaction() as db:
            db.execute("UPDATE document_presence SET seen=0")
        self.event(stream, "presence")
        self.event(stream, "heartbeat")
        with self.platform.store.transaction(write=False) as db:
            seen = dict(db.execute("SELECT principal,seen FROM document_presence"))
        self.assertGreater(seen["editor"], 0)
        self.assertEqual(seen["owner"], 0)
        # Direct administration, bypassing the HTTP notification path.
        self.platform.apply(self.owner, "revoke_access_grant", self.grant)
        self.platform.apply(self.owner, "set_access_grant", self.grant)
        self.event(stream, "revoked")

    @patch.object(document_stream, "MAX_PER_ACTOR", 1)
    def test_disconnected_tabs_release_their_slot_without_waiting_for_heartbeat(self):
        first = self.subscribe()
        self.denied(429, self.path, self.cookie)
        first.close()
        until = time.monotonic() + 1
        while True:
            try:
                self.subscribe()
                break
            except HTTPError as error:
                with error:
                    if error.code != 429 or time.monotonic() >= until:
                        raise
                time.sleep(0.01)
