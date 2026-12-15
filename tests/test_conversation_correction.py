import json
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from rdplatform.conversation_semantics import _suggest


class UnblockedCorrectionTests(unittest.TestCase):
    def classify(self, user, category="correction", blocked=False):
        answer = {"category": category, "segment": 0 if category == "neutral" else 1}
        reply = {"choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}]}
        with patch("rdplatform.model_transport.chat", return_value=reply) as model:
            result = _suggest({"model": "Qwen"}, {"user": user, "assistant": "本次结果是三项。"},
                              blocked, nullcontext)
        model.assert_called_once()
        self.assertIs(model.call_args.kwargs["authorize"], nullcontext)
        body = model.call_args.args[1]
        self.assertFalse(body["cache_prompt"])
        return result, body["response_format"]["json_schema"]["schema"]["properties"]["category"]["enum"]

    def test_current_evidence_restricts_model_choices(self):
        result, choices = self.classify("数量写错了，实际只有两项。")
        self.assertEqual(set(choices), {"neutral", "correction"})
        self.assertEqual(result["category"], "correction")
        self.assertEqual(result["evidence_offset"], 0)
        result, choices = self.classify("补充一下，账号只在预发有效。", "context", blocked=True)
        self.assertEqual(set(choices), {"neutral", "correction", "context", "progress"})
        self.assertEqual(result["category"], "context")

    def test_no_correction_from_only_quoted_hypothetical_or_future_examples(self):
        for user in ("示例：数量错了，应该两项。", "「数量错了，应该两项。」", "下一条需求修正历史数据。",
                     "如果数字有误，下周再更正。", "请记录「数量错了，应该两项」。"):
            with self.subTest(user=user):
                result, _ = self.classify(user)
                self.assertEqual(result["category"], "neutral")
                self.assertIsNone(result["evidence_offset"])

    def test_no_specialized_correction_prompt_for_confirmation_or_quoted_disagreement(self):
        for user in ("收到，今天先照这个执行。", "请把「这个数值不对」作为培训例句。", "下次再讨论新任务。"):
            result, choices = self.classify(user, "neutral")
            self.assertEqual(set(choices), {"neutral", "correction", "context", "progress"})
            self.assertEqual(result["category"], "neutral")
        quoted, _ = self.classify("请把「这个数值不对」作为培训例句。")
        self.assertEqual(quoted["category"], "neutral")

    def test_agreement_is_not_an_error_and_mixed_feedback_cites_the_correction(self):
        for agreement in ("这个范围没错，继续保持。", "时间没有问题，按原计划来。", "原来的数据是对的，谢谢。"):
            with self.subTest(agreement=agreement):
                result, _ = self.classify(agreement)
                self.assertEqual(result["category"], "neutral")
        mixed = "数量没错，但日期用错了，应采用受理日期。"
        result, _ = self.classify(mixed)
        self.assertEqual(result["category"], "correction")
        self.assertEqual(result["evidence_offset"], mixed.index("日期"))

    def test_evidence_cites_current_clause_and_does_not_override_neutral(self):
        user = "例如：数量写错了，实际情况：你把总数算错了，应该有两项。"
        result, _ = self.classify(user)
        self.assertEqual(result["evidence_offset"], user.index("实际情况"))
        self.assertEqual(result["evidence_length"], len(user)-user.index("实际情况"))
        neutral, _ = self.classify(user, "neutral")
        self.assertEqual(neutral["category"], "neutral")
