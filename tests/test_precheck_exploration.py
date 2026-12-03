"""Exercise the server-owned evaluation queue with explicit fixture reports."""

import unittest
from unittest.mock import patch

from rdplatform import precheck_exploration
from rdplatform.domain import PlatformError
from tests import test_precheck_platform as fixtures


class PrecheckExplorationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PlatformPrecheckSkillTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.platform = self.fixture.platform
        self.actor = self.fixture.owner
        self.primary, _ = self.fixture.failed_run(self.fixture.project, "Adjust receipt decoding")
        self.independent, _ = self.fixture.failed_run(self.fixture.project, "Preserve the second receipt type")
        self.payload = {"project": self.fixture.project, "primary": self.primary,
                        "independent": self.independent, "strategy": "entrypoint"}

    def request(self, **updates):
        return self.fixture.apply("request_precheck_evaluation", **(self.payload | updates))

    def public(self):
        return self.platform.view(self.actor)["precheck_evaluations"][self.fixture.project]["jobs"]

    def supplied_report(self, actor, source, strategy, *, authorize, arm_order, lock_fds):
        self.assertEqual(actor, self.actor)
        self.assertEqual(strategy, "entrypoint")
        with self.platform.store.transaction(write=False) as db:
            authorize(db, self.platform.store.load(db, actor.workspace))
        self.orders.append(arm_order)
        return self.fixture.comparison_fixture(source)

    def test_owner_queues_exactly_once_and_worker_registers_pending_from_both_results(self):
        first = self.request()
        self.assertEqual(first["status"], "queued")
        self.assertEqual(self.request()["id"], first["id"])
        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=self.supplied_report) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(runner.call_count, 2)
        self.assertEqual(self.orders, [("control", "candidate"), ("candidate", "control")])
        final = self.public()[first["id"]]
        self.assertEqual((final["status"], final["pending_version"]), ("completed", "v1"))
        self.assertEqual(self.platform.view(self.actor)["precheck_skills"][self.fixture.project]["active"], "baseline")
        self.assertNotIn("sources", final)
        self.assertNotIn("authority", str(final))
        self.assertFalse(self.platform.precheck_exploration.tick())

    def test_non_improvement_is_archived_without_a_version(self):
        key = self.request()["id"]
        self.orders = []

        def no_lift(*args, **kwargs):
            report = self.supplied_report(*args, **kwargs)
            check = report["arms"]["candidate"]["verification"]
            check.update(returncode=1, failure_kind="contract", gate="preview")
            return report

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=no_lift):
            self.assertTrue(self.platform.precheck_exploration.tick())
        result = self.public()[key]
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(result["pending_version"])
        self.assertEqual([row["verdict"] for row in result["results"]], ["no_improvement", "no_improvement"])
        self.assertFalse(self.platform.view(self.actor)["precheck_skills"])

    def test_no_client_report_cross_project_or_same_source_can_be_queued(self):
        other, _ = self.fixture.failed_run(self.fixture.other_project, "A different project")
        for invalid in ({"independent": other}, {"independent": self.primary}, {"report": {}}, {"strategy": "fake"}):
            with self.subTest(invalid=invalid), self.assertRaises(PlatformError):
                self.request(**invalid)
        with self.assertRaises(PlatformError):
            self.fixture.apply("request_precheck_evaluation", actor=self.fixture.reader, **self.payload)
        self.assertFalse(self.platform.view(self.actor)["precheck_evaluations"])

    def test_checkpoint_drift_cancels_before_second_run_or_registration(self):
        key = self.request()["id"]
        self.orders = []

        def changed(*args, **kwargs):
            report = self.supplied_report(*args, **kwargs)
            with self.platform.store.transaction() as db:
                state = self.platform.store.load(db, self.actor.workspace)
                state["runs"][self.independent]["evidence_revision"] += 1
                self.platform.store.save(db, self.actor.workspace, state)
            return report

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=changed) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(self.public()[key]["status"], "cancelled")
        self.assertFalse(self.platform.view(self.actor)["precheck_skills"])

    def test_interrupted_job_can_be_retried_once_for_each_explicit_attempt(self):
        first = self.request()
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["precheck_evaluations"][self.fixture.project][first["id"]]["status"] = "running"
            self.platform.store.save(db, self.actor.workspace, state)

        self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(self.request()["status"], "failed")
        successor = self.request(retry_of=first["id"])
        self.assertNotEqual(first["id"], successor["id"])
        self.assertEqual(successor["retry_of"], first["id"])
        self.assertEqual(self.request(retry_of=first["id"])["id"], successor["id"])

    def test_approval_rejects_current_alias_with_different_protected_configuration(self):
        from dataclasses import replace

        version = self.fixture.record_fixture()
        args = {"project": self.fixture.project, "version": version, "generation": 0}
        key = (self.actor.workspace, "local")
        binding = self.platform.tracked.repos[key]
        self.platform.tracked.repos[key] = replace(binding, suite="changed check")

        with self.assertRaises(PlatformError):
            self.fixture.apply("approve_precheck_skill", **args)

        self.assertEqual(self.platform.view(self.actor)["precheck_skills"][self.fixture.project]["active"], "baseline")

    def test_runtime_without_a_bounded_installed_pair_cannot_enqueue(self):
        with patch.object(self.platform.development, "precheck_strategies", {}):
            self.assertFalse(self.platform.view(self.actor)["precheck_evaluation_options"])
            with self.assertRaises(PlatformError) as error:
                self.request()
        self.assertEqual(error.exception.status, 409)
        self.assertFalse(self.platform.view(self.actor)["precheck_evaluations"])

    def test_old_repository_proof_is_hidden_after_project_scope_changes(self):
        self.request()
        version = self.fixture.record_fixture()
        before = self.platform.view(self.actor)
        self.assertTrue(before["precheck_evaluations"][self.fixture.project]["jobs"])
        self.assertIn(version, before["precheck_skills"][self.fixture.project]["versions"])

        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["projects"][self.fixture.project]["repos"] = []
            self.platform.store.save(db, self.actor.workspace, state)

        after = self.platform.view(self.actor)
        self.assertFalse(after["precheck_evaluations"][self.fixture.project]["jobs"])
        self.assertFalse(after["precheck_skills"][self.fixture.project]["versions"])
