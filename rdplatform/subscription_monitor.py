"""Scope local queue progress to the current run and consent without retaining source text."""

import hmac
import json
import os
import sqlite3
from contextlib import closing
from time import time

from . import conversation_events


def _scope(secret, env, selection):
    fields = ("source", "channel", "run", "version", "grant_revision", "semantic_revision", "port")
    payload = ["outbox-scope-v1", env, *(selection[key] for key in fields)]
    return hmac.digest(secret.encode(), json.dumps(payload).encode(), "sha256").hex()


def index_job(db, message, job, secret):
    env = job["secret_env"]
    scope = _scope(secret, env, job["selection"])
    db.execute("INSERT OR IGNORE INTO outbox_monitor(message,scope,changed) VALUES(?,?,?)",
               (message, scope, time()))


def initialize(db):
    # Final status updates erase the job, including its file path. Never copy those coordinates.
    db.execute("""CREATE TABLE IF NOT EXISTS outbox_monitor (
                   message TEXT PRIMARY KEY, scope TEXT NOT NULL, changed REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS outbox_scope ON outbox_monitor(scope, changed DESC)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS update_outbox_monitor
                  AFTER UPDATE OF status, acknowledged, attempts ON outbox
                  BEGIN
                    UPDATE outbox_monitor SET changed=(julianday('now')-2440587.5)*86400
                    WHERE message=NEW.message;
                  END""")


def _snapshot(path, scopes, summary):
    marks = ",".join("?" for _ in scopes)
    rows = f" FROM outbox_monitor JOIN outbox USING(message) WHERE scope IN ({marks})"
    # A busy or offline local sender must not block unrelated project pages.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for row in db.execute("SELECT status, COUNT(*) AS n, MIN(next_attempt) AS due, "
                              "SUM(attempts>1) AS retries" + rows + " GROUP BY status", scopes):
            status = row["status"]
            if status in ("delivered", "retrying", "stopped", "queued"):
                summary[status] = row["n"]
            if status == "retrying":
                summary["next_attempt"] = row["due"]
            if status == "delivered":
                summary["recovered"] = row["retries"]
        summary["history"] = [dict(row) for row in db.execute(
            "SELECT changed AS at, status, attempts, acknowledged" + rows +
            " ORDER BY changed DESC, outbox_monitor.rowid DESC LIMIT 8", scopes)]


def conversation(state, project, run, config, sender, owner, turns):
    if not owner:
        return None
    policies = conversation_events.policies(state, project, config)
    if not policies:
        return None
    managed = [row for row in policies if sender and row["configured"] and row["kind"] == "session"]
    summary = dict(managed=bool(managed), available=True, enabled=sum(row["enabled"] for row in policies),
                   semantic=sum(row["semantic_enabled"] for row in policies), received=turns["total"],
                   classified=sum(turns["classified"].values()), queued=0, retrying=0, delivered=0,
                   stopped=0, recovered=0, next_attempt=None, history=[])
    scopes = []
    for row in managed:
        if not row["semantic_enabled"]:
            continue
        source = config[row["source"]]
        env = source["secret_env"]
        secret = os.environ.get(env, "")
        if len(secret) < 32:
            return {**summary, "available": False}
        selection = dict(source=row["source"], channel=source["channel"], run=run["key"], version=run["version"],
                         port=sender.port, grant_revision=row["revision"], semantic_revision=row["semantic_revision"])
        scopes.append(_scope(secret, env, selection))
    if scopes:
        try:
            _snapshot(sender.outbox.database, scopes, summary)
        except sqlite3.Error:
            summary["available"] = False
    return summary
