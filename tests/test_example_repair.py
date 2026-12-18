"""Repair proposals use approved examples and target only failed functions."""

from contextlib import nullcontext
import json
from unittest import TestCase
from unittest.mock import patch

from rdplatform import business_repair, development
from rdplatform.domain import PlatformError


SOURCE = """def untouched(x):
    return "private-marker"


def count(n):
    return n // 3


def sibling():
    return 19
"""


class ExampleRepair(TestCase):
    def setUp(self):
        self.model = dict(id="local-qwen", provider="local", base_url="http://127.0.0.1:12345/v1",
                          runtime="managed-qwen", model="local")
        self.requirement = {"repository": "test", "source": "## test\n纸箱容量为三件\n## other\nother project",
                            "checked_dependencies": {"upstream": "unapproved"},
                            "repair": {"suite": "reviewed-examples/v1", "output": "AC-01 判定结果错误"}}
        self.failure = {"suite": "reviewed-examples/v1", "failed_ids": ["AC-01", "AC-03"],
                        "cases": [
                            dict(id="AC-01", repo="test", function="count", label="按三件分箱", args=[7], expected=3),
                            dict(id="AC-02", repo="test", function="count", label="整箱", args=[3], expected=1),
                            dict(id="AC-03", repo="elsewhere", function="discount", label="other-case", args=[2], expected=0),
                            dict(id="AC-04", repo="test", function="sibling", label="other-feature", args=[], expected=19)]}
        transport = patch("rdplatform.model_transport.chat")
        self.mock = transport.start()
        self.addCleanup(transport.stop)

    def propose(self, response, source=SOURCE):
        self.mock.return_value = dict(id="proposal", usage=dict(prompt_tokens=9, completion_tokens=4),
                                      choices=[dict(message=dict(content=json.dumps({"replacement": response})))])
        return business_repair.propose(self.model, self.requirement, {"service.py": source, "more.py": "secret-file"},
                                       {}, nullcontext, failure=self.failure)

    def test_scoped_single_function_and_passing_examples(self):
        expected = "def count(n):\n    return (n + 2) // 3"
        proposal, receipt = self.propose(expected)
        edit, = proposal["edits"]
        self.assertEqual(edit["path"], "service.py")
        self.assertEqual(SOURCE.replace(edit["old"], edit["new"]), SOURCE.replace("n // 3", "(n + 2) // 3"))
        self.assertEqual(receipt["output_tokens"], 4)
        prompt = self.mock.call_args.args[1]["messages"][-1]["content"]
        for text in ("private-marker", "other-feature", "other-case", "secret-file", "unapproved", "other project"):
            self.assertNotIn(text, prompt)
        for text in ("AC-01", "AC-02", "按三件分箱", "纸箱容量为三件", "def count(n)", "判定结果错误"):
            self.assertIn(text, prompt)
        self.assertEqual(self.mock.call_args.kwargs["authorize"], nullcontext)

    def test_missing_and_multiple_functions_are_added_or_replaced_together(self):
        self.failure["failed_ids"].append("AC-04")
        old = SOURCE.split("def sibling")[0]
        proposal, _ = self.propose("def sibling():\n    return 19\n\ndef count(n):\n    return (n + 2) // 3", old)
        edit, = proposal["edits"]
        self.assertEqual(old.replace(edit["old"],edit["new"]), SOURCE.replace("n // 3", "(n + 2) // 3"))

    def test_unrelated_edits_signature_change_and_top_level_effects_are_blocked(self):
        for text in ("def untouched(x):\n    return 19", "def count(m):\n    return m", "def count(n):\n    import os",
                     "def count(n):\n    return n\nprint(42)", "def count(n):\n    return n.__class__",
                     "@other\ndef count(n):\n    return n", "def count(n):\n    return n // 3",
                     "def count(n):\n    return n\ndef sibling():\n    return 10", "return 9"):
            with self.subTest(text=text), self.assertRaises(development.RepairPatchError):
                self.propose(text)

    def test_scope_mismatch_and_nonlocal_rejected_before_send(self):
        self.failure["failed_ids"] = ["AC-03"]
        with self.assertRaises(PlatformError):
            self.propose("")
        self.failure["failed_ids"] = ["AC-01"]
        self.model["base_url"] = "https://example.invalid/v1"
        with self.assertRaises(PlatformError):
            self.propose("")
        self.mock.assert_not_called()

    def test_natural_preamble_is_scoped_and_mixed_or_quoted_rules_excluded(self):
        self.requirement["source"] = """# 商品
纸箱容量为三件，零头单独装箱。储存服务按天计费。
纸箱与储存不得混入同一句。
> 纸箱的旧例
```
纸箱的代码示例
```
## 验收标准
- 纸箱七件分三箱。
- 储存十天三元。
"""
        self.failure["cases"][0]["label"] = "纸箱七件分三箱"
        self.failure["cases"][2]["label"] = "储存十天三元"
        self.propose("def count(n):\n    return (n + 2) // 3")
        payload = json.loads(self.mock.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(payload["rule"], "纸箱容量为三件，零头单独装箱。")
        self.assertNotIn("储存", str(payload))

    def test_explicit_other_repo_prevents_fallback_to_global_preamble(self):
        self.requirement["source"] = "分箱按三件\n## elsewhere\n分箱合同\n## 验收标准\n分箱测试"
        self.propose("def count(n):\n    return (n + 2) // 3")
        payload = json.loads(self.mock.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(payload["rule"], "")
        self.assertNotIn("合同", str(payload))
        self.assertNotIn("other-feature", str(payload))

    def test_approved_design_uses_assigned_clauses_not_rendered_line_numbers(self):
        from rdplatform import business_gates
        self.requirement["source"] = "## test\n原文第 3–3 行\n> 按原始设计排版"
        self.failure["cases"][0]["line"] = 5
        design = {"tasks": [{"repo": "test", "items": ["rule", "example"]},
                             {"repo": "other", "items": ["foreign"]}],
                  "clauses": [
                      dict(id="rule", repos=["test"], text="一箱容纳三件。", start_line=3, end_line=3,
                           note="有余数另开一箱。"),
                      dict(id="example", repos=["test"], text="单独列出的示例", start_line=5, end_line=5),
                      dict(id="foreign", repos=["other"], text="未授权内容", start_line=4, end_line=4)]}
        self.failure["design_rules"] = business_gates.design_rules(design, self.failure["cases"])
        self.propose("def count(n):\n    return (n + 2) // 3")
        payload = json.loads(self.mock.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(payload["rule"], "一箱容纳三件。\n有余数另开一箱。")
        self.assertNotIn("未授权内容", str(payload))
        self.assertNotIn("原文第", str(payload))
