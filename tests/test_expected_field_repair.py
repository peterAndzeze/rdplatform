import json
import unittest

from rdplatform import diagnostic_repair, expected_field_repair


BASE = '''def audit(receipts):
    for receipt in receipts:
        code = receipt.get("code")
        used_elsewhere = receipt.get("color")
        yield receipt
'''
BLOCK = '''        if "derived" in receipt:
            observed = receipt["derived"]
            if type(observed) is not int or observed < 0:
                raise ValueError("invalid derived field")
'''
PATH = "audit.py"
REQUIREMENT = {"source": "When derived is present it must be an exact int equal to the magnitude of negative code. Nonnegative code requires None.",
               "repository": "audit", "repair": {"output": "audit.py invalid derived field\naudit.py invalid derived field"}}


class ExpectedFieldRepairTests(unittest.TestCase):
    def setup_case(self, base=BASE, block=BLOCK):
        current = base.replace("        yield receipt", block + "        yield receipt")
        files = {PATH: current}
        regions = diagnostic_repair.regions({PATH: base}, files)
        return current, regions, files

    def test_selected_patch_preserves_optional_field_behavior_and_frozen_scope(self):
        current, regions, files = self.setup_case()
        target = expected_field_repair.target(REQUIREMENT, regions, files)
        self.assertEqual(target["inputs"], {"code": "code"})
        messages, schema, _ = expected_field_repair.prompt(REQUIREMENT, target)
        self.assertEqual(set(schema["properties"]), {"test", "true_value", "false_value"})
        packet = json.loads(messages[-1]["content"])
        self.assertEqual(target["findings"], ["audit.py invalid derived field"])
        self.assertIn("Nonnegative code", packet["rule_when_condition_false"])
        edit, = expected_field_repair.decode('{"test":"code < 0","true_value":"-code","false_value":"None"}', target)["edits"]
        self.assertEqual(edit["path"], PATH)
        proposed = current.replace(edit["old"], edit["new"])
        self.assertIn('if "derived" in receipt:', proposed)
        self.assertIn('raise ValueError("invalid derived field")', proposed)
        namespace = {}
        exec(proposed, namespace)
        audit = namespace["audit"]
        for item in ({"code": -1}, {"code": -1, "derived": 1}, {"code": 3, "derived": None}):
            self.assertEqual(list(audit([item])), [item])
        for item in ({"code": -1, "derived": True}, {"code": -1, "derived": 9}, {"code": 3, "derived": 0}):
            with self.assertRaises(ValueError):
                list(audit([item]))

    def test_refuses_unbound_names_constant_answers_and_more_than_one_expression(self):
        _, regions, files = self.setup_case()
        target = expected_field_repair.target(REQUIREMENT, regions, files)
        for expression in ("None", "-outside", "code; code", "f(code)", "code.__class__", "code\n+ 2"):
            with self.subTest(expression=expression), self.assertRaises(diagnostic_repair.DiagnosticPatchError):
                expected_field_repair.decode(json.dumps({"test": expression, "true_value": "-code", "false_value": "None"}), target)

    def test_ambiguous_or_unrelated_validators_fall_back_to_numbered_edits(self):
        _, regions, files = self.setup_case()
        self.assertIsNone(expected_field_repair.target({"source": "Unrelated exact int for code"}, regions, files))
        self.assertIsNone(expected_field_repair.target(REQUIREMENT, regions + regions, files))
        self.assertIsNone(expected_field_repair.target(REQUIREMENT, [{**regions[0], "original": BLOCK}], files))

    def test_does_not_select_validator_after_input_name_is_rebound(self):
        _, regions, files = self.setup_case(BASE.replace("        yield", "        code = 99\n        yield"))
        self.assertIsNone(expected_field_repair.target(REQUIREMENT, regions, files))

    def test_handles_utf8_before_inline_test_and_crlf(self):
        current, regions, files = self.setup_case(BASE.replace("\n", "\r\n"), BLOCK.replace("\n", "\r\n"))
        target = expected_field_repair.target(REQUIREMENT, regions, files)
        proposal = expected_field_repair.decode('{"test":"code < 0","true_value":"-code","false_value":"None"}', target)
        edit, = proposal["edits"]
        content = current.replace(edit["old"], edit["new"])
        self.assertNotIn("\n", content.replace("\r\n", ""))
        diagnostic_repair.check_syntax({PATH: content})
