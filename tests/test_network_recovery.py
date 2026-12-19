"""Recovery must preserve independent project approvals, scope, and original effects."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from rdplatform.domain import PlatformError

COMMAND = dict(
    workspace="lab",
    product="retail",
    operation="1" * 32,
    proof="f" * 64,
    inputs=[3, 3, 2, 110, 6],
    effects={"stock": [2], "refund": [220], "notice": [1]},
)


def permit(workspace, product, project, proof):
    return (workspace, product, proof) == ("lab", "retail", "f" * 64) and project in COMMAND["effects"]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        import importlib.util

        self.assertIsNotNone(
            importlib.util.find_spec("rdplatform.network_recovery"),
            "durable multi-project effects missing",
        )
        from rdplatform.network_recovery import RecoveryLedger

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "recovery.db"
        self.open = lambda: RecoveryLedger(self.path)
        self.api = self.open()

    def test_takeover_keeps_prior_receipt_and_requires_complete_reconciliation(self):
        first = self.api.post(COMMAND, "stock", authorize=permit)
        with self.assertRaises(PlatformError):
            self.open().reconcile(COMMAND, authorize=permit)
        peer = self.open()
        self.assertEqual(first, peer.post(COMMAND, "stock", authorize=permit))
        for project in ("refund", "notice"):
            peer.post(COMMAND, project, authorize=permit)
        rows = self.open().reconcile(COMMAND, authorize=permit)
        self.assertEqual(rows["stock"], first)
        self.assertEqual(len({r["receipt"] for r in rows.values()}), 3)
        self.assertEqual({p: r["value"] for p, r in rows.items()}, COMMAND["effects"])

    def test_concurrent_cold_workers_cannot_create_duplicate_postings(self):
        with ThreadPoolExecutor(12) as pool:
            rows = list(
                pool.map(
                    lambda p: self.api.post(COMMAND, p, authorize=permit),
                    ["stock", "notice", "refund"] * 24,
                )
            )
        self.assertEqual(len({r["receipt"] for r in rows}), 3)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM network_effects").fetchone()[0], 3)

    def test_changing_even_unexecuted_branch_inputs_or_commits_on_replay_is_rejected(self):
        self.api.post(COMMAND, "stock", authorize=permit)
        for changes in (
            {"proof": "b" * 64},
            {"effects": dict(COMMAND["effects"], refund=[660])},
            {"inputs": [3, 3, 6, 110, 6]},
            {"effects": dict(COMMAND["effects"], notice=[True])},
        ):
            with self.subTest(changes=changes), self.assertRaises(PlatformError):
                self.open().post({**COMMAND, **changes}, "refund", authorize=lambda *a: True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM network_effects").fetchone()[0], 1)

    def test_revocation_on_another_branch_blocks_read_replay_and_new_effect(self):
        self.api.post(COMMAND, "stock", authorize=permit)
        for auth in (lambda *a: a[2] != "refund", lambda *a: 1):
            for project in ("stock", "refund", "notice"):
                with self.assertRaises(PlatformError) as ex:
                    self.api.post(COMMAND, project, authorize=auth)
                self.assertEqual(ex.exception.status, 403)
            with self.assertRaises(PlatformError) as ex:
                self.api.reconcile(COMMAND, authorize=auth)
            self.assertEqual(ex.exception.status, 403)

    def test_namespace_isolation_even_with_same_operation_and_project_ids(self):
        first = self.api.post(COMMAND, "stock", authorize=permit)
        for change in (dict(workspace="other"), dict(product="other")):
            command = {**COMMAND, **change}
            with self.assertRaises(PlatformError):
                self.api.post(command, "stock", authorize=permit)
            second = self.api.post(command, "stock", authorize=lambda *a: True)
            self.assertNotEqual(first["receipt"], second["receipt"])
        with self.assertRaises(PlatformError):
            self.api.post(COMMAND, "unknown", authorize=permit)

    def test_corrupt_value_cannot_be_repaired_by_overwriting_existing_receipt(self):
        for project in COMMAND["effects"]:
            self.api.post(COMMAND, project, authorize=permit)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE network_effects SET value='[660]' WHERE project='refund'")
        with self.assertRaises(PlatformError):
            self.api.reconcile(COMMAND, authorize=permit)
        with self.assertRaises(PlatformError):
            self.api.post(COMMAND, "refund", authorize=permit)

    def test_never_projects_failed_stale_or_relabelled_commits_to_recovery(self):
        from copy import deepcopy
        from rdplatform.network_recovery import commands
        from rdplatform.team_memory import digest

        nodes = []
        for i, p in enumerate(COMMAND["effects"]):
            refs = [dict(repo=p, base="a" * 40, commit="b" * 40)]
            group = "CG-" + digest(["lab", p, refs])
            nodes.append(dict(project=p, run=p, commits=refs, group=group, approved=True))
        result = dict(
            id="day3",
            inputs=COMMAND["inputs"],
            trace="2" * 32,
            expected=[[2], [220], [1]],
            actual=[[2], [220], [1]],
            passed=True,
        )
        record = dict(
            groups={n["project"]: n["group"] for n in nodes},
            passed=True,
            results=[result],
            scope="3" * 64,
        )
        trial = dict(record, scope="4" * 64, results=[dict(result, trace="5" * 32)])
        panel = dict(
            phase="passed",
            limited=False,
            nodes=nodes,
            receipts=[dict(record, digest=digest(record))],
            trials=[dict(trial, digest=digest(trial))],
        )
        target = {"day3": COMMAND["operation"]}
        (row,) = commands("lab", "retail", panel, target)
        self.assertEqual(row["effects"], COMMAND["effects"])
        self.assertEqual(row["proof"], digest(record))
        for tamper in ("revoke", "receipt", "group", "trial", "commit", "permission", "case"):
            replay = deepcopy(panel)
            if tamper == "revoke":
                replay["phase"] = "stale"
            if tamper == "receipt":
                replay["receipts"][0]["results"][0]["actual"][1] = [660]
            if tamper == "group":
                replay["nodes"][1]["group"] = "other"
            if tamper == "trial":
                replay["trials"][0]["passed"] = False
            if tamper == "commit":
                replay["nodes"][1]["commits"][0]["commit"] = "c" * 40
            if tamper == "permission":
                replay["nodes"][0]["approved"] = False
            with self.subTest(tamper=tamper), self.assertRaises(PlatformError):
                commands("lab", "retail", replay, target if tamper != "case" else {})

    def test_unsigned_or_partial_review_never_grants_restore_authority(self):
        from rdplatform import network_recovery
        from tests.test_project_network import NetworkTests

        self.assertTrue(hasattr(network_recovery, "registered"))
        suite = NetworkTests()
        try:
            suite.setUp()
            key = suite.seed_checked(suite.run_probe)
            self.assertTrue(suite.worker.tick())
            self.assertEqual(suite.panel()["phase"], "review")
            for user in [suite.owner, suite.writer, suite.reader]:
                with self.subTest(user=user), self.assertRaises(PlatformError):
                    network_recovery.registered(suite.app, user, key, {"boundary": "1" * 32})
        finally:
            suite.doCleanups()
