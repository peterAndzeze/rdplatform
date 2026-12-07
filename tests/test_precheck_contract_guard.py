import json
import unittest
from unittest.mock import Mock, patch

from rdplatform import model_transport, models, precheck_contract_guard as contracts
from rdplatform.domain import PlatformError


MODEL = {"id": "local-qwen", "provider": "local", "runtime": "managed-qwen",
         "model": models.QWEN_MODEL, "base_url": "http://127.0.0.1:8795/v1"}
PATH, BASE = "receipt_audit.py", "1" * 40
FEEDBACK = {"base": BASE, "draft_commit": "2" * 40, "request": "old-qwen", "suite": "fixed", "check_sha256": "b" * 64}
SOURCE = '''import re
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

def summarize(receipts):
    for receipt in receipts:
        if not isinstance(receipt, dict):
            raise ValueError("each receipt must be an object")
        repo = receipt.get("repo")
        commit = receipt.get("commit")
        if not isinstance(repo, str) or not repo.strip():
            raise ValueError("receipt must have a nonblank repo")
        if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
            raise ValueError("receipt must have a full lowercase Git commit SHA")
    return len(receipts)
'''
NULL = ("In `receipt_audit.summarize`, reject all-zero Git object `commit` for 40 or 64 digits with "
        "`ValueError`. Keep leading zero hashes, normal SHA checks and legacy behavior.")
ALIAS = ("In `receipt_audit.summarize`, when `input` is `git_archive`, validate `repo`. "
         "Alias characters are lowercase ASCII letters, digits and hyphens. The first character is a lowercase letter or "
         "digit, total length 1 to 64. Report `repo` in `ValueError`. Legacy receipts without `input` keep the nonblank rule.")
NUMBER = ("For `receipt_audit.summarize`, records whose `input` is `git_archive` must provide `threshold` as a "
          "nonnegative integer, reject other values with `ValueError` mentioning `threshold`. "
          "Legacy receipts without `input` remain compatible.")


