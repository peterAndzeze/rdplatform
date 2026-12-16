"""OpenAPI evolution using committed schemas, including shared error payloads."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from rdplatform import api_compatibility, openapi_compatibility, service_catalog
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding, TrackedDelivery
from tests.test_openapi_compatibility import body, document
from tests.workspace_cleanup import cleanup_workspace


ROUTE = "POST /returns"


def ref(name):
    return {"$ref": "#/components/schemas/" + name}


def contract():
    responses = {"201": body(ref("Receipt")), "204": {"description": "No content"},
                 "409": body(ref("Error")), "4XX": body(ref("Error")), "default": body(ref("Error"))}
    spec = document({"requestBody": body({"type": "array", "items": ref("Line")}), "responses": responses})
    spec["components"] = {"schemas": {
        "Line": {"type": "object", "properties": {"sku": ref("Id"), "memo": {"type": "string"}},
                 "required": ["sku"]},
        "Id": {"type": "string", "format": "uuid"},
        "Receipt": {"type": "object", "properties": {"id": ref("Id")}, "required": ["id"]},
        "Error": {"type": "object", "properties": {"code": {"type": "integer"}}, "required": ["code"]},
    }}
    return spec


def responses(spec):
    return spec["paths"]["/returns"]["post"]["responses"]


class OpenAPIEvolutionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, directory)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "returns"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main", "--template=")
        (self.repo / "routes.py").write_text('@router.post("/returns")\ndef create(): pass\n')
        self.base = self.commit(contract())

    def git(self, *args):
        return GitWorkspace.git(self.repo, *args, local_only=True).stdout.strip()

    def commit(self, spec):
        (self.repo / "openapi.json").write_text(json.dumps(spec), encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "Record schema", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def compare(self, candidate):
        return openapi_compatibility.compare(self.repo, self.base, self.commit(candidate), [ROUTE])[ROUTE]

    def test_reviewed_route_integration_records_shared_components_once_across_all_responses(self):
        candidate = contract()
        components = candidate["components"]["schemas"]
        components["Receipt"]["properties"]["new"] = {"type": "integer"}
        del components["Line"]["required"]
        components["Unrelated"] = {"$ref": "https://example.invalid/private"}
        candidate["paths"]["/private"] = {"get": {"responses": {"200": body(ref("Unrelated"))}}}
        task = {"repo": "returns", "base": self.base, "change": {"commit": self.commit(candidate)}}
        (self.repo / "openapi.json").write_bytes(b"uncommitted")
        tracked = TrackedDelivery({("retail", "returns"): RepoBinding(self.repo, ())}, self.root / "locks")
        result = api_compatibility.check(tracked, "retail", task, service_catalog._scan(self.repo, self.base)[0])
        self.assertTrue(result["passed"])
        statuses = ["201", "204", "409", "4XX", "default"]
        self.assertEqual(result["checks"][0]["schema"], {
            "path": "openapi.json", "checked": 6, "passed": True, "issues": [],
            "statuses": statuses, "candidate_statuses": statuses, "references": 4,
        })

    def test_changed_shared_response_marks_all_affected_statuses_and_no_other_operation(self):
        initial = contract()
        initial["paths"]["/other"] = {"get": {"responses": {"200": body(ref("Receipt"))}}}
        self.base = self.commit(initial)
        spec = deepcopy(initial)
        del spec["components"]["schemas"]["Error"]["required"]
        checks = openapi_compatibility.compare(self.repo, self.base, self.commit(spec), [ROUTE, "GET /other"])
        self.assertTrue(checks["GET /other"]["passed"])
        self.assertFalse(checks[ROUTE]["passed"])
        self.assertEqual(checks[ROUTE]["issues"],
                         [f"HTTP {k} 响应.code 不再保证返回" for k in ("409", "4XX", "default")])

    def test_array_request_and_required_field_on_reference_are_preserved(self):
        candidate = contract()
        candidate["components"]["schemas"]["Line"]["required"].append("memo")
        candidate["components"]["schemas"]["Id"]["format"] = "date"
        result = self.compare(candidate)
        self.assertFalse(result["passed"])
        self.assertIn("请求[].memo 新增必填限制", result["issues"])
        self.assertIn("请求[].sku 类型或格式变化", result["issues"])
        self.assertIn("HTTP 201 响应.id 类型或格式变化", result["issues"])

    def test_alias_and_inline_refactoring_keep_equal_shapes_compatible(self):
        candidate = contract()
        models = candidate["components"]["schemas"]
        models["Result-v1.0"] = ref("Receipt")
        responses(candidate)["201"] = body(ref("Result-v1.0"))
        responses(candidate)["409"] = body(models["Error"])
        result = self.compare(candidate)
        self.assertTrue(result["passed"])
        self.assertEqual(result["references"], 5)

    def test_changed_explicit_statuses_ranges_or_default_block_even_if_another_response_matches(self):
        for status in ("201", "204", "409", "4XX", "default", "200", "202", "422", "2XX"):
            with self.subTest(status=status):
                spec = contract()
                items = responses(spec)
                if status in items:
                    del items[status]
                else:
                    items[status] = body(ref("Error"))
                result = self.compare(spec)
                self.assertFalse(result["passed"])
                self.assertEqual(result["candidate_statuses"], sorted(items))
                self.assertIn("HTTP " + status, result["issues"][0])

    def test_missing_or_malformed_response_map_does_not_pass(self):
        for items in ({}, {"600": body(ref("Receipt"))}, {"204": {}}, {"204": body(ref("Receipt"))},
                      {"205": {"description": 1}}, {"201": {"content": {"text/plain": {}}}}):
            with self.subTest(items=items):
                spec = contract()
                spec["paths"]["/returns"]["post"]["responses"] = items
                result = self.compare(spec)
                self.assertFalse(result["passed"])
                self.assertNotIn("statuses", result)

    def test_empty_body_changes_in_both_directions_block_including_http_200(self):
        for status in ("200", "201", "409"):
            with self.subTest(status=status):
                old = document({"responses": {status: body({"type": "integer"})}})
                empty = document({"responses": {status: {"description": "No content"}}})
                for before, after in ((old, empty), (empty, old)):
                    self.base = self.commit(before)
                    result = self.compare(after)
                    self.assertFalse(result["passed"])
                    self.assertIn(status, result["issues"][0])

    def test_only_exact_schema_references_allowed_with_no_leak_of_invalid_input(self):
        for target in (ref("Missing"), {"$ref": "https://example.invalid/private"}, {"$ref": "../private"},
                       ref("private/field"), ref("private%2Ffield"), {"$ref": "#/components/private"},
                       {**ref("Receipt"), "description": "private"}, {"$ref": []}, {"$ref": None}):
            with self.subTest(target=target):
                spec = contract()
                responses(spec)["409"] = body(target)
                result = self.compare(spec)
                self.assertFalse(result["passed"])
                self.assertIn("HTTP 409", result["issues"][0])
                self.assertNotIn("private", json.dumps(result))
                self.assertNotIn("references", result)

    def test_cyclic_missing_and_excessively_deep_reference_on_either_side_never_pass(self):
        for replacement in (ref("Error"), ref("Absent"), {"type": "array", "items": ref("Error")}, ref("A0")):
            with self.subTest(replacement=replacement):
                invalid = contract()
                models = invalid["components"]["schemas"]
                models.update({f"A{i}": ref(f"A{i+1}") for i in range(15)})
                models.update(Error=replacement, A15={"type": "string"})
                self.base = self.commit(contract())
                self.assertFalse(self.compare(invalid)["passed"])
                self.base = self.commit(invalid)
                self.assertFalse(self.compare(contract())["passed"])

    def test_combined_body_budget_limits_fanout_and_issue_list_stays_bounded(self):
        candidate = contract()
        error = candidate["components"]["schemas"]["Error"]
        error["properties"].update({f"extra{i}": {"type": "string"} for i in range(350)})
        self.assertFalse(self.compare(candidate)["passed"])
        del responses(candidate)["default"]
        self.base = self.commit(candidate)
        self.assertTrue(self.compare(candidate)["passed"])
        error["properties"] = {"code": {"type": "integer"}}
        result = self.compare(candidate)
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["issues"]), openapi_compatibility.MAX_ISSUES)
