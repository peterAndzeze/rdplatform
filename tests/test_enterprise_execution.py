"""Generation fences for ongoing Git, deployment and Issue operations."""
import unittest
from unittest.mock import patch

from rdplatform import github_issues, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.enterprise_directory import Directory
from tests import test_coordination


class ExecutionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.flow = test_coordination.MultiRepositoryWorkflowTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.platform = self.flow.platform
        self.operator = Actor("release operator", "lab", "owner", principal="operator")
        self.initiator = self.flow.actor
        maintenance.register_bootstrap(self.platform.store, [self.operator, self.initiator])
        self.enterContext(patch("rdplatform.development.codex_executable", return_value="/fixture/codex"))

    def operate(self, action, **payload):
        return self.platform.apply(self.operator, action, payload)

    def directory_login(self):
        self.directory = Directory("lab", "https://sso.example", "公司",
                                   {"lead": {"role": "owner", "grants": []}}, owner_subjects=["dev-1"])
        self.person = dict(sub="dev-1", name="开发", department="平台", position="工程师", group="lead", active=True)
        self.directory.sync(self.platform.store, {"version": 1, "members": [self.person]})
        self.flow.actor = self.initiator = self.directory.login(self.platform.store, "dev-1")

    def change_organization(self, *, leave=False):
        updated = dict(self.person, active=False) if leave else dict(self.person, position="架构师")
        self.directory.sync(self.platform.store, {"version": 2, "members": [updated]})
        self.flow.actor = self.operator
        with self.assertRaises(PlatformError) as stale:
            self.platform.view(self.initiator)
        self.assertEqual(stale.exception.status, 401)
        if leave:
            with self.assertRaises(PlatformError):
                self.directory.login(self.platform.store, "dev-1")
            self.directory.sync(self.platform.store, {"version": 3, "members": [self.person]})
        current = self.directory.login(self.platform.store, "dev-1")
        self.assertEqual((current.identity, current.role), (self.initiator.identity, "owner"))

    def invalidate_user(self):
        for status in ("disabled", "active"):
            self.operate("set_member_status", member=self.initiator.identity, status=status)

    def invalidate_developer(self):
        member = next(row for row in self.platform.view(self.operator)["access"]["employees"]
                      if row["role"] == "业务系统开发")
        scope = {"project": self.flow.project, "kind": "employee", "subject": member["id"]}
        self.operate("revoke_access_grant", **scope)
        repos = ["consumer", "provider"]
        self.operate("set_access_grant", **scope, repos=repos, write_repos=repos, environments={})

    def completed(self):
        self.flow.start_workflow(deploy=True)
        delivery = self.flow.pump()
        self.assertEqual(delivery["workflow"]["status"], "completed")
        self.assertNotIn("initiator", delivery["workflow"])
        self.assertNotIn("committer", delivery["workflow"])
        return delivery

    def test_disable_then_restore_while_model_runs_cannot_write_objects_or_refs(self):
        self.assert_git_blocked(self.invalidate_user)

    def test_same_role_transfer_while_model_runs_cannot_write_objects_or_refs(self):
        self.directory_login()
        self.assert_git_blocked(self.change_organization)

    def assert_git_blocked(self, change):
        def objects():
            return [self.flow.git(binding.path, "count-objects", "-v").stdout
                    for binding in self.flow.bindings.values()]

        def revoke(*args):
            change()
            return self.flow.propose(*args)

        self.platform.development.propose = revoke
        before = objects()
        self.flow.start_workflow()
        run = self.flow.pump()
        self.assertTrue(self.flow.calls)
        self.assertEqual(before, objects())
        self.assertEqual(run["workflow"]["status"], "blocked")
        for binding in self.flow.bindings.values():
            self.assertFalse(self.flow.git(binding.path, "for-each-ref", "refs/ai-rd/").stdout)
        self.assertTrue(all(task["change"] is None for task in run["tasks"]))
        with self.assertRaises(PlatformError):
            self.operate("retry_workflow", run=self.flow.key)

    def test_transfer_between_staging_and_registration_discards_the_whole_group(self):
        self.directory_login()
        self.flow.start_workflow()
        dispatcher = self.platform.dispatch
        stage = dispatcher._save_publication
        staged = []

        def transfer(job, outcome):
            accepted = stage(job, outcome)
            if accepted and job.stage == "development":
                staged.extend(result["commit"] for result in outcome["repositories"])
                self.change_organization()
            return accepted

        with patch.object(dispatcher, "_save_publication", side_effect=transfer):
            run = self.flow.pump()
        self.assertEqual(len(staged), 2)
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertTrue(all(task["change"] is None for task in run["tasks"]))
        for binding in self.flow.bindings.values():
            self.assertFalse(self.flow.git(binding.path, "for-each-ref", "refs/ai-rd/").stdout)

    def test_fresh_test_request_after_same_role_transfer_cannot_reuse_old_approval(self):
        self.flow.start_workflow()
        self.assertEqual(self.flow.pump()["workflow"]["status"], "completed")
        self.directory_login()
        payload = {"run": self.flow.key}
        original = self.flow.action("request_test_approval", **payload)["id"]
        self.change_organization()
        with self.assertRaises(PlatformError):
            self.operate("approve_test_approval", approval=original, **payload)
        self.flow.actor = self.directory.login(self.platform.store, "dev-1")
        replacement = self.flow.action("request_test_approval", **payload)["id"]
        self.assertNotEqual(original, replacement)
        self.assertEqual(self.flow.action("request_test_approval", **payload)["id"], replacement)
        decision = self.operate("approve_test_approval", approval=replacement, **payload)
        self.assertEqual(decision["status"], "approved")

    def test_initiator_change_while_installing_stops_test_publication(self):
        self.assert_test_install_blocked(self.invalidate_user)

    def test_leave_and_rehire_while_installing_stops_test_publication(self):
        self.directory_login()
        self.assert_test_install_blocked(lambda: self.change_organization(leave=True))

    def assert_test_install_blocked(self, change):
        self.completed()
        worker = self.platform.test_deployments
        self.assertTrue(worker.tick())
        verify = worker._integrity

        def after_install(path, record):
            rows = verify(path, record)
            change()
            return rows

        with patch.object(worker, "_integrity", side_effect=after_install):
            self.assertTrue(worker.tick())
        env = self.flow.deployments()
        release, = env["releases"].values()
        self.assertIsNone(env["active"])
        self.assertIsNone(env["healthy"])
        self.assertEqual(release["status"], "failed")
        self.assertFalse(worker._release_path("lab", self.flow.project, release).exists())

    def test_developer_regrant_blocks_approved_promotion_without_damaging_healthy_test(self):
        self.completed()
        healthy = self.flow.deployments()["healthy"]
        self.assertTrue(healthy)
        release = self.flow.action("request_preproduction", run=self.flow.key)["id"]
        self.operate("approve_preproduction", run=self.flow.key, release=release)
        self.assertTrue(self.platform.preproduction.tick())
        self.invalidate_developer()
        env = self.flow.preproduction_environment()
        self.assertIsNone(env["active"])
        self.assertEqual(env["releases"][release]["status"], "failed")
        self.assertEqual(self.flow.deployments()["healthy"], healthy)

    def import_issue(self):
        worker = self.platform.issue_workflow
        worker.sources["test"] = dict(workspace="lab", project=self.flow.project, repository="fixture/orders",
                                      token_env="ISSUE_FIXTURE_TOKEN")
        revision = "c" * 64
        snap = dict(repository="fixture/orders", number=16, id=116, title="Order totals", body="# AC\nCheck both",
                    state="open", revision=revision, url="https://github.com/fixture/orders/issues/16",
                    updated_at="2026-12-09T10:00:00Z")
        self.enterContext(patch.object(github_issues, "fetch", return_value=snap))
        self.operate("subscribe_github_issue", source="test", issue=16)
        self.assertTrue(worker.tick())
        req = self.operate("import_github_issue", source="test", issue=16, revision=revision)["requirement"]
        self.operate("confirm", requirement=req, version=1)
        self.flow.key = self.operate("start_delivery", requirement=req, version=1)["key"]

    def test_subscription_owner_cannot_write_through_revoked_workflow(self):
        self.check_writeback(self.invalidate_user)

    def test_subscription_owner_cannot_write_through_same_role_transfer(self):
        self.directory_login()
        self.check_writeback(self.change_organization)

    def test_subscription_owner_cannot_use_regranted_developer_for_writeback(self):
        self.check_writeback(self.invalidate_developer)

    def test_subscription_owner_cannot_use_regranted_tester_for_writeback(self):
        def replace_grant():
            self.operate("revoke_access_grant", project=self.flow.project, kind="employee", subject=self.flow.tester)
            self.flow.grant_automatic_test_deployment()

        self.check_writeback(replace_grant)

    def test_unchanged_sync_still_allows_the_exact_tested_release(self):
        self.directory_login()
        self.check_writeback(lambda: self.directory.sync(self.platform.store, {"version": 2, "members": [self.person]}),
                             allowed=True)

    def check_writeback(self, change, allowed=False):
        self.import_issue()
        self.completed()
        healthy = self.flow.deployments()["healthy"]
        self.assertTrue(healthy)

        def poll_due():
            with self.platform.store.transaction() as db:
                state = self.platform.store.load(db, "lab")
                row, = state["github_issue_subscriptions"].values()
                row["next_poll"] = 0
                self.platform.store.save(db, "lab", state)
            self.assertTrue(self.platform.issue_workflow.tick())

        def on_prepare(*_):
            change()
            return object()

        with (patch.object(github_issues, "prepare_status", side_effect=on_prepare) as prepared,
              patch.object(github_issues, "send_status", return_value={"id": 33, "updated_at": "test"}) as sent):
            poll_due()
            poll_due()
        prepared.assert_called_once()
        state, = self.platform.view(self.operator)["github_issues"]["subscriptions"]
        if allowed:
            sent.assert_called_once()
            self.assertEqual(state["writeback"]["status"], "posted")
            self.assertEqual(state["writeback"]["release"], healthy)
        else:
            sent.assert_not_called()
            self.assertNotEqual((state.get("writeback") or {}).get("status"), "posted")
            self.assertIn("授权", state["error"])
