import json
import tempfile
import unittest
from pathlib import Path

from rdplatform import diagnostic_repair
from rdplatform.development import _check_location, apply_edits


class DiagnosticRepairTests(unittest.TestCase):
    def test_changed_python_dictionary_offers_the_whole_statement_and_exact_original(self):
        source = (
            "from collections import Counter\n\n"
            "def collect(counter, values):\n"
            "    rows = []\n"
            "    for value in values:\n"
            "        rows.append({\n"
            "            'value': value,\n"
            "            'count': counter[value],\n"
            "        })\n"
            "    return rows\n"
        )
        current = source.replace("counter[value]", "counter[value] + 1")
        regions = diagnostic_repair.regions({"src/report.py": source}, {"src/report.py": current})
        region, = regions
        self.assertEqual(region["id"], 1)
        self.assertEqual(region["path"], "src/report.py")
        self.assertEqual(region["original"], source[source.index("        rows.append"):source.index("    return rows")])
        self.assertEqual(region["current"], region["original"].replace("counter[value]", "counter[value] + 1"))
        changed = "        total = counter[value]\n" + region["original"].replace("counter[value]", "total")
        proposal = diagnostic_repair.decode(json.dumps({"edits": [{"region": 1, "replacement": changed}]}), regions)
        edit, = proposal["edits"]
        self.assertEqual(edit, {"path": "src/report.py", "old": region["current"], "new": changed})
        diagnostic_repair.check_syntax({edit["path"]: current.replace(edit["old"], edit["new"], 1)})

    def test_statement_alignment_accounts_for_insertions_and_source_line_endings(self):
        source = "def total(value):\r\n    return (\r\n        value + 1\r\n    )\r\n"
        current = source.replace("        value + 1\r\n", "        value + 1\r\n        + 2\r\n")
        region, = diagnostic_repair.regions({"total.py": source}, {"total.py": current})
        self.assertEqual(region["current"], current[len("def total(value):\r\n"):])
        self.assertEqual(region["original"], source[len("def total(value):\r\n"):])

    def test_unicode_separator_in_python_string_does_not_shift_ast_lines(self):
        source = 'header = "line\u2028separator"\ndef f():\n    return (\n        1\n    )\n'
        current = source.replace("        1", "        2")
        region, = diagnostic_repair.regions({"source.py": source}, {"source.py": current})
        self.assertEqual(region["current"], "    return (\n        2\n    )\n")
        self.assertEqual(region["original"], "    return (\n        1\n    )\n")

    def test_overlapping_statement_changes_share_one_region(self):
        source = "values = [\n    1,\n    2,\n    3,\n]\n"
        current = source.replace("1,", "9,").replace("3,", "8,")
        region, = diagnostic_repair.regions({"counter.py": source}, {"counter.py": current})
        self.assertEqual(region, {"id": 1, "path": "counter.py", "current": current, "original": source})

    def test_provides_exact_windows_for_unchanged_files_and_non_python(self):
        before = {"notes.txt": "unchanged\nlast entry\n", "README.md": "## Previous\nentry\n"}
        current = {**before, "README.md": "## Current\nentry\n"}
        regions = diagnostic_repair.regions(before, current)
        self.assertEqual({item["path"] for item in regions}, set(before))
        for region in regions:
            self.assertEqual(current[region["path"]].count(region["current"]), 1)
            self.assertIn(region["original"], before[region["path"]])

    def test_out_of_scope_inputs_fail_closed(self):
        with self.assertRaises(diagnostic_repair.DiagnosticPatchError) as error:
            diagnostic_repair.regions({"valid.py": "key = 1\n"}, {"different.py": "key = 2\n"})
        self.assertEqual(error.exception.diagnostic["kind"], "scope_mismatch")

    def test_rejects_unrecognized_or_duplicate_ids_and_reports_parser_coordinates(self):
        regions = [{"id": 1, "path": "a.py", "current": "value = 1\n", "original": "value = 0\n"}]
        attempts = (
            ('{"edits":[', "invalid_json"),
            ('{"edits":[{"region":8,"replacement":"x"}]}', "unknown_region"),
            ('{"edits":[{"region":1,"replacement":"x"},{"region":1,"replacement":"y"}]}', "duplicate_region"),
            ('{"edits":[{"region":1,"replacement":"value = 1\\n"}]}', "no_effect"),
            ('{"edits":[{"region":1,"replacement":"x","path":"else.py"}]}', "invalid_schema"),
            ('{"edits":[{"region":true,"replacement":"x"}]}', "invalid_schema"),
            ('{"edits":[{"region":1,"region":1,"replacement":"x"}]}', "invalid_schema"),
            ('{"edits":[{"region":1,"replacement":"\\ud800"}]}', "invalid_schema"),
        )
        for answer, expected in attempts:
            with self.subTest(reason=expected):
                with self.assertRaises(diagnostic_repair.DiagnosticPatchError) as error:
                    diagnostic_repair.decode(answer, regions)
                self.assertEqual(error.exception.diagnostic["kind"], expected)
                if expected == "invalid_json":
                    self.assertEqual(error.exception.diagnostic["line"], 1)
                    self.assertGreater(error.exception.diagnostic["column"], 1)

    def test_prompt_contains_previous_check_and_reports_only_numbered_regions(self):
        requirement = {"source": "Preserve the receipt layout", "repository": "platform",
                       "repair": {"attempt": 2, "focus": "Missing value", "previous_check": {"output": "x" * 3000,
                           "diagnostic": {"line": 7, "message": "name is undefined"}}, "failed_draft": "use = unknown"}}
        regions = [{"id": 1, "path": "a.py", "current": "value = 1\n", "original": "value = 0\n"}]
        messages, schema, max_tokens = diagnostic_repair.prompt(requirement, regions)
        payload = json.loads(messages[-1]["content"])
        self.assertEqual(payload["regions"], regions)
        self.assertEqual(payload["previous_check"]["diagnostic"]["line"], 7)
        self.assertEqual(payload["failed_draft"], "use = unknown")
        region_schema = schema["properties"]["edits"]["items"]
        self.assertEqual(set(region_schema["properties"]), {"region", "replacement"})
        self.assertEqual(region_schema["properties"]["region"]["enum"], [1])
        self.assertNotIn("maxLength", region_schema["properties"]["replacement"])
        self.assertLess(max_tokens, 2400)

    def test_missing_field_retry_restores_original_dictionary_and_uses_the_model_setup(self):
        original = "    rows.append({\"existing\": len('北')})\r\n"
        current = original.replace("len('北')", "0")
        region = {"path": "report.py", "id": 1, "original": original, "current": current}
        requirement = {"source": "Add entry_count", "repair": {
            "focus": "report.py entry_count: expected 1, got None. Set count = len(rows); use count if count else 0.",
            "previous_check": {"diagnostic": {"kind": "NameError", "message": "name 'count' is not defined"}},
            "failed_draft": "entry_count: count if count else 0",
        }}
        field = diagnostic_repair.missing_dictionary_field(requirement, [region])
        self.assertEqual(field, "entry_count")
        messages, schema, _ = diagnostic_repair.prompt(requirement, [region], field=field)
        self.assertEqual(json.loads(messages[-1]["content"])["original_template"], original)
        self.assertNotIn("current", messages[-1]["content"])
        self.assertTrue(diagnostic_repair.recipe_retry(requirement, field))
        messages, schema, _ = diagnostic_repair.prompt(requirement, [region], field=field, recipe=True)
        self.assertEqual(set(schema["properties"]), {"setup", "value"})
        self.assertEqual(json.loads(messages[-1]["content"])["previous_check"]["kind"], "NameError")
        answer = json.dumps({"setup": "count = len(rows);", "value": "count if count else 0"})
        proposal = diagnostic_repair.decode_recipe(answer, region, field)
        expected = "    count = len(rows)\r\n    rows.append({\"entry_count\": count if count else 0, \"existing\": len('北')})\r\n"
        self.assertEqual(proposal["edits"], [{"path": "report.py", "old": current, "new": expected}])
        diagnostic_repair.check_syntax({"report.py": "def collect(rows):\n" + expected})
        with self.assertRaises(diagnostic_repair.DiagnosticPatchError) as error:
            diagnostic_repair.decode_recipe('{"setup":"count = 1; send(code)","value":"count"}', region, field)
        self.assertEqual(error.exception.diagnostic["kind"], "invalid_recipe")

    def test_missing_field_operation_is_unavailable_for_ambiguous_or_existing_keys(self):
        requirement = {"source": "Add size", "repair": {"focus": "store.py size: expected 4, got None."}}
        region = {"id": 1, "path": "store.py", "original": "return {'name': 'a'}\n",
                  "current": "return {'name': 'a', 'size': None}\n"}
        self.assertIsNone(diagnostic_repair.missing_dictionary_field(requirement, [region]))
        region["current"] = "return {'name': 'b'}\n"
        self.assertIsNone(diagnostic_repair.missing_dictionary_field(requirement, [region, region]))
        self.assertEqual(diagnostic_repair.missing_dictionary_field(requirement, [region]), "size")

    def test_numbered_replacements_resolve_against_the_untouched_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "a.py"
            target.write_text("alpha\nbeta\n")
            proposal = {"edits": [{"path": "a.py", "old": "alpha\n", "new": "beta\n"},
                                  {"path": "a.py", "old": "beta\n", "new": "gamma\n"}]}
            apply_edits(root, ("a.py",), proposal, numbered=True)
            self.assertEqual(target.read_text(), "beta\ngamma\n")
        with self.assertRaises(diagnostic_repair.DiagnosticPatchError):
            diagnostic_repair.regions({"a.txt": "alpha\nbeta\ngamma\n"}, {"a.txt": "alpha\nalpha\nalpha\n"})

    def test_precheck_traceback_attributes_an_upstream_same_named_path_to_its_own_repo(self):
        log = ('Traceback (most recent call last):\n  File "/sandbox/source/provider/api.py", line 9, in check\n'
               "KeyError: 'status'\n")
        hint = _check_location(log, "consumer", {"consumer": ["api.py"], "provider": ["api.py"]}, grouped=True)
        self.assertEqual(hint, {"repository": "provider", "path": "api.py", "line": 9,
                                "kind": "KeyError", "message": "'status'"})

    def test_python_syntax_diagnostic_does_not_include_arbitrary_output(self):
        with self.assertRaises(diagnostic_repair.DiagnosticPatchError) as error:
            diagnostic_repair.check_syntax({"a.py": "def item():\n    return (\n"})
        self.assertEqual(error.exception.diagnostic["kind"], "invalid_syntax")
        self.assertEqual(error.exception.diagnostic["path"], "a.py")
        self.assertEqual(error.exception.diagnostic["line"], 2)
        self.assertIn("column", error.exception.diagnostic)
