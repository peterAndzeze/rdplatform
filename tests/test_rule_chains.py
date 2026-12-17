"""Version 6: preserve every local definition from a business rule to its terminal fact."""
import unittest

from rdplatform import rule_conflicts as rules
from rdplatform import rule_semantics as terms
from rdplatform.domain import PlatformError
from tests.test_rule_semantics import compare


OLD = """BR-01 退款时限为7天。
BR-02 券状态以首次受理时间为准。
BR-03 库存释放数量为本次取消数量。"""
DOC = """# 术语
术语【门店退款期】指14天。
术语【退款窗口】指门店退款期。
术语【计券时点】指支付回执时间。
术语【返券基准】指计券时点。
术语【取消口径】指整单数量。
术语【释放口径】指取消口径。

# 业务规则
BR-01 退款时限为退款窗口。
BR-02 券状态以返券基准为准。
BR-03 库存释放数量为释放口径。"""


def facts(text):
    return {k: row["value"] for k, row in terms.policies(text).items()}


class RuleChainTests(unittest.TestCase):
    def test_independent_natural_phrasings_and_policy_boundaries(self):
        for body in ("返券按首次受理时间。", "券状态按照初次受理时刻判定。", "返券规则以首次受理时间为准。"):
            with self.subTest(body=body):
                self.assertEqual(facts(body), {"coupon": "acceptedAt"})
        for body in ("库存只能释放本次取消数量。", "仅释放本次取消件数的库存。", "按本次取消数量释放库存。"):
            with self.subTest(body=body):
                self.assertEqual(facts(body), {"stock": "cancelledQty"})
        for body in ("退货期限为7天。", "库存释放成功后通知用户。", "BR-02 返券时间为支付回执时间。"):
            self.assertEqual(facts(body), {})
        self.assertEqual(facts("术语【7天】指七个自然日。\n退款期限为7天。"), {"refund": "7"})

    def test_unresolved_references_or_incompatible_claims_in_the_first_version(self):
        for body in ("BR-01 退款时限为【未定义】。", "BR-03 库存释放数量为整单数量或本次取消数量。",
                     "BR-01 退款时限为七日。\nBR-01 退款期限为十四日。",
                     "BR-02 券状态按首次受理时间判断。\nBR-02 返券资格依据支付回执时间判定。"):
            with self.subTest(body=body):
                self.assertEqual(facts(body), {})
                issue, = terms.issues(body)
                self.assertEqual(issue["lines"], list(range(1, len(body.splitlines())+1)))

    def test_title_and_rule_in_separate_paragraphs_with_chained_references(self):
        source = (DOC.replace("退款时限为", "退款时限\n\n依据为")
                  .replace("库存释放数量为", "库存释放数量\n\n按"))
        self.assertEqual(facts(source), facts(DOC))
        self.assertEqual(terms.policies(source)["refund"]["lines"], [10, 2, 3, 12])
        self.assertEqual(terms.policies(source)["stock"]["lines"], [14, 6, 7, 16])
        conflicts = compare(source, OLD)
        for c in conflicts:
            c["decision"] = dict(choice="old", rule=c["old"])
        self.assertEqual(facts(rules.effective(source, conflicts)), facts(OLD))
        self.assertNotIn("refund", facts("BR-01 退款时限\n\n# 其他事项\n依据为14天。"))

    def test_original_row_numbers_and_all_three_rulings(self):
        expected = {"refund": "14", "coupon": "paidAt", "stock": "orderQty"}
        self.assertEqual(facts(DOC), expected)
        self.assertFalse(terms.issues(DOC))
        conflicts = compare(DOC, OLD)
        self.assertEqual(len(conflicts), 3)
        for i, (kind, conflict) in enumerate(zip(expected, conflicts, strict=True)):
            self.assertEqual(conflict["kind"], "跨段术语")
            self.assertEqual(conflict["lines"], [2+i*2, 3+i*2, 10+i])
            self.assertEqual(conflict["evidence"], [DOC.splitlines()[n-1] for n in conflict["lines"]])
            entry = terms.policies(DOC)[kind]
            for k in ("lines", "evidence", "subject"):
                self.assertEqual(entry[k], conflict[k])
            self.assertEqual(conflict["proposal"], DOC.splitlines()[9+i])
            self.assertEqual(conflict["old"], OLD.splitlines()[i])
            self.assertEqual(facts(conflict["new"]), {kind: expected[kind]})
            conflict["decision"] = dict(choice="old", rule=conflict["old"], revision=1)
        effective = rules.effective(DOC, conflicts)
        self.assertEqual(facts(effective), {"refund":"7", "coupon":"acceptedAt", "stock":"cancelledQty"})
        self.assertEqual(effective, "\n".join(rules.effective(row, conflicts, start_line=n)
                                              for n, row in enumerate(DOC.splitlines(), 1)))
        self.assertEqual(effective, rules.effective(effective, conflicts))
        self.assertFalse(any(term in effective for term in ("14天", "支付回执", "整单数量")))
        rules.product_fields({"rules": OLD}, conflicts)
        with self.assertRaises(PlatformError):
            rules.product_fields({"rules": OLD+"\n按整单数量释放库存。"}, conflicts)

    def test_forward_definitions_brackets_and_three_hops(self):
        body = """BR-03 库存仅释放【本次解锁量】。
术语【本次解锁量】指【可释放数量】。
术语【可释放数量】指冲减基数。
术语【冲减基数】指本次取消件数。"""
        item = terms.policies(body)["stock"]
        self.assertEqual(item["lines"], [4, 3, 2, 1])
        self.assertEqual(item["value"], "cancelledQty")
        self.assertFalse(compare(body, OLD))
        self.assertTrue(compare(body.replace("本次取消件数", "订单总件数"), OLD))

    def test_synonyms_preserve_meaning_and_workdays_are_not_calendar_days(self):
        source = DOC.replace("14天", "七个自然日").replace("整单数量", "本次实际取消数量").replace("支付回执时间", "第一次受理时刻")
        self.assertEqual(facts(source), facts(OLD))
        self.assertFalse(compare(source, OLD))
        changed = source.replace("七个自然日", "七个工作日")
        self.assertNotIn("refund", terms.policies(changed))
        c, = compare(changed, OLD)
        self.assertEqual(c["subject"], "BR-01")
        self.assertNotIn("stock", facts("BR-03 库存不得按整单数量释放。"))

    def test_conflicting_cycle_missing_or_overlong_chain_is_never_an_executable_fact(self):
        for source in (DOC.replace("14天", "退款窗口"), DOC.replace("14天", "未定义窗口"),
                       DOC + "\n术语【门店退款期】指七日。", DOC.replace("14天", "口径0")
                       + "".join(f"\n术语【口径{i}】指口径{i+1}。" for i in range(500))+"\n术语【口径500】指7天。"):
            with self.subTest(source=source[:100]):
                self.assertNotIn("refund", terms.policies(source))
                self.assertEqual(facts(source)["stock"], "orderQty")
                issue, = terms.issues(source)
                self.assertTrue(issue["reason"])
                self.assertEqual(issue["subject"], "BR-01")
                self.assertEqual(issue["lines"][-1], 10)
                self.assertLessEqual(len(issue["lines"]), 12)
                conflict = compare(source, OLD)[0]
                self.assertTrue(conflict["ambiguous"])
                self.assertIsNone(conflict["decision"])
                with self.assertRaises(PlatformError):
                    rules.required([conflict])

    def test_shared_definition_not_rewritten_for_an_unrelated_business_purpose(self):
        source = DOC+"\nBR-04 对账明细按计券时点显示。"
        c = compare(source, OLD)[1]
        c["decision"] = dict(choice="old", rule=c["old"])
        revised = rules.effective(source, [c])
        self.assertEqual(facts(revised)["coupon"], "acceptedAt")
        self.assertIn("术语【计券时点】指支付回执时间。", revised)
        self.assertEqual(revised.splitlines()[-1], source.splitlines()[-1])
        self.assertEqual(rules.effective(source.splitlines()[3], [c], start_line=4), source.splitlines()[3])

    def test_another_version_or_an_example_does_not_provide_a_missing_definition(self):
        self.assertEqual(facts(DOC)["stock"], "orderQty")
        for other in ("", "> 术语【取消口径】指整单数量。", "~~~\n术语【取消口径】指整单数量。\n~~~"):
            text = "术语【释放口径】指取消口径。\nBR-03 库存释放数量为释放口径。\n"+other
            self.assertNotIn("stock", facts(text))
            self.assertTrue(terms.issues(text))
