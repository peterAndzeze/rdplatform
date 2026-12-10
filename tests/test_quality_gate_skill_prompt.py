import unittest
from unittest.mock import patch

from rdplatform import managed_development


class QualityGateSkillPromptTest(unittest.TestCase):
    def setUp(self):
        self.model = {"kind": "local", "runtime": "managed-qwen", "model": "Qwen-test", "url": "http://127.0.0.1:8795/v1"}
        self.old = 'return {"reference": reference, "quantity": quantity}'
        self.new = 'return {"reference": reference, "quantity": quantity, "channel": "orders"}'
        self.path = "service.py"
        self.skill = {"id": "QGS-test", "version": 1, "strategy": "scoped-quality-findings-v1"}
        self.requirement = {
            "source": f"## orders\n> 最终验收：在 service.py 中精确替换 `{self.old}` 为 `{self.new}`。\n",
            "repository": "orders", "delivery_repositories": ["orders", "inventory"],
            "quality_gate_feedback": {"gate": "QG-test", "group": "CG-test",
                                      "findings": [{"rule": "unreviewed-delivery-placeholder", "repo": "orders",
                                                    "path": self.path}]},
        }
        self.files = {self.path: "def receipt(reference, quantity):\n    " + self.old + "\n"}

    def test_constrain_to_unique_approved_final_replacement(self):
        result = managed_development._approved_quality_replacement(self.requirement, self.files)
        self.assertEqual(result, {"path": self.path, "old": self.old, "new": self.new})

    def test_no_constraint_for_multiple_sources_or_out_of_scope_finding(self):
        repeated = {self.path: self.files[self.path] * 2}
        self.assertIsNone(managed_development._approved_quality_replacement(self.requirement, repeated))
        self.assertIsNone(managed_development._approved_quality_replacement(self.requirement, {"checks.py": self.old}))
        wrong_repo = {**self.requirement, "repository": "inventory"}
        self.assertIsNone(managed_development._approved_quality_replacement(wrong_repo, self.files))
        conflicting = {**self.requirement, "source": self.requirement["source"] * 2}
        self.assertIsNone(managed_development._approved_quality_replacement(conflicting, self.files))

    def test_ordinary_prompt_keeps_existing_schema(self):
        with (patch.object(managed_development, "is_local", return_value=True),
              patch.object(managed_development.model_transport, "chat") as chat,
              patch.object(managed_development.development, "_local_repair_response", return_value=({}, {}))):
            managed_development.propose_quality(self.model, self.requirement, "same-base", self.files)
            _, payload = chat.call_args.args
            edits = payload["response_format"]["json_schema"]["schema"]["properties"]["edits"]["items"]["properties"]
            self.assertNotIn("enum", edits["new"])
            self.assertEqual(payload["max_tokens"], 2400)

    def test_candidate_still_calls_qwen_under_same_budget(self):
        with (patch.object(managed_development, "is_local", return_value=True),
              patch.object(managed_development.model_transport, "chat") as chat,
              patch.object(managed_development.development, "_local_repair_response", return_value=({}, {}))):
            managed_development.propose_quality(self.model, self.requirement, "same-base", self.files, skill=self.skill)
            _, payload = chat.call_args.args
            edits = payload["response_format"]["json_schema"]["schema"]["properties"]["edits"]["items"]["properties"]
            self.assertEqual(edits["old"]["enum"], [self.old])
            self.assertEqual(edits["new"]["enum"], [self.new])
            self.assertEqual(payload["max_tokens"], 2400)
