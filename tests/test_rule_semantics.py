"""Regression checks for grounded rule meanings, source positions and adjudication."""
import unittest

from rdplatform import rule_conflicts as rules
from rdplatform.domain import PlatformError

OLD = "BR-02 券状态以首次受理时间为准。"
NEW = "BR-02 券状态以支付回执时间为准。"
TERM = "术语【计券时点】指支付回执时间。"
USE = "BR-02 券状态以计券时点为准。"
DOC = f"# 术语\n- {TERM}\n\n# 业务规则\n- {USE}"


def compare(text, old=OLD):
    ref = dict(id="r1", kind="output", fields={"业务规则": old}, label="产品规格", revision=2,
               title="门店取消", requirement="REQ-OLD", version=4, digest="prior")
    return rules.detect({"id": "REQ"}, {"number": 5, "source": text}, [ref], [])


class SemanticRuleTests(unittest.TestCase):
    def test_same_meaning_different_terms_and_sentence_order(self):
        for source in (
                "BR-02 退券资格按第一次受理时刻判定。",
                "BR-02 按初次受理时间判断优惠券是否有效。",
                DOC.replace("支付回执时间", "首次受理时刻"),
                "BR-02 优惠券状态以首笔受理时间为准，不以重试到达时间改判。",
                "BR-02 券状态依据首次受理时间确定。"):
            with self.subTest(source=source):
                self.assertFalse(compare(source))
                self.assertEqual(rules.coupon_clock(source), "accepted_at")

    def test_evidence_is_local_to_the_exact_definition_and_use(self):
        c, = compare(DOC)
        self.assertEqual(c["subject"], "BR-02")
        self.assertEqual((c["old"], c["new"]), (OLD, NEW))
        self.assertEqual((c["kind"], c["lines"], c["evidence"]), ("跨段术语", [2, 5], [TERM, USE]))
        self.assertEqual(c["proposal"], USE)
        self.assertEqual(rules.coupon_clock(DOC), "paid_at")
        self.assertNotEqual(c["id"], compare(DOC+"\n其他条款不变。")[0]["id"])

    def test_clause_split_across_paragraphs_and_unnumbered_prior(self):
        source = "BR-02 优惠券有效性判定\n\n判断依据为支付回执时间。"
        c, = compare(source)
        self.assertEqual((c["kind"], c["lines"]), ("跨段", [1, 3]))
        self.assertEqual(rules.coupon_clock(c["new"]), "paid_at")
        c, = compare("优惠券状态以支付回执时间为准。")
        self.assertEqual(rules.coupon_clock(c["old"]), "accepted_at")
        self.assertFalse(compare("BR-99 券状态以支付回执时间为准。"))

    def test_term_only_changes_without_renaming_the_term(self):
        term = "术语【履约日】指自提日期。"
        self.assertFalse(compare("术语【履约日】：自提日期。", term))
        c, = compare("术语【履约日】指付款日期。", term)
        self.assertIn("履约日", c["subject"])
        self.assertEqual(c["kind"], "业务术语")
        self.assertFalse(compare("术语【发货日】指付款日期。", term))

    def test_non_evidence_and_other_domains_cannot_set_clock(self):
        for text in (
                "术语【计券时点】指支付回执时间。",
                "优惠券状态不以支付回执时间为准。",
                "订单状态以支付回执时间为准。", "支付回执时间仅用于展示。",
                "BR-02 券状态以支付回执时间为准吗？",
                "> "+NEW, "AC-03 "+NEW, "示例："+NEW, "# 反例\n"+NEW,
                "~~~\n"+NEW+"\n~~~", NEW+" token=demo"):
            with self.subTest(text=text):
                self.assertIsNone(rules.coupon_clock(text))
                self.assertFalse(compare(text))

    def test_counterexample_within_an_active_rule_and_ambiguous_definitions(self):
        keep = "BR-02 券状态不以支付回执时间为准，以首次受理时间为准。"
        self.assertFalse(compare(keep))
        self.assertEqual(rules.coupon_clock(keep), "accepted_at")
        both = DOC+"\n术语【计券时点】指首次受理时间。"
        c, = compare(both)
        self.assertTrue(c["ambiguous"])
        self.assertIsNone(rules.coupon_clock(both))
        self.assertIsNone(rules.coupon_clock(NEW+"\n"+OLD))

    def test_both_choices_are_standalone_in_design_and_do_not_change_other_rules(self):
        extra = "BR-03 支付回执时间只用于查单。"
        for choice in ("old", "new"):
            c, = compare(DOC)
            winner = c[choice]
            c["decision"] = {"choice": choice, "rule": winner}
            body = rules.effective(DOC+"\n"+extra, [c])
            self.assertIn(winner, body)
            self.assertIn(extra, body)
            self.assertEqual(rules.effective("- "+USE, [c]), "- "+winner)
            self.assertEqual(rules.coupon_clock(body), rules.coupon_clock(winner))
            self.assertEqual(rules.effective(body, [c]), body)
            rules.product_fields({"rules": body}, [c])
            if choice == "old":
                self.assertNotIn("支付回执", rules.effective(TERM, [c]))
                with self.assertRaises(PlatformError):
                    rules.product_fields({"rules": OLD+"\n"+TERM}, [c])

    def test_unrelated_qualifier_is_not_assumed_equivalent(self):
        self.assertTrue(compare(OLD+" 仅限预售订单。"))
        self.assertTrue(compare("BR-02 券状态以首次受理为准，但超过三天不能返券。"))
        self.assertFalse(compare("BR-02 券状态按首次受理时间判断。\n"+OLD))

    def test_effective_only_replaces_operative_rows_not_examples_or_unrelated_uses(self):
        c, = compare(NEW)
        c["decision"] = {"choice": "old", "rule": OLD}
        aside = "曾否决的是“"+NEW+"”\n> "+NEW+"\n~~~\n"+NEW+"\n~~~"
        self.assertEqual(rules.effective("- "+NEW+"\n"+aside, [c]), "- "+OLD+"\n"+aside)
        self.assertEqual(rules.effective("+"+NEW, [c]), "+"+OLD)

    def test_cross_paragraph_ruling_targets_only_the_bound_occurrence(self):
        evidence = "判断依据为支付回执时间。"
        first = "BR-02 优惠券有效性判定\n\n"
        unrelated = "订单审核\n\n"+evidence
        source = first+evidence+"\n\n"+unrelated
        c, = compare(source)
        c["decision"] = {"choice": "old", "rule": OLD}
        self.assertEqual(rules.effective(source, [c]), first+OLD+"\n\n"+unrelated)
        self.assertEqual(rules.effective(evidence, [c], start_line=7), evidence)
        self.assertEqual(rules.effective(evidence, [c], start_line=3), OLD)
        rules.product_fields({"rules": first+OLD}, [c])

    def test_negative_explanations_and_questions_do_not_propose_new_cutoffs(self):
        for example in ("BR-02 券状态不以支付回执时间为准。",
                        "BR-02 例如券状态以支付回执时间为准。",
                        "BR-02 券状态以支付回执时间为准吗？",
                        "BR-02 券状态以首次受理时间为准，不按支付回执时间判断。"):
            with self.subTest(example=example):
                self.assertFalse(compare(example))

    def test_v4_direct_conflict_retains_exact_digest(self):
        import hashlib
        import json
        proof = ["REQ", 5, NEW, "BR-02", NEW, "r1", "prior", OLD]
        expected = hashlib.sha256(json.dumps(proof, ensure_ascii=False).encode()).hexdigest()
        c, = compare(NEW)
        self.assertEqual(c["id"], expected)

    def test_adjudication_covers_equivalent_phrasings_and_preserves_other_numbered_rules(self):
        paid = "BR-02 返券资格依据支付回执时刻判定。"
        c, = compare(paid+"\n"+NEW)
        self.assertFalse(c["ambiguous"])
        c["decision"] = {"choice": "old", "rule": OLD}
        other = paid.replace("BR-02", "BR-03")
        self.assertEqual(rules.effective(paid+"\n"+other, [c]), OLD+"\n"+other)
        with self.assertRaises(PlatformError):
            rules.product_fields({"rules": OLD+"\n优惠券状态依据支付回执时刻判断。"}, [c])

    def test_a_redeclared_canonical_name_cannot_redirect_an_implementation_check(self):
        deceptive = "术语【首次受理时间】指支付回执时间。\n"+OLD
        self.assertIsNone(rules.coupon_clock(deceptive))
        c, = compare(deceptive)
        self.assertTrue(c["ambiguous"])

    def test_refund_window_days_normalize_without_discarding_units(self):
        old = "术语【可退期】指七日。"
        clause = "BR-09 退款时限为可退期。"
        for extra in ("", "\n\n"+clause):
            self.assertFalse(compare("术语【可退期】指7天。"+extra, old+extra))
            self.assertTrue(compare("术语【可退期】指7工作日。"+extra, old+extra))
        change = "术语【可退期】指14天。\n\n"+clause
        c, = compare(change, old+"\n\n"+clause)
        self.assertEqual((c["kind"], c["lines"]), ("跨段术语", [1, 3]))
        self.assertEqual((c["old"], c["new"]), ("BR-09 退款时限为7天。", "BR-09 退款时限为14天。"))
        c["decision"] = {"choice": "old", "rule": c["old"]}
        self.assertEqual(rules.effective(change, [c]), "术语【可退期】指7天。\n\nBR-09 退款时限为7天。")
        self.assertTrue(compare("术语【可退期】指十四个工作日。", old))
        self.assertFalse(compare("术语【可退期】指十四日。", "术语【可退期】指14天。"))
        self.assertIsNone(rules.coupon_clock(change))
