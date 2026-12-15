import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


class ManualCompletionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.owner = Actor("管理员", "local", "owner", "owner-user")
        self.editor = Actor("项目负责人", "local", "editor", "editor-user")
        self.viewer = Actor("只读成员", "local", "viewer", "viewer-user")
        bindings = {}
        for name in ("orders", "ledger"):
            path = self.root / name
            path.mkdir()
            GitWorkspace.git(path, "init", "--initial-branch=main")
            self.commit(name, "print('baseline')")
            bindings["local", name] = RepoBinding(path, (sys.executable, "-B", "check.py"))
        self.system = Platform(self.root / "state", tracked_repos=bindings)
        maintenance.register_bootstrap(self.system.store, (self.owner, self.editor, self.viewer))

    def start(self, repos="orders"):
        self.project = self.op("create_project", name="流水线", mode="existing", repos=repos)["id"]
        self.req = self.op("create_requirement", project=self.project, title="添加回执", source="按版本记录提交")["id"]
        self.op("confirm", requirement=self.req, version=1)
        self.run = self.op("start_delivery", requirement=self.req, version=1)["key"]

    def commit(self, repo, content):
        path = self.root / repo
        (path / "check.py").write_text(content, encoding="utf-8")
        GitWorkspace.git(path, "add", "check.py")
        GitWorkspace.git(path, "commit", "-m", "Update check")
        return GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()

    def register(self, name="orders", content="print('v1')"):
        commit = self.commit(name, content)
        self.op("tracked_commit", run=self.run, repo=name, commit=commit)
        return commit

    def op(self, action, **payload):
        return self.system.apply(self.owner, action, payload)

    def view(self, actor=None):
        return self.system.view(actor or self.owner)["runs"][self.run]["completion"]

    def test_two_repositories_do_not_imply_ci_test_or_release_and_duplicate_is_safe(self):
        self.start("orders,ledger")
        first = self.register()
        self.assertIsNone(self.view()["confirmation"])
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", run=self.run, version=1)
        second = self.register("ledger")
        payload = {**self.view()["confirmation"], "pipeline": "https://ci.example/run/77", "note": "运营核对"}
        with patch.object(self.system.test_deployments, "queue", side_effect=AssertionError), \
                patch.object(self.system.tracked, "verify", side_effect=AssertionError), \
                patch("urllib.request.urlopen", side_effect=AssertionError):
            record = self.op("complete_delivery", **payload)
            self.assertEqual(self.op("complete_delivery", **payload), record)
        self.assertEqual(record["actor"], {"id": self.owner.identity, "name": self.owner.name})
        self.assertEqual(record["note"], "运营核对")
        self.assertTrue(record["at"])
        self.assertEqual({r["repo"]: r["commit"] for r in record["group"]["commits"]},
                         {"orders": first, "ledger": second})
        self.assertEqual(self.view()["current"], record)
        self.assertIsNone(self.view()["confirmation"])
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", **{**payload, "note": "冲突"})
        with self.system.store.transaction(write=False) as db:
            state = self.system.store.load(db, "local")
            run = state["runs"][self.run]
            self.assertEqual(run["status"], "tracked_ready")
            self.assertIsNone(run["validation"])
            self.assertNotIn("commit_group", run)
            self.assertFalse(state.get("test_environments"))
            self.assertFalse(state.get("preproduction_environments"))
            self.assertEqual(len(run["manual_completions"]), 1)
            self.assertEqual(sum(row["title"] == "人工确认已上线" for row in state["activity"]), 1)

    def test_group_change_even_back_to_same_commit_or_superseded_version_needs_new_confirmation(self):
        self.start()
        first = self.register()
        old = self.view()["confirmation"]
        self.op("complete_delivery", **old)
        self.register(content="print('v1.1')")
        self.assertIsNone(self.view()["current"])
        self.assertEqual(len(self.view()["history"]), 1)
        self.op("tracked_commit", run=self.run, repo="orders", commit=first)
        self.assertIsNone(self.view()["current"])
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", **old)
        latest = self.view()["confirmation"]
        self.op("complete_delivery", **latest)
        self.op("revise", requirement=self.req, source="补充操作人")
        self.op("confirm", requirement=self.req, version=2)
        self.assertIsNone(self.view()["current"])
        self.assertEqual(len(self.view()["history"]), 2)
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", **latest)
        self.run = self.op("start_delivery", requirement=self.req, version=2)["key"]
        self.assertEqual(self.view()["history"], [])

    def test_rejects_existing_failure_and_checks_the_current_receipts_again(self):
        self.start()
        self.register(content="raise SystemExit(1)")
        payload = self.view()["confirmation"]
        self.op("tracked_validate", run=self.run)
        self.assertIsNone(self.view()["confirmation"])
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", **payload)
        self.register(content="print('fixed')")
        payload = self.view()["confirmation"]
        with self.system.store.transaction() as db:
            state = self.system.store.load(db, "local")
            run = state["runs"][self.run]
            group = commit_group("local", self.run, run["tasks"])
            run.update(quality_policy="policy", quality_gate_history=[
                {"id": "Q", "round": None, "policy": "policy", "group": group["id"],
                 "commits": group["commits"], "passed": False, "review": {"reason": "复核未放行"}}])
            self.system.store.save(db, "local", state)
        self.assertIsNone(self.view()["confirmation"])
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", **payload)

    def test_member_must_still_have_scope_and_permission_and_old_form_cannot_survive_regrant(self):
        self.start("orders,ledger")
        self.register()
        self.register("ledger")
        grant = dict(project=self.project, kind="member", subject=self.editor.identity,
                     repos=["orders", "ledger"], environments={"preproduction": ["approve"]})
        self.op("set_access_grant", **grant)
        payload = self.view(self.editor)["confirmation"]
        self.assertTrue(payload)
        for change in ({"repos": ["orders"]}, {"environments": {"test": ["deploy"]}}):
            self.op("set_access_grant", **{**grant, **change})
            with self.assertRaises(PlatformError):
                self.system.apply(self.editor, "complete_delivery", payload)
        self.op("set_access_grant", **grant)
        with self.assertRaises(PlatformError):
            self.system.apply(self.editor, "complete_delivery", payload)
        self.op("set_access_grant", **{**grant, "subject": self.viewer.identity})
        self.assertIsNone(self.view(self.viewer)["confirmation"])
        with self.assertRaises(PlatformError):
            self.system.apply(self.viewer, "complete_delivery", payload)
        self.system.apply(self.editor, "complete_delivery", {**self.view(self.editor)["confirmation"], "note": "已核对"})
        self.assertEqual(self.view()["current"]["actor"]["id"], self.editor.identity)
        self.op("set_access_grant", **{**grant, "subject": self.viewer.identity, "environments": {}})
        self.assertNotIn("note", self.view(self.viewer)["current"])

    def test_previous_failed_group_needs_successful_recheck_even_after_reattaching_old_commit(self):
        self.start()
        failed = self.register(content="raise SystemExit(1)")
        self.op("tracked_validate", run=self.run)
        self.register(content="print('v1.1')")
        self.assertTrue(self.view()["confirmation"])
        self.op("tracked_commit", run=self.run, repo="orders", commit=failed)
        self.assertIsNone(self.view()["confirmation"])
        self.assertIn("失败", self.view()["reason"])

    def test_test_only_operator_does_not_receive_private_completion_fields_on_validation(self):
        self.start()
        self.register()
        self.op("complete_delivery", **self.view()["confirmation"], note="内部审批号")
        self.op("set_access_grant", project=self.project, kind="member", subject=self.editor.identity,
                repos=["orders"], environments={"test": ["test"]})
        result = self.system.apply(self.editor, "tracked_validate", {"run": self.run})
        self.assertEqual(result["status"], "tracked_verified")
        self.assertNotIn("manual_completions", result)
        self.assertNotIn("note", self.view(self.editor)["current"])
        self.assertEqual(self.view()["current"]["note"], "内部审批号")

    def test_local_read_of_failed_ci_stops_completion_until_same_group_success(self):
        self.start()
        self.register()
        payload = self.view()["confirmation"]

        def observe(attempt, conclusion):
            with self.system.store.transaction() as db:
                state = self.system.store.load(db, "local")
                run = state["runs"][self.run]
                group = commit_group("local", self.run, run["tasks"])
                run.update(remote_delivery={"group": group}, workflow={"stages": []})
                ledger = {"repo": "orders", "group": group["id"], "workflow_id": 54, "id": 9,
                          "status": "completed", "run_attempt": attempt, "conclusion": conclusion}
                state.setdefault("delivery_improvements", {})[self.run] = {"ci_api_latest": {"stream": ledger}}
                self.system.store.save(db, "local", state)
        observe(1, "failure")
        with self.assertRaisesRegex(PlatformError, "CI"):
            self.op("complete_delivery", **payload)
        observe(2, "success")
        self.assertEqual(self.op("complete_delivery", **payload)["group"]["id"], payload["group"])

    def test_untrusted_fields_or_unsafe_links_are_rejected(self):
        self.start()
        self.register()
        payload = self.view()["confirmation"]
        for fields in ({"pipeline": url} for url in ("javascript:alert(1)", "https://x@y/1", "http://x",
                                                     "https://", "https://a\\b", "https://x:bad", "https://x\ny")):
            with self.subTest(fields=fields), self.assertRaises(PlatformError):
                self.op("complete_delivery", **{**payload, **fields})
        for fields in ({"version": True}, {"group": "wrong"}, {"note": ["x"]}, {"note": "文" * 501}, {"actor": "admin"}):
            with self.subTest(fields=fields), self.assertRaises(PlatformError):
                self.op("complete_delivery", **{**payload, **fields})
        self.assertTrue(self.view()["confirmation"])
