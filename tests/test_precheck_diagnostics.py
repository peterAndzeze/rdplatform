import unittest
from hashlib import sha256

from rdplatform import precheck_diagnostics


OUTPUT = """starting checks
FAIL: test_file_input (AuditTests)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/secret_path.py", line 27, in test_file_input
    assert result.returncode == 0, result.stderr
AssertionError: 2 != 0 : usage: tool.py [-h] [file]
tool.py: error: Unexpected leading marker
unrelated.py: error: internal diagnostic should stay in the check log
private attachment contents

----------------------------------------------------------------------
FAIL: test_stdin (AuditTests)
----------------------------------------------------------------------
AssertionError: 0 != 2
----------------------------------------------------------------------
Ran 2 tests in 0.4s
FAILED (failures=2)
"""


class PrecheckDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.receipt = {"request": "local-qwen-1", "repo": "audit", "base": "a" * 40,
                        "check": {"suite": "fixed suite", "returncode": 1, "output": OUTPUT}}
        self.feedback = {"request": "local-qwen-1", "repo": "audit", "base": "a" * 40,
                         "suite": "fixed suite", "check_sha256": sha256(OUTPUT.encode()).hexdigest(),
                         "cases": ["test_file_input", "test_stdin"]}

    def test_reads_only_failed_cases_and_authorized_cli_message_from_fixed_receipt(self):
        result = precheck_diagnostics.from_receipt(self.receipt, self.feedback, ("audit/tool.py",))

        self.assertEqual(result, [{"case": "test_file_input", "assertion": "2 != 0",
                                   "program_error": "Unexpected leading marker", "program": "tool.py"},
                                  {"case": "test_stdin", "assertion": "0 != 2"}])
        self.assertNotIn("tests/secret_path.py", str(result))
        self.assertNotIn("private attachment", str(result))
        self.assertNotIn("unrelated", str(result))

    def test_old_feedback_does_not_copy_details_from_other_receipts_or_changed_log(self):
        for kwargs in ({"request": "different"}, {"base": "b" * 40}, {"repo": "elsewhere"},
                       {"check": self.receipt["check"] | {"output": OUTPUT + "new"}},
                       {"check": self.receipt["check"] | {"suite": "another"}},
                       {"check": self.receipt["check"] | {"returncode": True}}):
            with self.subTest(fixture=tuple(kwargs)):
                self.assertEqual(precheck_diagnostics.from_receipt(self.receipt | kwargs, self.feedback, ("tool.py",)), [])

    def test_requires_single_source_for_cli_error_and_bounds_text(self):
        self.assertEqual(precheck_diagnostics.from_receipt(self.receipt, self.feedback, ("a/tool.py", "b/tool.py")),
                         [{"case": "test_file_input", "assertion": "2 != 0"}, {"case": "test_stdin", "assertion": "0 != 2"}])
        modified = OUTPUT.replace("Unexpected leading marker", "X" * 2000)
        receipt = self.receipt | {"check": self.receipt["check"] | {"output": modified}}
        details = precheck_diagnostics.from_receipt(receipt, self.feedback | {"check_sha256": sha256(modified.encode()).hexdigest()},
                                                   ("tool.py",))
        self.assertLessEqual(len(details[0]["program_error"]), 180)

    def test_ignores_headers_not_frozen_in_the_original_case_list(self):
        result = precheck_diagnostics.from_receipt(self.receipt, self.feedback | {"cases": ["test_stdin"]}, ("tool.py",))

        self.assertEqual(result, [{"case": "test_stdin", "assertion": "0 != 2"}])

    def test_ignores_authorized_program_error_when_it_is_not_attached_to_its_assertion(self):
        modified = OUTPUT.replace("tool.py: error", "unrelated stderr line\ntool.py: error", 1)
        for raw in (modified, OUTPUT.replace("usage: tool.py", "usage: unrelated.py")):
            with self.subTest(log=raw[:20]):
                receipt = self.receipt | {"check": self.receipt["check"] | {"output": raw}}
                feedback = self.feedback | {"check_sha256": sha256(raw.encode()).hexdigest()}

                details = precheck_diagnostics.from_receipt(receipt, feedback, ("tool.py",))

                self.assertEqual(details[0], {"case": "test_file_input", "assertion": "2 != 0"})
