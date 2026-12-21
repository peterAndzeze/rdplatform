"""Exercise constrained Spring method binding independently of JVM evaluation."""
import unittest

from rdplatform import network_patch, source_repair, spring_repair
from rdplatform.domain import PlatformError
from tests.test_network_patch import FAILURE

GATE = """package sales.refunds;
import org.springframework.stereotype.Service;

@Service
public class RefundService {
    private boolean check(int cutoff, int days, int n) {
        return days >= 0 && days < cutoff && n > 0;
    }
    public boolean submit(int age, int ttl, int used) {
        int lastDay = ttl + 1;
        return relay(used, lastDay, age);
    }
    private boolean relay(int count, int end, int elapsed) {
        return this.check(end - 1, elapsed, count);
    }
}
"""
AMOUNT = """import org.springframework.stereotype.Service;
@Service
public class ChargeService {
    public int preview(int price, int reserved, int used) {
        return compute(used, price, reserved);
    }
    private int compute(int actual, int unit, int planned) {
        return unit * planned;
    }
}
"""


class SpringRepairTest(unittest.TestCase):
    def setUp(self):
        self.inputs = network_patch._samples(FAILURE)
        self.rows = FAILURE["examples"]

    def locate(self, source):
        return spring_repair.locate(source, self.inputs, self.rows)

    def test_boolean_chain_replays_transformed_arguments_before_editing_only_the_leaf(self):
        self.assertEqual(spring_repair.call_chain(GATE), ["submit", "relay", "check"])
        site = self.locate(GATE)
        match, end, tokens, args, col = site
        self.assertEqual((match[1], match[2], col), ("boolean", "check", 0))
        self.assertEqual(args[3], {"cutoff": 8, "days": 8, "n": 2})
        self.assertEqual(tokens, source_repair._tokens(GATE[match.end():end]))
        answer = dict(method="check", body="return days >= 0 && days <= cutoff && n > 0;")
        updated, _ = source_repair._validated_edit(GATE, site, answer, self.rows)
        self.assertEqual(updated, GATE.replace("days < cutoff", "days <= cutoff"))
        with self.assertRaises(PlatformError):
            source_repair._validated_edit(GATE, site, dict(answer, method="submit"), self.rows)

    def test_int_chain_binds_reordered_arguments_and_rejects_new_calls(self):
        site = self.locate(AMOUNT)
        self.assertEqual(site[3][0], {"actual": 1, "unit": 90, "planned": 2})
        self.assertEqual(site[-1], 1)
        answer = dict(method="compute", body="return unit * actual;")
        updated, _ = source_repair._validated_edit(AMOUNT, site, answer, self.rows)
        self.assertEqual(updated, AMOUNT.replace("unit * planned", "unit * actual"))
        for body in ("return compute(actual, unit, planned);", "return 0;", "return unit * used;"):
            with self.subTest(body=body), self.assertRaises(PlatformError):
                source_repair._validated_edit(AMOUNT, site, dict(answer, body=body), self.rows)

    def test_fail_closed_on_ambiguous_unsupported_or_inconsistent_delegation(self):
        for old, new in (
            ("@Service", "@Controller"),
            ("import org.springframework.stereotype.Service;", "import example.Service;"),
            ("public class RefundService {", "public class RefundService { int cache;"),
            ("private boolean relay", "public boolean relay"),
            ("private boolean relay", "private int relay"),
            ("private boolean relay", "private boolean relay(int x) { return true; } private boolean relay"),
            ("return relay", "return unknown"),
            ("return relay", "return external.relay"),
            ("return relay", "return !relay"),
            ("return relay", "if (used == 0) return false; return relay"),
            ("return relay", "sideEffect(); return relay"),
            ("return relay", "/* skip */ return relay"),
            ("return this.check", "return submit"),
            ("return this.check", "return relay"),
            ("return this.check", "return this.nested.check"),
            ("end - 1, elapsed", "end - 1, elapsed++"),
            ("end - 1, elapsed", "end - 1, adjust(elapsed)"),
            ("end - 1, elapsed", "end - 1, elapsed > 0"),
            ("end - 1, elapsed", "end - 1"),
            ("end - 1, elapsed", "end - 2, elapsed"),
            ("ttl + 1", "2147483647 + ttl"),
            ("int age,", "int missing,"),
            ("int age,", "int used,"),
            ("boolean submit", "static boolean submit"),
            ("n > 0", "n > unknown()"),
            ("n > 0", "n > 0 && valid(n)"),
        ):
            with self.subTest(old=old, new=new), self.assertRaises(PlatformError):
                self.locate(GATE.replace(old, new))

    def test_missing_or_duplicate_replayed_column_is_rejected(self):
        for duplicate in (True, False):
            with self.subTest(duplicate=duplicate), self.assertRaises(PlatformError):
                spring_repair.locate(GATE, self.inputs, [
                    dict(row, actual=[row["actual"][0]] * 2 if duplicate else [0, 1])
                    for row in self.rows
                ])

    def test_reports_requiring_distinct_results_for_identical_leaf_inputs_are_rejected(self):
        same_leaf = dict(self.rows[0], inputs=[-1, 8, 1, 17, 2], expected=[1, 17])
        rows = [*self.rows, same_leaf]
        inputs = network_patch._samples(dict(FAILURE, examples=rows))
        with self.assertRaises(PlatformError):
            spring_repair.locate(GATE, inputs, rows)

    def test_non_boolean_goal_is_rejected_before_sending_the_request(self):
        rows = [*self.rows, dict(self.rows[0], inputs=[-2, 9, 1, 17, 2], expected=[2, 17])]
        inputs = network_patch._samples(dict(FAILURE, examples=rows))
        with self.assertRaises(PlatformError):
            spring_repair.locate(GATE, inputs, rows)

    def test_spring_requires_explicit_mode_and_binds_approved_edits_to_the_call_chain(self):
        from contextlib import nullcontext
        import json
        from unittest.mock import patch

        from tests.test_project_patch import MODEL
        files = {"Window.java": GATE, "Amount.java": AMOUNT}
        answers = {
            "Window.java": dict(method="check", body="return days >= 0 && days <= cutoff && n > 0;"),
            "Amount.java": dict(method="compute", body="return unit * actual;"),
        }
        reply = dict(id="spring-1", choices=[dict(finish_reason="stop", message=dict(content=json.dumps(answers)))])
        issue = dict(FAILURE, business_rule="截止日有效，按实际用量计费。")
        with patch("rdplatform.model_transport.chat", return_value=reply) as chat:
            for unchanged in (issue, dict(issue, repair_mode="diagnostic")):
                with self.assertRaises(PlatformError):
                    network_patch.propose(MODEL, unchanged, files, nullcontext)
            chat.assert_not_called()
            edits, receipt = network_patch.propose(MODEL, dict(issue, repair_mode="spring"), files, nullcontext)
        self.assertEqual([edit["new"] for edit in edits["edits"]],
                         [AMOUNT.replace("unit * planned", "unit * actual"), GATE.replace("days <", "days <=")])
        self.assertEqual([item["chain"] for item in receipt["source_edits"]],
                         [["preview", "compute"], ["submit", "relay", "check"]])

    def test_diagnostics_resolve_argument_aliases_and_zero_controls_without_offering_code(self):
        from rdplatform import repair_feedback
        from tests.test_project_patch import MODEL
        import json
        files = {"Window.java": GATE, "Amount.java": AMOUNT}
        issue = dict(FAILURE, repair_mode="spring", business_rule="核验时限和试算。")
        sites = source_repair._sites(files, issue)
        payload = repair_feedback.request(MODEL, issue, files, sites, {})
        offered = json.loads(payload["messages"][1]["content"])["files"]
        self.assertEqual(offered["Amount.java"]["origins"]["actual"], ["used"])
        self.assertEqual(offered["Amount.java"]["zero_examples"], ["actual"])
        self.assertEqual(offered["Window.java"]["origins"]["n"], ["used", "count"])
        self.assertNotIn("cutoff",offered["Window.java"]["origins"])
        self.assertNotIn("unit * actual", str(offered))
