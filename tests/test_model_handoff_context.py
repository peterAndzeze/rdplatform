import json
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

from rdplatform import development
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform


MODEL = {"provider": "local", "runtime": "managed-qwen", "model": "fixture",
         "base_url": "http://127.0.0.1:8795/v1"}
BASE = "b" * 40
PREDECESSOR = "a" * 40
ANCHOR = "UTF8_RECEIPT_LABEL"
LABEL = "回执逐字保留 UTF-8 和全角逗号，旧账本格式不变。📦"
CONTRACT = f'{ANCHOR} = "{LABEL}"\r\n'
FILLER = "# 旧版背景记录暂供对比，仅在归档保留。\r\n" * 470
CURRENT = {"receipt.py": "def description():\n    return 'old'\n"}
REPLY = {"id": "fixture-local-qwen", "usage": {"prompt_tokens": 286, "completion_tokens": 20},
         "choices": [{"message": {"content": '{"edits": []}'}}]}


class ModelHandoffContextTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.platform = Platform(directory.name, tracked_repos={})
        self.propose = self.platform.development.propose
        self.requirement = {"id": "REQ-CONTEXT", "version": 2, "repository": "downstream",
            "source": f"AC-03 读取 `upstream:contract.py` 中的 `{ANCHOR}` 作为精确上游证据。",
            "model_handoff": {"checkpoint": "MC-fixture", "continue_repository": "downstream"},
            "checked_dependencies": {"upstream": {"commit": PREDECESSOR,
                "files": {"contract.py": FILLER + CONTRACT, "not-referenced.py": "do not copy this unrelated file"}}},
            "delivery_repositories": ["upstream", "downstream"]}

    def test_long_chinese_anchor_survives_and_stays_bound_to_predecessor(self):
        saved = deepcopy(self.requirement)
        self.assertGreater(len(FILLER.encode()), development.HANDOFF_INPUT_BYTES)
        with patch.object(development.model_transport, "chat", return_value=REPLY) as chat:
            _, receipt = self.propose(MODEL, self.requirement, BASE, CURRENT)
        body = chat.call_args.args[1]
        sent = body["messages"][1]["content"]
        content = json.loads(sent)
        upstream = content["requirement"]["checked_dependencies"]["upstream"]
        self.assertEqual(upstream["commit"], PREDECESSOR)
        self.assertEqual(upstream["files"], {"contract.py": CONTRACT})
        self.assertCountEqual(upstream["paths"], ["contract.py", "not-referenced.py"])
        self.assertNotIn("do not copy", sent)
        self.assertEqual(content["files"], CURRENT)
        self.assertEqual(content["git_baseline"], BASE)
        self.assertLessEqual(len(sent.encode()), development.HANDOFF_INPUT_BYTES)
        self.assertEqual(receipt["input_tokens"], REPLY["usage"]["prompt_tokens"])
        self.assertEqual(self.requirement, saved)

    def test_duplicate_or_missing_required_anchor_blocks_before_send(self):
        for body in (FILLER + CONTRACT * 2, FILLER + CONTRACT.replace(ANCHOR, "UNRELATED")):
            with self.subTest(matches=body.count(ANCHOR)):
                self.requirement["checked_dependencies"]["upstream"]["files"]["contract.py"] = body
                with patch.object(development.model_transport, "chat") as chat:
                    with self.assertRaises(PlatformError) as failure:
                        self.propose(MODEL, self.requirement, BASE, CURRENT)
                    self.assertEqual(failure.exception.status, 409)
                    chat.assert_not_called()

    def test_qualified_path_outside_original_changed_files_blocks(self):
        self.requirement["source"] = "AC-03 使用 `upstream:private.py` 中的 `PRIVATE_OTHER_VALUE`。"
        with patch.object(development.model_transport, "chat") as chat:
            with self.assertRaises(PlatformError) as failure:
                self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(failure.exception.status, 409)
            chat.assert_not_called()

    def test_ambiguous_bare_path_requires_qualification(self):
        self.requirement["source"] = f"AC-03 使用 `contract.py` 中的 `{ANCHOR}`。"
        self.requirement["checked_dependencies"]["peer"] = {"commit": "c" * 40, "files": {"contract.py": CONTRACT}}
        with patch.object(development.model_transport, "chat") as chat:
            with self.assertRaises(PlatformError) as failure:
                self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(failure.exception.status, 409)
            chat.assert_not_called()

    def test_oversized_required_line_and_required_source_both_block(self):
        with patch.object(development.model_transport, "chat") as chat:
            self.requirement["checked_dependencies"]["upstream"]["files"]["contract.py"] = CONTRACT.replace(
                LABEL, "汉" * 9_000 + LABEL)
            with self.assertRaises(PlatformError) as source:
                self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(source.exception.status, 409)
            self.requirement["checked_dependencies"]["upstream"]["files"]["contract.py"] = FILLER + CONTRACT
            self.requirement["source"] = FILLER + self.requirement["source"]
            with self.assertRaises(PlatformError) as requirement:
                self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(requirement.exception.status, 409)
            chat.assert_not_called()

    def test_required_full_file_cannot_be_replaced_by_a_separate_anchor(self):
        self.requirement["source"] += "\n完整核对 `upstream:contract.py` 冻结内容。"
        with patch.object(development.model_transport, "chat") as chat:
            with self.assertRaises(PlatformError) as failure:
                self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(failure.exception.status, 409)
            chat.assert_not_called()

    def test_final_compacted_json_fits_its_actual_utf8_budget(self):
        with patch.object(development.model_transport, "chat", return_value=REPLY) as chat:
            self.propose(MODEL, self.requirement, BASE, CURRENT)
            serialized = chat.call_args.args[1]["messages"][1]["content"]
            count = len(serialized.encode("utf-8"))
            self.assertGreater(count, len(serialized))
            limit = development.HANDOFF_INPUT_BYTES
            current = CURRENT["receipt.py"] + "a" * (limit - count)
            for length in (limit - 1, limit):
                self.propose(MODEL, self.requirement, BASE, {"receipt.py": current[:len(current) - (limit - length)]})
                serialized = chat.call_args.args[1]["messages"][1]["content"]
                self.assertEqual(len(serialized.encode("utf-8")), length)
                self.assertIn(LABEL, serialized)
            chat.reset_mock()
            with self.assertRaises(PlatformError):
                self.propose(MODEL, self.requirement, BASE, {"receipt.py": current + "a"})
            chat.assert_not_called()

    def test_short_context_uses_unmodified_proposer_payload(self):
        self.requirement["checked_dependencies"]["upstream"]["files"]["contract.py"] = CONTRACT
        with patch.object(development.model_transport, "chat", return_value=REPLY) as chat:
            original = development.propose(MODEL, self.requirement, BASE, CURRENT)
            expected = chat.call_args
            actual = self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(chat.call_args, expected)
            self.assertEqual(actual, original)

    def test_untargeted_long_context_preserves_reference_only_fallback(self):
        self.requirement["source"] = "AC-03 核对本仓回执。"
        with patch.object(development.model_transport, "chat", return_value=REPLY) as chat:
            original = development.propose(MODEL, self.requirement, BASE, CURRENT)
            expected = chat.call_args
            actual = self.propose(MODEL, self.requirement, BASE, CURRENT)
            self.assertEqual(chat.call_args, expected)
            self.assertEqual(actual, original)
