import sys
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, workflow
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import IntegrationBinding, RepoBinding


@unittest.skipUnless(sys.platform == "darwin", "native development checks use macOS isolation")
class NativeRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state = root / "state"
        self.owner = Actor("研发负责人", "recovery-lab", "owner")
        self.repositories = ("stock", "orders")
        self.bindings = {}
        self.calls = []
        for repo in self.repositories:
            checkout = root / repo
            checkout.mkdir()
            GitWorkspace.git(checkout, "init", "--initial-branch=main")
            (checkout / "service.py").write_text(f"VALUE = '{repo}-base'\n", encoding="utf-8")
            (checkout / "check.py").write_text(
                f"from service import VALUE\nassert VALUE == '{repo}-verified'\nprint(VALUE)\n", encoding="utf-8",
            )
            if repo == "orders":
                (checkout / "integrate.py").write_text(
                    "import json, sys\nfrom pathlib import Path\n"
                    "manifest = Path(sys.argv[1])\n"
                    "bundle = json.loads(manifest.read_text())\n"
                    "for name, repo in bundle['repositories'].items():\n"
                    "    line = (manifest.parent / repo['path'] / 'service.py').read_text().strip()\n"
                    "    assert line == f\"VALUE = '{name}-verified'\", (name, line)\n"
                    "print(bundle['group'])\n",
                    encoding="utf-8",
                )
            GitWorkspace.git(checkout, "add", ".")
            GitWorkspace.git(checkout, "commit", "-m", f"Initialize {repo} acceptance baseline")
            self.bindings[(self.owner.workspace, repo)] = RepoBinding(checkout, ("/usr/bin/python3", "-B", "check.py"))
        self.integrations = {(self.owner.workspace, frozenset(self.repositories)):
                             IntegrationBinding("orders", "integrate.py", "fixed-delivery")}
        self.platform = self.reopen()
        self.clock = 1_800_000_000
        clock = patch.object(workflow, "time", side_effect=lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.project = self.action("create_project", name="中断恢复验收", mode="existing", repos="stock,orders")["id"]
        requirement = self.action("create_requirement", project=self.project, title="固定双仓联调",
                                  source="# 验收\n保留双仓原始提交证据")
        self.action("confirm", requirement=requirement["id"], version=1)
        for employee in self.action("configure_employees"):
            role, identifier = employee["role"], access.employee_id(employee)
            self.action("set_access_grant", project=self.project, kind="employee", subject=identifier,
                        repos=list(self.repositories), write_repos=list(self.repositories) if role == "业务系统开发" else [],
                        environments={"test": ["test"]} if role == "测试" else {})
            if role == "测试":
                self.tester = identifier
            if role == "业务系统开发":
                self.developer = identifier
        self.run = self.action("start_delivery", requirement=requirement["id"], version=1)["key"]
        self.action("start_workflow", run=self.run, development_model="recovery-fixture",
                    source_paths="stock:service.py\norders:service.py", dependencies="orders:stock")

    def prepare_test_stage(self):
        for stage in ("product", "development", "review"):
            self.assertTrue(self.platform.dispatch.tick(), stage)
        delivery = self.delivery()
        self.assertEqual([step["status"] for step in delivery["workflow"]["stages"]], ["completed"] * 3 + ["queued"])
        self.frozen = deepcopy(delivery["commit_group"])
        self.assertEqual({row["repo"] for row in self.frozen["commits"]}, set(self.repositories))
        self.assertEqual(self.calls, ["stock", "orders"])

    def reopen(self):
        platform = Platform(self.state, self.bindings, self.propose, self.integrations)
        platform.models["recovery-fixture"] = {"id": "recovery-fixture", "provider": "local", "label": "Local fixture",
                                               "model": "fixture", "base_url": "http://127.0.0.1:12345/v1",
                                               "workspaces": [self.owner.workspace]}
        return platform

    def propose(self, model, requirement, base, files):
        repo = requirement["repository"]
        self.calls.append(repo)
        self.assertEqual(files, {"service.py": f"VALUE = '{repo}-base'\n"})
        return {"edits": [{"path": "service.py", "old": f"'{repo}-base'", "new": f"'{repo}-verified'"}]}, {
            "request": f"recovery-fixture-{repo}",
        }

    def action(self, operation, **payload):
        return self.platform.apply(self.owner, operation, payload)

    def delivery(self):
        return self.platform.view(self.owner)["runs"][self.run]

    def current_test_stage(self):
        return self.delivery()["workflow"]["stages"][-1]

    def claim_test(self):
        for _ in range(3):
            changed, job = self.platform.dispatch.advance()
            if job is not None:
                self.assertEqual((job.run, job.stage), (self.run, "test"))
                self.assertEqual(job.snapshot["commit_group"], self.frozen)
                return job
            if not changed:
                break
        self.fail("未领取固定双仓提交的测试任务")

    def advance_lease_clock(self):
        self.clock += workflow.LEASE_SECONDS + 1

    def assert_recovery(self, state, reason, restarts):
        step = self.current_test_stage()
        self.assertIn("recovery", step)
        recovery = step["recovery"]
        self.assertEqual((recovery["state"], recovery["reason"], recovery["automatic_restarts"], recovery["limit"]),
                         (state, reason, restarts, 3))
        datetime.fromisoformat(recovery["at"])
        self.assertNotIn("lease", step)

    def test_expired_attempt_budget_survives_restarts_and_owner_recovers_same_group(self):
        self.prepare_test_stage()
        original = self.claim_test()
        outcome = self.platform.dispatch._execute_job(original, ())
        expired = [original]
        for count in range(1, 4):
            self.advance_lease_clock()
            self.platform = self.reopen()
            replacement = self.claim_test()
            self.assert_recovery("recovering", "lease_expired", count)
            self.assertNotIn(replacement.lease, {job.lease for job in expired})
            self.assertFalse(self.platform.dispatch.finish(expired[-1], outcome))
            expired.append(replacement)

        self.advance_lease_clock()
        self.platform = self.reopen()
        changed, job = self.platform.dispatch.advance()
        self.assertTrue(changed)
        self.assertIsNone(job)
        self.assert_recovery("attention", "lease_expired", 3)
        blocked = self.delivery()
        self.assertEqual((blocked["workflow"]["status"], blocked["commit_group"]), ("blocked", self.frozen))
        self.assertEqual(self.platform.dispatch.advance(), (False, None))
        self.assertIsNone(blocked["validation"])
        self.assertFalse(blocked["validation_history"])
        self.assertFalse(self.platform.dispatch.finish(expired[-1], outcome))

        editor = Actor("项目编辑者", self.owner.workspace, "editor")
        with self.assertRaises(PlatformError) as denied:
            self.platform.apply(editor, "retry_workflow", {"run": self.run})
        self.assertEqual(denied.exception.status, 403)
        self.action("retry_workflow", run=self.run)
        self.assert_recovery("manual", "lease_expired", 3)
        manual = self.claim_test()
        self.advance_lease_clock()
        self.platform = self.reopen()
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        self.assert_recovery("attention", "lease_expired", 3)
        self.assertFalse(self.platform.dispatch.finish(manual, outcome))

        self.action("retry_workflow", run=self.run)
        final = self.claim_test()
        self.assertNotIn(final.lease, {job.lease for job in [*expired, manual]})
        self.assertTrue(self.platform.dispatch.finish(final, self.platform.dispatch._execute_job(final, ())))
        done = self.delivery()
        self.assertEqual((done["status"], done["workflow"]["status"]), ("tracked_verified", "completed"))
        self.assertEqual(done["workflow"]["round"], 1)
        self.assert_recovery("completed", "lease_expired", 3)
        self.assertEqual(done["commit_group"], self.frozen)
        self.assertEqual(done["integration_validation"]["commits"], self.frozen["commits"])
        self.assertEqual({row["repo"]: row["commit"] for row in done["validation"]},
                         {row["repo"]: row["commit"] for row in self.frozen["commits"]})
        self.assertEqual([packet["target_role"] for packet in done["handoffs"]], ["产品", "业务系统开发", "研发", "测试"])
        self.assertEqual(len(done["validation_history"]), 1)
        self.assertEqual(self.calls, ["stock", "orders"])

    def test_revoked_expired_lease_does_not_spend_the_interruption_budget(self):
        self.prepare_test_stage()
        old = self.claim_test()
        receipt = self.platform.dispatch._execute_job(old, ())
        self.action("revoke_access_grant", project=self.project, kind="employee", subject=self.tester)
        self.advance_lease_clock()
        self.platform = self.reopen()
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        step = self.current_test_stage()
        self.assertEqual(step["status"], "waiting_employee")
        self.assertNotIn("recovery", step)
        self.assertFalse(self.platform.dispatch.finish(old, receipt))
        self.assertIsNone(self.delivery()["validation"])

        self.action("set_access_grant", project=self.project, kind="employee", subject=self.tester,
                    repos=list(self.repositories), environments={"test": ["test"]})
        fresh = self.claim_test()
        self.assertNotEqual(old.lease, fresh.lease)
        self.assertNotIn("recovery", self.current_test_stage())
        self.assertTrue(self.platform.dispatch.finish(fresh, self.platform.dispatch._execute_job(fresh, ())))
        self.assertEqual(self.delivery()["status"], "tracked_verified")

    def test_unexpected_executor_exception_is_recorded_before_lease_expiry(self):
        self.prepare_test_stage()
        with (self.assertLogs(workflow.LOGGER, level="ERROR"),
              patch.object(self.platform.dispatch, "_execute_job", side_effect=RuntimeError("private detail"))):
            self.assertTrue(self.platform.dispatch.tick())
        interrupted_at = self.clock
        self.platform = self.reopen()
        persisted = self.current_test_stage()
        self.assertEqual(persisted["recovery"]["reason"], "executor_interrupted")
        self.assertNotIn("private detail", str(persisted))
        self.assertIsNone(self.delivery()["validation"])
        replacement = self.claim_test()
        self.assertEqual(self.clock, interrupted_at)
        self.assert_recovery("recovering", "executor_interrupted", 1)
        self.assertTrue(self.platform.dispatch.finish(replacement, self.platform.dispatch._execute_job(replacement, ())))
        self.assert_recovery("completed", "executor_interrupted", 1)
        self.assertEqual(len(self.delivery()["validation_history"]), 1)

    def test_orphaned_execution_lock_does_not_spend_additional_restarts(self):
        self.prepare_test_stage()
        old = self.claim_test()
        with self.platform.tracked.validation_slot(old.workspace, old.run) as slot:
            self.assertIsNotNone(slot)
            self.advance_lease_clock()
            self.platform = self.reopen()
            with patch.object(self.platform.dispatch, "_execute_job", wraps=self.platform.dispatch._execute_job) as execute:
                for _ in range(5):
                    self.assertTrue(self.platform.dispatch.tick())
                    self.assert_recovery("recovering", "lease_expired", 1)
                    self.assertNotIn("lock_retry_at", self.current_test_stage())
                    self.advance_lease_clock()
                execute.assert_not_called()
            self.assertIsNone(self.delivery()["validation"])

        self.assertTrue(self.platform.dispatch.tick())
        self.assert_recovery("completed", "lease_expired", 1)
        done = self.delivery()
        self.assertEqual(done["commit_group"], self.frozen)
        self.assertEqual(done["integration_validation"]["commits"], self.frozen["commits"])
        self.assertEqual(len(done["validation_history"]), 1)

    def test_regrant_cannot_reactivate_pending_publication_after_recovery_hold(self):
        worker = self.platform.dispatch
        self.assertEqual(worker.advance(), (True, None))
        _, initial = worker.advance()
        self.assertEqual(initial.stage, "development")
        outcome = worker._execute_job(initial, ())
        self.assertTrue(worker._save_publication(initial, outcome))
        staged = outcome["repositories"]
        part = staged[0]
        checkout = self.bindings[(self.owner.workspace, part["repo"])].path
        ref = f"refs/ai-rd/{self.owner.workspace}/{self.run}/{part['commit']}"
        GitWorkspace.git(checkout, "update-ref", ref, part["commit"])
        for _ in range(3):
            self.advance_lease_clock()
            changed, recovered = worker.advance()
            self.assertTrue(changed)
            self.assertEqual(recovered.snapshot["publication"]["repositories"], staged)
        self.advance_lease_clock()
        self.assertEqual(worker.advance(), (True, None))
        held = self.delivery()["workflow"]["stages"][1]
        self.assertTrue(held["publication_pending"])
        self.assertEqual(held["recovery"]["state"], "attention")

        self.action("revoke_access_grant", project=self.project, kind="employee", subject=self.developer)
        self.action("set_access_grant", project=self.project, kind="employee", subject=self.developer,
                    repos=list(self.repositories), write_repos=list(self.repositories), environments={})
        with self.assertRaises(PlatformError) as denied_before_cleanup:
            self.action("retry_workflow", run=self.run)
        self.assertEqual(denied_before_cleanup.exception.status, 403)

        self.assertEqual(worker.advance(), (True, None))
        stopped = self.delivery()
        stage = stopped["workflow"]["stages"][1]
        self.assertNotIn("publication_pending", stage)
        self.assertEqual(stage["recovery"]["state"], "stopped")
        self.assertTrue(stage["recovery"]["invalidated"])
        self.assertEqual(stopped["workflow"]["status"], "blocked")
        self.assertNotIn("commit_group", stopped)
        self.assertTrue(all(task["change"] is None for task in stopped["tasks"]))
        self.assertNotEqual(GitWorkspace.git(checkout, "rev-parse", "--verify", ref, check=False).returncode, 0)
        with self.assertRaises(PlatformError) as denied_after_cleanup:
            self.action("retry_workflow", run=self.run)
        self.assertEqual(denied_after_cleanup.exception.status, 403)
        self.assertFalse(worker.finish(recovered, outcome))
        self.assertEqual(self.calls, ["stock", "orders"])


if __name__ == "__main__":
    unittest.main()
