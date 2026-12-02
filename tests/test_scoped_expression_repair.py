import json
import unittest
from unittest.mock import patch

from rdplatform import development, diagnostic_repair, repair_skills, scoped_expression_repair


VALUE_OLD = """def collect(log):
    return {'name': '北', 'output_lines': len(log.splitlines()), 'other': True}
"""
VALUE_BASE = VALUE_OLD.replace(", 'output_lines': len(log.splitlines())", "")
GUARD_BASE = """def audit(receipt):
    if 'output' not in receipt:
        return
    return receipt
"""
GUARD = """    if 'output_lines' in receipt:
        count = receipt['output_lines']
        output = receipt.get('output')
        if type(count) is int and isinstance(output, str):
            if count != output.count('\\n'):
                raise ValueError('bad output_lines')
"""
GUARD_OLD = GUARD_BASE.replace("    return receipt", GUARD + "    return receipt")


class ScopedExpressionTests(unittest.TestCase):
    def target(self, path, base, current, finding):
        files = {path: current}
        regions = diagnostic_repair.regions({path: base}, files)
        req = {"source": "Validate output_lines exactly.", "repair": {"focus": finding, "numbered_regions": regions}}
        return scoped_expression_repair.target(req, regions), req

    def test_dictionary_patch_changes_only_the_named_value(self):
        hint = "log.count('\\n') + (1 if log and not log.endswith('\\n') else 0)"
        target, _ = self.target("tracked.py", VALUE_BASE, VALUE_OLD,
                                f"platform tracked.py [output_lines:line] expected 1, got 4. Replace its value with {hint}. A lone CR is content.")
        edit, = scoped_expression_repair.decode(json.dumps({"expression": hint}), target)["edits"]
        self.assertEqual(VALUE_OLD.replace(edit["old"], edit["new"]), VALUE_OLD.replace("len(log.splitlines())", hint))
        with self.assertRaises(diagnostic_repair.DiagnosticPatchError):
            scoped_expression_repair.decode('{"expression":"len(log.splitlines())"}', target)

    def test_guard_rejects_malformed_types_and_preserves_existing_value_check(self):
        hint = "type(count) is not int or not isinstance(output, str)"
        target, _ = self.target("audit.py", GUARD_BASE, GUARD_OLD,
                                f"audit audit.py [invalid:matching-true] accepted malformed output_lines. Raise ValueError when {hint}. Then compare the count.")
        edit, = scoped_expression_repair.decode(json.dumps({"expression": hint}), target)["edits"]
        code = GUARD_OLD.replace(edit["old"], edit["new"])
        namespace = {}
        exec(code, namespace)
        for number in (True, 9):
            with self.assertRaises(ValueError):
                namespace["audit"]({"output": "\n", "output_lines": number})
        row = {"output": "\n", "output_lines": 1}
        self.assertEqual(namespace["audit"](row), row)
        self.assertEqual(namespace["audit"]({"output": "x"}), {"output": "x"})

    def test_target_rejects_unscoped_paths_names_and_side_effects(self):
        for path, hint in (("other.py", "log.count('\\n')"), ("tracked.py", "other.count('\\n')"),
                           ("tracked.py", "log.__class__()"), ("tracked.py", "log.count('\\n'); do_more()")):
            with self.subTest(path=path, hint=hint):
                target, _ = self.target("tracked.py", VALUE_BASE, VALUE_OLD,
                    f"platform {path} [output_lines:line] expected 1, got 4. Replace its value with {hint}.")
                self.assertIsNone(target)

    def test_local_transport_requests_a_single_expression(self):
        hint = "log.count('\\n')"
        _, requirement = self.target("tracked.py", VALUE_BASE, VALUE_OLD,
                                     f"tracked.py [output_lines:line] expected 1, got 4. Replace its value with {hint}.")
        requirement["repair"]["strategy"] = repair_skills.SCOPED_EXPRESSION
        reply = {"id": "local-request", "choices": [{"message": {"content": json.dumps({"expression": hint})}}]}
        with patch.object(development.model_transport, "chat", return_value=reply) as chat:
            proposal, receipt = development._propose_diagnostic({"model": "local"}, requirement, {"tracked.py": VALUE_OLD}, None)
        packet = chat.call_args.args[1]
        self.assertEqual(packet["response_format"]["json_schema"]["name"], "scoped_expression")
        self.assertNotIn("splitlines", packet["messages"][-1]["content"])
        self.assertIn(hint, proposal["edits"][0]["new"])
        self.assertEqual(receipt["patch_mode"], "scoped_expression")
