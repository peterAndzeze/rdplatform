"""Model examples are reviewed JSON data, validated independently from sandboxed code."""

from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from rdplatform import acceptance_examples as examples, checks, managed_template, models
from rdplatform.domain import PlatformError
from rdplatform.tracked import TrackedDelivery


DOC = """# 通知订阅
> AC-88 引用的旧需求
## 验收标准
- AC-01 通知仓 alerts 中 enabled，输入 5 时返回 true。
- AC-02 发送仓 dispatch 中 format_data，输入 1 时返回 {"n": 1}。
```
AC-99 代码示例
```"""
REPOS = ["alerts", "dispatch"]
MODEL = dict(id="local-qwen", provider="local", runtime="managed-qwen", model=models.QWEN_MODEL,
             base_url="http://127.0.0.1:8795/v1", runtime_dir="/tmp/fixture")
RAW = [dict(id="AC-01", repo="alerts", function="enabled", args="[5]", expected="true"),
       dict(id="AC-02", repo="dispatch", function="format_data", args="[1]", expected='{"n":1}')]


def cases():
    return [dict(row, line=n, label=line[8:], text_sha256=sha256(line.encode()).hexdigest(),
                 args=json.loads(row["args"]), expected=json.loads(row["expected"]))
            for n, row, line in zip([4, 5], RAW, DOC.splitlines()[3:])]


def plan():
    return dict(profile=examples.PROFILE, script_sha256=examples.SCRIPT, cases=cases(), blocked="")


def reply(rows, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": json.dumps({"cases": rows})}}],
            "usage": {"total_tokens": 7, "extra": "redacted"}}


