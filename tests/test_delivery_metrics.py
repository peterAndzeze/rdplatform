import tempfile
import unittest
from copy import deepcopy

from rdplatform import access, delivery_metrics as metrics
from rdplatform.domain import Actor, PlatformError, project, revision, seed
from rdplatform.platform import Platform


def at(minute):
    return f"2026-12-08T16:{minute:02d}:00+00:00"


class DeliveryMetricsTests(unittest.TestCase):
    def setUp(self):
        self.actor = Actor("owner", "store-demo", "owner", "owner")
        self.state = seed(self.actor.workspace)
        self.state["projects"]["P"] = project("业务", "existing", ("a", "b"), "P", "0" * 40)
        access.matrix(self.state)
        rev = revision(1, "secret body", "私有.txt")
        rev.update(status="confirmed", confirmed_at=at(0), work_type="feature")
        self.req = {"id": "REQ-1", "title": "对账", "active": 1, "project": "P", "revisions": [rev]}
        self.state["requirements"]["REQ-1"] = self.req
        self.run = {"key": "req-1-v1", "kind": "tracked", "version": 1, "requirement": "REQ-1",
                    "tasks": [{"repo": "a"}, {"repo": "b"}], "status": "tracked_verified",
                    "workflow": {"id": "WF-1", "status": "completed", "started_at": at(2), "history": [],
                                 "stages": [{"id": "development", "accepted_at": at(3), "completed_at": at(6)},
                                            {"id": "test", "accepted_at": at(7), "completed_at": at(9)}]}}
        self.state["runs"][self.run["key"]] = self.run
        self.events = self.state.setdefault("delivery_interactions", {}).setdefault(self.run["key"], {})
        self.view = {k: self.state[k] for k in ("workspace", "projects", "requirements", "runs")}
        self.view["test_environments"] = {}

    def check_receipt(self, passed, minute, stage="test", number=1, group="CG-1"):
        self.events[str(len(self.events))] = {"kind": "check", "at": at(minute), "stage": stage,
            "passed": passed, "round": number, "group": group, "commits": {"a": "1", "b": "2"},
            "output": "secret output"}

    def rows(self, actor=None):
        before = deepcopy(self.state)
        rows = metrics.build(self.state, actor or self.actor, self.view)
        self.assertEqual(self.state, before)
        self.assertNotIn("secret", str(rows))
        return rows

    def test_all_confirmed_versions_but_no_demo_drafts_or_unknown_first_results(self):
        self.req["revisions"].append(revision(2, "draft", "new.md"))
        self.check_receipt(True, 8, stage="review")
        self.check_receipt(None, 9)
        row, = self.rows()
        self.assertIsNone(row["first"])
        self.assertIsNone(row["lead"])
        self.assertTrue(row["automated"])
        self.assertEqual(row["day"], "2026-12-09")
        self.req["revisions"][1].update(status="confirmed", confirmed_at=at(20))
        self.req["active"] = 2
        new, old = self.rows()
        self.assertEqual(new["type"], "unknown")
        self.assertFalse(new["automated"])
        self.assertIsNone(new["run"])
        self.assertEqual(old["type"], "feature")

    def test_first_failure_survives_retry_and_gate_requires_matching_group(self):
        self.run["quality_policy"] = "scope"
        self.check_receipt(True, 5)
        self.run["quality_gate_history"] = [{"group": "stale", "round": 1, "policy": "scope", "passed": True}]
        self.assertIsNone(self.rows()[0]["first"])
        self.run["quality_gate_history"] = [{"group": "CG-1", "round": 1, "policy": "scope", "passed": False,
            "at": at(5), "review": {"at": at(7)}}, {"group": "CG-2", "round": 2, "policy": "scope", "passed": True}]
        self.check_receipt(True, 9, number=2, group="CG-2")
        for gate in self.run["quality_gate_history"]:
            gate["commits"] = [{"repo": "a", "commit": "1"}, {"repo": "b", "commit": "2"}]
        self.run["workflow"]["history"] = [{"round": 1, "stages": []}]
        row, = self.rows()
        self.assertIs(row["first"], False)
        self.assertEqual(row["failure"], "gate")
        self.assertEqual((row["lead"], row["reviews"], row["rework"]), (540, 1, 1))
        self.assertEqual(row["timing"]["human"], 120)
        self.assertEqual(sum(row["timing"].values()), row["lead"])
        self.run["quality_gate_history"][1]["commits"][0]["commit"] = "old"
        self.assertIsNone(self.rows()[0]["lead"])

    def test_scope_requires_all_repositories_and_environment_even_if_payload_contains_a_run(self):
        viewer = Actor("view", "store-demo", "viewer", "v")
        self.assertEqual(self.rows(viewer), [])
        grant = {"repos": ["a"], "write_repos": [], "environments": {"test": ["read"]}}
        access.matrix(self.state)["grants"].setdefault("P", {}).setdefault("member", {})["v"] = grant
        self.assertEqual(self.rows(viewer), [])
        grant["repos"].append("b")
        self.assertEqual(len(self.rows(viewer)), 1)
        grant["environments"].clear()
        self.assertEqual(self.rows(viewer), [])
        self.assertEqual(self.rows(Actor("owner", "other", "owner")), [])

    def test_duplicate_checks_do_not_inflate_rows_or_elapsed_time(self):
        for _ in range(110):
            self.check_receipt(True, 9)
        row, = self.rows()
        self.assertTrue(row["first"])
        self.assertEqual(row["timing"], {"preparation": 120, "queue": 120, "execution": 300, "human": 0, "other": 0})
        self.assertEqual(row["lead"], 540)
        self.assertIsNone(row["deployment"])

    def test_failed_integration_counts_even_if_no_deployment(self):
        self.check_receipt(False, 4, stage="review")
        self.run["workflow"]["status"] = "blocked"
        self.events["a"] = {"kind": "operation", "action": "retry_workflow"}
        row, = self.rows()
        self.assertEqual((row["first"], row["failure"], row["rework"]), (False, "integration", 1))
        self.assertIsNone(row["lead"])

    def test_external_approval_wait_is_not_double_counted_as_preparation(self):
        self.run["model_approvals"] = [{"requested": {"at": at(0)}, "decision": {"at": at(1)}}]
        self.check_receipt(True, 9)
        timing = self.rows()[0]["timing"]
        self.assertEqual((timing["human"], timing["preparation"], sum(timing.values())), (60, 60, 540))

    def test_no_negative_durations_or_invented_history(self):
        self.check_receipt(True, 9)
        self.req["revisions"][0]["confirmed_at"] = "bad timestamp"
        row, = self.rows()
        self.assertIsNone(row["day"])
        self.assertIsNone(row["lead"])
        self.assertIsNone(row["timing"])

    def test_late_evidence_without_first_round_does_not_turn_into_first_success(self):
        self.check_receipt(True, 8, number=2)
        row, = self.rows()
        self.assertTrue(row["accepted"])
        self.assertIsNone(row["first"])

    def test_only_projected_issue_and_release_are_reported(self):
        self.view["github_issues"] = {"subscriptions": [
            {"requirement": "REQ-1", "requirement_version": 1, "issue": 77}]}
        self.view["test_environments"]["P"] = {"releases": {
            "a": {"run": self.run["key"], "status": "passed"},
            "b": {"run": self.run["key"], "status": "rolled_back"}}}
        row, = self.rows()
        self.assertEqual((row["issue"], row["deployment"]), (77, "rolled_back"))
        self.view["runs"] = {}
        self.assertIsNone(self.rows()[0]["deployment"])

    def test_type_frozen_at_confirmation_is_version_scoped_and_persistent(self):
        with tempfile.TemporaryDirectory() as folder:
            platform = Platform(folder)
            result = platform.apply(self.actor, "create_requirement", {"title": "核查", "source": "正文", "project": "P-01"})
            params = {"requirement": result["id"], "version": 1}
            for bad in (False, "anything", [], "unknown"):
                with self.assertRaises(PlatformError):
                    platform.apply(self.actor, "confirm", dict(params, work_type=bad))
            platform.apply(self.actor, "confirm", dict(params, work_type="fix"))
            platform.apply(self.actor, "confirm", dict(params, work_type="feature"))
            view = Platform(folder).view(self.actor)
            self.assertEqual(view["delivery_metrics"][0]["type"], "fix")
