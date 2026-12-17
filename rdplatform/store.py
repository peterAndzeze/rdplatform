import json
import sqlite3
from contextlib import contextmanager

from . import dispatch_maintenance


class Store:
    def __init__(self, path):
        self.path = path
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workspace (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            dispatch_maintenance.initialize(db)

    @contextmanager
    def transaction(self, write=True):
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def workspaces(db):
        return [row[0] for row in db.execute("SELECT id FROM workspace ORDER BY id")]

    @staticmethod
    def load(db, workspace):
        row = db.execute("SELECT state FROM workspace WHERE id = ?", (workspace,)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def save(db, workspace, state):
        if state.get("product_teams"):
            from . import team_memory
            team_memory.capture(state)
        db.execute(
            "INSERT INTO workspace (id,state) VALUES (?,?) "
            "ON CONFLICT(id) DO UPDATE SET state=excluded.state",
            (workspace, json.dumps(state, ensure_ascii=False)),
        )
