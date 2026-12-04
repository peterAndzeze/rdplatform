import json
import unittest
from unittest.mock import Mock, patch

from rdplatform import model_transport, models
from rdplatform.domain import PlatformError
from rdplatform.precheck_repair import propose


MODEL = {
    "id": "local-qwen", "model": models.QWEN_MODEL, "provider": "local",
    "runtime": "managed-qwen", "runtime_dir": "/private/tmp/fixture-qwen",
    "base_url": "http://127.0.0.1:8795/v1",
}
BASE = "a" * 40
PATH = "report.py"
DRAFT = (
    "from pathlib import PurePath\n\n"
    "def render(path):\n"
    "    # Preserve the authorized report formatting.\n"
    "    value = PurePath(path).name\n"
    "    return f'wrong:{value}'\n"
)
REQUIREMENT = {
    "id": "REQ-EXAMPLE", "title": "Repair report labels", "version": 1,
    "source": "Use the file name for the report label and return unnamed for an empty name.",
    "precheck_feedback": {
        "request": "known-failed-draft", "suite": "report precheck", "repo": "reports", "base": BASE,
        "command_sha256": "c" * 64, "check_sha256": "d" * 64, "draft_commit": "e" * 40,
        "cases": ["test_report_label"], "draft": [],
        "diagnostic": {"kind": "AssertionError", "message": "The report label was incorrect", "path": PATH, "line": 6},
    },
}


def response(request, edits, *, finish="stop"):
    return {"id": request, "usage": {"prompt_tokens": 200, "completion_tokens": 55}, "choices": [
        {"finish_reason": finish, "message": {"content": json.dumps({"edits": edits})}},
    ]}


