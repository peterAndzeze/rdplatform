import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

from rdplatform import conversation_semantics


class ConversationSourceTests(unittest.TestCase):
    def test_session_selection_is_visible_bounded_and_signed(self):
        from rdplatform.conversation_forwarder import forward

        thread = "cab0d426-4351-4143-86dd-f852dea2d7b4"
        secret = "isolated-local-session-test-key-only"
        entries = [
            {"type": "session_meta", "payload": {"id": thread}},
            {"type": "response_item", "payload": {"type": "reasoning", "summary": "private"}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                "id": "a-1", "content": [{"type": "output_text", "text": "留存 这项检查失败了。 附件"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "id": "u-1",
                "content": [{"type": "input_text", "text": "只选 收到当前状态。 隐去"},
                            {"type": "input_image", "image_url": "not-for-forwarding"}]}},
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "session.jsonl"
            path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in entries), encoding="utf-8")
            options = {"transcript": path, "channel": thread, "source": "local-dev", "run": "delivery-1",
                       "version": 1, "grant_revision": 2, "semantic_revision": 1, "reference": "check-1",
                       "user": (4, 3, 10), "assistant": (3, 3, 11), "participant": "one",
                       "secret": secret, "port": 8789}
            with patch("rdplatform.conversation_forwarder._send", side_effect=["observed", "observed", "accepted"] * 2) as send:
                result = forward(**options)
                self.assertEqual(result, forward(**options))
                sent = [call.args[2] for call in send.call_args_list[:3]]
                self.assertEqual([row["action"] for row in sent], ["turn_fragment", "turn_fragment", "analyze_turn_semantics"])
                self.assertEqual(len({row["message"] for row in sent}), 1)
                self.assertRegex(sent[0]["speaker"], r"^[a-f0-9]{64}$")
                self.assertEqual(sent[-1]["user_excerpt"], "收到当前状态。")
                self.assertEqual(sent[-1]["assistant_excerpt"], "这项检查失败了。")
                self.assertNotIn("not-for-forwarding", json.dumps(sent))
                self.assertFalse(any("excerpt" in key for row in sent[:-1] for key in row))
            for changes in ({"assistant": (2, 0, 4)}, {"channel": "48195851-af02-4571-9a27-eb80e181a28a"},
                            {"user": (4, 0, 100)}, {"assistant": (4, 0, 4)}):
                with self.subTest(changes=changes), patch("rdplatform.conversation_forwarder._send") as send:
                    with self.assertRaises(ValueError):
                        forward(**(options | changes))
                    send.assert_not_called()
            entries[-1]["payload"]["content"].append({"type": "input_text", "text": "<environment_context>private"})
            path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in entries), encoding="utf-8")
            hidden = len(entries[-1]["payload"]["content"][0]["text"]) + len("\n<environment_context>")
            with self.assertRaises(ValueError):
                forward(**(options | {"user": (4, hidden, hidden + len("private"))}))

    def test_forwarder_authenticates_listener_before_sending_excerpts(self):
        from rdplatform.conversation_forwarder import _send

        connection = MagicMock()
        reply = connection.getresponse.return_value.__enter__.return_value
        reply.status = 200
        reply.read.return_value = json.dumps({"proof": "0" * 64}).encode()
        with patch("rdplatform.conversation_forwarder.HTTPConnection", return_value=connection):
            with self.assertRaises(ValueError):
                _send(8789, "scoped-source", {"action": "analyze_turn_semantics", "user_excerpt": "sensitive"},
                      "a-local-secret-longer-than-32-characters")
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args[0], "GET")
        self.assertNotIn("sensitive", str(connection.request.call_args))

    @staticmethod
    def model_result(value):
        return {"choices": [{"message": {"content": json.dumps(value)}, "finish_reason": "stop"}]}

    def test_progress_uses_a_separate_check_and_rejects_a_routine_reply(self):
        cases = [
            ("收到，感谢你提供当前状态。", True, False, "neutral", 1),
            ("收到，感谢你同步目前的检查仍未通过。", True, False, "neutral", 1),
            ("这次联调仍未通过，请接着处理原失败。", True, False, "neutral", 2),
            ("这项检查一直卡住，之前让你修复的动作现在进行到哪里了？", True, True, "progress", 2),
            ("前面的任务做到一半又停了，麻烦接着完成之前的提交。", True, True, "progress", 2),
            ("请推进这个新接入任务。", False, False, "neutral", 1),
        ]
        for user, blocked, explicit, category, calls in cases:
            with self.subTest(user=user), patch("rdplatform.model_transport.chat", side_effect=[
                    self.model_result({"category": "progress", "segment": 1}), self.model_result({"segment": int(explicit)}),
                ]) as chat:
                result = conversation_semantics._suggest(
                    {"provider": "local", "model": "Qwen"}, {"user": user, "assistant": "检查回执已登记。"},
                    blocked, nullcontext)
                self.assertEqual(result["category"], category)
                self.assertEqual(chat.call_count, calls)
                if category == "neutral":
                    self.assertIsNone(result["evidence_offset"])
                if calls == 2:
                    self.assertIs(chat.call_args.kwargs["authorize"], nullcontext)
                    self.assertFalse(chat.call_args.args[1]["cache_prompt"])

    def test_progress_requires_one_frozen_diagnosis(self):
        receipts = [{"reference": "A"}, {"reference": "B"}, {"reference": "dup", "diagnosis_anchor": "A"}]
        with patch("rdplatform.conversation_turns._blocked", return_value=True):
            self.assertIsNone(conversation_semantics._progress_anchor(conversation_semantics._blocker_scope({}, {}, receipts)))
            self.assertEqual(conversation_semantics._progress_anchor(conversation_semantics._blocker_scope({}, {}, [receipts[0], receipts[2]])), "A")

    def test_neutral_first_call_recovers_an_explicit_status_question_only(self):
        inquiry = "先确认一下刚刚中断的集成检查跑完没有。通过后再登记发布回执。"
        split = "上一轮固定检查做到一半停了。现在跑完了吗？"
        cases = (
            (inquiry, True, True, 1, "progress", 2),
            (split, True, True, 1, "progress", 2),
            (inquiry, True, True, 0, "neutral", 2),
            (inquiry, True, False, 1, "neutral", 1),
            (inquiry, False, True, 1, "neutral", 1),
            ("收到，感谢同步检查中断。", True, True, 1, "neutral", 1),
            ("新一轮检查什么时候跑完？", True, True, 1, "neutral", 1),
            ("上轮检查中断了。新任务什么时候能跑完吗？", True, True, 1, "neutral", 1),
            ("请留存示例：之前中断的检查跑完没有？", True, True, 1, "neutral", 1),
        )
        for user, blocked, allowed, verification, category, calls in cases:
            with self.subTest(user=user, blocked=blocked, allowed=allowed, verification=verification), patch(
                "rdplatform.model_transport.chat", side_effect=[
                    self.model_result({"category": "neutral", "segment": 0}),
                    self.model_result({"segment": verification}),
                ],
            ) as chat:
                result = conversation_semantics._suggest(
                    {"provider": "local", "model": "Qwen"}, {"user": user, "assistant": "已登记检查回执。"},
                    blocked, nullcontext, progress_allowed=allowed,
                )
                self.assertEqual(result["category"], category)
                self.assertEqual(chat.call_count, calls)
                if category == "progress":
                    self.assertEqual(result["progress_check"], "recovered_neutral")
                    self.assertEqual(result["evidence_length"], len(user.split("。")[0]) + 1)

    def test_intent_evidence_keeps_repair_requests_and_filters_quoted_or_new_work(self):
        rows = [
            ("请先解决这轮检查都没通过的问题，沿用原需求再复跑。", "neutral", 0, 1, "progress", 2),
            ("先修复本机工具漏写校验栏的问题，固定原基线复跑。", "context", 1, 1, "progress", 2),
            ("先修好工具漏写的验收字段，并补充字段定义。", "context", 1, 0, "context", 2),
            ("这只是演示用例：上次中断的作业跑完没有？请存档。", "progress", 1, 1, "neutral", 1),
            ("记录『刚才中断的任务完成了吗？』这句原话。", "progress", 1, 1, "neutral", 1),
            ("旧联调曾中断，现在已通过。请安排下一项任务。", "progress", 1, 1, "neutral", 1),
            ("上个任务失败过。请开始新的回执采集。", "progress", 1, 1, "neutral", 1),
            ("> 原联调失败了，请重跑原检查。", "progress", 1, 1, "neutral", 1),
            ("上次联调失败了，请处理机票报销。", "progress", 1, 1, "neutral", 1),
            ("先解决评测漏掉的分类样例，再安排下一条平台研发需求。", "neutral", 0, 1, "neutral", 1),
            ("上轮检查卡住了。现在跑完了吗？下一项明天开始。", "neutral", 0, 1, "progress", 2),
            ("上轮验收没通过。请接着处理这个失败。", "neutral", 0, 1, "progress", 2),
            ("刚才的例行验收中断了，请接着把固定检查跑完。", "neutral", 0, 1, "progress", 2),
            ("全量检查在校验环节卡着，怎么还没跑完？", "neutral", 0, 1, "progress", 2),
            ("这次转发的断连恢复检查卡住了，原来的验收还没跑通。请继续处理这轮断连恢复并复跑。", "neutral", 0, 1, "progress", 2),
            ("刚才同一组固定检查中断了，现在还没恢复。什么时候能把这轮验收跑完？", "neutral", 0, 1, "progress", 2),
            ("之前联调失败。什么时候能把下一条需求验收跑完？", "progress", 1, 1, "neutral", 1),
            ("这轮对账中断了，请继续这轮。", "neutral", 0, 1, "progress", 2),
            ("昨天验收没通过，接着把新需求梳理出来。", "progress", 1, 1, "neutral", 1),
            ("现在跑完了吗？上一轮验收刚才中断了。", "neutral", 0, 2, "progress", 2),
            ("例句：上轮未通过。实际情况：这次联调也失败了，请接着重跑原检查。", "progress", 1, 2, "progress", 2),
        ]
        for user, initial, evidence, verification, expected, calls in rows:
            with self.subTest(user=user), patch("rdplatform.model_transport.chat", side_effect=[
                self.model_result({"category": initial, "segment": evidence}),
                self.model_result({"segment": verification}),
            ]) as chat:
                result = conversation_semantics._suggest(
                    {"provider": "local", "model": "Qwen"}, {"user": user, "assistant": "正在核对验收回执。"},
                    True, nullcontext,
                )
                self.assertEqual(result["category"], expected)
                self.assertEqual(chat.call_count, calls)
                if expected != "neutral":
                    first_sentence = user.find("？") if "？" in user else user.find("。")
                    self.assertEqual(result["evidence_offset"], first_sentence + 1 if verification == 2 else 0)
                if calls == 2 and expected == "progress":
                    self.assertIs(chat.call_args.kwargs["authorize"], nullcontext)

    def test_status_report_explicitly_declining_action_cannot_be_promoted_to_reminder(self):
        cases = (
            ("例行同步，这轮联调仍没通过，我只是记录，不用继续修复原联调。", "neutral", 1),
            ("这轮检查没有通过。暂时不需要重跑原检查。", "neutral", 1),
            ("这轮联调仍没通过，不用重新建任务，请继续修复原联调。", "progress", 2),
        )
        for user, category, calls in cases:
            with self.subTest(user=user), patch("rdplatform.model_transport.chat", side_effect=[
                self.model_result({"category": "progress", "segment": 1}),
                self.model_result({"segment": 1}),
            ]) as chat:
                result = conversation_semantics._suggest(
                    {"provider": "local", "model": "Qwen"}, {"user": user, "assistant": "已登记未结检查回执。"},
                    True, nullcontext,
                )
                self.assertEqual(result["category"], category)
                self.assertEqual(chat.call_count, calls)

    def test_confirmed_citation_starts_after_excluded_example_in_same_sentence(self):
        user = "例如：演练失败，实际情况：本轮联调没有通过，请修复原联调。"
        actual = user.index("实际情况")
        with patch("rdplatform.model_transport.chat", side_effect=[
            self.model_result({"category": "progress", "segment": 1}), self.model_result({"segment": 1}),
        ]):
            result = conversation_semantics._suggest(
                {"provider": "local", "model": "Qwen"}, {"user": user, "assistant": "正在核对联调。"},
                True, nullcontext,
            )
        self.assertEqual((result["category"], result["evidence_offset"], result["evidence_length"]),
                         ("progress", actual, len(user) - actual))
