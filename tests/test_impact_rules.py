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


JAVA_ACS = """
## 验收标准
- AC-01 POST /orders/cancel 五件取消三件，返回剩余两件
- AC-02 按 BR-03 核对 order.cancelled 五件取消三件仅返还三件
- AC-03 按 BR-02 核对首次受理时券仍有效即使回执超时仍可使用
- AC-04 按 BR-01 核对第七天可办理次日拒绝"""


class JavaImpactTests(TestCase):
    def test_java_terms_and_br_ids_across_revisions(self):
        from tests.test_rule_chains import DOC, OLD
        prior = JAVA_ACS.replace("首次受理时券仍有效即使回执超时仍可使用", "回执超时则不再返还")
        changes = impact_rules.changes(DOC + prior, OLD + JAVA_ACS)
        self.assertEqual([(r["key"], r["before"], r["value"], r["previous_line"], r["line"],
                           r["previous_criteria"], r["criteria"]) for r in changes],
                         [("refund", "14天", "7天", 10, 1, ["AC-04"], ["AC-04"]),
                          ("coupon", "支付回执时间", "首次受理时间", 11, 2, ["AC-03"], ["AC-03"]),
                          ("stock", "整单数量", "本次取消数量", 12, 3, ["AC-02"], ["AC-02"])])

    def test_explicit_references_win_over_coincidental_keywords(self):
        from tests.test_rule_chains import OLD
        doc = OLD + """
- AC-01 按 BR-02 核对退款之后的库存记录。
- AC-02 按 BR-01 和 BR-03 核对券有效期。
- AC-03 按 BR-010 核对退款时限。
- AC-04 不适用 BR-03 的库存释放规则。
- AC-05 按 BR-01B 核对退款时限。"""
        self.assertEqual({r["key"]:r["criteria"] for r in impact_rules.extract(doc)},
                         {"refund":["AC-02"], "stock":["AC-02"], "coupon":["AC-01"]})

    def test_qualified_labels_follow_only_their_own_continuation(self):
        source = """BR-01 在节假日时，退款时限
依据为14天。
BR-02 在工作日时，退款时限为7天。
BR-03 库存释放数量
按本次取消数量。
- AC-01 按 BR-01 测试。
- AC-02 按 BR-02 测试。
- AC-03 按 BR-03 测试。
- AC-04 退款后通知用户。"""
        changed = source.replace("14天", "21天")
        row, = impact_rules.changes(source, changed)
        self.assertEqual((row["condition"], row["line"], row["criteria"], row["value"]),
                         ("在节假日时", 2, ["AC-01"], "21天"))
        self.assertNotEqual(row["key"], "refund")
        self.assertFalse(impact_rules.changes(source, changed.replace("在节假日时，", "")))
        self.assertFalse(impact_rules.changes(source, changed.replace("依据", "# 其他规则\n依据")))

    def test_ac_values_and_message_text_are_not_rules(self):
        for source in ("- AC-01 退款时限为14天。", "## 验收用例\n券状态以支付回执时间为准。",
                       "- AC-02 库存释放数量为整单数量。", "退款通知：退款时限为7天。",
                       "库存消息：库存释放数量为整单数量。", "退款时限为7天，仅作样例。",
                       "库存释放数量为整单数量，属于测试数据。", '{"order.cancelled": "库存释放数量为整单数量。"}',
                       "券状态以首次受理时间为准，示范数据。"):
            with self.subTest(source=source):
                self.assertFalse(impact_rules.extract(source))

    def test_message_and_example_sections_cannot_introduce_facts_or_duplicate_ac(self):
        from tests.test_rule_chains import DOC, OLD
        for heading in ("消息样本", "运行回执", "接口示例", "旧版规则", "用例样例", "历史版本"):
            source = "## " + heading + "\n" + OLD + "\n- AC-02 按 BR-01 测试。\n"
            with self.subTest(heading=heading):
                self.assertFalse(impact_rules.extract(source))
                self.assertEqual([r["criteria"] for r in impact_rules.extract(source + DOC + JAVA_ACS)],
                                 [["AC-04"], ["AC-03"], ["AC-02"]])

    def test_ambiguous_label_does_not_identify_a_rule(self):
        doc = "BR-01 退款时限为7天。\nBR-01 券状态以首次受理时间为准。\n- AC-01 按 BR-01 测试。"
        self.assertFalse(any(r["criteria"] for r in impact_rules.extract(doc)))

    def test_title_cannot_absorb_a_second_br_or_different_condition(self):
        for line in ("BR-02 在工作日时，依据为7天。", "在工作日时，依据为7天。"):
            doc = "BR-01 在节假日时，退款时限\n" + line + "\n- AC-01 按 BR-01 判断。"
            self.assertFalse(impact_rules.extract(doc))

    def test_qualified_term_uses_assertion_scope_not_the_glossarys(self):
        source = "术语【释放口径】指整单数量。\nBR-03 若已受理，库存释放数量为释放口径。" + JAVA_ACS
        new = source.replace("整单数量", "本次取消数量")
        row, = impact_rules.changes(source, new)
        self.assertEqual((row["condition"], row["criteria"]), ("若已受理", ["AC-02"]))
        self.assertFalse(impact_rules.changes(source, new.replace("若已受理，", "")))

    def test_reviewed_service_case_parameters_do_not_change_java_facts(self):
        source = "BR-01 退款时限为7天。\n- AC-01 按 BR-01 测试。\n- AC-02 退款时限为14天。"
        row, = impact_rules.extract(source)
        self.assertEqual((row["line"], row["value"]), (1, "7天"))
        self.assertFalse(impact_rules.changes(source, source.replace("14天", "21天")))
