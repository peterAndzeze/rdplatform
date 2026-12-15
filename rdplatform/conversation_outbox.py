"""Persist explicitly selected conversation coordinates and sender checkpoints."""

import errno
import hmac
import json
import logging
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from stat import S_ISREG
from time import time

from . import subscription_monitor
from . import conversation_events, conversation_forwarder as forwarder, supervisor_lock


RETRY_SECONDS = (2, 5, 15, 30, 60)
PUBLIC_COLUMNS = "message, status, attempts, acknowledged, next_attempt, reason, receiver_status"
LOGGER = logging.getLogger(__name__)


def _digest(secret, job, packets):
    data = json.dumps([job, packets], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.digest(secret.encode(), data.encode(), "sha256").hex()


class ConversationOutbox:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database = self.directory / "outbox.sqlite3"
        try:
            os.close(os.open(self.database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            if not S_ISREG(self.database.lstat().st_mode):
                raise ValueError("本机会话队列须为普通文件") from None
        with self._transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS outbox (
                    message TEXT PRIMARY KEY, digest TEXT NOT NULL, job TEXT,
                    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    acknowledged INTEGER NOT NULL DEFAULT 0, next_attempt REAL,
                    reason TEXT, receiver_status TEXT
                )
            """)
            subscription_monitor.initialize(db)

    @contextmanager
    def _transaction(self, *, write=True):
        with closing(sqlite3.connect(self.database, timeout=10, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    def enqueue(self, *, transcript, secret_env, **selection):
        if not isinstance(secret_env, str) or not conversation_events.ENV.fullmatch(secret_env):
            raise ValueError("会话来源密钥须由有效的环境变量提供")
        secret = os.environ.get(secret_env, "")
        path = Path(transcript).resolve(strict=True)
        if not path.is_file():
            raise ValueError("须选择本机 JSONL 会话文件")
        message, packets, offsets = forwarder._prepare(transcript=path, secret=secret, **selection)
        selection.pop("participant", None)
        selection.update(transcript=str(path), offsets=offsets, speaker=packets[0].get("speaker"))
        job = {"secret_env": secret_env, "selection": selection}
        digest = _digest(secret, job, packets)
        with self._transaction() as db:
            prior = db.execute("SELECT digest FROM outbox WHERE message=?", (message,)).fetchone()
            if prior and not hmac.compare_digest(prior["digest"], digest):
                raise ValueError("同一轮次已登记不同的会话选段或交付范围")
            if not prior:
                db.execute("INSERT INTO outbox(message, digest, job, status, next_attempt) VALUES (?, ?, ?, 'queued', ?)",
                           (message, digest, json.dumps(job, ensure_ascii=False), time()))
            subscription_monitor.index_job(db, message, job, secret)
        return self.status(message)

    def status(self, message=None):
        with self._transaction(write=False) as db:
            if message is not None:
                row = db.execute(f"SELECT {PUBLIC_COLUMNS} FROM outbox WHERE message=?", (message,)).fetchone()
                return dict(row) if row else None
            return [dict(row) for row in db.execute(f"SELECT {PUBLIC_COLUMNS} FROM outbox ORDER BY rowid")]

    def _next(self, managed):
        with self._transaction() as db:
            rows = db.execute("""
                SELECT * FROM outbox WHERE status IN ('queued', 'retrying') AND next_attempt<=?
                ORDER BY next_attempt, rowid
            """, (time(),))
            # Only inspect routing coordinates here. Never open the platform DB under this write lock.
            row = next((row for row in rows if managed is None or managed.matches(row["job"])), None)
            if row is None:
                return None
            db.execute("UPDATE outbox SET attempts=attempts+1 WHERE message=?", (row["message"],))
            return dict(row)

    def tick(self, *, managed=None, stopped=None):
        try:
            return self._tick(managed, stopped)
        except supervisor_lock.SupervisorUnavailable as error:
            cause = error.__cause__
            if (isinstance(cause, OSError) and cause.filename is None
                    and cause.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)):
                # CLI and managed workers may poll the same queue. Only one can send.
                return None
            raise

    def _tick(self, managed, stopped):
        with supervisor_lock.claim(self.directory / ".sender"):
            if stopped is not None and stopped.is_set():
                return None
            row = self._next(managed)
            if row is None:
                return None
            try:
                self._deliver(row, managed, stopped)
            except forwarder.RejectedSend as error:
                with self._transaction() as db:
                    db.execute("UPDATE outbox SET status='stopped', next_attempt=NULL, reason=?, job=NULL WHERE message=?",
                               (error.reason, row["message"]))
            except forwarder.RetryableSend as error:
                delay = RETRY_SECONDS[min(row["attempts"], len(RETRY_SECONDS) - 1)]
                with self._transaction() as db:
                    db.execute("UPDATE outbox SET status='retrying', next_attempt=?, reason=? WHERE message=?",
                               (time() + delay, error.reason, row["message"]))
            return self.status(row["message"])

    def _deliver(self, row, managed, stopped):
        job = json.loads(row["job"])
        if managed:
            managed.authorize(job["selection"])
        secret = os.environ.get(job["secret_env"], "")
        if len(secret) < 32:
            raise forwarder.RetryableSend("credential_unavailable")
        try:
            selection = dict(job["selection"])
            path = selection["transcript"] = Path(selection["transcript"])
            if not path.is_absolute() or not S_ISREG(path.lstat().st_mode) or path.resolve() != path:
                raise OSError
            message, packets, _ = forwarder._prepare(secret=secret, **selection)
        except OSError:
            raise forwarder.RejectedSend("source_unavailable") from None
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            raise forwarder.RejectedSend("selection_changed") from None
        if message != row["message"] or not hmac.compare_digest(row["digest"], _digest(secret, job, packets)):
            raise forwarder.RejectedSend("selection_changed")
        # Index legacy pending jobs only after the original selection and its MAC are verified.
        with self._transaction() as db:
            subscription_monitor.index_job(db, message, job, secret)
        for index in range(row["acknowledged"], len(packets)):
            if stopped is not None and stopped.is_set():
                return
            if managed:
                managed.authorize(selection)
            result = forwarder._send(selection["port"], selection["source"], packets[index], secret, verify_peer=True)
            with self._transaction() as db:
                if index + 1 == len(packets):
                    db.execute("""
                        UPDATE outbox SET acknowledged=?, status='delivered', receiver_status=?,
                        next_attempt=NULL, reason=NULL, job=NULL WHERE message=?
                    """, (index + 1, result, message))
                else:
                    db.execute("UPDATE outbox SET acknowledged=? WHERE message=?", (index + 1, message))


class ManagedSender:
    """Drain only explicitly enqueued Codex selections bound to this server."""

    def __init__(self, platform, port, directory):
        self.platform = platform
        self.port = port
        self.outbox = ConversationOutbox(directory)

    @classmethod
    def configured(cls, platform, port):
        directory = os.environ.get("AI_RD_CONVERSATION_OUTBOX", "")
        if not directory.strip() or not any(s["kind"] == "session" for s in platform.conversation_sources.values()):
            return None
        try:
            return cls(platform, port, directory)
        except (OSError, ValueError, sqlite3.Error):
            LOGGER.error("无法打开已配置的会话队列，本机自动转发未启动")
            return None

    def matches(self, raw):
        try:
            job = json.loads(raw)
            selection = job["selection"]
            scope = self.platform.conversation_sources.get(selection["source"])
            return (selection["port"] == self.port and scope is not None and scope["kind"] == "session"
                    and selection["channel"] == scope["channel"] and job["secret_env"] == scope["secret_env"])
        except (ValueError, KeyError, TypeError):
            return False

    def authorize(self, selection):
        sources = self.platform.conversation_sources
        name = selection["source"]
        scope = sources[name]
        if (not isinstance(selection.get("run"), str) or any(type(selection.get(field)) is not int
                for field in ("version", "grant_revision", "semantic_revision"))):
            raise forwarder.RejectedSend("selection_changed")
        store = self.platform.store
        with store.transaction(write=False) as db:
            state = store.load(db, scope["workspace"])
        run = state and conversation_events.authorized_run(state, sources, name, selection, require_current=True)
        grant = conversation_events._grants(state, scope["project"]).get(name, {}) if run else {}
        if not grant.get("semantic_enabled") or grant.get("semantic_revision") != selection["semantic_revision"]:
            raise forwarder.RejectedSend("receiver_rejected")

    def tick(self, stopped=None):
        return self.outbox.tick(managed=self, stopped=stopped)

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick(stopped)
            except Exception:
                # Queue data and exception text can include private coordinates.
                LOGGER.error("会话队列处理暂时中断，将自动重试")
                stopped.wait(5)
            else:
                stopped.wait(0.05 if worked else 0.5)
