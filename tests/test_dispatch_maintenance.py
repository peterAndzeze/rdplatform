import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rdplatform.store import Store


class DispatchMaintenanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "platform.sqlite3"

    def run_cli(self, *args, root=None, error=False):
        from rdplatform import dispatch_maintenance as control

        report = io.StringIO()
        errors = io.StringIO()
        with redirect_stdout(report), redirect_stderr(errors):
            if error:
                with self.assertRaises(SystemExit) as bad:
                    control.main(["--data-dir", str(root or self.root), *args])
                self.assertNotEqual(bad.exception.code, 0)
                self.assertEqual(report.getvalue(), "")
                return errors.getvalue()
            control.main(["--data-dir", str(root or self.root), *args])
        return json.loads(report.getvalue())

    def seed(self, workers=2):
        from rdplatform import dispatch_maintenance as control

        store = Store(self.path)
        with store.transaction() as db:
            store.save(db, "sensitive", {"payload": "tenant data stays unchanged"})
            control.configure(db, workers)
        return store

    def test_status_does_not_create_a_missing_database(self):
        self.assertIn("platform.sqlite3", self.run_cli("status", error=True))
        self.assertFalse(self.path.exists())

    def test_status_and_idempotent_changes_only_affect_the_selected_worker(self):
        from rdplatform import dispatch_maintenance as control

        store = self.seed()
        self.assertEqual(self.run_cli("status"), {"clients": [
            {"id": "local-worker-1", "paused": False}, {"id": "local-worker-2", "paused": False},
        ]})
        self.assertTrue(self.run_cli("pause", "local-worker-1")["changed"])
        self.assertFalse(self.run_cli("pause", "local-worker-1")["changed"])
        with store.transaction(write=False) as db:
            self.assertTrue(control.paused(db, "local-worker-1"))
            self.assertFalse(control.paused(db, "local-worker-2"))
            self.assertEqual(control.paused_clients(db), {"local-worker-1"})
            self.assertEqual(store.load(db, "sensitive"), {"payload": "tenant data stays unchanged"})
        self.assertTrue(self.run_cli("resume", "local-worker-1")["changed"])
        self.assertFalse(self.run_cli("resume", "local-worker-1")["changed"])

    def test_old_pause_survives_thread_mode_and_slot_count_changes(self):
        from rdplatform import dispatch_maintenance as control

        store = self.seed(workers=3)
        self.run_cli("pause", "local-worker-3")
        with store.transaction() as db:
            control.configure(db, None)
        self.assertEqual(self.run_cli("status"), {"clients": []})
        self.run_cli("resume", "local-worker-3", error=True)
        with store.transaction() as db:
            control.configure(db, 2)
        self.run_cli("pause", "local-worker-3", error=True)
        with store.transaction() as db:
            control.configure(db, 3)
        self.assertEqual(self.run_cli("status")["clients"][-1], {"id": "local-worker-3", "paused": True})

    def test_cli_refuses_absolute_aliases_and_a_symlink_database(self):
        self.seed()
        for invalid in ("local-worker-0", "local-worker-3", "local-worker-5", "local-worker-01", "../local-worker-1"):
            self.run_cli("pause", invalid, error=True)
        folder = self.root / "linked"
        folder.mkdir()
        (folder / self.path.name).symlink_to(self.path)
        self.run_cli("pause", "local-worker-1", root=folder, error=True)
        self.assertFalse(self.run_cli("status")["clients"][0]["paused"])

    def test_uninitialized_database_stays_unchanged_and_uri_path_is_literal(self):
        with sqlite3.connect(self.path) as database:
            database.execute("CREATE TABLE unrelated (id INTEGER)")
        original = self.path.read_bytes()
        self.run_cli("status", error=True)
        self.assertEqual(self.path.read_bytes(), original)

        folder = self.root / "fixture ? mode=memory # 中文"
        folder.mkdir()
        self.path = folder / self.path.name
        self.seed(workers=1)
        self.assertTrue(self.run_cli("pause", "local-worker-1", root=folder)["paused"])
