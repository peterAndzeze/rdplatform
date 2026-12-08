import json
import unittest
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rdplatform import development, model_transport, precheck_experiment, precheck_profiles
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform
from tests import test_precheck_repair as structured_fixture


MODEL = {"provider": "local", "id": "local-qwen", "runtime": "managed-qwen", "model": "fixture",
         "base_url": "http://127.0.0.1:8795/v1"}
REQUIREMENT = {"source": "Repair the confirmed failure.", "precheck_feedback": {
    "request": "old-request", "suite": "fixed", "check_sha256": "a" * 64, "draft_commit": "b" * 40,
}}
FILES = {"audit.py": "print('old')\n"}
PATCH = {"edits": [{"path": "audit.py", "old": "'old'", "new": "'new'"}]}


def receipt(identifier):
    return {"request": identifier, "finish_reason": "stop", "output_tokens": 22}


class PrecheckProfileTests(unittest.TestCase):
    def test_enabling_catalog_keeps_active_runtime_baseline_and_uses_a_bounded_control(self):
        disabled = development.Development(None, {})
        enabled = development.Development(None, {}, precheck_strategies=precheck_profiles.builtin())
        base = {"strategy": "baseline", "protocol_sha256": disabled.precheck_manifest["baseline"]}
        self.assertEqual(enabled.precheck_manifest["baseline"], base["protocol_sha256"])
        self.assertIsNone(enabled.precheck_adapter(base))
        self.assertIs(enabled.precheck_evaluation_adapter(base), precheck_profiles.ordinary)
        self.assertTrue(precheck_experiment.supports_evaluation(enabled.precheck_strategies["structured-v2"][1]))
        self.assertNotIn("structured-v2", disabled.precheck_manifest)

    def test_platform_structured_execution_marks_real_strategy_without_changing_its_pin(self):
        strategies = precheck_profiles.builtin()
        strategy = precheck_profiles.STRUCTURED
        protocol, original = strategies[strategy]
        reply = structured_fixture.response("structured-proposal", [{"line": 6, "remove": 1, "code": "return value"}])
        review = structured_fixture.response("structured-review", [])
        review["choices"][0]["message"]["content"] = json.dumps({"verdict": "accept", "reason": "verified"})
        verify = Mock(return_value={"returncode": 0, "output": "OK", "suite": "report precheck"})
        with TemporaryDirectory() as data, patch.object(model_transport, "chat", side_effect=[reply, review]) as chat:
            platform = Platform(data, tracked_repos={}, precheck_strategies=strategies)
            adapter = platform.development.precheck_adapter({"strategy": strategy, "protocol_sha256": protocol})
            self.assertTrue(precheck_experiment.supports_evaluation(adapter))
            proposal, proof = adapter(structured_fixture.MODEL, structured_fixture.REQUIREMENT, structured_fixture.BASE,
                                      {structured_fixture.PATH: structured_fixture.DRAFT}, max_tokens=740, verify=verify)
            self.assertEqual(platform.development.precheck_manifest[strategy], protocol)

        self.assertIs(strategies[strategy][1], original)
        self.assertEqual(proof["precheck_strategy"], strategy)
        self.assertEqual([item["request"] for item in proof["precheck_attempts"]], ["structured-proposal", "structured-review"])
        self.assertEqual([call.args[1]["max_tokens"] for call in chat.call_args_list], [740, 740])
        verify.assert_called_once_with(proposal)

    def test_same_named_custom_adapter_keeps_its_receipts_and_permitted_budget(self):
        strategy = precheck_profiles.STRUCTURED
        protocol = precheck_profiles.builtin()[strategy][0]
        fake = Mock(return_value=(PATCH, {"request": "custom-proposal", "precheck_strategy": "baseline"}))
        with TemporaryDirectory() as data:
            platform = Platform(data, tracked_repos={}, precheck_strategies={strategy: (protocol, fake)})
            adapter = platform.development.precheck_adapter({"strategy": strategy, "protocol_sha256": protocol})
            self.assertIs(adapter, fake)
            self.assertEqual(adapter(MODEL, REQUIREMENT, "a" * 40, FILES)[1]["precheck_strategy"], "baseline")

    def test_two_ordinary_proposals_share_frozen_inputs_when_first_check_fails(self):
        secret = "private-value-in-traceback"
        output = (f'FAIL: test_example (tests.Check.test_example)\nTraceback (most recent call last):\n'
                  f'  File "/isolated/source/audit.py", line 1, in validate\n    {secret}\nAssertionError: {secret}\n')
        failed = {"returncode": 1, "output": output, "suite": "fixed"}
        original = {**REQUIREMENT, "precheck_feedback": {**REQUIREMENT["precheck_feedback"], "cases": ["test_previous"],
            "draft": [{"path": "audit.py", "replacement": "rejected draft excerpt"}]}}
        frozen = deepcopy(original)
        with patch.object(development, "propose", side_effect=[(PATCH, receipt("first")), (PATCH, receipt("second"))]) as draft:
            with self.assertRaises(development.RepairPatchError) as rejected:
                precheck_profiles.ordinary(MODEL, original, "1" * 40, FILES, max_tokens=1100,
                                           authorize=None, verify=lambda _patch: failed)
        attempts = rejected.exception.model_receipt["precheck_attempts"]
        self.assertEqual([row["status"] for row in attempts], ["check_failed", "check_failed"])
        first, second = draft.call_args_list
        self.assertEqual(original, frozen)
        self.assertEqual(first.args[1], frozen)
        self.assertEqual(second.args[1], {**original, "precheck_feedback": {
            **REQUIREMENT["precheck_feedback"], "cases": ["test_previous"],
        }})
        self.assertEqual((first.args[0], first.args[2:]), (second.args[0], second.args[2:]))
        self.assertEqual([call.kwargs["max_tokens"] for call in (first, second)], [1100, 1100])
        reason = second.kwargs["precheck_rejection"]
        self.assertEqual(reason, {"kind": "protected_precheck", "error_type": "AssertionError",
                                 "cases": ["test_example"], "path": "audit.py", "line": 1})
        self.assertNotIn(secret, json.dumps(second.args[1]) + json.dumps(reason))
        self.assertEqual(rejected.exception.model_receipt["request"], "second")

    def test_bounded_retry_corrects_verified_six_hundred_byte_no_op_without_copying_draft_excerpt(self):
        excerpt = "#" * 599 + "\n"
        source = excerpt + FILES["audit.py"]
        requirement = {**REQUIREMENT, "precheck_feedback": {**REQUIREMENT["precheck_feedback"],
            "draft": [{"path": "audit.py", "replacement": excerpt}]}}
        copied = {"edits": [{"path": "audit.py", "old": excerpt, "new": excerpt}]}
        responses = [{"id": request, "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]}
                     for request, value in (("first", copied), ("second", PATCH))]
        with TemporaryDirectory() as target, patch.object(model_transport, "chat", side_effect=responses) as chat:
            root = Path(target)
            (root / "audit.py").write_text(source)
            tracked = Mock()
            tracked.snapshot.return_value = nullcontext(root)
            tracked.original_file.side_effect = lambda _binding, commit, _path, *, maximum: (
                "100644", (source if commit == "b" * 40 else FILES["audit.py"]).encode())
            tracked.check_candidate.return_value = (0, "OK", 1)

            def verify(value):
                _, check = development.preview_precheck_patch(tracked, SimpleNamespace(suite="fixed"), "ws",
                    "run", {"base": "1" * 40, "repo": "repo"}, "b" * 40, ("audit.py",), value, (), Mock(), nullcontext)
                return check

            result, proof = precheck_profiles.ordinary(MODEL, requirement, "1" * 40, {"audit.py": source},
                max_tokens=1100, authorize=None, verify=verify)
        self.assertEqual(result, PATCH)
        self.assertEqual([row["status"] for row in proof["precheck_attempts"]], ["rejected", "checked"])
        self.assertEqual(proof["precheck_input"], REQUIREMENT["precheck_feedback"])
        tracked.commit_candidate.assert_called_once()
        tracked.check_candidate.assert_called_once()
        first, second = (call.args[1] for call in chat.call_args_list)
        first_packet, second_packet = (json.loads(body["messages"][1]["content"]) for body in (first, second))
        self.assertEqual([body["max_tokens"] for body in (first, second)], [1100, 1100])
        self.assertEqual(first["response_format"], second["response_format"])
        self.assertEqual(second_packet["files"], first_packet["files"])
        self.assertEqual(second_packet["requirement"]["precheck_feedback"], REQUIREMENT["precheck_feedback"])
        self.assertEqual(first_packet["requirement"]["precheck_feedback"]["draft"][0]["replacement"], excerpt)
        self.assertEqual(second_packet["precheck_rejection"], {"kind": "empty_edit"})
        self.assertIn("must differ", second["messages"][0]["content"])

    def test_same_old_and_new_outside_authorized_paths_still_rejected_as_invalid(self):
        with TemporaryDirectory() as target:
            root = Path(target)
            (root / "audit.py").write_text(FILES["audit.py"])
            tracked = Mock()
            tracked.snapshot.return_value = nullcontext(root)
            tracked.original_file.return_value = ("100644", FILES["audit.py"].encode())
            edits = {"edits": [{"path": "unapproved.py", "old": "'old'", "new": "'old'"}]}
            with self.assertRaises(development.RepairPatchError) as rejected:
                development.preview_precheck_patch(tracked, SimpleNamespace(suite="fixed"), "ws",
                    "run", {"base": "1" * 40, "repo": "repo"}, "b" * 40, ("audit.py",), edits, (), Mock(), nullcontext)
        self.assertEqual(rejected.exception.diagnostic, {"kind": "invalid_edit"})
        tracked.commit_candidate.assert_not_called()

    def test_non_contract_protected_failure_leaves_the_comparison_unconfirmed(self):
        failed = {"returncode": 2, "output": "AssertionError: test runner aborted", "suite": "fixed"}
        with patch.object(development, "propose", return_value=(PATCH, receipt("first"))) as draft:
            with self.assertRaises(development.RepairPatchError) as unconfirmed:
                precheck_profiles.ordinary(MODEL, REQUIREMENT, "1" * 40, FILES, max_tokens=1100,
                                           authorize=None, verify=lambda _patch: failed)
        draft.assert_called_once()
        self.assertEqual(unconfirmed.exception.diagnostic, {"kind": "protected_precheck"})
        receipt_data = unconfirmed.exception.model_receipt
        self.assertEqual(receipt_data["precheck_input"], REQUIREMENT["precheck_feedback"])
        self.assertEqual(receipt_data["precheck_attempts"], [
            {"ordinal": 1, "purpose": "proposal", "status": "check_failed", **receipt("first")}
        ])

    def test_first_passing_proposal_gets_actual_review_without_counting_a_rework(self):
        response = {"id": "review", "choices": [{"finish_reason": "stop", "message": {"content":
                    '{"verdict":"concern","reason":"Check existing behavior"}'}}], "usage": {"completion_tokens": 20}}
        with patch.object(development, "propose", return_value=(PATCH, receipt("first"))) as draft:
            with patch.object(model_transport, "chat", return_value=response) as chat:
                _, result = precheck_profiles.ordinary(MODEL, REQUIREMENT, "1" * 40, FILES, max_tokens=1100,
                    authorize=None, verify=lambda _patch: {"returncode": 0, "output": "OK"})
        draft.assert_called_once()
        chat.assert_called_once()
        self.assertEqual(chat.call_args.args[1]["max_tokens"], 1100)
        self.assertEqual(chat.call_args.args[1]["response_format"]["json_schema"]["name"], "precheck_review")
        self.assertEqual(result["request"], "first")
        self.assertEqual([row["purpose"] for row in result["precheck_attempts"]], ["proposal", "review"])

    def test_ordinary_keeps_first_proposal_receipt_when_review_times_out(self):
        with patch.object(development, "propose", return_value=(PATCH, receipt("first"))), \
             patch.object(model_transport, "chat", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError) as interrupted:
                precheck_profiles.ordinary(MODEL, REQUIREMENT, "1" * 40, FILES, max_tokens=1100, authorize=None,
                                           verify=lambda _patch: {"returncode": 0, "output": "OK"})
        self.assertEqual(interrupted.exception.model_receipt["precheck_attempts"], [
            {"ordinal": 1, "purpose": "proposal", "status": "checked", **receipt("first")}
        ])

    def test_ordinary_live_prompt_budget_only_changes_for_explicit_bounded_precheck(self):
        response = {"id": "proposal", "choices": [{"finish_reason": "stop", "message": {"content": '{"edits":[]}'}}]}
        with patch.object(model_transport, "chat", return_value=response) as chat:
            development.propose(MODEL, REQUIREMENT, "1" * 40, FILES)
            development.propose(MODEL, REQUIREMENT, "1" * 40, FILES, max_tokens=1100)
        self.assertEqual([call.args[1]["max_tokens"] for call in chat.call_args_list], [2400, 1100])
        for call in chat.call_args_list:
            packet = json.loads(call.args[1]["messages"][1]["content"])
            self.assertNotIn("precheck_rejection", packet)

    def test_retry_feedback_rejects_unbounded_calls(self):
        with patch.object(model_transport, "chat") as chat:
            with self.assertRaises(PlatformError):
                development.propose(MODEL, REQUIREMENT, "1" * 40, FILES, precheck_rejection={"kind": "empty_edit"})
        chat.assert_not_called()

    def test_unsupported_structured_scopes_are_refused_before_enqueue(self):
        tracked = Mock()
        platform = SimpleNamespace(tracked=tracked)
        point = {"paths": ["audit.py", "other.py"], "draft": "b" * 40}
        with self.assertRaises(PlatformError):
            precheck_profiles.require_frozen_scope(platform, None, point, "baseline", precheck_profiles.STRUCTURED)
        tracked.original_file.assert_not_called()

        point["paths"] = ["audit.pyi"]
        for source in (b"\xff", b"# Only a comment\n", b"a = 1\n" * 3000):
            tracked.original_file.return_value = ("100644", source)
            with self.assertRaises(PlatformError):
                precheck_profiles.require_frozen_scope(platform, None, point, precheck_profiles.STRUCTURED)
        tracked.original_file.return_value = ("100644", b"x: int\n")
        precheck_profiles.require_frozen_scope(platform, None, point, precheck_profiles.STRUCTURED)
        tracked.original_file.assert_called_with(None, point["draft"], "audit.pyi", maximum=16_000, local_only=True)

    def test_live_unsupported_scope_uses_local_baseline_and_records_actual_route(self):
        with TemporaryDirectory() as target:
            root = Path(target)
            tracked = Mock()
            paths = ("audit.py", "other.py")
            for path in paths:
                (root / path).write_text("print('old')\n")
            tracked.snapshot.return_value = nullcontext(root)
            tracked.original_file.return_value = ("100644", b"print('old')\n")
            tracked.commit_candidate.return_value = "c" * 40
            tracked.check_candidate.return_value = (0, "OK", 1)
            structured = Mock()
            proposal = Mock(return_value=(PATCH, receipt("live")))
            strategy = precheck_profiles.STRUCTURED
            app = development.Development(tracked, {}, proposal=proposal, precheck_strategies={strategy: ("a" * 64, structured)})
            active = {"strategy": strategy, "protocol_sha256": "a" * 64}
            task = {"repo": "local-repo", "base": "1" * 40}
            with patch.object(app, "_check_scope", return_value=SimpleNamespace(suite="fixed")):
                row, _ = app._develop_repository("workspace", "run", MODEL, REQUIREMENT, task, paths, {}, (),
                                                 Mock(), nullcontext, Mock(), None, precheck_skill=active)
            structured.assert_not_called()
            proposal.assert_called_once()
            self.assertIs(proposal.call_args.kwargs["authorize"], nullcontext)
            self.assertEqual((row["precheck_strategy"], row["destination"], row["commit"]), ("baseline", "local", "c" * 40))
