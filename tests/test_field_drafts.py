import json
import unittest
from unittest.mock import patch

from rdplatform import field_drafts, development
from rdplatform.domain import PlatformError


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.base = "b"*40
        self.model = {"provider": "local", "runtime": "managed-qwen", "model": "qwen",
                      "base_url": "http://127.0.0.1:8795/v1"}
        self.plan = {"status": "approved", "sha256": "a"*64, "requirement": "R", "version": 1,
                     "tasks": [{"repo": "a", "baseline": self.base, "items": ["c"]}],
                     "clauses": [{"id": "c", "repos": ["a"], "text": "回执新增 value 和 delta。只修改 a.py 中的 build。"}]}
        self.req = {"repository": "a", "id": "R", "version": 1, "source": "设计摘要 " + self.plan["sha256"]}
        self.files = {"a.py": 'def build(n: int):\n    return {"old": n + 1}\n'}

    def propose(self, result):
        response = {"id": "r", "choices": [{"message": {"content": json.dumps(result)}, "finish_reason": "stop"}]}
        with patch.object(development.model_transport, "chat", return_value=response):
            return field_drafts.propose(self.model, self.req, self.base, self.files, plan=self.plan)

    def test_preserves_original_fields_and_only_appends_model_expressions(self):
        patch_set, receipt = self.propose({"value": "abs(n)", "delta": "-n"})
        edit, = patch_set["edits"]
        self.assertEqual(edit, {"path": "a.py", "old": '{"old": n + 1}',
                                "new": '{"old": n + 1, "value": abs(n), "delta": -n}'})
        self.assertEqual(receipt["request"], "r")

    def test_refuses_extra_field_unknown_name_or_non_expression(self):
        for result in ({"old": "n", "value": "n", "delta": "n"}, {"value": "n", "delta": "value"},
                       {"value": "n", "delta": "n.real"}, {"value": "n"}):
            with self.subTest(result=result), self.assertRaises(PlatformError):
                self.propose(result)

    def test_no_inference_on_changed_scope_or_repair(self):
        with patch.object(development.model_transport, "chat", side_effect=AssertionError):
            for plan, req, model in ((dict(self.plan, status="draft"), self.req, self.model),
                                     (self.plan, dict(self.req, repair={"attempt": 1}), self.model),
                                     (self.plan, self.req, dict(self.model, provider="chat")),
                                     (self.plan, dict(self.req, id="stale"), self.model),
                                     (dict(self.plan, tasks=[]), self.req, self.model)):
                with self.assertRaises(PlatformError):
                    field_drafts.propose(model, req, self.base, self.files, plan=plan)
            with self.assertRaises(PlatformError):
                field_drafts.propose(self.model, self.req, "c"*40, self.files, plan=self.plan)

    def test_integer_draft_cannot_use_the_reference_number_as_a_quantity(self):
        self.files["a.py"] = self.files["a.py"].replace("n: int", "ref: str, n: int")
        with self.assertRaises(PlatformError):
            self.propose({"value": "abs(ref)", "delta": "n"})
        self.files["a.py"] = self.files["a.py"].replace("n: int", "n: str")
        with patch.object(development.model_transport, "chat", side_effect=AssertionError):
            with self.assertRaises(PlatformError):
                field_drafts.propose(self.model, self.req, self.base, self.files, plan=self.plan)
