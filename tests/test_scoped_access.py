import errno
import json
import tempfile
import time
import unittest
from http.client import HTTPConnection
from threading import Thread
from unittest.mock import Mock

from rdplatform.platform import Platform
from rdplatform.domain import Actor
from rdplatform.server import build_server


def cleanup_workspace(directory):
    # A workstation service may populate .git/hooks between scandir and rmdir.
    for attempt in range(3):
        try:
            directory.cleanup()
            return
        except OSError as error:
            if error.errno != errno.ENOTEMPTY or attempt == 2:
                raise
            time.sleep(0.05 * (attempt + 1))


class TestWorkspaceCleanup(unittest.TestCase):
    def test_retries_when_a_git_hook_appears_during_teardown(self):
        directory = Mock()
        directory.cleanup.side_effect = [OSError(errno.ENOTEMPTY, "hooks"), None]
        cleanup_workspace(directory)
        self.assertEqual(directory.cleanup.call_count, 2)

    def test_persistent_or_unrelated_errors_still_fail(self):
        for code, attempts in [(errno.ENOTEMPTY, 3), (errno.EACCES, 1)]:
            with self.subTest(code=code):
                directory = Mock()
                directory.cleanup.side_effect = OSError(code, "cleanup")
                with self.assertRaises(OSError) as caught:
                    cleanup_workspace(directory)
                self.assertEqual(caught.exception.errno, code)
                self.assertEqual(directory.cleanup.call_count, attempts)


