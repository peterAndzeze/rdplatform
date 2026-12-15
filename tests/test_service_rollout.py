"""End-to-end release gating for ordered service candidates and verified restoration."""

import unittest
import sys
from dataclasses import replace
from copy import deepcopy
from unittest.mock import patch

from rdplatform import promotions, release_evidence
from rdplatform.checks import isolation_available
from rdplatform.deployments import TestDeployments
from rdplatform.domain import PlatformError
from tests import test_deployment_reuse as reuse
from tests import test_remote_pr as remote


class StagedWorkflowTests(remote.RemotePublicationFixture):
    write_sources = remote.ContractPublicationTests.write_sources
    prepare_delivery = remote.ContractPublicationTests.prepare_delivery
    start_reviewed_delivery = remote.ContractPublicationTests.start_reviewed_delivery

    def test_explicit_stages_follow_the_approved_plan_and_are_in_both_receipts(self):
        args = dict(run=self.run, development_model=self.model, publish_pull_requests=True,
                    source_paths="one:check.py\ntwo:check.py")
        with self.assertRaises(PlatformError):
            self.op("start_workflow", **args, staged_services="true")
        result = self.op("start_workflow", **args, staged_services=True)
        self.assertTrue(result["staged_services"])
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "completed")
        with self.assertRaises(PlatformError):
            self.op("retry_workflow", run=self.run, staged_services=False)
        release = self.op("deploy_test", run=self.run)
        self.assertEqual(release["rollout"]["traffic"], "closed")
        for i in range(5):
            self.assertTrue(self.platform.test_deployments.tick())
            env = self.platform.view(self.owner)["test_environments"][self.project]
            if i < 4:
                self.assertIsNone(env["active"])
                self.assertIsNone(env["healthy"])
        installed = self.deployment_status(release)
        self.assertEqual(installed["status"], "passed", installed.get("error"))
        self.assertEqual(installed["rollout"]["traffic"], "switched")
        self.assertEqual([s["status"] for s in installed["rollout"]["services"]], ["ready", "ready"])
        projected = self.platform.view(self.owner)["runs"][self.run]["release_evidence"]["releases"][0]
        self.assertEqual(projected["rollout"], installed["rollout"])
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
            original = state["runs"][self.run]
            self.assertTrue(release_evidence.eligible(original))
            self.assertTrue(promotions.current_test_release(state, original))
            original["workflow"]["staged_services"] = False
            self.assertFalse(release_evidence.eligible(original))
        for field, value in (("status", "pending"), ("check_sha256", "1"*64), ("commit", "2"*40)):
            copy = deepcopy(installed)
            copy["rollout"]["services"][0][field] = value
            self.assertFalse(release_evidence.accepted(copy))
        copy = deepcopy(installed)
        del copy["rollout"]
        self.assertFalse(release_evidence.accepted(copy))


