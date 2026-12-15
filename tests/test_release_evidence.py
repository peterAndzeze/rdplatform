import json
import unittest
from copy import deepcopy

from rdplatform import release_evidence as evidence, service_catalog
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform


class ScenarioReceiptTests(unittest.TestCase):
    scenarios = [{"id": "AC-03", "title": "旧客户端"}, {"id": "AC-04", "title": "部署容量"}]

    def setUp(self):
        self.a = {"id": "AC-03", "passed": True}
        self.b = {"id": "AC-04", "passed": True}

    def parse(self, rows, **extra):
        data = {"group": "CG-a", "scenarios": rows, **extra}
        return evidence.parse("driver started\n" + json.dumps(data) + "\n", "CG-a", self.scenarios)

    def test_exact_set_is_ordered_by_approved_design_and_failure_is_retained(self):
        self.assertEqual(self.parse([self.b, self.a]), ([self.a, self.b], ""))
        self.a.update(passed=False)
        rows, error = self.parse([self.b, self.a])
        self.assertIn("AC-03", error)
        self.assertEqual(rows, [self.a, self.b])

    def test_partial_duplicate_unknown_extra_and_non_boolean_receipts_fail(self):
        for rows in ([self.a], [self.a, self.a], [self.a, self.b, self.b], [self.b, None],
                     [self.a, dict(self.b, id="AC-05")], [dict(self.a, passed=1), self.b],
                     [self.b, dict(self.a, passed="false")], [self.a, dict(self.b, extra=True)],
                     [dict(self.a, id=[]), self.b], {"AC-03": True}, None):
            with self.subTest(rows=rows):
                self.assertTrue(self.parse(rows)[1])
        self.assertTrue(self.parse([self.a, self.b], group="CG-old")[1])
        self.assertTrue(self.parse([self.a, self.b], extra=1)[1])

    def test_ambiguous_json_and_invalid_end_of_log_cannot_authorize(self):
        text = json.dumps({"group": "CG-a", "scenarios": [self.a, self.b]})
        for bad in ("", None, "ok", text[:-1], text + "\nother",
                    text.replace('"group":', '"group":"old","group":'),
                    text.replace('"passed":', '"passed":false,"passed":')):
            self.assertTrue(evidence.parse(bad, "CG-a", self.scenarios)[1])

    def test_frozen_design_requires_unique_scenarios_and_pinned_catalog(self):
        profiles = {"a": {"baseline": "x", "facts": [{"kind": "table"}, {"kind": "route"}]}}
        state = {"requirement_reviews": {"REQ": {"1": {"service_context": {"profiles": profiles}}}}}
        design = {"sha256": "plan", "catalog_sha256": service_catalog._hash(profiles)}
        run = {"requirement_design": design, "requirement": "REQ", "version": 1,
               "tasks": [{"repo": "a", "base": "x"}, {"repo": "b", "base": "y"}]}
        for rows in ([], ["unnumbered"], ["AC-03A"], ["AC-03 old", "- ac-03 duplicate"]):
            design["clauses"] = [{"kind": "scenario", "text": row} for row in rows]
            with self.assertRaises(PlatformError):
                evidence.freeze(state, run)
        design["clauses"] = [{"kind": "scenario", "text": "- AC-03 旧客户端"}]
        evidence.freeze(state, run)
        frozen = deepcopy(run["release_policy"])
        self.assertEqual(frozen["facts"], {"a": [{"kind": "route"}]})
        self.assertEqual(frozen["scenarios"], self.scenarios[:1])
        with self.assertRaises(PlatformError):
            Platform._guard_manual_validation(run)
        profiles["a"]["facts"].clear()
        self.assertEqual(frozen, run["release_policy"])
        with self.assertRaises(PlatformError):
            evidence.freeze(state, run)

    def test_legacy_design_without_catalog_does_not_claim_contract_checks(self):
        run = {"tasks": [{}, {}], "requirement_design": {"sha256": "old"}}
        evidence.freeze({}, run)
        self.assertTrue(evidence.eligible(run))
        self.assertIsNone(evidence.public({}, run, "project"))
        run["integration_review"] = {"policy_sha256": "lost"}
        self.assertFalse(evidence.eligible(run))
