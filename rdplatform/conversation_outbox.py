"""Persist explicitly selected conversation coordinates and sender checkpoints."""

import hmac
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from stat import S_ISREG
from time import time

from . import conversation_events, conversation_forwarder as forwarder, supervisor_lock


RETRY_SECONDS = (2, 5, 15, 30, 60)
PUBLIC_COLUMNS = "message, status, attempts, acknowledged, next_attempt, reason, receiver_status"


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
        return self.status(message)

    def status(self, message=None):
        with self._transaction(write=False) as db:
            if message is not None:
                row = db.execute(f"SELECT {PUBLIC_COLUMNS} FROM outbox WHERE message=?", (message,)).fetchone()
                return dict(row) if row else None
            return [dict(row) for row in db.execute(f"SELECT {PUBLIC_COLUMNS} FROM outbox ORDER BY rowid")]

    def _next(self):
        with self._transaction() as db:
            row = db.execute("""
                SELECT * FROM outbox WHERE status IN ('queued', 'retrying') AND next_attempt<=?
                ORDER BY next_attempt, rowid LIMIT 1
            """, (time(),)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE outbox SET attempts=attempts+1 WHERE message=?", (row["message"],))
            return dict(row)

    def tick(self):
        with supervisor_lock.claim(self.directory / ".sender"):
            row = self._next()
            if row is None:
                return None
            try:
                self._deliver(row)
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

    def _deliver(self, row):
        job = json.loads(row["job"])
        secret = os.environ.get(job["secret_env"], "")
        if len(secret) < 32:
            raise forwarder.RetryableSend("credential_unavailable")
        selection = dict(job["selection"])
        selection["transcript"] = Path(selection["transcript"])
        try:
            message, packets, _ = forwarder._prepare(secret=secret, **selection)
        except OSError:
            raise forwarder.RejectedSend("source_unavailable") from None
        except ValueError:
            raise forwarder.RejectedSend("selection_changed") from None
        if message != row["message"] or not hmac.compare_digest(row["digest"], _digest(secret, job, packets)):
            raise forwarder.RejectedSend("selection_changed")
        for index in range(row["acknowledged"], len(packets)):
            result = forwarder._send(selection["port"], selection["source"], packets[index], secret, verify_peer=True)
            with self._transaction() as db:
                if index + 1 == len(packets):
                    db.execute("""
                        UPDATE outbox SET acknowledged=?, status='delivered', receiver_status=?,
                        next_attempt=NULL, reason=NULL, job=NULL WHERE message=?
                    """, (index + 1, result, message))
                else:
                    db.execute("UPDATE outbox SET acknowledged=? WHERE message=?", (index + 1, message))