@unittest.skipUnless(isolation_available(), "requires isolation")
class ServiceRolloutTests(unittest.TestCase):
    setUp = reuse.DeploymentReuseTests.setUp
    start = reuse.DeploymentReuseTests.start
    commit = reuse.DeploymentReuseTests.commit
    queue = reuse.DeploymentReuseTests.queue
    tick = reuse.DeploymentReuseTests.tick

    def prepare(self, value="next", *, canary=False):
        from rdplatform import service_rollout
        for key, binding in self.tracked.repos.items():
            self.tracked.repos[key] = replace(binding, test_command=(
                sys.executable, "-B", "-c", "compile(open('routes.py','rb').read(), 'routes.py', 'exec')"))
        self.start(2, value)
        run = self.state["runs"][self.run_key]
        tasks = {t["repo"]: t for t in run["tasks"]}
        plan = [{"repo": "stock", "requires": []}, {"repo": "orders", "requires": ["stock"]}]
        run["requirement_design"]["tasks"] = [{**row, "baseline": tasks[row["repo"]]["base"]} for row in plan]
        config = run["workflow"]["development"]
        config.update(repositories=plan, model={"destination": "local"})
        service_rollout.freeze(self.tracked, "lab", run, config, True, canary_enabled=canary)
        if canary:
            run["workflow"]["canary_enabled"] = True
        run["workflow"]["staged_services"] = True
        for role, field in (("review", "integration_review"), ("test", "integration_validation")):
            run[field] = self.tracked.integrate("lab", dict(run, release_stage=role), ())
        self.queue()
        self.assertEqual([row["repo"] for row in self.release["rollout"]["services"]], ["stock", "orders"])

    def advance(self):
        self.worker = TestDeployments(self.store, self.tracked, self.root / "test")
        self.tick(1)

    def old_serving(self):
        self.assertEqual(self.env["active"], self.original["id"])
        self.assertEqual(self.env["healthy"], self.original["id"])
        current = self.worker.serving_group("lab", "P-A")
        self.assertEqual(current["group"], self.original["group"]["id"])
        self.assertEqual((current["repositories"]["orders"] / "version").read_text(), "first")

    def test_restart_holds_old_traffic_until_atomic_switch_with_reused_upstream(self):
        self.prepare()
        for count in (0, 0, 1, 2):
            self.advance()
            self.old_serving()
            self.assertEqual(sum(s["status"] == "ready" for s in self.release["rollout"]["services"]), count)
        self.assertEqual(self.release["status"], "accepting")
        self.advance()
        self.assertEqual(self.release["status"], "passed", self.release.get("error"))
        self.assertEqual(self.env["active"], self.env["healthy"])
        self.assertEqual(self.env["active"], self.release["id"])
        current = self.worker.serving_group("lab", "P-A")
        self.assertEqual((current["repositories"]["orders"] / "version").read_text(), "next")
        self.assertEqual(self.release["artifact_reuse"]["stock"], self.expected)
        (current["repositories"]["orders"] / "version").write_text("different")
        with self.assertRaises(PlatformError):
            self.worker.serving_group("lab", "P-A")
        with self.assertRaises(PlatformError):
            self.worker._check_installed("lab", "P-A", self.release)

    def test_scenario_failure_reverses_ready_services_one_at_a_time_then_retests(self):
        self.prepare("broken")
        self.tick(4)
        self.assertEqual(self.release["status"], "accepting")
        for expected in ([], ["orders"], ["orders", "stock"]):
            self.advance()
            self.old_serving()
            self.assertEqual(self.release["status"], "rolling_back")
            self.assertEqual(self.release["rollout"]["reverted"], expected)
        self.advance()
        self.old_serving()
        self.assertEqual(self.release["status"], "rolled_back")
        self.assertEqual(self.release["rollout"]["traffic"], "restored")
        self.assertTrue(self.release["rollback"]["receipt"]["passed"])
        self.assertFalse(self.release["acceptance"]["scenarios"][0]["passed"])

    def test_second_service_failure_keeps_first_private_and_does_not_skip_compensation(self):
        self.prepare()
        self.tick(3)
        with patch("rdplatform.service_slots.install", side_effect=PlatformError("下游预设检查未通过")):
            self.advance()
        self.old_serving()
        self.assertEqual(self.release["status"], "rolling_back")
        self.assertEqual(self.release["rollout"]["services"][1]["status"], "failed")
        for _ in range(3):
            if self.release["status"] != "rolling_back":
                break
            self.advance()
        self.old_serving()
        self.assertEqual(self.release["status"], "rolled_back")
        self.assertEqual(self.release["rollout"]["reverted"], ["stock"])
        self.assertIsNone(self.release["acceptance"])

    def test_lost_authority_after_slot_install_cleans_uncommitted_candidate(self):
        self.prepare()
        self.tick(2)
        from rdplatform import service_slots
        install = service_slots.install
        paths = []

        def revoke(*args):
            elapsed = install(*args)
            paths.append(service_slots.verify(*args[:-1]))
            with self.store.transaction() as db:
                state = self.store.load(db, "lab")
                state["requirements"]["REQ-A"]["active"] = 3
                self.store.save(db, "lab", state)
            return elapsed

        with patch.object(service_slots, "install", side_effect=revoke):
            self.advance()
        self.old_serving()
        self.assertEqual(self.release["status"], "rolling_back")
        for _ in range(4):
            if self.release["status"] != "rolling_back":
                break
            self.advance()
        self.assertEqual(self.release["status"], "rolled_back")
        self.assertFalse(paths[0].exists())
        self.old_serving()

    def test_cleanup_failure_is_explicit_and_never_marks_candidate_passed(self):
        self.prepare("broken")
        self.tick(5)
        with patch("rdplatform.service_slots.remove", side_effect=OSError("device busy")):
            self.advance()
        self.assertEqual(self.release["status"], "rollback_failed")
        self.assertFalse(self.release["rollback"]["passed"])
        self.assertNotEqual(self.env["active"], self.release["id"])

    def test_drift_after_acceptance_but_before_cutover_never_changes_the_route(self):
        self.prepare()
        self.tick(4)
        from rdplatform import service_slots
        path = service_slots.verify(self.worker, "lab", "P-A", self.release,
                                    self.release["rollout"]["services"][0])

        def change(*args):
            (path / "version").write_text("drift")

        with patch.object(self.worker, "_remote_check", side_effect=change):
            self.tick(1)
        self.old_serving()
        self.assertEqual(self.release["status"], "rolling_back")
        self.assertFalse(self.release["acceptance"]["passed"])

    def test_mutated_rollout_during_install_is_stopped_without_rewriting_history(self):
        self.prepare()
        self.tick(3)
        row = self.release["rollout"]["services"][1]
        row.update(status="ready", elapsed_ms=1, ready_at="unexpected")
        with self.store.transaction() as db:
            self.store.save(db, "lab", self.state)
        self.advance()
        self.assertEqual(self.release["status"], "rolling_back")
        self.old_serving()
