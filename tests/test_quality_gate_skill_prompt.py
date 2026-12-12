import json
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

    def test_v2_sends_only_reviewed_anchor_to_same_qwen_budget_and_preserves_public_scope(self):
        def captured(requirement, files, **strategy):
            with (patch.object(managed_development, "is_local", return_value=True),
                  patch.object(managed_development.model_transport, "chat") as chat,
                  patch.object(managed_development.development, "_local_repair_response", return_value=({}, {}))):
                managed_development.propose_quality(self.model, requirement, "same-base", files, **strategy)
                return chat.call_args.args[1]

        skill = {**self.skill, "version": 2, "strategy": "scoped-quality-findings-v2"}
        note = f"最终验收：在 {self.path} 中精确替换 `{self.old}` 为 `{self.new}`。"
        requirement = {**self.requirement, "source": self.requirement["source"] + "\n不要把首轮讨论重复发给模型。",
                       "checked_dependencies": {"inventory": {"files": {"service.py": "upstream code not needed"}}}}
        ordinary = captured(requirement, self.files)
        candidate = captured(requirement, self.files, skill=skill, approved_note=note)
        sent = json.loads(candidate["messages"][-1]["content"])
        self.assertEqual(candidate["max_tokens"], ordinary["max_tokens"])
        self.assertEqual(sent["files"], {self.path: self.old})
        self.assertEqual(sent["requirement"]["quality_gate_feedback"], requirement["quality_gate_feedback"])
        self.assertEqual(sent["quality_repair_skill"], {**skill, "mode": "approved_replacement"})
        self.assertNotIn("checked_dependencies", sent["requirement"])
        self.assertLess(len(candidate["messages"][-1]["content"]), len(ordinary["messages"][-1]["content"]))
        self.assertEqual(captured(requirement, self.files, skill=skill), ordinary)

    def test_review_notes_are_from_single_adopted_clause_in_approved_plan(self):
        plan = {"status": "approved", "clauses": [
            {"id": "p1", "repos": ["orders"], "note": "approved order"},
            {"id": "p2", "repos": ["inventory"], "note": "approved inventory"},
        ], "tasks": [{"repo": "orders", "items": ["p1"]}, {"repo": "inventory", "items": ["p1", "p2"]}]}
        self.assertEqual(managed_development.approved_quality_notes(plan), {"orders": "approved order"})
        self.assertEqual(managed_development.approved_quality_notes({**plan, "status": "draft"}), {})
