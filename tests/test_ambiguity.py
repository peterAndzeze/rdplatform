"""Answerable business gaps must survive weak model suggestions and source changes."""
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import patch
import json

from rdplatform import ambiguity as gaps
from rdplatform.domain import PlatformError
from tests.test_transaction_cases import MODEL, reply
from tests.spring_scenario import SOURCE

CROSS = "取消确认时优惠券仍有效。服务恢复后才补发，此时该券已经过期。"
IMPLICIT = SOURCE.replace("这次取消已确认，优惠券仍有效。", CROSS)
REFERENCES = "门店按原退款时限受理，库存按原释放规则处理。"


def evidence(kind, text, **props):
    return dict(kind=kind, label="原项目", digest="e"*64, text=text, **props)


HISTORY = [evidence("knowledge", "退款时限为24小时。"), evidence("decision", "库存按本次取消数量释放。")]
CODE = evidence("code", "返券补发判断要求取消时未到期，补发时可已到期。", repo="coupon", line=29,
                commit="a"*40, path="src/Handler.java")
RULE = "返券资格以取消时为准，补发时过期仍返同一张券。"


class Discover(TestCase):
    def scan(self, source, history=(), explicit=(), choose=None):
        def predict(model, body, *, authorize, timeout):
            self.assertEqual(model, MODEL)
            with authorize():
                data = json.loads(body["messages"][-1]["content"])
                self.content = data
            return reply({key: (choose or {}).get(key, "none") for key in data["lines"]})
        with patch("rdplatform.model_transport.chat", side_effect=predict):
            scan = gaps.generate(MODEL, source, nullcontext, list(history), list(explicit))
        self.assertEqual(gaps.validate(source, scan, list(explicit)), scan["questions"])
        return scan

    def test_context_is_not_policy_and_omissions_are_not_silently_accepted(self):
        scan = self.scan(IMPLICIT+"\n## 补充\n"+REFERENCES, HISTORY + [CODE])
        self.assertEqual({(r["criterion"],r["status"]) for r in scan["items"]},
                         {("AC-01","resolved"), ("AC-02","resolved"), ("AC-03","ask")})
        q, = scan["questions"]
        self.assertEqual((q["origin"], q["role"], q["criterion"]), ("inferred", "产品", "AC-03"))
        self.assertIn("取消", q["question"])
        self.assertIn("补发", q["question"])
        self.assertNotIn("执行前澄清", IMPLICIT)
        self.assertIn(CODE["text"], json.dumps(self.content, ensure_ascii=False))
        scan["questions"] = []
        with self.assertRaises(PlatformError):
            gaps.validate(IMPLICIT+"\n## 补充\n"+REFERENCES, scan, [])

    def test_cross_paragraph_equivalent_decisions_and_implementation_disagreement(self):
        source = IMPLICIT.replace("。服务恢复", "。\n服务恢复")
        scan = self.scan(source, [CODE, evidence("decision", RULE)])
        self.assertFalse(scan["questions"])
        self.assertEqual(scan["items"][0]["status"], "resolved")
        self.assertFalse(self.scan(source+"\n## 规则\n退券按取消确认时间判定。", [CODE])["questions"])
        changed = self.scan(source, [CODE, evidence("knowledge", "返券资格以补发时为准。")])
        self.assertEqual(changed["items"][0]["status"], "conflict")
        self.assertEqual(changed["questions"][0]["role"], "研发")
        self.assertTrue(self.scan(source, [evidence("decision", "不按取消时判断返券资格。")])["questions"])

    def test_signed_rule_beats_inference_but_conflicting_rules_need_help(self):
        clear = IMPLICIT+"\n## 规则\n"+RULE
        self.assertFalse(self.scan(clear, choose={"L3":"AC-03"})["questions"])
        scan = self.scan(clear, [evidence("decision","返券资格按补发时判断。")])
        self.assertEqual(scan["items"][0]["status"], "conflict")
        self.assertEqual(scan["questions"][0]["role"], "产品")
        self.assertEqual(len(self.scan(IMPLICIT+"\n## 约定\n"+CROSS)["questions"]), 1)

    def test_existing_question_does_not_hide_another_missing_rule(self):
        source = IMPLICIT.replace("## 验收标准", REFERENCES+"\n## 执行前澄清\n- 产品：补发时券已过期，是否返券？\n## 验收标准")
        explicit = [{"criterion":"AC-03","question":"补发时券已过期，是否返券？"}]
        self.assertEqual({r["criterion"] for r in self.scan(source, [], explicit)["questions"]}, {"AC-01","AC-02"})

    def test_sensitive_data_quotes_fences_and_information_outside_the_contract(self):
        text = SOURCE+"\n## 示例\n"+CROSS+"\n## 其他\n> "+CROSS+"\n~~~\n"+CROSS+"\n~~~\n密码："+CROSS
        self.assertFalse(gaps.needed(text))
        self.assertFalse(gaps.needed(SOURCE))
        scan = self.scan(IMPLICIT.replace("AC-03", "AC-78"), [evidence("decision","令牌："+RULE)])
        self.assertEqual(scan["questions"][0]["criterion"],"AC-78")
        self.assertNotIn("令牌", json.dumps(self.content, ensure_ascii=False))

    def test_model_detects_another_domain_without_a_predefined_topic(self):
        src = "# 入会\n会员积分转赠在等级变动之前发起，之后才实际入账。\n## 验收标准\n- AC-21 会员仓应累计积分 50 分。"
        scan = self.scan(src, choose={"L2":"AC-21"})
        self.assertEqual(scan["questions"][0]["criterion"],"AC-21")
        self.assertEqual(scan["questions"][0]["line"],2)

    def test_model_transport_is_mandatory_local_and_strict(self):
        with patch("rdplatform.model_transport.chat") as chat:
            with self.assertRaises(PlatformError):
                gaps.generate(MODEL | {"base_url":"https://example.invalid"}, IMPLICIT, nullcontext, [], [])
            chat.assert_not_called()
            for bad in [reply({}), reply({"L3":"AC-99"}), reply({"L3":"AC-03"}, "length")]:
                chat.return_value = bad
                with self.assertRaises(PlatformError):
                    gaps.generate(MODEL, IMPLICIT, nullcontext, [], [])

    def test_unsettled_language_must_not_be_cited_as_a_rule(self):
        for key, sentence in [
            ("coupon","返券资格是否以取消时为准。"), ("coupon","返券资格未按取消时判定。"),
            ("coupon","返券资格以取消时为准或以补发时为准。"),
            ("refund","退款时限为24小时或72小时。"), ("refund","退款时限为24小时至72小时。"),
            ("coupon","返券资格暂按取消时为准，尚待确认。"), ("stock","库存按本次取消数量或整单数量释放。"),
            ("coupon","历史版本返券资格按补发时判定。")]:
            with self.subTest(sentence=sentence):
                self.assertFalse(gaps.values(key, sentence))

    def test_declared_decision_and_other_topic_on_same_criterion(self):
        source = IMPLICIT.replace("## 验收标准", "## 执行前澄清\n- 已明确 AC-03："+RULE+"\n## 验收标准")
        self.assertFalse(self.scan(source)["questions"])
        other = [dict(criterion="AC-03",question="返券后需要通知会员吗？")]
        self.assertEqual(self.scan(IMPLICIT, explicit=other)["questions"][0]["criterion"], "AC-03")
        self.assertFalse(self.scan(IMPLICIT+"\n## 附加规则\n返券资格以取消时为准。")["questions"])

    def test_current_fact_cannot_confirm_a_rule_for_another_topic(self):
        scope = IMPLICIT+"\n## 受理\n"+REFERENCES
        scan = self.scan(scope,[evidence("memory", RULE+"退款时限为3天。",topic="coupon")])
        self.assertEqual({r["criterion"] for r in scan["questions"]}, {"AC-01","AC-02"})

    def test_inference_in_acceptance_line_and_indirect_condition(self):
        source = SOURCE.replace("应返券 1 张", "延迟补发时券已过期，应返券 1 张")
        self.assertTrue(gaps.needed(source))
        self.assertEqual(self.scan(source)["questions"][0]["criterion"],"AC-03")
        self.assertTrue(gaps.needed("兑换积分在等级变动之前发起，之后才实际入账。"))
        self.assertTrue(gaps.needed("退券按取消确认时间判定。"))

    def test_reviewed_notification_sla_covers_only_the_cited_clause(self):
        text = "账单日生成账单。\n- 账单尽快通知。"
        link = dict(questions=[dict(start_line=2, end_line=2, excerpt="账单尽快通知。", text="通知时限？")],
                    check=dict(answers=[dict(decision="answered", note="出单后 10 分钟内完成")]))
        self.assertTrue(gaps.needed(text))
        self.assertFalse(gaps.needed(text, link))
        self.assertTrue(gaps.needed(text+"\n退款按原时限办理。", link))
        self.assertTrue(gaps.needed(text.replace("通知","重发"), link))
        link["check"]["answers"][0]["note"] = "按规定处理"
        self.assertTrue(gaps.needed(text, link))

    def test_same_criterion_prediction_is_not_evidence_of_a_new_gap(self):
        source = IMPLICIT.replace("。服务恢复", "。\n服务恢复")
        model = {"L3":"AC-03","L4":"AC-03","L5":"AC-03","L8":"AC-01","L9":"AC-02","L10":"AC-03"}
        scan = self.scan(source, [CODE], choose=model)
        self.assertEqual([q["criterion"] for q in scan["questions"]], ["AC-03"])
        open_line = "# 通知\n## 验收标准\n- AC-44 通知仓应尽快发出 1 条消息。"
        self.assertEqual(self.scan(open_line,choose={"L3":"AC-44"})["questions"][0]["criterion"], "AC-44")
