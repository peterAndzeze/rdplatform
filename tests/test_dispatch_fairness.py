import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import access, dispatch_maintenance, maintenance
from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.workspace_cleanup import cleanup_workspace


class DispatchFairnessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temporary)
        root = Path(temporary.name)
        repo = root / "orders"
        repo.mkdir()
        GitWorkspace.git(repo, "init", "--initial-branch=main")
        (repo / "service.py").write_text("STATUS = 'baseline'\n")
        GitWorkspace.git(repo, "add", "service.py")
        GitWorkspace.git(repo, "commit", "-m", "Freeze the checkout for dispatch claims")
        self.first = Actor("First owner", "fair-alpha", "owner", "first-owner")
        self.second = Actor("Second owner", "fair-beta", "owner", "second-owner")
        self.viewer = Actor("Scoped viewer", "fair-alpha", "viewer", "scoped-viewer")
        self.unscoped = Actor("Unscoped viewer", "fair-alpha", "viewer", "unscoped-viewer")
        bindings = {(actor.workspace, "orders"): RepoBinding(repo, ("/usr/bin/python3", "-B", "check.py"))
                    for actor in (self.first, self.second)}
        self.platform = Platform(root / "state", bindings, dispatch_workers=2)
        self.dispatch = self.platform.dispatch
        self.platform.models["local-fixture"] = {
            "id": "local-fixture", "model": "local-fixture", "label": "Local fixture", "provider": "local",
            "base_url": "http://127.0.0.1:12345/v1",
            "workspaces": [self.first.workspace, self.second.workspace],
        }
        maintenance.register_bootstrap(self.platform.store, (self.first, self.second, self.viewer, self.unscoped))
        self.employees = {}
        for actor in (self.first, self.second):
            roster = self.action(actor, "configure_employees")
            self.employees[actor.workspace] = {employee["role"]: access.employee_id(employee) for employee in roster}

    def action(self, actor, operation, **payload):
        return self.platform.apply(actor, operation, payload)

    def queued(self, actor, name, *, exclusive=False, pending=3):
        project = self.action(actor, "create_project", name=name, mode="existing", repos="orders")["id"]
        requirement = self.action(actor, "create_requirement", project=project, title=name,
                                  source="# 验收\n核对项目授权和固定交付队列。")["id"]
        self.action(actor, "confirm", requirement=requirement, version=1)
        key = self.action(actor, "start_delivery", requirement=requirement, version=1)["key"]
        for role, identifier in self.employees[actor.workspace].items():
            self.action(actor, "set_access_grant", project=project, kind="employee", subject=identifier, repos=["orders"],
                        write_repos=["orders"] if role == "业务系统开发" else [],
                        environments={"test": ["test"]} if role == "测试" else {})
        if exclusive:
            plan = {"orders": {"repository": "fixture/orders", "target": "main", "workflows": [1]}}
            with patch("rdplatform.remote_pr.plan", return_value=plan):
                self.action(actor, "start_workflow", run=key, development_model="local-fixture",
                            source_paths="service.py", publish_pull_requests=True)
            pending = 1
        else:
            self.action(actor, "start_workflow", run=key)
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, actor.workspace)
            for stage in state["runs"][key]["workflow"]["stages"][:pending]:
                stage["status"] = "completed"
            self.platform.store.save(db, actor.workspace, state)
        return project, key

    def stage(self, actor, key, index):
        return self.platform.view(actor)["runs"][key]["workflow"]["stages"][index]

    def test_queued_stage_advances_without_waiting_for_a_poll_after_product(self):
        _, key = self.queued(self.first, "Immediate dispatch", pending=0)
        stopped = Event()
        # No timer may be needed to reach the next ready assignment.
        with patch.object(stopped, "wait", side_effect=lambda timeout: stopped.set()):
            def stop_after_assignment():
                return self.stage(self.first, key, 1)["status"] == "waiting_evidence"

            original = self.dispatch.tick
            def tick(**options):
                result = original(**options)
                if stop_after_assignment() or not result:
                    stopped.set()
                return result

            with patch.object(self.dispatch, "tick", side_effect=tick):
                self.dispatch._serve_worker(stopped, None)
        self.assertTrue(stop_after_assignment())

    def test_workflow_commit_wakes_waiter_even_between_claim_and_sleep(self):
        observed = self.dispatch.generation()
        self.queued(self.first, "Wake on commit", pending=0)
        self.assertTrue(self.dispatch.wait_for_work(observed, timeout=0))
        observed = self.dispatch.generation()
        self.assertFalse(self.dispatch.wait_for_work(observed, timeout=0))
        self.assertTrue(self.dispatch.tick())
        self.assertTrue(self.dispatch.wait_for_work(observed, timeout=0))

    def reserve_behind_active_test(self):
        _, active = self.queued(self.first, "An active independent authorized check")
        _, running_job = self.dispatch.advance()
        self.assertEqual((running_job.run, running_job.stage), (active, "test"))
        _, exclusive = self.queued(self.first, "An authorized exclusive PR development", exclusive=True)
        _, following = self.queued(self.first, "A later independent authorized check")
        running = {(running_job.workspace, running_job.run): (None, False)}
        return running_job, exclusive, following, running

    def test_waiting_exclusive_job_drains_active_test_before_any_new_lease(self):
        self.dispatch.clients = (SimpleNamespace(identifier="local-worker-1", online=True),)
        active, exclusive, following, running = self.reserve_behind_active_test()

        self.assertEqual(self.dispatch.advance(running=running), (False, None))
        self.assertEqual(self.dispatch.advance(running=running), (False, None))
        self.assertEqual(self.stage(self.first, following, 3)["status"], "queued")
        self.assertEqual(self.stage(self.first, exclusive, 1)["status"], "queued")
        self.assertEqual(self.platform.view(self.first)["native_dispatch"]["draining"],
                         {"run": exclusive, "stage": "development"})
        for actor in (self.second, self.unscoped):
            self.assertNotIn("draining", self.platform.view(actor)["native_dispatch"])

        self.assertTrue(self.dispatch.finish(active, error="Fixture releases the original test slot"))
        changed, job = self.dispatch.advance()
        self.assertTrue(changed)
        self.assertEqual((job.run, job.stage), (exclusive, "development"))
        self.assertNotIn("draining", self.platform.view(self.first)["native_dispatch"])
        self.assertEqual(self.stage(self.first, following, 3)["status"], "queued")

    def test_revoked_exclusive_assignment_does_not_keep_the_dispatcher_draining(self):
        _, exclusive, following, running = self.reserve_behind_active_test()
        self.assertEqual(self.dispatch.advance(running=running), (False, None))
        state = self.platform.view(self.first)
        project = state["requirements"][state["runs"][exclusive]["requirement"]]["project"]
        self.action(self.first, "revoke_access_grant", project=project, kind="employee",
                    subject=self.employees[self.first.workspace]["业务系统开发"])

        for _ in range(3):
            _, next_job = self.dispatch.advance(running=running)
            if next_job is not None:
                break
        self.assertIsNotNone(next_job, "an invalid exclusive reservation blocked ordinary work")
        self.assertEqual((next_job.run, next_job.stage), (following, "test"))

    def test_ordinary_claims_rotate_across_workspaces_with_backlogs(self):
        first = [self.queued(self.first, f"First workspace check {number}")[1] for number in (1, 2)]
        second = [self.queued(self.second, f"Second workspace check {number}")[1] for number in (1, 2)]
        claims = []
        for _ in range(4):
            changed, job = self.dispatch.advance()
            self.assertTrue(changed)
            claims.append((job.workspace, job.run))
        self.assertEqual([scope for scope, _ in claims], [self.first.workspace, self.second.workspace] * 2)
        self.assertCountEqual([key for _, key in claims], first + second)

    def test_workspace_rotation_counts_product_transition_without_a_lease(self):
        _, left = self.queued(self.first, "First workspace product freeze", pending=0)
        _, right = self.queued(self.second, "Second workspace product freeze", pending=0)
        self.assertEqual(self.dispatch.advance(), (True, None))
        self.assertEqual(self.stage(self.first, left, 0)["status"], "completed")
        self.assertEqual(self.stage(self.second, right, 0)["status"], "queued")

        self.assertEqual(self.dispatch.advance(), (True, None))
        self.assertEqual(self.stage(self.second, right, 0)["status"], "completed")
        self.assertEqual(self.stage(self.first, left, 1)["status"], "queued")

    def test_client_slots_show_only_current_authorized_assignments(self):
        project, key = self.queued(self.first, "Scoped native test assignment")
        self.action(self.first, "set_access_grant", project=project, kind="member", subject=self.viewer.identity,
                    repos=["orders"], environments={"test": ["read"]})
        started, release = Event(), Event()
        busy = SimpleNamespace(identifier="local-worker-1", online=True)
        offline = SimpleNamespace(identifier="local-worker-2", online=False)

        def execute(job, *, lease_state=None):
            started.set()
            release.wait(8)

        busy.run = execute
        self.dispatch.clients = (busy, offline)
        thread = Thread(target=self.dispatch.tick, kwargs={"client": busy}, daemon=True)
        thread.start()
        try:
            self.assertTrue(started.wait(5), "the authorized test did not claim a lease")
            normal = [{"id": busy.identifier, "status": "online"}, {"id": offline.identifier, "status": "offline"}]
            working = [{"id": busy.identifier, "status": "working", "run": key, "stage": "test"}, normal[1]]
            for actor in (self.first, self.viewer):
                with self.subTest(viewer=actor.identity):
                    self.assertEqual(self.platform.view(actor)["native_dispatch"].get("client_slots"), working)
            for actor in (self.second, self.unscoped):
                with self.subTest(viewer=actor.identity):
                    self.assertEqual(self.platform.view(actor)["native_dispatch"].get("client_slots"), normal)
            with self.platform.store.transaction() as db:
                dispatch_maintenance.configure(db, 2)
                dispatch_maintenance._change(db, busy.identifier, True)
            paused = [{"id": busy.identifier, "status": "paused"}, normal[1]]
            draining = [{**working[0], "status": "draining"}, normal[1]]
            for actor in (self.first, self.viewer):
                self.assertEqual(self.platform.view(actor)["native_dispatch"]["client_slots"], draining)
            for actor in (self.second, self.unscoped):
                self.assertEqual(self.platform.view(actor)["native_dispatch"]["client_slots"], paused)
            self.assertEqual(self.platform.view(self.first)["native_dispatch"]["maintenance"],
                             {"accepting": 0, "paused": 1})
            self.action(self.first, "revoke_access_grant", project=project, kind="employee",
                        subject=self.employees[self.first.workspace]["测试"])
            self.assertEqual(self.platform.view(self.first)["native_dispatch"].get("client_slots"), paused)
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
