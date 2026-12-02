import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, maintenance, release_access
from rdplatform.coordination import commit_group
from rdplatform.deployments import TestDeployments
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.promotions import PreproductionDeployments
from rdplatform.store import Store
from rdplatform.tracked import TrackedDelivery


class ReleaseAccessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.store = Store(root / "state.sqlite3")
        maintenance.initialize(self.store)
        self.requester = Actor("申请人", "lab", "owner", "requester")
        self.approver = Actor("审批人", "lab", "owner", "approver")
        maintenance.register_bootstrap(self.store, [self.requester, self.approver])
        self.state = seed("lab")
        self.state["projects"]["P-A"] = project("交付项目", "existing", ["a", "b"], "P-A")
        self.state["requirements"]["REQ-A"] = {"id": "REQ-A", "project": "P-A", "active": 2}
        self.run = {"key": "req-a-v2", "requirement": "REQ-A", "version": 2, "kind": "tracked",
                    "status": "tracked_verified",
                    "tasks": [{"repo": "a", "base": "a" * 40, "change": {"commit": "b" * 40}},
                              {"repo": "b", "base": "c" * 40, "change": {"commit": "d" * 40}}]}
        group = commit_group("lab", self.run["key"], self.run["tasks"])
        proof = {"passed": True, "returncode": 0, "group": group["id"], "commits": group["commits"],
                 "script_sha256": "fixture-script"}
        self.run.update(commit_group=group, integration_review=proof, integration_validation=deepcopy(proof),
                        validation=[{"repo": "a", "commit": "b" * 40, "passed": True, "returncode": 0},
                                    {"repo": "b", "commit": "d" * 40, "passed": True, "returncode": 0}],
                        workflow={"development": {"integration": {"sha256": "fixture-script"}}})
        self.state["runs"][self.run["key"]] = self.run
        tracked = TrackedDelivery({}, root / "locks")
        self.test_environment = TestDeployments(self.store, tracked, root / "test")
        self.preproduction = PreproductionDeployments(self.store, tracked, root / "preproduction",
                                                     self.test_environment)

    def passed_test_release(self):
        group = deepcopy(self.run["commit_group"])
        source = {"id": "TD-source", "run": self.run["key"], "status": "passed", "group": group,
                  "acceptance": {"passed": True, "group": group["id"], "at": "accepted"},
                  "installed": deepcopy(group["commits"]), "integration": {"sha256": "test-script"}}
        self.state["test_environments"] = {"P-A": {"active": source["id"], "healthy": source["id"],
                                                   "releases": {source["id"]: source}}}
        return source

    def save(self):
        with self.store.transaction() as db:
            self.store.save(db, "lab", self.state)

    def test_preproduction_owner_cannot_decide_own_request(self):
        self.passed_test_release()
        with self.store.transaction() as db:
            request = self.preproduction.request(self.state, self.run, self.requester, db=db)
            for approve in (True, False):
                with self.subTest(approve=approve):
                    with self.assertRaises(PlatformError) as denied:
                        self.preproduction.decide(self.state, self.run, {"release": request["id"]},
                                                  self.requester, db=db, approve=approve)
                    self.assertEqual(denied.exception.status, 403)
        self.assertEqual(request["status"], "awaiting_approval")

    def test_queued_preproduction_checks_approver_membership_again(self):
        self.passed_test_release()
        with self.store.transaction() as db:
            request = self.preproduction.request(self.state, self.run, self.requester, db=db)
            self.preproduction.decide(self.state, self.run, {"release": request["id"]},
                                      self.approver, db=db, approve=True)
        self.save()
        with self.store.transaction() as db:
            db.execute("UPDATE workspace_members SET enabled = 0 WHERE principal = ?", (self.approver.identity,))
        self.assertTrue(self.preproduction.tick())
        with self.store.transaction(write=False) as db:
            env = self.store.load(db, "lab")["preproduction_environments"]["P-A"]
        self.assertIsNone(env["active"])
        self.assertEqual(env["releases"][request["id"]]["status"], "failed")

    def test_required_test_approval_blocks_direct_tracked_queue(self):
        release_access.set_test_policy(self.state, self.requester, {"project": "P-A", "required": True})
        with self.store.transaction() as db, self.assertRaises(PlatformError):
            self.test_environment.queue(self.state, self.run, self.requester, db=db)
        self.assertFalse(self.test_environment.has_pending(self.state, [self.run]))

    def test_approved_tracked_queue_freezes_commits_and_rechecks_approval(self):
        release_access.set_test_policy(self.state, self.requester, {"project": "P-A", "required": True})
        with self.store.transaction() as db:
            request = release_access.request_test(self.state, self.run, self.requester, db=db)
            release_access.decide_test(self.state, self.run, {"approval": request["id"]},
                                       self.approver, db=db, approve=True)
            release = self.test_environment.queue(self.state, self.run, self.requester, db=db,
                                                  approval_id=request["id"])
        self.assertEqual(request["commits"], {"a": "b" * 40, "b": "d" * 40})
        self.assertEqual(release["approval"], request["id"])
        self.save()
        with self.store.transaction() as db:
            db.execute("UPDATE workspace_members SET enabled = 0 WHERE principal = ?", (self.approver.identity,))
        self.assertTrue(self.test_environment.tick())
        with self.store.transaction(write=False) as db:
            env = self.store.load(db, "lab")["test_environments"]["P-A"]
        self.assertIsNone(env["active"])
        self.assertEqual(env["releases"][release["id"]]["status"], "failed")

    def test_gated_tracked_automation_requires_separate_human_request_and_approval(self):
        tester = {"name": "自动验证岗", "role": "测试"}
        self.state["agents"].append(tester)
        employee = Actor(tester["name"], "lab", "editor", access.employee_id(tester))
        release_access.set_test_policy(self.state, self.requester, {"project": "P-A", "required": True})
        with self.store.transaction() as db:
            access.apply(db, self.state, self.requester, "set_access_grant", {
                "project": "P-A", "kind": "employee", "subject": employee.identity, "repos": ["a", "b"],
                "environments": {"test": ["test", "deploy"]},
            })
            legacy_grant = self.state["access"]["grants"]["P-A"]["employee"][employee.identity]
            legacy_grant["environments"]["test"].append("request")
            with self.assertRaises(PlatformError):
                self.test_environment.queue(self.state, self.run, employee, db=db, kind="employee")
            with self.assertRaises(PlatformError):
                release_access.request_test(self.state, self.run, employee, db=db, kind="employee")
            self.assertFalse(self.run.get("test_approvals"))
            self.assertFalse(self.test_environment.has_pending(self.state, [self.run]))
            request = release_access.request_test(self.state, self.run, self.requester, db=db)
            with self.assertRaises(PlatformError) as denied:
                release_access.decide_test(self.state, self.run, {"approval": request["id"]},
                                           self.requester, db=db, approve=True)
            self.assertEqual(denied.exception.status, 403)
            release_access.decide_test(self.state, self.run, {"approval": request["id"]},
                                       self.approver, db=db, approve=True)
            self.assertFalse(self.test_environment.has_pending(self.state, [self.run]))
            release = self.test_environment.queue(self.state, self.run, self.requester, db=db,
                                                  approval_id=request["id"])
        self.assertTrue(self.test_environment.has_pending(self.state, [self.run]))
        self.assertEqual(release["executor"]["id"], self.requester.identity)

    def test_local_recovery_approval_stays_bound_to_original_commits(self):
        run = {**self.run, "kind": "local", "status": "validated", "test_commits": {"a": "b" * 40, "b": "d" * 40}}
        release_access.set_test_policy(self.state, self.requester, {"project": "P-A", "required": True})
        with self.store.transaction() as db:
            request = release_access.request_test(self.state, run, self.requester, db=db)
            release_access.decide_test(self.state, run, {"approval": request["id"]},
                                       self.approver, db=db, approve=True)
            run["status"] = "partial"
            run["release"] = {"commits": dict(run["test_commits"])}
            self.assertEqual(release_access.require_test(db, self.state, run, request["id"]), request)
            run["tasks"][0]["change"]["commit"] = run["test_commits"]["a"] = "e" * 40
            with self.assertRaises(PlatformError):
                release_access.require_test(db, self.state, run, request["id"])
            with self.assertRaises(PlatformError):
                release_access.request_test(self.state, run, self.requester, db=db)
        self.assertEqual(request["commits"]["a"], "b" * 40)

    def test_authorization_lost_during_acceptance_restores_previous_test_release(self):
        baseline = self.passed_test_release()
        baseline["group"]["id"] = baseline["acceptance"]["group"] = "CG-previous"
        with self.store.transaction() as db:
            release = self.test_environment.queue(self.state, self.run, self.requester, db=db)
        release.update(status="accepting", previous=baseline["id"])
        self.state["test_environments"]["P-A"]["active"] = release["id"]
        self.save()

        def accept(workspace, project_id, candidate, slot):
            if candidate["id"] == release["id"]:
                with self.store.transaction() as db:
                    db.execute("UPDATE workspace_members SET enabled = 0 WHERE principal = ?",
                               (self.requester.identity,))
            return {"passed": True, "checks": [], "group": candidate["group"]["id"], "at": "accepted"}

        with patch.object(self.test_environment, "_accept", side_effect=accept):
            self.assertTrue(self.test_environment.tick())
            with self.store.transaction(write=False) as db:
                env = self.store.load(db, "lab")["test_environments"]["P-A"]
            self.assertEqual(env["releases"][release["id"]]["status"], "rolling_back")
            self.assertIsNone(env["active"])
            self.assertTrue(self.test_environment.tick())
        with self.store.transaction(write=False) as db:
            env = self.store.load(db, "lab")["test_environments"]["P-A"]
        self.assertEqual(env["releases"][release["id"]]["status"], "rolled_back")
        self.assertEqual(env["active"], baseline["id"])
        self.assertEqual(env["healthy"], baseline["id"])
