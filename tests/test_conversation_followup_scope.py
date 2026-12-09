import json
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from rdplatform.conversation_semantics import _suggest


class ConversationFollowupScopeTests(unittest.TestCase):
    @staticmethod
    def response(data):
        return {"choices": [{"message": {"content": json.dumps(data)}, "finish_reason": "stop"}]}

    def suggest(self, user, *, confirmation=1, blocked=True, progress_allowed=True):
        with patch("rdplatform.model_transport.chat", side_effect=[
            self.response({"category": "neutral", "segment": 0}), self.response({"segment": confirmation}),
        ]) as model:
            result = _suggest({"model": "fixture Qwen"}, {"user": user, "assistant": "这是本轮状态。"},
                              blocked, nullcontext, progress_allowed=progress_allowed)
        return result, model.call_count

    def test_explicit_followup_on_unique_prior_work_reaches_independent_verification(self):
        turns = (
            "本次回归没完成。那一段，把剩下的接着做。",
            "检查还没完成，何时能拿到上回的验证结果？",
            "原检查仍未通过。请接着处理它。",
            "这批校验跑到中途卡住了。进行到哪一步了？",
        )
        for user in turns:
            with self.subTest(user=user):
                result, calls = self.suggest(user)
                self.assertEqual(result["category"], "progress")
                self.assertEqual(calls, 2)
                self.assertEqual(result["progress_check"], "recovered_neutral")
                self.assertEqual(result["evidence_offset"], 0)

    def test_adjacency_does_not_admit_new_hypothetical_or_without_action(self):
        cases = (
            "本次回归没完成。那一段留档就好。",
            "本次回归没完成。那一段明天再接着做。",
            "本次回归没完成。那一段，稍后再接着做。",
            "本次回归没完成。那一段不用再接着做。",
            "本次回归没完成。那一段只是提醒下。",
            "检查还没完成，下一条需求什么时候能拿到结果？",
            "复核仍未通过，这轮部署什么时候能看到上一轮的结果？",
            "校验还没完成，何时能拿到另一个小组上次的结论？",
            "检查还没完成，假如过几天再做，上回那项检查何时能拿到结果？",
            "原检查仍未通过。例句：请接着处理它。",
            "这批校验没有卡住。进行到哪一步了？",
            "回归还没完成，验收也没恢复。进行到哪一步了？",
        )
        for user in cases:
            with self.subTest(user=user):
                result, calls = self.suggest(user)
                self.assertEqual((result["category"], calls), ("neutral", 1))

    def test_implicit_followup_still_requires_current_unique_diagnosis_and_qwen_agreement(self):
        user = "这批校验跑到中途卡住了。进行到哪一步了？"
        result, calls = self.suggest(user, blocked=False)
        self.assertEqual((result["category"], calls), ("neutral", 1))
        result, calls = self.suggest(user, progress_allowed=False)
        self.assertEqual((result["category"], calls), ("neutral", 1))
        result, calls = self.suggest(user, confirmation=0)
        self.assertEqual((result["category"], calls), ("neutral", 2))
        self.assertEqual(result["progress_check"], "routine_or_unclear")

    def test_quotes_and_different_parts_cannot_supply_a_current_blocker(self):
        turns = (
            "‘旧联调卡住了，什么时候修好？’是聊天样例，请修复样例测试的引号。",
            "订单构建失败了，请重跑报表回归。",
            "请重跑断点恢复测试，备份部署昨天失败了。",
            "旧验收已经通过。请重跑日志校验，旧验收曾失败过。",
            "消息核对已通过。请重跑这轮库存核对，前次演练失败过。",
        )
        for user in turns:
            with self.subTest(user=user):
                result, calls = self.suggest(user, confirmation=0)
                self.assertEqual((result["category"], calls), ("neutral", 1))

    def test_quote_mask_preserves_a_separate_current_followup(self):
        user = "纪要里‘过去验收失败了’只是引用。实际情况：本次订单测试中断，请复跑订单测试。"
        result, calls = self.suggest(user, confirmation=2)
        self.assertEqual((result["category"], calls), ("progress", 2))
        self.assertEqual(result["evidence_offset"], user.index("实际情况"))

    def test_current_evidence_can_support_a_different_named_task_after_completion(self):
        turns = (
            "消息核对已通过。请重跑这轮库存核对，库存核对前次失败过。",
            "消息核对已通过。请重跑这轮库存核对，前次失败后至今仍卡着。",
        )
        for user in turns:
            with self.subTest(user=user):
                result, calls = self.suggest(user, confirmation=2)
                self.assertEqual((result["category"], calls), ("progress", 2))

    def test_status_needs_the_same_explicit_or_implicit_subject(self):
        for user in (
            "库存测试失败了。培训进行到哪一步了？",
            "刚才这次联调失败了，报表开发进行到哪一步了？",
            "库存测试失败了。‘报表测试’进行到哪一步了？",
            "库存测试失败了。‘报表研发’这一步接着做。",
            "库存测试失败了。库存测试现在已经通过，进行到哪一步了？",
            "库存测试已通过。不要重新打开库存测试的失败记录。进行到哪一步了？",
        ):
            with self.subTest(user=user):
                result, calls = self.suggest(user, confirmation=0)
                self.assertEqual((result["category"], calls), ("neutral", 1))

    def test_ordinary_request_verbs_do_not_create_a_different_name(self):
        for user in (
            "库存测试失败了。请接着处理这轮测试。",
            "库存测试失败了。麻烦继续处理这轮测试。",
            "库存测试失败了。请接着完成这轮测试。",
            "库存测试失败了。请接着处理原测试。",
            "库存测试失败了。请问现在进行到哪一步了？",
        ):
            with self.subTest(user=user):
                result, calls = self.suggest(user)
                self.assertEqual((result["category"], calls), ("progress", 2))

    def test_explicit_prohibition_on_reopening_does_not_report_a_blocker(self):
        user = "消息核对已通过。先重跑这轮库存核对，不要重新打开原事项的失败记录。"
        result, calls = self.suggest(user, confirmation=0)
        self.assertEqual((result["category"], calls), ("neutral", 1))

    def test_do_not_reopen_a_prior_item_preserves_a_later_actual_failure(self):
        user = "不必重开原任务的失败记录但这轮库存核对仍失败，请复跑这轮库存核对。"
        result, calls = self.suggest(user)
        self.assertEqual((result["category"], calls), ("progress", 2))

    def test_denied_and_actual_failure_do_not_make_two_implicit_anchors(self):
        user = "不要重开库存测试的失败记录，但库存测试后来又失败。进行到哪一步了？"
        result, calls = self.suggest(user)
        self.assertEqual((result["category"], calls), ("progress", 2))

    def test_bare_followup_can_target_only_one_current_blocker(self):
        expected = (
            ("上次联调还没跑完，请接着检查。", "progress", 2),
            ("上次联调还没跑完，请接着检查培训材料。", "neutral", 1),
            ("上次联调还没跑完。库存测试没通过。请接着检查。", "neutral", 1),
            ("这次联调已经完成。请接着检查。", "neutral", 1),
            ("库存测试失败了。‘报表研发’请接着检查。", "neutral", 1),
        )
        for user, category, observed in expected:
            with self.subTest(user=user):
                result, calls = self.suggest(user, confirmation=1 if category == "progress" else 0)
                self.assertEqual((result["category"], calls), (category, observed))