class ScopedAccessHTTP(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, directory)
        self.platform = Platform(directory.name, tracked_repos={})
        self.owner = Actor("Owner", "store-demo", "owner", "owner")
        self.operator = Actor("Operator", "store-demo", "editor", "operator")
        self.reviewer = Actor("Reviewer", "store-demo", "editor", "reviewer")
        self.server = build_server(self.platform, 0, {
            "owner-test": self.owner, "operation-test": self.operator, "review-test": self.reviewer,
        })
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.operator_cookie = self.login("operation-test")
        self.reviewer_cookie = self.login("review-test")

    def http(self, method, path, payload=None, token=None, cookie=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        headers = {"Origin": f"http://127.0.0.1:{self.server.server_port}", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if cookie:
            headers["Cookie"] = cookie
        try:
            connection.request(method, path, None if payload is None else json.dumps(payload), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read()), response.getheader("Set-Cookie")
        finally:
            connection.close()

    def login(self, token):
        status, _, cookie = self.http("POST", "/api/session", {"token": token})
        self.assertEqual(status, 200)
        return cookie.split(";", 1)[0]

    def action(self, action, payload=None, *, cookie=None, expect=200):
        status, body, _ = self.http("POST", "/api/actions", {"action": action, "payload": payload or {}},
                                    token=None if cookie else "owner-test", cookie=cookie)
        self.assertEqual(status, expect, body)
        return body.get("result", body)

    def request(self, path, cookie, expect=200):
        status, body, _ = self.http("GET", path, cookie=cookie)
        self.assertEqual(status, expect, body)
        return body

    def grant(self, subject, repos, environments=None, project="P-01", kind="member", *, write=()):
        return self.action("set_access_grant", {"project": project, "kind": kind, "subject": subject,
                           "repos": repos, "write_repos": list(write), "environments": environments or {}})

    def seed_v2(self):
        for action, payload in (
            ("start_delivery", {"requirement": "REQ-042", "version": 1}),
            ("demo_revision", {}),
            ("confirm", {"requirement": "REQ-042", "version": 2}),
            ("start_delivery", {"requirement": "REQ-042", "version": 2}),
            ("run_model", {"run": "req-042-v2"}),
            ("handoff", {"run": "req-042-v2"}),
            ("validate", {"run": "req-042-v2"}),
        ):
            self.action(action, payload)

    def test_project_and_repository_grants_apply_to_old_session_and_exports(self):
        self.seed_v2()
        hidden = self.action("create_project", {"name": "内部财务", "mode": "new", "repos": "finance"})
        self.action("create_requirement", {"project": hidden["id"], "title": "内部财务规则", "source": "FIN-PRIVATE"})
        self.assertNotIn("P-01", self.request("/api/workspace", self.operator_cookie)["projects"])
        self.grant(self.operator.identity, ["promotion-service"])
        view = self.request("/api/workspace", self.operator_cookie)
        self.assertEqual(list(view["projects"]), ["P-01"])
        self.assertEqual([row["name"] for row in view["projects"]["P-01"]["repos"]], ["promotion-service"])
        self.assertFalse(view["runs"])
        self.assertNotIn("FIN-PRIVATE", json.dumps(view))
        self.request(f"/api/knowledge/export?project={hidden['id']}", self.operator_cookie, 404)
        self.action("create_requirement", {"project": hidden["id"], "title": "越权", "source": "越权录入"},
                    cookie=self.operator_cookie, expect=404)
        scoped = self.request("/api/knowledge?project=P-01&version=2", self.operator_cookie)
        self.assertEqual({item["repo"] for item in scoped["commits"]}, {"promotion-service"})
        self.assertIsNone(scoped["release"])
        self.request("/api/knowledge?project=P-01&version=2&environment=local_verified", self.operator_cookie, 403)
        self.action("preview_case_context", {"run": "req-042-v2"}, cookie=self.operator_cookie, expect=403)
        self.action("revise", {"requirement": "REQ-042", "source": "允许的项目修改"}, cookie=self.operator_cookie)
        self.action("revoke_access_grant", {"project": "P-01", "kind": "member", "subject": self.operator.identity})
        self.assertFalse(self.request("/api/workspace", self.operator_cookie)["requirements"])
        self.action("revise", {"requirement": "REQ-042", "source": "撤权后修改"},
                    cookie=self.operator_cookie, expect=404)

    def test_commit_bound_release_and_revocation_of_connected_approver(self):
        self.seed_v2()
        key = "req-042-v2"
        repos = ["store-order", "stock-service", "promotion-service"]
        self.grant("operator", repos, {"test": ["request", "approve", "deploy", "recover"]})
        self.grant("reviewer", repos, {"test": ["approve"]})
        self.action("set_test_approval_policy", {"project": "P-01", "required": True})
        self.action("deploy", {"run": key}, cookie=self.operator_cookie, expect=409)
        pending = self.action("request_test_approval", {"run": key}, cookie=self.operator_cookie)
        args = {"run": key, "approval": pending["id"]}
        self.action("approve_test_approval", args, cookie=self.operator_cookie, expect=403)
        self.action("approve_test_approval", args, cookie=self.reviewer_cookie)
        self.action("revoke_access_grant", {"project": "P-01", "kind": "member", "subject": "reviewer"})
        self.action("approve_test_approval", args, cookie=self.reviewer_cookie, expect=404)
        self.action("deploy", args, cookie=self.operator_cookie, expect=403)
        self.assertIsNone(self.request("/api/workspace", self.operator_cookie)["runs"][key]["release"])

        self.grant("reviewer", repos, {"test": ["approve"]})
        self.action("deploy", args, cookie=self.operator_cookie, expect=403)
        fresh = self.action("request_test_approval", {"run": key}, cookie=self.operator_cookie)
        self.assertNotEqual(fresh["id"], pending["id"])
        args["approval"] = fresh["id"]
        self.action("approve_test_approval", args, cookie=self.reviewer_cookie)
        partial = self.action("deploy", args, cookie=self.operator_cookie)["release"]
        self.assertFalse(partial["flag_open"])
        self.assertEqual(partial["approval"], fresh["id"])
        self.assertEqual(partial["services"]["promotion-service"]["state"], "failed")
        recovered = self.action("retry_release", {"run": key}, cookie=self.operator_cookie)["release"]
        self.assertTrue(recovered["flag_open"])
        self.assertEqual(recovered["commits"], fresh["commits"])
        self.assertEqual(sum(row["passed"] for row in recovered["recovery_tests"]), 6)
        self.action("request_preproduction", {"run": key}, cookie=self.operator_cookie, expect=403)
        self.grant("operator", repos, {"test": ["read"]})
        self.action("retry_release", args, cookie=self.operator_cookie, expect=403)

    def test_sample_ai_employee_cannot_resume_after_scope_is_revoked(self):
        for op, params in (
            ("start_delivery", {"requirement": "REQ-042", "version": 1}),
            ("demo_revision", {}),
            ("confirm", {"requirement": "REQ-042", "version": 2}),
            ("start_delivery", {"requirement": "REQ-042", "version": 2}),
            ("run_model", {"run": "req-042-v2"}),
        ):
            self.action(op, params)
        _, data, _ = self.http("GET", "/api/workspace", token="owner-test")
        employee = next(item for item in data["access"]["employees"] if item["role"] == "业务系统开发")
        key = "req-042-v2"
        original = data["runs"][key]["checkpoint"]["commit"]
        self.action("revoke_access_grant", {"project": "P-01", "kind": "employee", "subject": employee["id"]})
        self.action("handoff", {"run": key, "model": "B"}, expect=403)
        self.grant(employee["id"], ["promotion-service"], kind="employee")
        run = self.action("handoff", {"run": key, "model": "B"})
        self.assertEqual(run["tasks"][2]["verification"]["commit"], original)

    def test_repository_read_only_grant_cannot_write_git_changes(self):
        for op, params in (
            ("start_delivery", {"requirement": "REQ-042", "version": 1}),
            ("demo_revision", {}),
            ("confirm", {"requirement": "REQ-042", "version": 2}),
            ("start_delivery", {"requirement": "REQ-042", "version": 2}),
        ):
            self.action(op, params)
        repos = ["store-order", "stock-service", "promotion-service"]
        self.grant("operator", repos)
        self.action("run_model", {"run": "req-042-v2"}, cookie=self.operator_cookie, expect=403)
        run = self.request("/api/workspace", self.operator_cookie)["runs"]["req-042-v2"]
        self.assertIsNone(run["tasks"][2]["change"])
        self.grant("operator", repos, write=["promotion-service"])
        run = self.action("run_model", {"run": "req-042-v2"}, cookie=self.operator_cookie)
        self.assertEqual(run["tasks"][2]["change"]["review"], "PR-103")

    def test_editing_allowed_template_does_not_disclose_other_project_overrides(self):
        private = self.action("create_project", {"name": "隔离模板", "mode": "new", "repos": "restricted"})
        self.action("template_override", {"project": private["id"], "version": 1, "text": "private override"})
        self.grant("operator", [])
        allowed = self.action("template_override", {"project": "P-01", "version": 1, "text": "allowed override"},
                              cookie=self.operator_cookie)
        self.assertEqual(set(allowed["overrides"]), {"P-01"})
        self.assertNotIn("private override", json.dumps(allowed))

    def test_disabling_then_reenabling_approver_does_not_restore_old_approval(self):
        self.seed_v2()
        repos = ["store-order", "stock-service", "promotion-service"]
        self.grant("operator", repos, {"test": ["request", "deploy"]})
        self.grant("reviewer", repos, {"test": ["approve"]})
        self.action("set_test_approval_policy", {"project": "P-01", "required": True})
        key = {"run": "req-042-v2"}
        pending = self.action("request_test_approval", key, cookie=self.operator_cookie)
        args = {**key, "approval": pending["id"]}
        self.action("approve_test_approval", args, cookie=self.reviewer_cookie)
        self.action("set_member_status", {"member": "reviewer", "status": "disabled"})
        self.request("/api/workspace", self.reviewer_cookie, 401)
        self.action("set_member_status", {"member": "reviewer", "status": "active"})
        self.assertIn("P-01", self.request("/api/workspace", self.reviewer_cookie)["projects"])
        self.action("deploy", args, cookie=self.operator_cookie, expect=403)
