"""Source-only rule graph edges are scoped, reproducible and conservative."""
from unittest import TestCase

from rdplatform import decision_ontology, impact_rules
from tests.transaction_scenario import SOURCE as SERVICES


SOURCE = """# 门店订单部分取消
## 验收标准
- AC-01 门店部分取消的受理时限为24小时。订单仓 orders 的 service.py 中 can_cancel，间隔为24小时时应返回1。
- AC-02 订单仓 orders 的 service.py 中 can_cancel，间隔为25小时时应返回0。
- AC-03 通知仓 notice 的 service.py 中 can_cancel，间隔为25小时时应返回0。
- AC-04 订单仓 orders 的 service.py 中 can_cancel_more，间隔为25小时时应返回0。"""


class RuleImpactTests(TestCase):
    def test_method_neighbors_and_original_lines_across_versions(self):
        new = "\n" + SOURCE.replace("24小时", "36小时").replace("AC-01", "AC-11")
        row, = impact_rules.changes(SOURCE, new)
        self.assertEqual(row, dict(key=decision_ontology.policy_key("门店部分取消", "受理时限"),
                                   topic="受理时限", subject="门店部分取消", condition="",
                                   line=4, previous_line=3, value="36小时", before="24小时",
                                   criteria=["AC-11", "AC-02"], previous_criteria=["AC-01", "AC-02"]))

    def test_reference_and_different_scopes(self):
        line = "门店部分取消的受理时限为24小时。"
        direct, = impact_rules.extract(line)
        for text in ["门店部分取消沿用原受理时限。", "门店部分取消的受理时限按现行规定执行。"]:
            ref, = impact_rules.extract(text)
            self.assertEqual((ref["key"], ref["value"]), (direct["key"], ""))
            self.assertFalse(impact_rules.changes(line, text))
        for text in ["在寒假时，门店部分取消的受理时限为36小时。", "线上部分取消的受理时限为36小时。"]:
            other, = impact_rules.extract(text)
            self.assertNotEqual(direct["key"], other["key"])
            self.assertFalse(impact_rules.changes(line, text))

    def test_body_anchors_and_scoped_examples(self):
        doc = """# 业务规则
- BR-05 在寒假时，档案借阅的册数上限为5册。
- BR-06 在暑假时，档案借阅的册数上限为8册。
## 验收标准
- AC-01 按 BR-05 判断。
- AC-02 在暑假时，档案借阅的册数上限照旧。
- AC-03 按 BR-050 判断。
- AC-04 档案借阅的册数上限沿用原标准。"""
        row, = impact_rules.changes(doc, doc.replace("5册", "6册"))
        self.assertEqual((row["condition"], row["line"], row["criteria"]), ("在寒假时", 2, ["AC-01"]))
        self.assertFalse(impact_rules.changes(doc, doc.replace("5册", "５.０册")))

    def test_legacy_aliases_and_service_bindings(self):
        prior = ("## 规则\n退款时限为七日。\n库存释放数量为整单数量。\n"
                 "BR-03 券状态以首次受理时间为准。\n" + SERVICES)
        same = prior.replace("七日", "7天").replace("首次受理时间", "首笔受理时刻")
        self.assertFalse(impact_rules.changes(prior, same))
        new = same.replace("7天", "14天").replace("整单数量", "本次取消数量").replace("首笔受理时刻", "支付回执时间")
        self.assertEqual({d["key"]:(d["value"], d["criteria"]) for d in impact_rules.changes(prior, new)},
                         {"refund":("14天", ["AC-01"]), "stock":("本次取消数量", ["AC-02"]),
                          "coupon":("支付回执时间", ["AC-03"])})
        self.assertEqual(impact_rules.changes("退款时限为24小时。", "退款时限为36小时。")[0]["before"], "24小时")

    def test_glossary_and_cross_paragraph(self):
        text = "术语【受理节点】指首次受理时间。\nBR-03 券状态\n判断依据为受理节点。"
        changed = text.replace("首次受理时间", "支付回执时间")
        row, = impact_rules.changes(text, changed)
        self.assertEqual((row["key"], row["line"], row["value"]), ("coupon", 3, "支付回执时间"))
        self.assertFalse(impact_rules.changes(text, changed + "\n术语【受理节点】指首次受理时间。"))

    def test_conflicts_and_invalid_sources_cannot_select_a_value(self):
        statement = "门店部分取消的受理时限为36小时。"
        for text in [statement + "\n门店部分取消的受理时限为48小时。", "> "+statement,
                     "## 示例\n"+statement, "~~~\n"+statement+"\n~~~", "令牌："+statement,
                     statement+"待确认", statement+"或48小时", SOURCE.replace("24小时。", "36天。")]:
            self.assertFalse(impact_rules.changes(SOURCE, text))
        self.assertFalse(impact_rules.changes(SOURCE, SOURCE.replace("25小时", "36小时")))

    def test_missing_rules_are_not_inferred_from_case_arguments(self):
        self.assertFalse(impact_rules.extract(SOURCE.replace("门店部分取消的受理时限为24小时。", "")))
        self.assertFalse(impact_rules.changes("", SOURCE))
        self.assertFalse(impact_rules.changes(SOURCE, ""))

    def test_scoped_refund_cannot_create_a_second_unscoped_rule(self):
        text = "退款赔付的退款时限为36小时。"
        rule, = impact_rules.extract(text)
        self.assertTrue(rule["key"].startswith("policy-"))
        self.assertFalse(impact_rules.changes("退款时限为24小时。", text))

    def test_malformed_or_conflicting_revisions_are_not_a_unique_change(self):
        for text in ("门店部分取消的受理时限为36小时。\n门店部分取消的受理时限为38小时或40小时。",
                     "- AC-01 门店部分取消的受理时限为36小时。\n- AC-01 同一编号。"):
            self.assertFalse(impact_rules.changes(SOURCE, text))

    def test_previous_typed_decisions_keep_their_scope(self):
        old = "普通快递的包邮门槛为99元。"
        other = "加急快递的包邮门槛为120元。"
        self.assertFalse(impact_rules.changes(old, other))
        new, = impact_rules.changes(old, "普通快递实付满120元包邮。")
        self.assertEqual((new["key"], new["before"], new["value"]), ("shipping/普通快递", "99元", "120元"))

    def test_case_only_inputs_do_not_assert_a_historical_rule(self):
        source = "## 验收标准\n- AC-01 退款仓 refund 的 service.py 中 check，退款时限为24小时时应返回1。"
        self.assertFalse(impact_rules.extract(source))

    def test_reference_can_target_a_split_br_clause(self):
        text = "BR-01 券状态\n判断依据为支付回执时间。\n## 验收标准\n- AC-01 按 BR-01 执行。"
        row, = impact_rules.extract(text)
        self.assertEqual((row["line"], row["criteria"]), (2, ["AC-01"]))