class PrecheckRepairTests(unittest.TestCase):
    def run_two_requests(self, first, final):
        with patch.object(model_transport, "chat", side_effect=[first, final]) as chat:
            proposal, receipt = propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT}, max_tokens=740)
        self.assertEqual(chat.call_count, 2)
        for call in chat.call_args_list:
            self.assertEqual(call.args[0], MODEL)
            self.assertEqual(call.args[1]["max_tokens"], 740)
        second_input = chat.call_args.args[1]["messages"][-1]["content"]
        self.assertIn("wrong:{value}", second_input)
        evidence = json.dumps(receipt)
        self.assertIn(first["id"], evidence)
        self.assertIn(final["id"], evidence)
        return proposal, second_input

    def assert_replacement(self, proposal, new):
        self.assertEqual(proposal, {"edits": [{"path": PATH, "old": DRAFT, "new": new}]})

    def test_numbered_schema_marks_only_the_editable_statement_starts(self):
        first = response("invalid-comment", [{"line": 4, "remove": 1, "code": "return 'wrong'"}])
        final = response("valid-return", [{"line": 6, "remove": 1, "code": "return value or 'unnamed'"}])
        with patch.object(model_transport, "chat", side_effect=[first, final]) as chat:
            propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT})

        for call in chat.call_args_list:
            body = call.args[1]
            schema = body["response_format"]["json_schema"]["schema"]
            line = schema["properties"]["edits"]["items"]["properties"]["line"]
            self.assertEqual(line.get("enum"), [1, 3, 5, 6])
            draft = json.loads(body["messages"][1]["content"])["draft"].splitlines()
            self.assertEqual([line[:4] for line in draft], ["001*", "002 ", "003*", "004 ", "005*", "006*"])

    def test_empty_or_past_end_anchor_is_explicitly_rejected_before_reproposal(self):
        source = "def render(value):\n" + "    checkpoint = value\n" * 24 + "\n"
        source += "    checkpoint = value\n" * 92 + "    return checkpoint\n"
        self.assertEqual(len(source.splitlines()), 119)
        final = response("valid-return", [{"line": 119, "remove": 1, "code": "return checkpoint or 'unnamed'"}])
        scenarios = [(26, "blank_line", [24, 25, 27, 28]), (120, "out_of_range", [116, 117, 118, 119])]
        for rejected, reason, nearby in scenarios:
            with self.subTest(rejected=rejected):
                first = response("invalid-anchor", [{"line": rejected, "remove": 1, "code": "return 'wrong'"}])
                verify = Mock(return_value={"returncode": 0, "output": "OK", "suite": "fixed"})
                with patch.object(model_transport, "chat", side_effect=[first, final]) as chat:
                    proposal, receipt = propose(MODEL, REQUIREMENT, BASE, {PATH: source}, max_tokens=740, verify=verify)
                self.assertEqual([call.args[1]["max_tokens"] for call in chat.call_args_list], [740, 740])
                self.assertEqual(proposal["edits"][0]["new"], source.replace("return checkpoint\n", "return checkpoint or 'unnamed'\n"))
                verify.assert_called_once_with(proposal)
                retry = json.loads(chat.call_args.args[1]["messages"][1]["content"])["rejection"]
                self.assertEqual(retry["kind"], "invalid_edit")
                self.assertEqual(retry["line"], rejected)
                self.assertEqual(retry.get("reason"), reason)
                self.assertEqual(retry.get("nearby_allowed_starts"), nearby)
                self.assertEqual(retry.get("draft_line_count"), 119)
                self.assertEqual(receipt["precheck_attempts"][0]["diagnostic"], retry)

    def test_overlap_identifies_both_original_line_numbers_before_reproposal(self):
        first = response("overlap", [{"line": 5, "remove": 2, "code": "value = str(path)"},
                                     {"line": 6, "remove": 1, "code": "return value"}])
        final = response("corrected", [{"line": 6, "remove": 1, "code": "return value"}])
        proposal, second = self.run_two_requests(first, final)
        self.assert_replacement(proposal, DRAFT.replace("return f'wrong:{value}'", "return value"))
        diagnostic = json.loads(second)["rejection"]
        self.assertEqual((diagnostic["kind"], diagnostic["line"], diagnostic.get("conflicts_with")), ("overlap", 6, 5))

    def test_execution_failure_keeps_actual_receipt_and_stops_structured_retry(self):
        first = response("verified", [{"line": 6, "remove": 1, "code": "return value"}])
        verify = Mock(return_value={"returncode": 2, "output": "AssertionError: runner aborted", "suite": "fixed"})
        with patch.object(model_transport, "chat", return_value=first) as chat:
            with self.assertRaises(PlatformError) as problem:
                propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT}, verify=verify)
        chat.assert_called_once()
        verify.assert_called_once()
        self.assertEqual(problem.exception.diagnostic["kind"], "protected_precheck")
        self.assertEqual(problem.exception.model_receipt["request"], "verified")
        self.assertEqual([row["status"] for row in problem.exception.model_receipt["precheck_attempts"]], ["check_failed"])

    def test_parseable_truncated_response_is_rejected_and_retried(self):
        first = response("length-attempt", [{"line": 6, "remove": 1, "code": "return 'truncated'"}], finish="length")
        final = response("complete-attempt", [{"line": 6, "remove": 1, "code": "return value or 'unnamed'"}])

        proposal, second_input = self.run_two_requests(first, final)

        self.assertRegex(second_input, r"(?i)truncat|token_limit|length")
        self.assert_replacement(proposal, (
            "from pathlib import PurePath\n\n"
            "def render(path):\n"
            "    # Preserve the authorized report formatting.\n"
            "    value = PurePath(path).name\n"
            "    return value or 'unnamed'\n"
        ))

    def test_nested_relative_indentation_is_checked_before_using_the_patch(self):
        first = response("invalid-indentation", [{"line": 6, "remove": 1, "code": "if value:\nreturn value"}])
        final = response("valid-indentation", [
            {"line": 6, "remove": 1, "code": "if value:\n    return value\nreturn 'unnamed'"},
        ])

        proposal, second_input = self.run_two_requests(first, final)

        self.assertRegex(second_input, r"(?i)IndentationError|expected an indented block")
        self.assert_replacement(proposal, (
            "from pathlib import PurePath\n\n"
            "def render(path):\n"
            "    # Preserve the authorized report formatting.\n"
            "    value = PurePath(path).name\n"
            "    if value:\n"
            "        return value\n"
            "    return 'unnamed'\n"
        ))

    def test_undefined_name_is_reported_and_the_replacement_restarts_from_the_draft(self):
        first = response("unbound-attempt", [
            {"line": 5, "remove": 0, "code": "unused_partial_change = PurePath(path)"},
            {"line": 6, "remove": 1, "code": "return unseen_label"},
        ])
        final = response("bound-attempt", [
            {"line": 5, "remove": 0, "code": "fallback = 'unnamed'"},
            {"line": 6, "remove": 1, "code": "return value or fallback"},
        ])

        proposal, second_input = self.run_two_requests(first, final)

        self.assertIn("NameError", second_input)
        self.assertIn("unseen_label", second_input)
        self.assert_replacement(proposal, (
            "from pathlib import PurePath\n\n"
            "def render(path):\n"
            "    # Preserve the authorized report formatting.\n"
            "    fallback = 'unnamed'\n"
            "    value = PurePath(path).name\n"
            "    return value or fallback\n"
        ))

    def test_model_cannot_add_a_path_to_the_numbered_patch(self):
        bad_edit = {"line": 6, "remove": 1, "code": "return value", "path": "tests/acceptance.py"}

        with patch.object(model_transport, "chat", side_effect=[
                response("scope-first", [bad_edit]), response("scope-second", [bad_edit])]):
            with self.assertRaises(PlatformError):
                propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT})

    def test_second_proposal_must_also_bind_names_it_introduces(self):
        first = response("unknown-label", [{"line": 6, "remove": 1, "code": "return unseen_label"}])
        final = response("unknown-fallback", [{"line": 6, "remove": 1, "code": "return unseen_fallback"}])

        with patch.object(model_transport, "chat", side_effect=[first, final]):
            with self.assertRaises(PlatformError):
                propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT})

    def test_protected_first_failure_goes_back_to_qwen_before_returning_second_patch(self):
        first = response("protected-red", [{"line": 6, "remove": 1, "code": "return value"}])
        final = response("protected-green", [{"line": 6, "remove": 1, "code": "return value or 'unnamed'"}])
        verify = Mock(side_effect=[{"returncode": 1, "output": "AssertionError: empty label must be named", "suite": "fixed"},
                                   {"returncode": 0, "output": "OK", "suite": "fixed"}])
        with patch.object(model_transport, "chat", side_effect=[first, final]) as chat:
            proposal, evidence = propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT}, verify=verify)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(verify.call_args.args[0], proposal)
        self.assertIn("empty label must be named", chat.call_args.args[1]["messages"][1]["content"])
        self.assertEqual([row["status"] for row in evidence["precheck_attempts"]], ["check_failed", "checked"])

    def test_damaged_review_does_not_discard_a_first_patch_that_passed_the_protected_check(self):
        first = response("protected-green", [{"line": 6, "remove": 1, "code": "return value or 'unnamed'"}])
        final = response("truncated-review", [], finish="length")
        verify = Mock(return_value={"returncode": 0, "output": "OK", "suite": "fixed"})
        with patch.object(model_transport, "chat", side_effect=[first, final]) as chat:
            proposal, evidence = propose(MODEL, REQUIREMENT, BASE, {PATH: DRAFT}, verify=verify)
        verify.assert_called_once_with(proposal)
        self.assertEqual(chat.call_args.args[1]["response_format"]["json_schema"]["name"], "precheck_review")
        self.assertEqual(evidence["request"], first["id"])
        self.assertEqual(evidence["precheck_attempts"][-1]["status"], "review_unconfirmed")

    def test_named_loop_proposes_one_coherent_guard_with_two_fixed_insertions(self):
        source = (
            "def summarize(items):\n"
            "    total = 0\n"
            "    for item in items:\n"
            "        label = item.get('label')\n"
            "        total += item['count']\n"
            "    return total\n"
        )
        requirement = {**REQUIREMENT, "source": "In summarize(items), reject a duplicate item label with ValueError before adding the count."}
        first = response("loop-patch", [])
        first["choices"][0]["message"]["content"] = json.dumps({
            "identity_fields": ["label"], "message": "repeated label"})
        second = response("model-review", [], finish="length")
        with patch.object(model_transport, "chat", side_effect=[first, second]) as chat:
            proposal, _ = propose(MODEL, requirement, BASE, {PATH: source})
        original_request = chat.call_args_list[0].args[1]
        self.assertEqual(original_request["response_format"]["json_schema"]["name"], "loop_precheck_patch")
        self.assertEqual(json.loads(original_request["messages"][1]["content"])["before_accumulation"], "total += item['count']")
        self.assertEqual(proposal["edits"][0]["old"], source)
        updated = proposal["edits"][0]["new"]
        self.assertTrue(updated.endswith("        total += item['count']\n    return total\n"))
        namespace = {}
        exec(updated, namespace)
        summarize = namespace["summarize"]
        first_item = {"label": {"id": [1, 2], "kind": "history"}, "count": 2}
        different_item = {"label": {"id": [2, 1], "kind": "history"}, "count": 4}
        self.assertEqual(summarize([first_item, different_item]), 6)
        same_item = {"label": {"kind": "history", "id": [1, 2]}, "count": 100}
        with self.assertRaisesRegex(ValueError, "repeated label"):
            summarize([first_item, same_item])

    def test_external_and_unmanaged_models_are_rejected_before_transport(self):
        external = {"id": "external", "model": "remote", "provider": "chat", "base_url": "https://example.test/v1"}
        unmanaged = {key: value for key, value in MODEL.items() if key not in {"runtime", "runtime_dir"}}
        for model in (external, unmanaged):
            with self.subTest(model=model["provider"]), patch.object(model_transport, "chat") as chat:
                with self.assertRaises(PlatformError):
                    propose(model, REQUIREMENT, BASE, {PATH: DRAFT})
                chat.assert_not_called()
