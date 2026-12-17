"""Local document analysis only suggests source-grounded assignments."""
import json
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rdplatform import document_analysis, maintenance, managed_qwen, models
from rdplatform.domain import Actor, CASE_V2, REPOS, PlatformError
from rdplatform.platform import Platform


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
        self.assertEqual(result["questions"], [{"block": 1, "line": 4, "text": "如何确认有效期？",
                                                "excerpt": CASE_V2.splitlines()[2]}])

    def test_unambiguous_rules_allow_an_empty_question_list_in_both_directions(self):
        self.answer["questions"] = []
        result = self.analyze()
        self.assertEqual(result["questions"], [])
        schema = self.chat.call_args.args[1]["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["questions"].get("minItems", 0), 0)
        self.assertIn("questions", schema["required"])

    def test_unambiguous_deadlines_and_examples_do_not_generate_speculative_questions(self):
        rows = ["失败应尽快告知，最迟不超过五分钟。", "高额付款（单笔超过 1000 元）需要复核。",
                "每隔一段时间（间隔为 30 分钟）重试。", "不得使用“尽快”作为验收标准。"]
        self.document["blocks"] = [{"type":"paragraph", "text":s} for s in rows]
        self.answer = dict(rules=[1,2,3,4], tasks={"pay":1}, questions=[])
        self.assertEqual(self.analyze(repositories=["pay"])["questions"], [])

    def test_missing_decision_boundaries_survive_empty_model_questions_and_rule_omissions(self):
        self.document["blocks"] = [{"type":"paragraph","text":
            "高额转账需要二次审核。\n失败后重试若干次。\n系统定期清理。\n账号冻结后尽快通知。"}]
        self.answer = dict(rules=[2,3], tasks={"audit":1,"notification":4}, questions=[])
        report=self.analyze(repositories=["audit","notification"])
        self.assertEqual([q["line"] for q in report["questions"]], [1,2,3,4])
        for q,term in zip(report["questions"],["阈值","次数","间隔","时限"], strict=True):
            self.assertIn(term, q["text"])
            self.assertEqual(q["excerpt"], self.document["blocks"][0]["text"].splitlines()[q["line"]-1])
        self.assertEqual(len(report["rules"]),4)
        self.assertEqual(report["rule_repos"],[["audit"],[],[],["notification"]])
        self.assertEqual(report["review_protocol"],1)

    def test_source_specific_question_kept_once_and_explicit_repository_beats_wrong_position(self):
        self.document["blocks"] = [{"type":"paragraph","text":
            "到期尽快告知。\nAC-09 由 account-api 更新余额；AC-01 由 account-api 核对同一流水"}]
        self.answer = dict(rules=[1], tasks={"receipt":0,"account-api":1},
                           questions=[{"source":1,"text":"到期通知时限是多少？"}],
                           tests={"AC-09":"receipt","AC-01":"account-api"})
        report=self.analyze(repositories=["receipt","account-api"])
        self.assertEqual(len(report["questions"]),1)
        self.assertEqual([r["repo"] for r in report["scenarios"]],["account-api","account-api"])
        self.assertEqual([t["repo"] for t in report["tasks"]],["account-api"])

    def test_align_scenario_to_a_uniquely_supported_rule_not_just_one_shared_term(self):
        self.document["blocks"] = [{"type":"paragraph","text":
            "挂失的借阅卡禁止注销。\n锁定状态不能预约新书。\nAC-27 拒绝注销挂失借阅卡；AC-04 注销后清退押金"}]
        self.answer = dict(rules=[1,2],tasks={"cards":1,"reserve":2,"deposit":0},questions=[],
                           tests={"AC-27":"reserve","AC-04":"deposit"})
        result=self.analyze(repositories=["cards","reserve","deposit"])
        self.assertEqual([s["repo"] for s in result["scenarios"]], ["cards","deposit"])
        self.assertEqual(result["tasks"][0]["scenarios"],["AC-27"])
        self.answer["tasks"]["deposit"]=1
        conflict=self.analyze(repositories=["cards","reserve","deposit"])
        self.assertEqual(conflict["scenarios"][0]["repo"],"reserve")

    def test_positional_task_list_is_not_a_reason_to_split_one_scenario_owner(self):
        self.document["blocks"] = [{"type": "paragraph", "text":
            "仅支持当日送达。\n相同运单只允许派送一次。\n失败派送应记录时间。\nAC-01 当日送达；AC-08 相同运单禁止二次派送"}]
        self.answer = dict(rules=[1, 2, 3], questions=[], tasks={"shipping": 1, "order": 2, "bill": 3},
                           tests={"AC-01": "shipping", "AC-08": "shipping"})
        result = self.analyze(repositories=["shipping", "order", "bill"])
        self.assertEqual([s["repo"] for s in result["scenarios"]], ["shipping", "shipping"])
        self.assertEqual(result["rule_repos"], [["shipping"], [], []])
        self.assertEqual([t["repo"] for t in result["tasks"]], ["shipping"])

    def test_do_not_replace_the_only_evidence_for_a_service_by_indirect_inference(self):
        self.document["blocks"] = [{"type": "paragraph", "text":
            "补发运单前需要核验地址。\nAC-01 补发运单前核验地址"}]
        self.answer = dict(rules=[1], questions=[], tasks={"order": 1, "shipping": 0},
                           tests={"AC-01": "shipping"})
        result = self.analyze(repositories=["order", "shipping"])
        self.assertEqual(result["scenarios"][0]["repo"], "shipping")
        self.assertEqual(result["rule_repos"], [[]])
        self.assertEqual([t["repo"] for t in result["tasks"]], ["shipping"])

    def test_explicit_rule_assignment_consistent_across_rule_scenario_and_task(self):
        self.document["blocks"] = [{"type": "paragraph", "text":
            "由 dispatch-worker 校验运单地址。\nAC-03 校验运单地址"}]
        self.answer = dict(rules=[1], questions=[], tasks={"dispatch-worker": 0, "store": 1},
                           tests={"AC-03": "store"})
        result = self.analyze(repositories=["dispatch-worker", "store"])
        self.assertEqual(result["scenarios"][0]["repo"], "dispatch-worker")
        self.assertEqual(result["rule_repos"], [["dispatch-worker"]])
        self.assertEqual([t["repo"] for t in result["tasks"]], ["dispatch-worker"])

    def test_no_inferred_owner_from_negated_repository_or_shared_order_identifiers(self):
        self.document["blocks"] = [{"type":"paragraph","text":
            "落库到采集服务。\nAC-07 不由 sync-worker 处理；AC-09 失败不影响 sync-worker"}]
        self.answer = dict(rules=[1], tasks={"collect":1,"sync-worker":0},questions=[],
                           tests={"AC-07":"collect","AC-09":"collect"})
        report=self.analyze(repositories=["collect","sync-worker"])
        self.assertEqual([s["repo"] for s in report["scenarios"]],["collect","collect"])

    def test_period_word_in_a_noun_and_negation_are_not_unresolved_schedules(self):
        self.document["blocks"] = [{"type":"paragraph","text":"定期存款到期后自动转出。\n记录未及时处理的消息。"}]
        self.answer = dict(rules=[1,2], tasks={"cash":1}, questions=[])
        self.assertEqual(self.analyze(repositories=["cash"])["questions"],[])

    def test_payment_unit_does_not_fill_in_unrelated_notification_deadline(self):
        self.document["blocks"] = [{"type":"paragraph","text":"退订后保留数据七天，尽快向用户发送确认短信。"}]
        self.answer = dict(rules=[1], tasks={"push":1}, questions=[])
        self.assertEqual(len(self.analyze(repositories=["push"])["questions"]),1)

    def test_missing_boundary_in_acceptance_uses_its_own_anchor(self):
        self.document["blocks"] = [{"type":"paragraph","text":"按户对账。\nAC-74 差异需及时反馈给客服"}]
        self.answer = dict(rules=[1], tasks={"audit":1}, questions=[], tests={"AC-74":"audit"})
        result = self.analyze(repositories=["audit"])
        self.assertEqual(len(result["questions"]),1)
        self.assertEqual(result["questions"][0]["excerpt"], "差异需及时反馈给客服")
        self.assertEqual(result["questions"][0]["line"],2)

    def test_transfer_keeps_advice_on_the_reviewed_lines_without_adopting_it(self):
        with tempfile.TemporaryDirectory() as directory:
            platform = Platform(directory, tracked_repos={})
            platform.models = {"local-qwen": {**self.model, "label": "本机测试"}}
            author = Actor("起草人", "store-demo", "owner", "author")
            reviewer = Actor("评审人", "store-demo", "editor", "reviewer")
            maintenance.register_bootstrap(platform.store, [author, reviewer])
            grant = dict(project="P-01", kind="member", subject=reviewer.identity, environments={})
            platform.apply(author, "set_access_grant", {**grant, "repos": list(REPOS)})
            doc = platform.apply(author, "save_document", {
                "project": "P-01", "title": "对账通知", "expected_version": 0,
                "blocks": [{"type": "heading1", "text": "对账"},
                           {"type": "paragraph", "text": "按账期出单。\n\n付款后发出通知。"},
                           {"type": "code", "text": "timeout = 30"},
                           {"type": "paragraph", "text": "重复通知只记一次。\n"}]})
            self.answer = {"rules": [1, 3, 4], "questions": [{"source": 2, "text": "超时是否重发？"}],
                           "tasks": dict(zip(REPOS, (1, 0, 0)))}
            key = {"document": doc["id"], "version": 1}
            analysis = platform.apply(author, "analyze_document", key)
            proof = {**key, "digest": analysis["review"]["digest"], "comment_revision": doc["comment_revision"]}
            platform.apply(reviewer, "approve_document", proof)
            target = platform.apply(author, "transfer_document", proof)["review"]["target"]
            req = target["requirement"]
            world = platform.view(author)
            link = world["document_links"][req + "/1"]
            self.assertEqual(link["rules"], [
                {"block": 2, "line": 1, "text": "按账期出单。", "start_line": 2, "end_line": 2},
                {"block": 3, "text": "timeout = 30", "start_line": 6, "end_line": 6},
                {"block": 4, "text": "重复通知只记一次。", "start_line": 8, "end_line": 8},
            ])
            self.assertEqual(link["questions"], [
                {"block": 2, "line": 3, "text": "超时是否重发？", "excerpt": "付款后发出通知。",
                 "start_line": 4, "end_line": 4},
            ])
            self.assertEqual(world["requirements"][req]["revisions"][0]["source"],
                             "# 对账\n按账期出单。\n\n付款后发出通知。\n```\ntimeout = 30\n```\n重复通知只记一次。")
            payload = {"requirement": req, "version": 1}
            confirmation = {**payload, "document_digest": link["confirmation"]}
            with self.assertRaises(PlatformError):
                platform.apply(author,"confirm",confirmation)
            check = platform.apply(author, "review_document_suggestions", dict(**confirmation, expected_revision=0,
                decisions=[dict(decision="adopted",repos=[REPOS[0]],note="") for _ in link["facts"]],
                answers=[dict(decision="answered",note="超时仅重试一次")]))
            platform.apply(author, "confirm", {**confirmation, "check_revision":check["revision"]})
            link = platform.view(author)["document_links"][req + "/1"]
            design = platform.apply(author, "preview_requirement_design", payload)
            self.assertTrue(design["items"])
            self.assertTrue(all(row["decision"] == "pending" for row in design["items"]))
            self.assertNotIn("超时是否重发", str(design["items"]))
            self.assertEqual(platform.view(reviewer)["document_links"][req + "/1"], link)
            platform.apply(author, "set_access_grant", {**grant, "repos": [REPOS[0]]})
            self.assertNotIn(req + "/1", platform.view(reviewer)["document_links"])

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
                    {"questions": [{"source": 1, "text": "未确认", "excerpt": "虚构原文"}]},
                    {"questions": valid["questions"] * 4}, {"questions": None},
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
