"""Check the reviewed HTTP operation against real, pinned Git objects."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from rdplatform import api_compatibility, service_catalog, tracked_knowledge
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding, TrackedDelivery
from tests.workspace_cleanup import cleanup_workspace


def body(shape):
    return {"content": {"application/json": {"schema": shape}}}


def operation():
    line = {"type": "object", "properties": {"units": {"type": "integer"}, "reason": {"type": "string"}},
            "required": ["units"]}
    order = {"type": "object", "properties": {"lines": {"type": "array", "items": line}}, "required": ["lines"]}
    identifier = {"type": "object", "properties": {"id": {"type": "integer"}, "note": {"type": "string"}},
                  "required": ["id"]}
    return {"requestBody": body(order),
            "responses": {"200": {"description": "OK", **body({"type": "array", "items": identifier})}}}


def document(op):
    return {"openapi": "3.0.3", "info": {"title": "Returns", "version": "1.0"},
            "paths": {"/returns": {"post": op}}}


class OpenAPICompatibilityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, directory)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "returns"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main", "--template=")
        self.tracked = TrackedDelivery({("retail", "returns"): RepoBinding(self.repo, ())}, self.root / "locks")
        self.path = self.repo / "openapi.json"
        (self.repo / "routes.py").write_text('@router.post("/returns")\ndef create(): pass\n')
        self.base = self.commit(document(operation()))

    def git(self, *args):
        return GitWorkspace.git(self.repo, *args, local_only=True).stdout.strip()

    def commit(self, data):
        self.path.unlink(missing_ok=True)
        if data == "link":
            self.path.symlink_to("../untrusted.json")
        elif data is not None:
            self.path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.git("add", ".")
        self.git("commit", "-m", "Schema fixture", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def check(self, head):
        task = {"repo": "returns", "base": self.base, "change": {"commit": head}}
        result = api_compatibility.check(self.tracked, "retail", task, service_catalog._scan(self.repo, self.base)[0])
        self.assertEqual(len(result["checks"]), 1)
        self.assertIs(result["checks"][0]["passed"], result["passed"])
        return result["checks"][0]

    def test_response_field_loss_type_changes_and_weaker_guarantees_block_even_if_route_kept(self):
        for change in ("remove", "type", "required", "nullable"):
            with self.subTest(change=change):
                op = operation()
                row = op["responses"]["200"]["content"]["application/json"]["schema"]["items"]
                if change == "remove":
                    del row["properties"]["note"]
                elif change == "type":
                    row["properties"]["id"]["type"] = "string"
                elif change == "required":
                    del row["required"]
                else:
                    row["properties"]["id"]["nullable"] = True
                result = self.check(self.commit(document(op)))
                self.assertFalse(result["passed"])
                self.assertFalse(result["schema"]["passed"])
                self.assertIn("响应[]." + ("note" if change == "remove" else "id"), " ".join(result["schema"]["issues"]))

    def test_nested_request_constraints_and_new_mandatory_inputs_block_old_clients(self):
        for change in ("new", "required", "type", "body"):
            with self.subTest(change=change):
                op = operation()
                line = op["requestBody"]["content"]["application/json"]["schema"]["properties"]["lines"]["items"]
                if change == "new":
                    line["properties"]["batch"] = {"type": "integer"}
                    line["required"].append("batch")
                elif change == "required":
                    line["required"].append("reason")
                elif change == "type":
                    line["properties"]["units"]["type"] = "number"
                else:
                    op["requestBody"]["required"] = True
                result = self.check(self.commit(document(op)))
                self.assertFalse(result["passed"])
                self.assertIn("请求" if change == "body" else "请求.lines[].", " ".join(result["schema"]["issues"]))

    def test_pinned_additions_and_relaxed_request_accepted_despite_worktree_changes(self):
        op = operation()
        request = op["requestBody"]["content"]["application/json"]["schema"]
        request["properties"]["memo"] = {"type": "string"}
        del request["properties"]["lines"]["items"]["required"]
        response = op["responses"]["200"]["content"]["application/json"]["schema"]["items"]
        response["properties"]["new"] = {"type": "boolean"}
        response["required"].append("note")
        head = self.commit(document(op))
        self.commit(None)
        result = self.check(head)
        self.assertEqual(result.get("schema"), {"path": "openapi.json", "passed": True, "checked": 5, "issues": []})

    def test_missing_duplicate_invalid_and_non_regular_contracts_do_not_fall_back_to_static_checks(self):
        duplicate = json.dumps(document(operation())).replace('"post":', '"post": {}, "post":').encode()
        for data in (duplicate, b"\xff", None, "link", b" " * (tracked_knowledge.MAX_FILE_BYTES + 1),
                     {"paths": {}}, {**document(operation()), "openapi": "3.1.0"},
                     {**document(operation()), "paths": {"/returns": {"get": operation()}}}):
            with self.subTest(data=str(data)[:80]):
                result = self.check(self.commit(data))
                self.assertFalse(result["passed"])
                self.assertTrue(result["schema"]["issues"])
        for bad_base in ("link", b"{"):
            self.base = self.commit(bad_base)
            self.assertFalse(self.check(self.commit(document(operation())))["passed"])

    def test_dynamic_references_and_invalid_shape_in_the_selected_operation_fail_closed(self):
        invalid = [{"$ref": "https://example.invalid/private/path"}, {"type": "string", "oneOf": []},
                   {"type": "object", "required": ["missing"], "properties": {"a": {"type": "boolean"}}},
                   {"type": "array"}, {"type": "string", "nullable": 1}, {"type": ["string"]}]
        for shape in invalid:
            with self.subTest(shape=shape):
                op = operation()
                op["responses"]["200"] = body(shape)
                result = self.check(self.commit(document(op)))
                self.assertFalse(result["passed"])
                self.assertNotIn("example.invalid", json.dumps(result))

    def test_response_map_cannot_mix_inline_success_with_a_dynamic_reference(self):
        op = operation()
        op["responses"]["$ref"] = "https://example.invalid/rewritten"
        result = self.check(self.commit(document(op)))
        self.assertFalse(result["passed"])
        self.assertNotIn("example.invalid", json.dumps(result))

    def test_sha256_get_retains_response_array_and_detects_changed_item_format(self):
        self.repo = self.root / "lookup"
        self.repo.mkdir()
        self.git("init", "--object-format=sha256", "--initial-branch=main", "--template=")
        self.path = self.repo / "openapi.json"
        self.tracked = TrackedDelivery({("retail", "returns"): RepoBinding(self.repo, ())}, self.root / "locks")
        (self.repo / "api.py").write_text('@router.get("/returns")\ndef list_returns(): pass\n')
        doc = document({})
        op = doc["paths"]["/returns"] = {"get": {"responses": operation()["responses"]}}
        identifier = op["get"]["responses"]["200"]["content"]["application/json"]["schema"]["items"]["properties"]["id"]
        identifier["format"] = "int64"
        self.base = self.commit(doc)
        same = self.check(self.commit(doc))
        self.assertTrue(same["schema"]["passed"])
        self.assertEqual(same["schema"]["checked"], 2)
        identifier["format"] = "int32"
        self.assertFalse(self.check(self.commit(doc))["passed"])
        op["get"]["responses"]["200"] = body({"type": "integer"})
        self.assertFalse(self.check(self.commit(doc))["passed"])

    def test_only_matching_reviewed_routes_are_evaluated_without_claiming_legacy_coverage(self):
        old = document(operation())
        old["paths"]["/private"] = {"get": operation()}
        new = deepcopy(old)
        del new["paths"]["/private"]
        self.base = self.commit(old)
        result = self.check(self.commit(new))
        self.assertTrue(result.get("schema", {}).get("passed"))
        self.base = self.commit(None)
        result = self.check(self.commit(old))
        self.assertTrue(result["passed"])
        self.assertNotIn("schema", result)
        self.assertIn("未核对字段", result["reason"])
