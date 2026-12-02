import unittest

from rdplatform import cases


class ScenarioTests(unittest.TestCase):
    def test_all_scenarios_execute_and_report_independent_expected_results(self):
        results = cases.run_acceptance()
        self.assertEqual([x["id"] for x in results], [f"AC-0{i}" for i in range(1, 7)])
        self.assertTrue(all(result["passed"] for result in results), results)
        self.assertEqual(results[0]["observed"]["inventory_released"], 1)
        self.assertEqual(results[2]["observed"]["coupon"], "expired")
        self.assertEqual(results[3]["observed"]["coupon_returns"], 1)
        self.assertEqual(results[5]["observed"]["before"], "pending")
        self.assertEqual(results[5]["observed"]["timed_out"], "reconcile")

    def test_skill_candidate_beats_baseline_on_separate_fixtures(self):
        evaluation = cases.evaluate_skill()
        self.assertGreater(evaluation["candidate_passed"], evaluation["baseline_passed"])
        self.assertTrue(evaluation["eligible"])
        self.assertTrue(all(row["candidate"] == row["expected"] for row in evaluation["cases"]))
        self.assertTrue(any(row["suite"] == "独立案例" for row in evaluation["cases"]))
