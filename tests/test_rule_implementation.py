"""End-to-end boundaries between design, Git evidence and a scoped repair."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from rdplatform import rule_code, rule_evidence, models
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from tests import test_rule_code as fixture
from tests.test_rule_chains import DOC, OLD

VALUES = {"refund":"7", "stock":"cancelledQty", "coupon":"acceptedAt"}


def row(kind, value):
    caller = dict(repo="order", path="Order.java", line=9, method="Order.cancel", anchor="cancel()", commit="1"*40)
    target = dict(repo="stock", path="Stock.java", line=8, method="Stock.release",
                  anchor="release(int,int)", commit="2"*40)
    return dict(target, chain=[caller, target], kind=kind, actual=value, original="return "+value+";",
                replacement="return "+VALUES[kind]+";")


class ChainProof(unittest.TestCase):
    def test_shifted_lines_are_ok_but_rewired_overloads_and_detached_methods_are_not(self):
        before = row("stock", "orderQty")
        after = row("stock", "cancelledQty")
        after.update(line=42, commit="3"*40)
        after["chain"][-1].update(line=42, commit="3"*40)
        expected = {"stock":"cancelledQty"}
        self.assertTrue(rule_evidence.corrected([before], [after], expected))
        for key in ("repo","method","path","anchor"):
            for position in (0, -1):
                changed = deepcopy(after)
                changed["chain"][position][key] += "Other"
                self.assertFalse(rule_evidence.corrected([before], [changed], expected), key)
        for changed in [[],[dict(after, chain=[])],[after,after],[before]]:
            self.assertFalse(rule_evidence.corrected([before], changed, expected))
        self.assertFalse(rule_evidence.corrected([before], [after], VALUES))

    def test_other_repository_chain_cannot_enter_a_patch_request(self):
        finding = dict(row("stock", "orderQty"), expected="cancelledQty")
        task = dict(repo="stock", base="2"*40)
        selected, = rule_code.for_repository([finding], task, ["Stock.java"])
        self.assertNotIn("chain", selected)
        self.assertNotIn("Order.java", str(selected))
        self.assertEqual(selected["replacement"], "return cancelledQty;")
        self.assertEqual(len(finding["chain"]), 2)
        self.assertFalse(rule_code.for_repository([finding], dict(task, base="4"*40), ["Stock.java"]))

    def test_requirements_show_actual_source_lines_and_adopted_values(self):
        run = dict(requirement_design=dict(clauses=[dict(text=OLD)]))
        facts = rule_code._policies(dict(source=DOC), run)
        self.assertEqual({k:v["value"] for k,v in facts.items()}, VALUES)
        self.assertEqual(facts["refund"]["lines"], [2,3,10])
        self.assertEqual(facts["refund"]["evidence"][0], DOC.splitlines()[1])
        self.assertEqual(facts["refund"]["proposed"], "14")


class ImplementationTests(unittest.TestCase):
    setUp = fixture.RuleCodeTests.setUp
    do = fixture.RuleCodeTests.do
    team = fixture.RuleCodeTests.team
    grant = fixture.RuleCodeTests.grant
    project = fixture.RuleCodeTests.project
    authorize_team = fixture.RuleCodeTests.authorize_team
    preview = fixture.RuleCodeTests.preview
    commit = fixture.RuleCodeTests.commit
    setup_project = fixture.RuleCodeTests.setup_project

    def test_first_requirement_with_unresolved_term_must_be_corrected_before_design(self):
        self.setup_project()
        source = DOC.replace("14天", "退款窗口")
        req = self.do("create_requirement", project=self.key, title="订单撤销", source=source)
        self.base = dict(requirement=req["id"], version=1)
        self.do("confirm", **self.base)
        self.assertTrue(self.preview()["governance"]["issues"])
        with self.assertRaisesRegex(PlatformError, "术语"):
            self.do("start_delivery", **self.base)

    def test_java_dispatch_uses_pinned_git_and_limits_even_when_python_looks_good(self):
        self.setup_project(fixture.GOOD)
        path = Path(self.path)/"order"
        (path/"Order.java").write_text("class Order {}")
        GitWorkspace.git(path,"add","Order.java")
        GitWorkspace.git(path,"commit","-m","java")
        base = GitWorkspace.git(path,"rev-parse","HEAD").stdout.strip()
        (path/"Order.java").write_text("uncommitted")
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            task = next(t for t in run["tasks"] if t["repo"] == "order")
            task["base"] = base
        with patch("rdplatform.rule_java.inspect",return_value=dict(rows=[],limited=True,reason="JDK")) as call:
            result = rule_evidence.inspect(self.app.tracked, "unit-team", run, policies={"coupon":{"value":"acceptedAt"}})
        self.assertEqual(call.call_args.args[0], [dict(repo="order",path="Order.java",commit=base,source="class Order {}")])
        self.assertTrue(result["limited"])
        self.assertEqual(result["rows"], [])

    def test_real_scan_protocol_incomplete_chain_and_wrong_answer_fail_closed(self):
        self.setup_project()
        board = self.preview()["implementation"]
        def scan(result, answer):
            def respond(model, request, *, authorize, timeout):
                with authorize():
                    self.assertEqual(model["id"], models.QWEN_ID)
                    self.assertNotIn("Order.java",str(request))
                    self.assertNotIn("stock",request["response_format"]["json_schema"]["schema"]["required"])
                return {"choices":[dict(finish_reason="stop",message=dict(content=json.dumps(answer)))]}
            with patch.object(rule_evidence, "inspect", return_value=result), patch("rdplatform.model_transport.chat",side_effect=respond):
                return self.do("audit_rule_code", **self.base,token=board["token"])["implementation"]
        before = row("coupon", "paidAt")
        data = dict(rows=[before], checked=2, limited=False, java=True)
        with self.assertRaises(PlatformError):
            scan(data, {"coupon":"paidAt"})
        with self.assertRaises(PlatformError):
            scan(data, {"coupon":"acceptedAt","other":"surplus"})
        result = scan(dict(data, limited=True, reason="调用链不完整"), {"coupon":"acceptedAt"})
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["findings"])
        self.assertTrue(result["can_scan"])
        self.assertFalse(result["can_retest"])
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            self.assertTrue(rule_code.blocks_completion(db,state,state["runs"][self.run]))
        board = result
        result = scan(data, {"coupon":"acceptedAt"})
        self.assertEqual(result["status"], "repair")
        self.assertEqual(result["findings"][0]["expected"],"acceptedAt")
        self.grant(self.writer, test=False)
        self.assertIsNone(self.preview(self.writer)["implementation"])

    def test_matching_baseline_does_not_exempt_later_java_commits(self):
        self.setup_project()
        board = self.preview()["implementation"]
        current = row("coupon", "acceptedAt")
        data = dict(rows=[current], checked=2, limited=False, java=True)
        with patch.object(rule_evidence, "inspect", return_value=data), \
             patch.object(rule_code, "_select", return_value=({"coupon":"acceptedAt"}, {})):
            matched = self.do("audit_rule_code", **self.base, token=board["token"])["implementation"]
        self.assertEqual(matched["status"], "matched")
        self.assertFalse(matched["can_retest"])
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            self.assertTrue(rule_code.blocks_completion(db, state, state["runs"][self.run]))
        proof = dict(group="CG-current", commits=[{"repo":h["repo"], "commit":h["commit"]} for h in current["chain"]])
        with patch.object(rule_code, "_proof", return_value=proof):
            board = self.preview()["implementation"]
            self.assertTrue(board["can_retest"])
            with patch.object(rule_evidence, "inspect", return_value=dict(data, rows=[row("coupon","paidAt")])), \
                 self.assertRaisesRegex(PlatformError, "仍有差异"):
                self.do("retest_rule_code", **self.base, token=board["token"])
            with patch.object(rule_evidence, "inspect", return_value=data):
                board = self.do("retest_rule_code", **self.base, token=board["token"])["implementation"]
            self.assertEqual(board["status"], "verified")
        self.assertNotEqual(self.preview()["implementation"]["status"], "verified")
