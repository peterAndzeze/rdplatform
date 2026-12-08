import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, domain, maintenance, workflow
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


@unittest.skipUnless(sys.platform == "darwin", "native development checks use macOS isolation")
class RecoveryImprovementTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/private/tmp", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.repo = root / "orders"
        self.repo.mkdir()
        GitWorkspace.git(self.repo, "init", "--initial-branch=main")
        (self.repo / "service.py").write_text("VALUE = 'baseline'\n", encoding="utf-8")
        (self.repo / "check.py").write_text(
            "from service import VALUE\nassert VALUE.startswith('verified-')\nprint(VALUE)\n", encoding="utf-8",
        )
        self.commit("固定受保护检查")
        self.owner = Actor("改进负责人", "recovery-improvement", "owner", "owner-review")
        self.editor = Actor("具名改进复核人", self.owner.workspace, "editor", "human-review")
        self.clock = 1_800_000_000
        epoch = patch.object(workflow, "time", side_effect=lambda: self.clock)
        stamp = patch.object(domain, "datetime", wraps=datetime)
        epoch.start()
        self.addCleanup(epoch.stop)
        stamp.start().now.side_effect = lambda zone=UTC: datetime.fromtimestamp(self.clock, tz=zone)
        self.addCleanup(stamp.stop)

        self.state_path = root / "state"
        self.bindings = {(self.owner.workspace, "orders"):
                         RepoBinding(self.repo, ("/usr/bin/python3", "-B", "check.py"), "订单受保护检查")}
        self.platform = Platform(self.state_path, self.bindings)
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.editor))
        self.project = self.make_project("原生岗位改进验收")
        self.action("set_access_grant", project=self.project, kind="member", subject=self.editor.identity,
                    repos=["orders"], environments={"test": ["read"]})

    def action(self, action, *, actor=None, **payload):
        return self.platform.apply(actor or self.owner, action, payload)

    def commit(self, message):
        GitWorkspace.git(self.repo, "add", ".")
        GitWorkspace.git(self.repo, "commit", "-m", message)
        return GitWorkspace.git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def make_project(self, name):
        project = self.action("create_project", name=name, mode="existing", repos="orders")["id"]
        for employee in self.action("configure_employees"):
            environment = {"test": ["test"]} if employee["role"] == "测试" else {}
            self.action("set_access_grant", project=project, kind="employee", subject=access.employee_id(employee),
                        repos=["orders"], environments=environment)
        return project

    def make_delivery(self, name, *, project=None, passing=True):
        self.clock += 1
        requirement = self.action("create_requirement", project=project or self.project, title=name,
                                  source=f"# 验收\n验证 {name} 的固定 Git 快照。")
        self.action("confirm", requirement=requirement["id"], version=1)
        run = self.action("start_delivery", requirement=requirement["id"], version=1)["key"]
        value = f"verified-{name}" if passing else f"rejected-{name}"
        (self.repo / "service.py").write_text(f"VALUE = '{value}'\n", encoding="utf-8")
        commit = self.commit(f"验收 {name}")
        self.action("tracked_commit", run=run, repo="orders", commit=commit)
        self.action("start_workflow", run=run)
        return run, commit

    def run_view(self, run, *, actor=None):
        return self.platform.view(actor or self.owner)["runs"][run]

    def incidents(self, run, *, actor=None):
        board = self.run_view(run, actor=actor).get("improvement", {})
        return [event for child in board.get("children", ()) if child["kind"] == "native_recovery_review"
                for event in child["events"] if event["source"] == "native_role_interruption"]

    def take_test(self, run):
        for _ in range(6):
            changed, job = self.platform.dispatch.advance()
            self.assertTrue(changed)
            if job is not None:
                self.assertEqual((job.run, job.stage), (run, "test"))
                return job
        self.fail("未领取固定 Git 测试")

    def expire(self):
        self.clock += workflow.LEASE_SECONDS + 1

    def exhaust(self, run):
        self.take_test(run)
        for _ in range(3):
            self.expire()
            self.take_test(run)
            self.assertEqual(self.incidents(run), [])
        self.expire()
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        self.assertEqual(self.run_view(run)["workflow"]["stages"][-1]["recovery"]["state"], "attention")

    def execute_test(self, job):
        outcome = self.platform.dispatch._execute_job(job, ())
        self.assertTrue(self.platform.dispatch.finish(job, outcome))
        run = self.run_view(job.run)
        self.assertEqual(run["status"], "tracked_verified")
        return next(row for row in run["trace"]["events"] if row["kind"] == "check" and row["passed"] is True)

    def recover(self, run):
        self.action("retry_workflow", run=run)
        return self.execute_test(self.take_test(run))

    def review(self, run, event, *, resolution="verified", reason="固定提交的受保护检查已核验"):
        return self.action("review_native_recovery", actor=self.editor, run=run, event=event["id"],
                           revision=event["native_revision"], resolution=resolution, reason=reason)

    def bind(self, run, event, followup, trace, *, actor=None):
        return self.action("record_native_recovery_followup", actor=actor or self.editor, run=run, event=event["id"],
                           revision=event["native_revision"], followup=followup, trace=trace)

    def test_only_exhaustion_creates_one_task_with_frozen_execution_coordinates(self):
        transient, _ = self.make_delivery("single-outage")
        self.take_test(transient)
        self.expire()
        self.execute_test(self.take_test(transient))
        self.assertEqual(self.incidents(transient), [])

        run, commit = self.make_delivery("repeated-outage")
        self.exhaust(run)
        events = self.incidents(run)
        self.assertEqual(len(events), 1, events)
        event, = events
        self.assertEqual((event["state"], event["native_revision"]), ("open", 0))
        evidence = event["evidence"]
        self.assertEqual((evidence["round"], evidence["stage"], evidence["reason"], evidence["automatic_restarts"]),
                         (1, "test", "lease_expired", 3))
        self.assertEqual(evidence["commits"], {"orders": commit})
        self.assertTrue(evidence["baselines"]["orders"])
        trace = next(row for row in self.run_view(run)["trace"]["events"] if row["id"] == evidence["trace"])
        self.assertEqual(trace["action"], "native_recovery_attention")

        self.action("retry_workflow", run=run)
        self.take_test(run)
        self.expire()
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        second, = self.incidents(run)
        self.assertEqual((second["id"], second["evidence"]["trace"], second["native_revision"]),
                         (event["id"], evidence["trace"], 0))

    def test_human_can_confirm_recovery_only_after_the_same_frozen_git_test_passes(self):
        run, commit = self.make_delivery("frozen-recovery")
        self.exhaust(run)
        events = self.incidents(run)
        self.assertEqual(len(events), 1, events)
        event, = events
        self.assertIsNone(event.get("recovery"))
        with self.assertRaises(PlatformError) as unproven:
            self.review(run, event)
        self.assertEqual(unproven.exception.status, 409)

        trace = self.recover(run)
        event, = self.incidents(run)
        self.assertEqual(event["state"], "open")
        self.assertEqual(event["recovery"]["trace"], trace["id"])
        self.assertEqual(event["recovery"]["commits"], {"orders": commit})
        self.assertEqual(event["recovery"]["suites"], {"repo:orders": "订单受保护检查"})
        self.review(run, event)
        saved, = self.incidents(run)
        self.assertEqual(saved["state"], "done")
        self.assertEqual(saved["native_review"]["actor"]["id"], self.editor.identity)
        self.assertEqual(saved["native_review"]["resolution"], "verified")
        with self.assertRaises(PlatformError) as stale:
            self.review(run, event, resolution="dismiss", reason="旧版本重复提交")
        self.assertEqual(stale.exception.status, 409)

    def test_discovery_command_fingerprints_changed_protected_test_files(self):
        test_directory = self.repo / "tests"
        test_directory.mkdir()
        contract = test_directory / "test_contract.py"
        original = "import unittest\n\nclass Contract(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(3, 3)\n"
        contract.write_text(original, encoding="utf-8")
        before = self.commit("固定受保护的测试发现目录")
        contract.write_text(original.replace("assertEqual(3, 3)", "assertEqual(4, 4)"), encoding="utf-8")
        after = self.commit("保持执行命令并修改目录中的测试")
        binding = RepoBinding(self.repo, ("/usr/bin/python3", "-m", "unittest", "discover", "-s", "tests"),
                              protected_paths=("tests/",))
        fingerprint = self.platform.tracked._check_entry_sha256
        self.assertNotEqual(fingerprint(binding, before), fingerprint(binding, after))

    def test_followup_requires_independent_later_same_scope_and_recipe_git_evidence(self):
        run, original = self.make_delivery("independent-origin")
        self.exhaust(run)
        origin_trace = self.recover(run)

        earlier, _ = self.make_delivery("verified-too-early")
        earlier_trace = self.execute_test(self.take_test(earlier))
        self.clock += 2
        event, = self.incidents(run)
        self.review(run, event)

        followup, commit = self.make_delivery("verified-followup")
        trace = self.execute_test(self.take_test(followup))
        self.assertNotEqual(commit, original)

        foreign_project = self.make_project("无关项目的等价检查")
        foreign, _ = self.make_delivery("unrelated-project", project=foreign_project)
        foreign_trace = self.execute_test(self.take_test(foreign))

        check_path = self.repo / "check.py"
        original_check = check_path.read_text(encoding="utf-8")
        check_path.write_text(original_check + "print('updated check entrypoint')\n", encoding="utf-8")
        self.commit("相同命令和套件使用不同检查脚本")
        changed_script, _ = self.make_delivery("same-command-different-check-entrypoint")
        changed_script_trace = self.execute_test(self.take_test(changed_script))
        check_path.write_text(original_check, encoding="utf-8")
        self.commit("恢复原受保护检查脚本")

        switched = {(self.owner.workspace, "orders"):
                    RepoBinding(self.repo, ("/usr/bin/python3", "-B", "-X", "utf8", "check.py"), "订单受保护检查")}
        self.platform = Platform(self.state_path, switched)
        changed_recipe, _ = self.make_delivery("same-suite-different-command")
        changed_trace = self.execute_test(self.take_test(changed_recipe))

        event, = self.incidents(run, actor=self.editor)
        options = {option["run"]: option for option in event.get("followup_options", ())}
        self.assertEqual(set(options), {followup}, options)
        self.assertEqual(options[followup]["trace"], trace["id"])
        self.assertEqual(options[followup]["automatic_restarts"], 0)
        for target, evidence in ((run, origin_trace["id"]), (earlier, earlier_trace["id"]),
                                 (foreign, foreign_trace["id"]), (changed_recipe, changed_trace["id"]),
                                 (changed_script, changed_script_trace["id"]),
                                 (followup, earlier_trace["id"]), (followup, "unknown-receipt")):
            with self.subTest(target=target, evidence=evidence):
                with self.assertRaises(PlatformError) as denied:
                    self.bind(run, event, target, evidence, actor=self.owner)
                self.assertIn(denied.exception.status, (403, 404, 409))

        self.bind(run, event, followup, trace["id"])
        linked, = self.incidents(run, actor=self.editor)
        self.assertEqual(linked["native_followup"]["run"], followup)
        self.assertEqual(linked["native_followup"]["trace"], trace["id"])
        self.assertEqual(linked["native_followup"]["commits"], {"orders": commit})
        self.assertEqual(linked["native_followup"]["recorded_by"]["id"], self.editor.identity)
        self.assertEqual(linked["native_followup"]["automatic_restarts"], 0)
        self.assertTrue(linked["followup_current"])
        try:
            self.bind(run, event, followup, trace["id"])
        except PlatformError as stale:
            self.assertEqual(stale.status, 409)
        same, = self.incidents(run)
        self.assertEqual(same["native_followup"], linked["native_followup"])

        requirement = self.run_view(followup)["requirement"]
        revision = self.action("revise", requirement=requirement, source="# 验收\n新的交付证据须按新版本执行。")
        self.action("confirm", requirement=requirement, version=revision["number"])
        archived, = self.incidents(run)
        self.assertFalse(archived["followup_current"])
        self.assertEqual(archived["native_followup"], linked["native_followup"])

    def test_project_editor_without_test_evidence_permission_cannot_review(self):
        run, _ = self.make_delivery("private-execution-evidence")
        self.exhaust(run)
        event, = self.incidents(run)
        self.action("set_access_grant", project=self.project, kind="member", subject=self.editor.identity,
                    repos=["orders"], environments={})
        self.assertNotIn("improvement", self.run_view(run, actor=self.editor))
        with self.assertRaises(PlatformError) as denied:
            self.review(run, event, resolution="dismiss", reason="无法读取测试环境证据")
        self.assertEqual(denied.exception.status, 403)
        outside = Actor("外部空间负责人", "other-workspace", "owner", "other-owner")
        with self.assertRaises(PlatformError) as outside_scope:
            self.action("review_native_recovery", actor=outside, run=run, event=event["id"],
                        revision=event["native_revision"], resolution="dismiss", reason="另一个空间")
        self.assertEqual(outside_scope.exception.status, 404)
        self.assertIsNone(self.incidents(run)[0].get("native_review"))

    def test_business_failure_remains_a_check_and_dismissal_needs_no_pass_proof(self):
        failing, _ = self.make_delivery("actual-assertion-failure", passing=False)
        job = self.take_test(failing)
        self.assertTrue(self.platform.dispatch.finish(job, self.platform.dispatch._execute_job(job, ())))
        failed_run = self.run_view(failing)
        self.assertEqual(failed_run["status"], "tracked_failed")
        self.assertTrue(any(row["kind"] == "check" and row["passed"] is False for row in failed_run["trace"]["events"]))
        self.assertEqual(self.incidents(failing), [])

        dismissed, _ = self.make_delivery("maintenance-outage")
        self.exhaust(dismissed)
        event, = self.incidents(dismissed)
        self.review(dismissed, event, resolution="dismiss", reason="维护窗内已知中断，无需独立跟进")
        saved, = self.incidents(dismissed)
        self.assertEqual((saved["state"], saved["native_review"]["resolution"]), ("done", "dismiss"))
        self.assertFalse(saved.get("followup_options"))


if __name__ == "__main__":
    unittest.main()