class ExtractionTests(unittest.TestCase):
    def test_anchors_are_authoritative_for_different_formats(self):
        extracted = examples.criteria(DOC)
        self.assertEqual([r["line"] for r in extracted], [4, 5])
        self.assertEqual(extracted[0]["text"], cases()[0]["label"])
        self.assertEqual(extracted[1]["text_sha256"], cases()[1]["text_sha256"])
        self.assertEqual([r["id"] for r in examples.criteria("背景\n## 验收\n1. 第一项\n- 第二项\n## 备注\n正文")],
                         ["AC-L3", "AC-L4"])
        self.assertEqual(examples.criteria("## 需求\n- 其他\n> AC-05 引用"), [])
        for extra in ("AC-01 重复编号", "AC-02", "AC-03", "AC_12 编号异常"):
            with self.assertRaises(PlatformError):
                examples.criteria(DOC + "\n" + extra)

    def test_executable_declaration_excludes_fences_and_workflow_notes(self):
        for header in ("## 验收标准", "验收条件：", "## 业务验收", "## 验收用例", "## Acceptance criteria",
                       "## Acceptance Tests", "## test cases"):
            source = header + "\n- [x] AC-02 第一项\n- [ ] 未完成"
            self.assertTrue(examples.declared(source))
            self.assertEqual([r["id"] for r in examples.criteria(source)], ["AC-02", "AC-L3"])
            with self.assertRaises(PlatformError):
                examples.criteria(header + "\n> 仅有引用")
            self.assertTrue(examples.declared(header + "\n> 仅有引用"))
        for optional in ("## 验收\n- 运营人员复核", "AC-01 人工核对", "修改 service.py",
                         "> ## 验收标准\n- 备注", "## 验收\n- 复核\n~~~\n参考 service.py\n~~~",
                         "AC-02 线下复核\n> 例如 changed(n)"):
            self.assertFalse(examples.declared(optional))
        for declared in ("## 验收\n- 执行calculate(n)", "AC-01 对service.py核对", "AC-02\n使用 ready()"):
            self.assertTrue(examples.declared(declared))

    @patch("rdplatform.model_transport.chat")
    def test_model_catalog_and_usage(self, chat):
        chat.return_value = reply(RAW)
        output, usage = examples.generate(MODEL, DOC, REPOS, nullcontext)
        self.assertEqual(output, cases())
        self.assertEqual(usage, {"total_tokens": 7})
        self.assertIs(chat.call_args.kwargs["authorize"], nullcontext)
        self.assertNotIn("AC-99", chat.call_args.args[1]["messages"][-1]["content"])
        self.assertNotIn("AC-88", chat.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(examples.validate(DOC, REPOS, output), output)

    @patch("rdplatform.model_transport.chat")
    def test_no_cloud_or_unauthorized_fallback(self, chat):
        for model in [None, dict(MODEL, provider="chat"), dict(MODEL, id="external"),
                      dict(MODEL, base_url="https://host.invalid"), dict(MODEL, runtime="custom")]:
            with self.assertRaises(PlatformError):
                examples.generate(model, DOC, REPOS, nullcontext)
        with self.assertRaises(PlatformError):
            examples.generate(MODEL, DOC, REPOS, None)
        chat.assert_not_called()
        chat.side_effect = OSError("internal path")
        with self.assertRaises(PlatformError) as error:
            examples.generate(MODEL, DOC, REPOS, nullcontext)
        self.assertNotIn("internal path", str(error.exception))
        chat.assert_called_once()

    @patch("rdplatform.model_transport.chat")
    def test_malformed_or_partial_model_reply_never_fills_missing_cases(self, chat):
        for answer in [reply(RAW, "length"), {}, reply(RAW[:1]), reply([RAW[0], RAW[0]]), reply(RAW[::-1]),
                       reply([RAW[0], dict(RAW[1], repo="private")]),
                       reply([RAW[0], dict(RAW[1], expected='{"n":1,"n":2}')]),
                       reply([RAW[0], dict(RAW[1], expected="NaN")]),
                       reply([RAW[0], dict(RAW[1], args="not_json")])]:
            chat.return_value = answer
            with self.assertRaises(PlatformError):
                examples.generate(MODEL, DOC, REPOS, nullcontext)

    def test_modified_line_meta_unknown_repo_unsafe_identifiers_and_non_json(self):
        for field, value in [("id", "AC-03"), ("line", True), ("line", 3), ("label", "rewrite"),
                             ("text_sha256", "0"*64), ("repo", "other"), ("repo", "../alerts"),
                             ("function", "__builtins__"), ("function", "a.b"), ("function", "import"),
                             ("args", {}), ("args", [b"a"]), ("args", [float("inf")]), ("expected", (1, 2)),
                             ("args", ["x"*100000]), ("expected", {1: "x"}), ("path", "other.py")]:
            changed = cases()
            changed[0][field] = value
            with self.subTest(field=field), self.assertRaises(PlatformError):
                examples.validate(DOC, REPOS, changed)
        with self.assertRaises(PlatformError):
            examples.validate(DOC, REPOS, cases()[:1])

    def test_only_declared_functions_with_simple_data_processing(self):
        examples.check_source("def twice(n):\n    return max(0, n * 2) // 3")
        for invalid in ["import os", "def _hidden(n): return n", "def f(n): return n.__class__",
                        'def f(n): return eval(n)', "def f(n): return n ** 10", "print('ok')",
                        "def f(: pass", "def f(n): return 1\ndef f(n): return 2"]:
            with self.subTest(invalid=invalid), self.assertRaises(PlatformError):
                examples.check_source(invalid)

    def test_bad_execution_evidence_does_not_pass(self):
        with TemporaryDirectory() as tmp:
            tracked = Mock()
            for bad in [dict(script_sha256="0"*64), dict(profile="unknown"), dict(blocked="unsupported"),
                        dict(cases=[]), dict(cases=[cases()[0]]*2)]:
                with self.assertRaises(PlatformError):
                    examples.execute(tracked, Path(tmp), {**plan(), **bad})
            tracked.check_snapshot.assert_not_called()
            for code, output in [(1, "ok ok\n"), (0, "ok\n"), (0, "ok ok ok\n"), (0, "marker\nok ok\n")]:
                tracked.check_snapshot.return_value = code, output, 5
                with self.assertRaises(PlatformError):
                    examples.execute(tracked, Path(tmp), plan())
            self.assertTrue(tracked.check_snapshot.call_args.kwargs["isolated"])
            self.assertFalse(list(Path(tmp).iterdir()))


@unittest.skipUnless(checks.isolation_available(), "requires isolated Python check runner")
class ExecutionTests(unittest.TestCase):
    def run_cases(self, first, second, policy=None):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "fixture"
            tracked = TrackedDelivery({}, root.parent / "locks")
            for repo, code in zip(REPOS, (first, second)):
                (root / repo).mkdir(parents=True)
                (root / repo / "service.py").write_text(managed_template.STARTER_FILES["service.py"] + "\n" + code)
            policy = policy or plan()
            before = deepcopy(policy)
            result = examples.execute(tracked, root, policy)
            self.assertEqual(before, policy)
            self.assertEqual([r["id"] for r in result["results"]], ["AC-01", "AC-02"])
            return result["results"]

    def test_comparison_is_nested_and_type_strict(self):
        result = self.run_cases("def enabled(n): return 1", "def format_data(n): return {'n':True}")
        self.assertEqual([r["passed"] for r in result], [False, False])
        result = self.run_cases("def enabled(n): return n >= 5", "def format_data(n): return {'n':n}")
        self.assertEqual([r["passed"] for r in result], [True, True])

        result = self.run_cases("def enabled(n): return True", "def format_data(n): return {'n':1.0}")
        self.assertEqual([r["passed"] for r in result], [True, True])

    def test_missing_method_and_unknown_output_are_not_exposed(self):
        result = self.run_cases("", "def format_data(n): return 'candidate-output'")
        self.assertIn("缺少", result[0]["detail"])
        self.assertFalse(result[1]["passed"])
        self.assertNotIn("candidate-output", str(result))
