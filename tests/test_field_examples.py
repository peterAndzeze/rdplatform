import unittest

from rdplatform import field_examples as numeric


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.report = ('integer-cases/v1 {"input":"n","points":[0,1,-1,3,-3,4,-4],'
                       '"fields":{"value":[0,7,-7,7,-7,14,-14],"unused":[0,2,2,0,0,2,2]}}')
        self.fields = ["value", "unused"]
        self.predicted = {"value": "abs(n) // 3 * 7", "unused": "abs(n) % 3"}

    def repair(self, **changes):
        args = dict(report=self.report, fields=self.fields, parameter="n", source="每 3 件一组，费用 7 分",
                    proposals=self.predicted)
        return numeric.refine(**{**args, **changes})

    def test_combines_rounding_and_polarity_without_touching_original_proposals(self):
        result = self.repair()
        self.assertEqual(result["value"], "((abs(n) + 2) // 3 * 7 if n >= 0 else -((abs(n) + 2) // 3 * 7))")
        self.assertEqual(result["unused"], "(-abs(n)) % 3")
        self.assertEqual(self.predicted["unused"], "abs(n) % 3")

    def test_does_not_infer_missing_constants_or_run_model_code(self):
        self.assertEqual(self.repair(source="每 3 件")["value"], self.predicted["value"])
        bare = {"value": "abs(n)", "unused": "n"}
        self.assertEqual(self.repair(proposals=bare), bare)
        unsafe = {"value": "probe(n, 7)", "unused": "obj.n % 3"}
        self.assertEqual(self.repair(proposals=unsafe), unsafe)

    def test_conflicting_partial_untyped_and_out_of_scope_samples_are_not_evidence(self):
        for raw in (self.report.replace("4,-4", "3,-3"), self.report.replace("0,1", "false,1"),
                    self.report.replace("0,7", "0,7.0"), self.report.replace("unused", "prior"),
                    self.report.replace("0,2,2", "2,2"), self.report[:-1], self.report.replace('"n"', '"x"'),
                    self.report.replace("0,1,-1", "0,1,2").replace("-3", "5").replace("-4", "6")):
            with self.subTest(raw=raw):
                self.assertEqual(self.repair(report=raw), self.predicted)

    def test_ambiguous_and_sparse_points_do_not_trigger_rewrites(self):
        sparse = ('integer-cases/v1 {"input":"n","points":[0,1,-1],'
                  '"fields":{"value":[0,7,-7],"unused":[0,2,2]}}')
        self.assertEqual(self.repair(report=sparse), self.predicted)

    def test_shared_unit_requires_checked_input_arithmetic_and_local_approval(self):
        proposals = {"value": "n * 7", "unused": "abs(n)"}
        deps = {"a": {"files": {"a.py": "def charge(n): return (abs(n) + 2) // 3"}}}
        revised = self.repair(proposals=proposals, dependencies=deps)
        self.assertEqual(revised["unused"], "(-abs(n)) % 3")
        self.assertEqual(self.repair(proposals=proposals, dependencies=deps, source="费用 7 分"), proposals)
        for source in ("VERSION = 3", "other // 3", "n + 3", "not Python!", "3 // n"):
            deps["a"]["files"]["a.py"] = source
            self.assertEqual(self.repair(proposals=proposals, dependencies=deps), proposals)

    def test_handles_reverse_signed_magnitude_and_preserves_correct_prediction(self):
        proposals = {"value": "n", "unused": "abs(n) % 3"}
        report = self.report.replace("7,-7,7,-7,14,-14", "-1,1,-3,3,-4,4").replace("0,2,2,0,0,2,2", "0,1,1,0,0,1,1")
        self.assertEqual(self.repair(report=report, proposals=proposals), {"value": "-n", "unused": "abs(n) % 3"})
