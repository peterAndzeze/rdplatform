import unittest
from copy import deepcopy

from rdplatform import field_cohort as cohort, field_trials, repair_skills
from rdplatform.domain import PlatformError


def entry(issue, left, right, duration=(1000, 600)):
    def arm(label, passes_on, elapsed):
        attempts = passes_on or 2
        return {"first": passes_on == 1, "passed": bool(passes_on), "attempts": attempts,
                "requests": [f"{issue}-{label}-{k}" for k in range(2 * attempts)],
                "elapsed_ms": elapsed, "model_ms": elapsed // 2}

    version = repair_skills._snapshot_for("v1", repair_skills.FIELD)
    return {"issue": issue, "frozen": {"protocol": version["protocol_sha256"], "budget": deepcopy(field_trials.BUDGET),
            "requirement": f"REQ-{issue}", "group": f"CG-{issue}",
            "receipt": f"receipt-{issue}", "design": f"design-{issue}"},
            "order": ["control", "v1"] if issue % 2 else ["v1", "control"],
            "control": arm("control", left, duration[0]), "v1": arm("v1", right, duration[1])}


class CohortTests(unittest.TestCase):
    def setUp(self):
        self.pin = cohort.pin(repair_skills._snapshot_for("v1", repair_skills.FIELD), [1, 2, 3, 4])
        self.data = [entry(i, 0, 1) for i in range(1, 5)]

    def test_mixed_protocol_or_budget_after_measurement_rejected(self):
        for key in ("budget", "protocol"):
            data = deepcopy(self.data)
            data[2]["frozen"][key] = None
            with self.assertRaises(PlatformError):
                cohort.summarize(self.pin, data)

    def test_same_client_or_non_process_handoff_rejected(self):
        developer = {"id": "a", "transport": "process"}
        reviewer = {"id": "b", "transport": "process"}
        for other in (developer, dict(reviewer, transport="mock"), {}, reviewer):
            step = {"stages": [{}, {"id": "development", "executor": developer},
                               {"id": "review", "executor": other}]}
            flow = {"history": [{}, step], "repairs": [{}, {}]}
            if other == reviewer:
                cohort._verify_handoff(flow)
            else:
                with self.assertRaises(PlatformError):
                    cohort._verify_handoff(flow)

    def test_four_improvements_without_a_common_success_do_not_estimate_delivery_speedup(self):
        result = cohort.summarize(self.pin, self.data)
        self.assertTrue(result["consistent_first_repair_gain"])
        self.assertEqual(result["joint_successes"], 0)
        self.assertIsNone(result["paired_delivery_delta_ms"])
        self.assertEqual(result["control"]["repairs"], 8)
        self.assertEqual(result["v1"]["repairs"], 4)
        self.assertEqual(result["v1"]["first_passes"], 4)
        self.assertEqual(result["control"]["repeat_repairs"], 4)
        self.assertEqual(result["v1"]["repeat_repairs"], 0)
        self.assertEqual(result["v1"]["terminal_total_ms"], 2400)
        self.assertEqual(result["control"]["model_total_ms"], 2000)

    def test_ties_and_regression_remain_visible(self):
        self.data[1] = entry(2, 1, 1, (900, 940))
        self.data[2] = entry(3, 1, 0)
        self.data[3] = entry(4, 0, 0)
        result = cohort.summarize(self.pin, self.data)
        self.assertFalse(result["consistent_first_repair_gain"])
        self.assertEqual(result["first_comparison"], {"better": 1, "same": 2, "worse": 1})
        self.assertEqual(result["v1"]["first_passes"], 2)
        self.assertEqual(result["joint_successes"], 1)
        self.assertEqual(result["paired_delivery_delta_ms"], 40)

    def test_incomplete_series_cannot_claim_stability(self):
        result = cohort.summarize(self.pin, self.data[:-1])
        self.assertEqual(result["missing"], [4])
        self.assertFalse(result["consistent_first_repair_gain"])
        self.assertEqual(result["compared"], 3)
        self.assertIsNone(cohort.summarize(self.pin, [])["v1"]["terminal_median_ms"])

    def test_duplicate_case_receipt_or_model_request_and_swapped_order_rejected(self):
        for key in ("issue", "receipt", "group", "requirement", "requests", "order"):
            rows = deepcopy(self.data)
            if key in ("order", "issue"):
                rows[1][key] = rows[0][key]
            elif key == "requests":
                rows[1]["v1"][key][0] = rows[0]["control"][key][0]
            else:
                rows[1]["frozen"][key] = rows[0]["frozen"][key]
            with self.subTest(key=key), self.assertRaises(PlatformError):
                cohort.summarize(self.pin, rows)

    def test_stale_protocol_or_changed_budget_rejected(self):
        skill = repair_skills._snapshot_for("v1", repair_skills.FIELD)
        with self.assertRaises(PlatformError):
            cohort.pin({**skill, "protocol_sha256": "0" * 64}, [1, 2])
        with self.assertRaises(PlatformError):
            cohort.pin(skill, [1, 1])
        self.pin["budget"]["max_output_tokens"] = 650
        with self.assertRaises(PlatformError):
            cohort.summarize(self.pin, self.data)
        self.assertEqual(field_trials.BUDGET["max_output_tokens"], 2400)

    def test_impossible_success_and_underreported_time_rejected(self):
        for bad in ({"elapsed_ms": 0}, {"attempts": True}, {"attempts": 2}, {"passed": False},
                    {"model_ms": 10000}, {"requests": []}):
            rows = deepcopy(self.data)
            rows[1]["v1"].update(bad)
            with self.subTest(bad=bad), self.assertRaises(PlatformError):
                cohort.summarize(self.pin, rows)
