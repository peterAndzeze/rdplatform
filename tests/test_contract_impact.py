"""Regression for the frozen service catalogue, response evidence and manual completion."""

import unittest
from copy import deepcopy

from rdplatform import release_evidence as evidence


class ContractImpactTests(unittest.TestCase):
    def setUp(self):
        def fact(key, kind, value):
            return {"kind": kind, "id": key, "value": value, "path": "api.py", "line": 1}

        facts = {
            "orders": [fact("post", "route", "POST /cancel"), fact("send", "publish", "order.cancelled")],
            "store": [fact("client", "call", "POST /cancel"), fact("read", "call", "GET /cancel")],
            "stock": [fact("listen", "subscribe", "order.cancelled")],
        }
        self.state = {"workspace": "here"}
        scenarios = [{"id": f"AC-0{i}", "title": f"case {i}"} for i in range(1, 4)]
        clauses = [{"id": "item"+str(i), "kind": "scenario", "text": " - "+case["id"]+" "+case["title"],
                    "repos": [repo]} for i, (repo, case) in enumerate(zip(facts, scenarios))]
        design = {"clauses": clauses, "tasks": [{"repo": repo, "items": [clause["id"]]}
                                               for repo, clause in zip(facts, clauses)]}
        self.run = {"key": "r", "release_policy": {"design": "frozen", "facts": facts, "scenarios": scenarios},
                    "tasks": [{"repo": repo} for repo in facts],
                    "requirement_design": {**design, "sha256": "frozen"}}

    def rows(self):
        view = evidence.public(self.state, self.run, "project")
        return {row["id"]: row for row in view["contracts"]}

    def test_preview_matches_verb_and_event_direction_without_creating_a_receipt(self):
        original = deepcopy(self.run)
        rows = self.rows()
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row["passed"] is None for row in rows.values()))
        self.assertEqual(rows["post"]["impact"], {"providers": ["orders"], "consumers": ["store"],
                          "scenarios": ["AC-01", "AC-02"], "ambiguous": False})
        self.assertEqual(rows["post"]["impact"], rows["client"]["impact"])
        self.assertEqual(rows["read"]["impact"]["providers"], [])
        self.assertEqual(rows["listen"]["impact"], {"providers": ["orders"], "consumers": ["stock"],
                          "scenarios": ["AC-01", "AC-03"], "ambiguous": False})
        self.assertEqual(rows["listen"]["impact"], rows["send"]["impact"])
        self.assertEqual(original, self.run)
        self.assertFalse(evidence.eligible(self.run))

    def test_multiple_providers_and_out_of_scope_consumers_cannot_be_silently_assigned(self):
        profiles = self.run["release_policy"]["facts"]
        profiles["stock"].append(dict(profiles["orders"][0], id="other"))
        self.state["service_catalogs"] = {"project": {"unreviewed": {"facts": profiles["store"]}}}
        self.run["requirement_design"]["clauses"][2]["repos"] = ["unreviewed"]
        impact = self.rows()["post"]["impact"]
        self.assertEqual(impact, {"providers": ["orders", "stock"], "consumers": ["store"],
                                  "scenarios": ["AC-01", "AC-02"], "ambiguous": True})

    def test_design_mismatch_or_missing_task_mapping_cannot_create_scenario_evidence(self):
        self.run["requirement_design"]["tasks"][1]["items"] = []
        self.assertEqual(self.rows()["post"]["impact"]["scenarios"], ["AC-01"])
        self.run["requirement_design"]["sha256"] = "wrong"
        self.assertEqual(self.rows()["post"]["impact"]["scenarios"], [])

    def test_legacy_and_extended_success_require_consistent_metadata(self):
        legacy = {"path": "openapi.json", "checked": 2, "passed": True, "issues": []}
        self.assertTrue(evidence._compatible_schema(legacy))
        current = {**legacy, "statuses": ["201", "409", "default"],
                   "candidate_statuses": ["201", "409", "default"], "references": 1}
        self.assertTrue(evidence._compatible_schema(current))
        for key in ("statuses", "candidate_statuses", "references"):
            self.assertFalse(evidence._compatible_schema({k: v for k, v in current.items() if k != key}))
        for bad in ([], ["600"], ["201", "201"], [200], ["201", "409", True], ["409", "201"], ["2xx"], "200"):
            self.assertFalse(evidence._compatible_schema(dict(current, statuses=bad, candidate_statuses=bad)))
        for invalid in (dict(references=True), dict(references=-1), dict(references=2049),
                        dict(checked=True), dict(issues=["changed"]), dict(passed=1), dict(statuses=["409"])):
            self.assertFalse(evidence._compatible_schema({**current, **invalid}))
