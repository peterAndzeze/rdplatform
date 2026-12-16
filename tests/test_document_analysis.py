"""Local document analysis only suggests source-grounded assignments."""
import json
import unittest
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rdplatform import document_analysis, managed_qwen, models
from rdplatform.domain import CASE_V2, REPOS, PlatformError


class DocumentAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.model = {"id": "local-qwen", "provider": "local", "model": models.QWEN_MODEL,
                      "runtime": managed_qwen.RUNTIME, "runtime_dir": "/private/tmp/example",
                      "base_url": "http://127.0.0.1:8795/v1", "workspaces": ["store-demo"]}
        self.platform = SimpleNamespace(models={"local-qwen": self.model})
        self.document = {"title": "门店订单部分取消", "version": 2,
                         "blocks": [{"type": "paragraph", "text": line} for line in CASE_V2.splitlines()],
                         "comments": ["不得传出讨论"], "history": ["旧版本只读"]}
        self.answer = {"rules": [1, 2], "questions": [{"source": 2, "text": "如何确认有效期？"}],
                       "tasks": dict(zip(REPOS, (1, 1, 2))),
                       "tests": {f"AC-{n:02}": REPOS[2] if n in (2, 3) else REPOS[0] for n in range(1, 7)}}
        transport = patch("rdplatform.model_transport.chat", side_effect=self.respond)
        self.chat = transport.start()
        self.addCleanup(transport.stop)

    def respond(self, model, request, *, authorize, timeout):
        with authorize():
            return {"choices": [{"message": {"content": json.dumps(self.answer)}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140,
                              "private": "omit"}}

    def analyze(self, *, authorize=nullcontext, repositories=REPOS):
        return document_analysis.analyze(self.platform, "store-demo", self.document, repositories, authorize)

    def test_exact_acceptance_and_rule_links_exclude_private_collaboration_data(self):
        self.document["blocks"][-1]["text"] = self.document["blocks"][-1]["text"].replace("；", ";", 3)
        result = self.analyze()
        self.assertEqual(result["model"], "local-qwen")
        self.assertEqual(result["usage"], {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140})
        self.assertEqual([row["text"] for row in result["rules"]], CASE_V2.splitlines()[1:3])
        self.assertEqual(result["scenarios"][2], {"id": "AC-03", "text": "过期券", "block": 5,
                                                 "repo": "promotion-service"})
        self.assertEqual([row["repo"] for row in result["tasks"]], list(REPOS))
        self.assertEqual(result["tasks"][2]["scenarios"], ["AC-02", "AC-03"])
        self.assertIn("首次受理时间", result["tasks"][2]["text"])
        self.assertEqual(result["questions"][0]["block"], 3)
        self.assertNotIn("approved", result)
        self.chat.assert_called_once()
        sent = self.chat.call_args.args[1]
        self.assertFalse(sent["cache_prompt"])
        self.assertNotIn("不得传出讨论", str(sent))
        self.assertNotIn("旧版本只读", str(sent))

    def test_full_multiline_source_is_anchored_to_its_document_block(self):
        self.document["blocks"] = [{"type": "paragraph", "text": "\n" + CASE_V2 + "\n"}]
        result = self.analyze(repositories=[{"name": repo} for repo in REPOS])
        for section in ("rules", "tasks", "questions", "scenarios"):
            self.assertEqual({row["block"] for row in result[section]}, {1})
        self.assertEqual([row["id"] for row in result["scenarios"]], list(self.answer["tests"]))
        self.assertEqual([row["line"] for row in result["tasks"]], [3, 3, 4])
        self.assertEqual({row["line"] for row in result["scenarios"]}, {6})

    def test_different_project_without_explicit_scenarios_never_fabricates_ids(self):
        self.document = {"title": "资料维护", "blocks": [{"type": "heading1", "text": "信息核对"},
                                                       {"type": "paragraph", "text": "公开资料不展示个人电话。"}]}
        self.answer = {"rules": [1], "questions": [{"source": 1, "text": "企业电话是否也需隐藏？"}],
                       "tasks": {"public-api": 1}}
        result = self.analyze(repositories=["public-api"])
        self.assertEqual(result["scenarios"], [])
        self.assertEqual(result["rules"], [{"block": 2, "text": "公开资料不展示个人电话。"}])
        self.assertEqual(result["tasks"][0]["repo"], "public-api")
        self.assertNotIn("过期券", str(result))

    def test_drawing_uses_local_structured_text_and_excludes_geometry(self):
        from tests.test_document_blocks import diagram
        self.document["blocks"].append(diagram())
        self.analyze()
        sent = self.chat.call_args.args[1]["messages"][-1]["content"]
        self.assertIn("n2 → n3（是）", sent)
        self.assertNotIn("diamond", sent)
        self.assertNotIn("teal", sent)

    def test_unrelated_repository_can_be_left_out_of_suggested_work(self):
        self.answer["tasks"]["other"] = 0
        report = self.analyze(repositories=[*REPOS, "other"])
        self.assertEqual([t["repo"] for t in report["tasks"]], list(REPOS))

    def test_bad_or_missing_runtime_cannot_select_alternative(self):
        self.platform.models["cloud"] = {"provider": "chat", "workspaces": ["store-demo"]}
        for override in ({"runtime": None}, {"model": "other"}, {"provider": "chat"},
                         {"base_url": "https://example.org"}, {"workspaces": ["other"]},
                         {"token_env": "EXAMPLE"}):
            with self.subTest(override=override), self.assertRaises(PlatformError):
                self.platform.models["local-qwen"] = {**self.model, **override}
                self.analyze()
        self.platform.models.pop("local-qwen")
        with self.assertRaises(PlatformError):
            self.analyze()
        self.chat.assert_not_called()

    def test_authorization_at_body_write_and_no_cloud_retry_on_outage(self):
        @contextmanager
        def denied():
            raise PlatformError("文档授权已变化", 403)
            yield
        with self.assertRaisesRegex(PlatformError, "授权已变化"):
            self.analyze(authorize=denied)
        self.chat.reset_mock()
        self.chat.side_effect = TimeoutError("不得泄露的底层错误")
        self.platform.models["remote"] = {"provider": "chat", "workspaces": ["store-demo"]}
        with self.assertRaises(PlatformError) as error:
            self.analyze()
        self.assertNotIn("不得泄露", str(error.exception))
        self.assertEqual(self.chat.call_count, 1)
        self.assertEqual(self.chat.call_args.args[0]["id"], "local-qwen")

    def test_invalid_references_or_unregistered_destinations_are_rejected(self):
        valid = self.answer
        for bad in ({"rules": [True]}, {"rules": [1, True]}, {"tasks": {**valid["tasks"], "another": 1}},
                    {"tasks": {REPOS[0]: 1}}, {"tasks": {**valid["tasks"], REPOS[0]: 99}},
                    {"questions": [{"source": 10, "text": "跨范围"}]},
                    {"tests": {"AC-09": REPOS[0]}}, {"tests": {**valid["tests"], "AC-03": "unlisted"}},
                    {"rules": ["原文外新增规则"]}, {"approved": True}):
            with self.subTest(bad=bad), self.assertRaises(PlatformError):
                self.answer = {**valid, **bad}
                self.analyze()

    def test_incomplete_output_and_duplicate_numbered_scenarios_fail_closed(self):
        self.chat.side_effect = None
        self.chat.return_value = {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}
        with self.assertRaises(PlatformError):
            self.analyze()
        self.chat.reset_mock()
        self.document["blocks"].append({"type": "paragraph", "text": "AC-03 券重复"})
        with self.assertRaisesRegex(PlatformError, "重复"):
            self.analyze()
        self.chat.assert_not_called()

    def test_oversized_document_or_missing_authorization_does_not_send_partial_content(self):
        with self.assertRaises(PlatformError):
            self.analyze(authorize=None)
        self.document["blocks"] = [{"type": "paragraph", "text": "业务" * 1000}] * 20
        guard = Mock(return_value=nullcontext())
        with self.assertRaisesRegex(PlatformError, "拆分"):
            self.analyze(authorize=guard)
        self.chat.assert_not_called()