class ContractGuardTests(unittest.TestCase):
    def execute(self, requirement):
        option, = contracts.offers(PATH, SOURCE, requirement)
        namespace = {}
        exec(option.updated, namespace)
        return option.updated, namespace["summarize"]

    def test_null_condition_keeps_existing_checks_and_leading_zeros(self):
        updated, audit = self.execute(NULL)
        self.assertIn(SOURCE.splitlines()[11], updated)
        for width in (40, 64):
            self.assertEqual(audit([{"repo": "legal", "commit": "0" * (width - 1) + "1"}]), 1)
            with self.assertRaisesRegex(ValueError, r"\bcommit\b"):
                audit([{"repo": "legal", "commit": "0" * width}])

    def test_scoped_rule_keeps_legacy_and_rejects_native_edges(self):
        updated, audit = self.execute(ALIAS)
        record = {"repo": "历史/A B", "commit": "1" * 40}
        self.assertIn('raise ValueError("receipt must have a nonblank repo")', updated)
        self.assertEqual(audit([record]), 1)
        self.assertEqual(audit([{**record, "input": "git_archive", "repo": "r" * 64}]), 1)
        for invalid in ("历史/A B", "r" * 65, "a\n", "-a"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, r"\brepo\b"):
                audit([{**record, "input": "git_archive", "repo": invalid}])

    def test_required_field_with_only_native_marker_cannot_use_generic_retry(self):
        self.assertEqual(contracts.offers(PATH, SOURCE, NUMBER), ())
        with patch.object(model_transport, "chat") as chat, \
             patch.object(contracts.precheck_complete_region, "propose") as generic:
            with self.assertRaisesRegex(PlatformError, "旧回执") as failure:
                contracts.propose(MODEL, {"source": NUMBER, "precheck_feedback": FEEDBACK},
                                  BASE, {PATH: SOURCE}, verify=Mock())
        self.assertEqual(failure.exception.status, 409)
        chat.assert_not_called()
        generic.assert_not_called()

    def test_explicit_chinese_scope_and_presence_are_rejected(self):
        text = ("对于 `input` 明确等于 `git_archive` 的记录，`receipt_audit.summarize` "
                "必须要求存在 `threshold`，而且必须是非负整数。出现错误时抛 `ValueError`。"
                "未声明 `input` 的旧回执允许省略。")
        self.assertEqual(contracts.offers(PATH, SOURCE, text), ())
        with self.assertRaisesRegex(PlatformError, "旧回执"):
            contracts.require_compatible(text)
        contracts.require_compatible(text.replace("明确等于", "不等于"))
        contracts.require_compatible(text.replace("必须要求存在", "不要求存在"))

    def test_native_upper_bound_preserves_optional_field_legacy_and_inclusive_edge(self):
        source = SOURCE.replace("    return len(receipts)", (
            '        if "output_bytes" in receipt:\n'
            '            size = receipt["output_bytes"]\n'
            '            if type(size) is not int or size < 0:\n'
            '                raise ValueError("invalid output_bytes")\n'
            '    return len(receipts)'
        ))
        text = ("In `receipt_audit.summarize`, when `input` is `git_archive`, `output_bytes` must not exceed 36,000. "
                "Report `output_bytes` in `ValueError`. Preserve the existing check of `output` and count. "
                "Omitted values and legacy receipts without `input` stay accepted.")
        option, = contracts.offers(PATH, source, text)
        self.assertEqual(option.updated.replace(option.added, "", 1), source)
        namespace = {}
        exec(option.updated, namespace)
        audit = namespace["summarize"]
        old = {"repo": "r", "commit": "1" * 40}
        native = {**old, "input": "git_archive"}
        self.assertEqual(audit([native, {**native, "output_bytes": 36000}, {**old, "output_bytes": 36001}]), 3)
        with self.assertRaisesRegex(ValueError, r"\boutput_bytes\b"):
            audit([{**native, "output_bytes": 36001}])
        with self.assertRaisesRegex(ValueError, r"\boutput_bytes\b"):
            audit([{**old, "output_bytes": True}])
        invalid = source.replace("type(size) is not int or size < 0", "size is None")
        self.assertEqual(contracts.offers(PATH, invalid, text), ())

    def test_ambiguous_scope_or_shadowed_regexp_has_no_mechanical_offer(self):
        self.assertEqual(contracts.offers(PATH, SOURCE, ALIAS.replace("`git_archive`", "`remote`")), ())
        self.assertEqual(contracts.offers(PATH, SOURCE.replace("    for receipt", "    re = None\n    for receipt"), ALIAS), ())
        self.assertEqual(contracts.offers(PATH, SOURCE, NUMBER.replace("must provide", "may omit")), ())

    def test_model_choice_and_review_respect_fixed_budget_and_check(self):
        verify = Mock(return_value={"returncode": 0, "output": "ok", "suite": "fixed"})
        sessions = []

        def respond(model, body, **_):
            schema = body["response_format"]["json_schema"]
            self.assertEqual((model, body["max_tokens"]), (MODEL, 1100))
            sessions.append(schema["name"])
            allowed = schema["schema"]["properties"].get("operation")
            result = {"operation": allowed["enum"][0]} if allowed else {"verdict": "accept", "reason": "preserves legacy"}
            return {"id": f"qwen-{len(sessions)}", "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]}

        with patch.object(model_transport, "chat", side_effect=respond):
            patch_value, receipt = contracts.propose(MODEL, {"source": ALIAS, "precheck_feedback": FEEDBACK},
                                                    BASE, {PATH: SOURCE}, verify=verify)
        verify.assert_called_once_with(patch_value)
        self.assertEqual(sessions, ["precheck_contract_operation", "precheck_review"])
        self.assertEqual([row["purpose"] for row in receipt["precheck_attempts"]], ["proposal", "review"])
