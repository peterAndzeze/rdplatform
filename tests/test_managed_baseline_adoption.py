import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform


class ManagedBaselineAdoptionTests(unittest.TestCase):
    workspace = "template-iteration"
    repositories = ("orders", "audit")

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name) / "state"
        self.owner = Actor("Workspace owner", self.workspace, "owner", "workspace-owner")
        self.requester = Actor("Baseline requester", self.workspace, "editor", "baseline-requester")
        self.approver = Actor("Baseline approver", self.workspace, "editor", "baseline-approver")
        self.proposals = []
        self.platform = Platform(self.data, tracked_repos={}, development_proposal=self.propose)
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.requester, self.approver))
        self.platform.models["local-fixture"] = {
            "id": "local-fixture", "provider": "local", "model": "fixture", "label": "Synthetic model",
            "base_url": "http://127.0.0.1:12345/v1", "workspaces": [self.workspace],
        }
        self.project = self.action("create_project", name="托管迭代验收", mode="new", repos="orders,audit")["id"]
        for employee in self.action("configure_employees"):
            role = employee["role"]
            self.action("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                        repos=list(self.repositories), write_repos=list(self.repositories) if role == "业务系统开发" else [],
                        environments={"test": ["test"]} if role == "测试" else {})
        self.grant(self.requester, "request")
        self.grant(self.approver, "approve", writable=self.repositories)

    def action(self, operation, *, actor=None, **payload):
        return self.platform.apply(actor or self.owner, operation, payload)

    def grant(self, actor, *permissions, writable=()):
        return self.action("set_access_grant", project=self.project, kind="member", subject=actor.identity,
                           repos=list(self.repositories), write_repos=list(writable),
                           environments={"test": list(permissions)})

    def propose(self, model, requirement, base, files):
        revision = requirement["id"]
        self.proposals.append((revision, requirement["repository"], base))
        return {
            "edits": [{"path": "service.py", "old": "CONTRACT_VERSION = 1",
                       "new": f"CONTRACT_VERSION = 1\nDELIVERY = {revision!r}"}],
        }, {"request": f"fixture-{revision}-{requirement['repository']}"}

    def start(self, **options):
        requirement = self.action("create_requirement", project=self.project, title="双仓迭代",
                                  source="# 验收\n保持两个服务契约。")
        self.action("confirm", requirement=requirement["id"], version=1)
        return self.action("start_delivery", requirement=requirement["id"], version=1, **options)

    def start_development(self, run):
        self.action("start_workflow", run=run["key"], development_model="local-fixture",
                    source_paths="orders:service.py\naudit:service.py", dependencies="orders:audit")

    @staticmethod
    @contextmanager
    def fixture_checks():
        # This isolated fixture executes only the known starter scripts and the synthetic proposal above.
        # Keep the real Git archive, subprocess checks, and artifact install while substituting the OS sandbox.
        with (patch("rdplatform.development.isolation_available", return_value=True),
              patch("rdplatform.deployments.isolation_available", return_value=True),
              patch("rdplatform.tracked.isolated_command", side_effect=lambda command, *_: command)):
            yield

    def verified_run(self, *, external=False):
        run = self.start()
        self.start_development(run)
        with self.fixture_checks():
            for _ in range(12):
                if not self.platform.dispatch.tick():
                    break
            run = self.platform.view(self.owner)["runs"][run["key"]]
            self.assertEqual(run["status"], "tracked_verified", run.get("workflow"))
            if external:
                self.assertFalse(run["managed_baseline"]["eligible"])
                self.action("complete_delivery", **run["completion"]["confirmation"])
                run = self.platform.view(self.owner)["runs"][run["key"]]
                return run, run["managed_baseline"]["deployment"]
            release = self.action("deploy_test", run=run["key"])["id"]
            for _ in range(8):
                if not self.platform.test_deployments.tick():
                    break
            env = self.platform.view(self.owner)["test_environments"][self.project]
            self.assertEqual((env["active"], env["healthy"]), (release, release))
            self.assertEqual(env["releases"][release]["status"], "passed")
        return run, release

    @staticmethod
    def bases(run):
        return {task["repo"]: task["base"] for task in run["tasks"]}

    def request(self, run, release, *, actor=None):
        return self.action("request_managed_baseline", actor=actor or self.requester,
                           run=run["key"], deployment=release)

    def decide(self, run, request, *, actor=None, approve=True):
        operation = "approve_managed_baseline" if approve else "reject_managed_baseline"
        return self.action(operation, actor=actor or self.approver, run=run["key"], baseline_request=request["id"])

    def assert_active_bases(self, expected, *, generation):
        project = self.platform.view(self.owner)["projects"][self.project]
        self.assertEqual({row["name"]: row["baseline"] for row in project["repos"]}, expected)
        self.assertEqual(project.get("baseline_generation", 0), generation)

    def test_external_confirmation_and_two_role_checks_allow_next_baseline_without_deployment(self):
        run, source = self.verified_run(external=True)
        self.assertTrue(source.startswith("MC-"))
        request = self.request(run, source)
        with self.assertRaises(PlatformError):
            self.decide(run, request, actor=self.requester)
        self.assertEqual(self.decide(run, request)["status"], "approved")
        expected = {t["repo"]: t["change"]["commit"] for t in run["tasks"]}
        self.assertEqual(self.bases(self.start()), expected)
        view = self.platform.view(self.owner)
        self.assertFalse(view["test_environments"].get(self.project, {}).get("releases"))
        self.assertFalse(view["preproduction_environments"].get(self.project, {}).get("releases"))

    def test_external_confirmation_does_not_bypass_a_changed_integration_receipt(self):
        run, source = self.verified_run(external=True)
        request = self.request(run, source)
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.workspace)
            state["runs"][run["key"]]["integration_validation"]["passed"] = False
            self.platform.store.save(db, self.workspace, state)
        self.assertFalse(self.platform.view(self.approver)["runs"][run["key"]]["managed_baseline"]["can_decide"])
        with self.assertRaises(PlatformError):
            self.decide(run, request)
        self.assert_active_bases(self.bases(run), generation=0)

    def test_approved_complete_group_is_the_next_default_while_history_stays_fixed(self):
        run, release = self.verified_run()
        try:
            request = self.request(run, release)
        except PlatformError as error:
            self.fail(f"a healthy complete two-repository release should be requestable: {error}")
        self.assertEqual((request["status"], request["deployment"]), ("pending", release))
        self.assertEqual(request["repositories"], run["commit_group"]["commits"])
        self.assertEqual(request["requested_by"]["id"], self.requester.identity)
        requester = self.platform.view(self.requester)["runs"][run["key"]]["managed_baseline"]
        approver = self.platform.view(self.approver)["runs"][run["key"]]["managed_baseline"]
        self.assertEqual(requester["request"]["id"], request["id"])
        self.assertFalse(requester["can_decide"])
        self.assertTrue(approver["can_decide"])
        in_flight = self.start()
        self.assertEqual(self.bases(in_flight), self.bases(run))
        self.start_development(in_flight)
        dispatch = self.platform.dispatch
        self.assertEqual(dispatch.advance(), (True, None))
        changed, job = dispatch.advance()
        self.assertTrue(changed)
        self.assertEqual((job.run, job.stage), (in_flight["key"], "development"))
        self.assert_active_bases(self.bases(run), generation=0)
        result = self.decide(run, request)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["decided_by"]["id"], self.approver.identity)
        self.assertEqual(self.decide(run, request)["id"], request["id"])

        expected = {task["repo"]: task["change"]["commit"] for task in run["tasks"]}
        self.assert_active_bases(expected, generation=1)
        historical = self.platform.view(self.owner)["runs"][run["key"]]
        self.assertEqual(self.bases(historical), self.bases(run))
        self.assertEqual(historical["commit_group"], run["commit_group"])
        next_run = self.start()
        self.assertEqual(self.bases(next_run), expected)
        provenance = self.platform.view(self.owner)["runs"][next_run["key"]]["managed_baseline"]
        self.assertEqual((provenance["frozen_generation"], provenance["source_run"], provenance["source_request"]),
                         (1, run["key"], request["id"]))
        self.start_development(next_run)
        integration = self.platform.view(self.owner)["runs"][next_run["key"]]["workflow"]["development"]["integration"]
        self.assertEqual(integration["base"], expected[integration["repo"]])
        for task in run["tasks"]:
            binding = self.platform.tracked.binding_for_task(self.workspace, task)
            original = GitWorkspace.git(binding.path, "show", f"{task['base']}:service.py").stdout
            self.assertNotIn("DELIVERY =", original)
        for task in next_run["tasks"]:
            binding = self.platform.tracked.binding_for_task(self.workspace, task)
            adopted = GitWorkspace.git(binding.path, "show", f"{task['base']}:service.py").stdout
            self.assertIn(f"DELIVERY = {run['requirement']!r}", adopted)
        with self.fixture_checks():
            dispatch._run_job(job)
        scoped_bases = {repo: base for requirement, repo, base in self.proposals
                        if requirement == in_flight["requirement"]}
        self.assertEqual(scoped_bases, self.bases(run))
        recorded = self.platform.view(self.owner)["runs"][in_flight["key"]]
        self.assertEqual(self.bases(recorded), self.bases(run))
        self.assertTrue(all(task["change"] for task in recorded["tasks"]))
        with self.assertRaises(PlatformError):
            self.start(baselines=self.bases(run))

    def test_forbidden_decisions_and_rejection_cannot_advance_project_bases(self):
        self.grant(self.requester, "request", "approve", writable=self.repositories)
        self.grant(self.approver, "approve", writable=("orders",))
        run, release = self.verified_run()
        request = self.request(run, release)
        for actor in (self.requester, self.approver):
            with self.subTest(actor=actor.identity), self.assertRaises(PlatformError):
                self.decide(run, request, actor=actor)
            self.assert_active_bases(self.bases(run), generation=0)
        self.grant(self.approver, "approve", writable=self.repositories)
        rejected = self.decide(run, request, approve=False)
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["decided_by"]["id"], self.approver.identity)
        with self.assertRaises(PlatformError):
            self.decide(run, request)
        self.assert_active_bases(self.bases(run), generation=0)

    def test_latest_healthy_release_invalidates_previous_pending_request(self):
        first, previous = self.verified_run()
        pending = self.request(first, previous)
        second, healthy = self.verified_run()
        self.assertNotEqual(previous, healthy)
        with self.assertRaises(PlatformError):
            self.decide(first, pending)
        self.assert_active_bases(self.bases(first), generation=0)
        approved = self.decide(second, self.request(second, healthy))
        self.assertEqual(approved["status"], "approved")
        expected = {task["repo"]: task["change"]["commit"] for task in second["tasks"]}
        self.assert_active_bases(expected, generation=1)

    def test_switching_source_requirement_version_invalidates_approval(self):
        run, release = self.verified_run()
        pending = self.request(run, release)
        self.action("revise", requirement=run["requirement"], source="# 验收\n调整本轮规则。")
        self.action("confirm", requirement=run["requirement"], version=2)
        with self.assertRaises(PlatformError):
            self.decide(run, pending)
        self.assert_active_bases(self.bases(run), generation=0)

    def test_requester_grant_revocation_and_regrant_do_not_restore_old_approval(self):
        run, release = self.verified_run()
        pending = self.request(run, release)
        self.action("revoke_access_grant", project=self.project, kind="member", subject=self.requester.identity)
        self.grant(self.requester, "request")
        with self.assertRaises(PlatformError):
            self.decide(run, pending)
        self.assert_active_bases(self.bases(run), generation=0)

    def test_second_repository_pin_failure_keeps_all_project_bases_and_allows_retry(self):
        run, release = self.verified_run()
        pending = self.request(run, release)
        initial = self.bases(run)
        pin = self.platform.tracked.pin_managed_baseline
        pinned = []

        def pin_with_failure(binding, commit):
            if pinned:
                raise PlatformError("fixture: second repository pin unavailable")
            pin(binding, commit)
            pinned.append(commit)

        with (patch.object(self.platform.tracked, "pin_managed_baseline", side_effect=pin_with_failure),
              self.assertRaisesRegex(PlatformError, "second repository pin unavailable")):
            self.decide(run, pending)
        self.assertEqual(len(pinned), 1)
        self.assert_active_bases(initial, generation=0)
        self.assertEqual(self.bases(self.start()), initial)
        approved = self.decide(run, pending)
        self.assertEqual(approved["status"], "approved")
        self.assert_active_bases({task["repo"]: task["change"]["commit"] for task in run["tasks"]}, generation=1)

    def test_incomplete_release_and_stale_project_generation_are_rejected(self):
        run, release = self.verified_run()
        store = self.platform.store
        with store.transaction() as db:
            state = store.load(db, self.workspace)
            stage = state["test_environments"][self.project]["releases"][release]
            last_installed = stage["installed"].pop()
            store.save(db, self.workspace, state)
        with self.assertRaises(PlatformError):
            self.request(run, release)
        with store.transaction() as db:
            state = store.load(db, self.workspace)
            state["test_environments"][self.project]["releases"][release]["installed"].append(last_installed)
            store.save(db, self.workspace, state)
        pending = self.request(run, release)
        # Simulate a different generation winning before this approval enters its write transaction.
        with store.transaction() as db:
            state = store.load(db, self.workspace)
            state["projects"][self.project]["baseline_generation"] = 1
            store.save(db, self.workspace, state)
        with self.assertRaises(PlatformError):
            self.decide(run, pending)
        self.assert_active_bases(self.bases(run), generation=1)


if __name__ == "__main__":
    unittest.main()
