"""Project-wide owner decisions need a bounded applicability key, not a title similarity."""
from unittest import TestCase

from rdplatform import ambiguity, decision_rules as rules
from tests.acceptance_scenarios import FREIGHT, ATTENDANCE
from tests import test_ambiguity as history

BUSINESSES = [
    ("shipping", "普通快递订单在支付前按原门槛包邮。", "普通快递实付满99元包邮。", "99元", "普通快递", "加急快递"),
    ("overtime", "工作日加班结束后，移动端按原时限受理申报。", "工作日加班结束后24小时内申报。",
     "24小时", "工作日", "休息日"),
    ("support", "普通工单进入队列后，坐席按原时限首次响应。", "普通工单在进入队列后15分钟内首次响应。",
     "15分钟", "普通工单", "紧急工单"),
]


def document(*clauses):
    return "# 独立需求\n## 验收标准\n" + "\n".join(
        f"- AC-{21+i} {clause}服务仓 core 的 service.py 中 act，输入为120时应返回1。"
        for i, clause in enumerate(clauses))


class DecisionRules(TestCase):
    scan = history.Discover.scan

    def test_fallback_and_cross_title_learning(self):
        for key, clause, answer, value, _, _ in BUSINESSES:
            with self.subTest(key=key):
                src = document(clause)
                self.assertTrue(ambiguity.needed(src))
                self.assertEqual(rules.value(key, answer), value)
                question, = self.scan(src)["questions"]
                self.assertEqual((question["topic"], question["criterion"]), (key, "AC-21"))
                scene = rules.scope(key, clause)
                self.assertTrue(scene)
                self.assertEqual(scene, rules.scope(key, ambiguity._rows(src)[3]))
                self.assertEqual(scene, rules.scope(key, answer))
                memory = history.evidence("memory", answer, topic=key, scene=scene)
                scan = self.scan(src, [memory], choose={"L3":"AC-21"})
                self.assertFalse(scan["questions"])
                self.assertEqual(scan["items"][0]["evidence"], [memory])
                self.assertFalse(self.scan(document(answer))["questions"])

    def test_mixed_channels_are_independent_and_wrong_scene_is_not_reused(self):
        for key, clause, answer, _, name, other in BUSINESSES:
            with self.subTest(key=key):
                src = document(clause, clause.replace(name, other))
                mem = history.evidence("memory", answer, topic=key, scene=rules.scope(key, clause))
                self.assertEqual([q["criterion"] for q in self.scan(src, [mem])["questions"]], ["AC-22"])
                self.assertTrue(self.scan(document(clause), [mem | {"scene":"wrong"}])["questions"])
                self.assertFalse(rules.scope(key, "仅限新会员的"+clause))

    def test_repeated_references_grouped_unknown_scope_not_shared(self):
        key, clause, answer, *_ = BUSINESSES[0]
        repeated = document(clause, clause.replace("支付前", "重新结算时"))
        self.assertEqual(len(self.scan(repeated, choose={"L4":"AC-22"})["questions"]), 1)
        self.assertFalse(self.scan(repeated, [history.evidence("knowledge", answer)])["questions"])
        self.assertTrue(self.scan(document(clause.replace("普通快递","偏远地区普通快递")),
                                  [history.evidence("knowledge", answer)])["questions"])

    def test_unreliable_or_retired_knowledge_is_not_evidence(self):
        for key, clause, answer, value, _, _ in BUSINESSES:
            for bad in ["旧版"+answer, answer+"现已废止。", "试行"+answer, answer.replace(value, "约"+value),
                        "例如"+answer, "暂定"+answer, answer+"需要再核实。", answer.replace(value, "3至"+value),
                        answer.replace(value, "不超过"+value), answer.replace(value, "1.5"+value),
                        answer.replace(value, "-"+value), answer.replace(value, "0"+value), value]:
                with self.subTest(key=key, bad=bad):
                    self.assertFalse(rules.value(key, bad))
                    self.assertTrue(self.scan(document(clause), [history.evidence("knowledge", bad)])["questions"])

    def test_different_amounts_and_changed_explicit_rules_are_conflicts(self):
        for key, clause, answer, value, *_ in BUSINESSES:
            with self.subTest(key=key):
                revised = answer.replace(value, "2"+value)
                first = history.evidence("decision", answer)
                second = history.evidence("knowledge", revised)
                for source, context in [(document(clause), [first, second]), (document(revised), [first])]:
                    result = self.scan(source, context)
                    self.assertEqual(result["items"][0]["status"], "conflict")
                    self.assertEqual(result["questions"][0]["role"], "产品")
                self.assertFalse(self.scan(document(clause), [first, first])["questions"])

    def test_previous_complete_workflows_stay_unchanged(self):
        for doc in (FREIGHT, ATTENDANCE):
            self.assertFalse(ambiguity.needed(doc))
        self.assertFalse(rules.scope("coupon", history.IMPLICIT))
        self.assertFalse(rules.value("unknown", "42小时"))

    def test_business_clocks_and_units_are_not_interchangeable(self):
        aliases = [("shipping", "普通快递满９９元即可免运费。"),
                   ("overtime", "工作日加班结束后，24小时内提交加班申请。"),
                   ("support", "普通工单自入队起15分钟内首次回复。")]
        for (key, alternate), (_, clause, answer, value, *_) in zip(aliases, BUSINESSES):
            with self.subTest(key=key):
                self.assertEqual(rules.scope(key, clause), rules.scope(key, alternate))
                self.assertEqual(rules.value(key, alternate), value)
                self.assertFalse(self.scan(document(clause), [history.evidence("decision",alternate)])["questions"])
                self.assertFalse(rules.value(key, answer.replace(value, "1小时30分钟")))
        self.assertTrue(self.scan(document("在线客服接入新会话后，按原时限首次响应。"), [
            history.evidence("decision", "在线客服收到工单后15分钟内首次响应。")])["questions"])

    def test_irrelevant_model_link_cannot_apply_a_policy_to_a_different_service(self):
        key, clause, answer, *_ = BUSINESSES[0]
        context = [history.evidence("memory", answer, topic=key, scene=rules.scope(key, clause))]
        doc = f"# 需求\n{clause}\n## 验收标准\n- AC-21 退款仓 refund 应退 48 元。"
        scan = self.scan(doc, context, choose={"L2":"AC-21"})
        self.assertFalse(any(row["status"] == "resolved" for row in scan["items"]))

    def test_expired_project_knowledge_not_sent_to_model_or_used_as_evidence(self):
        for text in ("原返券规则已废止。", "本条决策已过期。", "适用期限截至2023年11月。"):
            old = history.evidence("knowledge", history.RULE + text)
            scan = self.scan(history.IMPLICIT, [old])
            self.assertEqual(len(scan["questions"]), 1)
            self.assertEqual(self.content["evidence"], [])
        # The business object expiring is not the rule expiring.
        self.assertFalse(self.scan(history.IMPLICIT, [history.evidence("decision", history.RULE)])["questions"])

    def test_legacy_scan_replays_with_frozen_vocabulary(self):
        doc = document(BUSINESSES[0][1])
        mapping = {f"L{n}":"none" for n in ambiguity._rows(doc)}
        old = dict(items=[],questions=[],context=[],mapping=mapping)
        self.assertEqual(ambiguity.validate(doc, old, []), [])

    def test_unsupported_revised_boundary_blocks_silent_reuse(self):
        key, clause, answer, *_ = BUSINESSES[0]
        src = document(clause) + "\n## 改动\n普通快递实付满88.5元包邮。"
        mem = history.evidence("memory", answer, topic=key, scene=rules.scope(key, clause))
        scan = self.scan(src, [mem])
        self.assertEqual(scan["items"][0]["status"], "conflict")
        self.assertEqual(scan["questions"][0]["criterion"], "AC-21")

    def test_implicit_body_and_unambiguous_service_match_even_when_model_abstains(self):
        key, clause, answer, *_ = BUSINESSES[0]
        src = f"# 结算\n{clause}\n## 验收标准\n- AC-21 运费仓 freight 的 service.py 中 shipping_fee，输入120时应返回0。"
        mem = history.evidence("memory", answer, topic=key, scene=rules.scope(key, clause))
        self.assertEqual(self.scan(src)["questions"][0]["criterion"], "AC-21")
        self.assertFalse(self.scan(src, [mem])["questions"])
