"""Project-level recovery must never revive dispatch, access or approval records."""
import hashlib
import io
import json
import secrets
import tempfile
import threading
import unittest
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, project_recovery
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from rdplatform.server import DEMO, build_server
from tests import test_managed_baseline_adoption as adoption


class ProjectRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        f = cls.flow = adoption.ManagedBaselineAdoptionTests()
        f.setUp()
        cls.addClassCleanup(f.doCleanups)
        cls.run_record, deployment = f.verified_run()
        cls.approval = f.decide(cls.run_record, f.request(cls.run_record, deployment))
        cls.token = secrets.token_urlsafe(40)
        cls.invite = f.action("invite_member", name="old-owner", role="owner")
        f.action("create_requirement", project=f.project, title="后续待办", source="private-unrelated-task")
        cls.server = build_server(f.platform, 0, {cls.token: f.owner, "operator": f.requester, "lead": f.approver})
        threading.Thread(target=cls.server.serve_forever, args=(.02,), daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.target = Path(self.enterContext(tempfile.TemporaryDirectory())) / "restored"

    def request(self, server, action, body, token=None, cookie=None):
        c = HTTPConnection("127.0.0.1", server.server_port, timeout=30)
        headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}"}
        if cookie:
            headers["Cookie"] = cookie
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            c.request("POST", action, json.dumps(body), headers=headers)
            r = c.getresponse()
            return r.status, r.headers, r.read()
        finally:
            c.close()

    def package(self):
        status, headers, body = self.request(self.server, "/api/recovery/package",
                                             {"project": self.flow.project}, self.token)
        self.assertEqual(status, 200, body[:120])
        self.assertEqual(headers.get_content_type(), "application/zip")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Recovery-SHA256"], hashlib.sha256(body).hexdigest())
        return body

    def restore(self, body, workspace="drill"):
        return project_recovery.restore(body, hashlib.sha256(body).hexdigest(), self.target, workspace)

    def test_restore_same_project_fresh_identity_no_old_tasks_or_approvals(self):
        f = self.flow
        status, headers, _ = self.request(self.server, "/api/session", {"token": self.token})
        self.assertEqual(status, 200)
        old_cookie = headers["Set-Cookie"].split(";")[0]
        body = self.package()
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertFalse(any("sqlite" in n or "config" in n for n in z.namelist()))
            self.assertNotIn(b"private-unrelated-task", body)
            self.assertNotIn(self.invite["access_token"].encode(), body)
            self.assertNotIn(self.invite["member"]["id"].encode(), body)
        receipt = self.restore(body)
        manifest = json.loads((self.target / "recovery.json").read_text())
        project_recovery.verify_evidence(manifest["evidence"], self.target / "recovery-evidence")
        app = Platform(self.target, tracked_repos={})
        owner = Actor("新管理员", "drill", "owner", "new-admin")
        other = Actor("新成员", "drill", "editor", "new-member")
        with self.assertRaises(ValueError):
            build_server(app, 0, {"demo": DEMO}, "demo")
        with build_server(app, 0, {"fresh": owner, "new": other}) as live:
            threading.Thread(target=live.serve_forever, args=(.02,), daemon=True).start()
            try:
                for token in (self.invite["access_token"], self.token):
                    self.assertEqual(self.request(live, "/api/session", {"token": token})[0], 401)
                self.assertEqual(self.request(live, "/api/actions", {"action": "configure_employees"},
                                              cookie=old_cookie)[0], 401)
            finally:
                live.shutdown()
        view = app.view(owner)
        self.assertEqual(view["recovery"], receipt)
        self.assertNotIn("recovery", app.view(other))
        self.assertEqual(receipt["approval"], self.approval["id"])
        self.assertEqual(receipt["generation"], 1)
        self.assertEqual(receipt["package_sha256"], hashlib.sha256(body).hexdigest())
        for field in ("runs", "requirements", "agents", "test_environments", "preproduction_environments"):
            self.assertFalse(view[field], field)
        with app.store.transaction(write=False) as db:
            state = app.store.load(db, owner.workspace)
            self.assertTrue(access.test_approval_required(state, f.project))
            self.assertFalse(access.matrix(state)["grants"])
            self.assertNotIn("managed_baselines", state)
        self.assertFalse(app.dispatch.tick())
        self.assertFalse(app.test_deployments.tick())
        self.assertFalse(app.preproduction.tick())
        with self.assertRaises(PlatformError):
            app.apply(owner, "deploy_test", dict(run=self.run_record["key"]))
        req = app.apply(owner, "create_requirement", dict(title="新空间后续需求", project=f.project, source="保留契约"))
        app.apply(owner, "confirm", dict(requirement=req["id"], version=1))
        run = app.apply(owner, "start_delivery", dict(requirement=req["id"], version=1))
        self.assertEqual(f.bases(run), {r["repo"]: r["commit"] for r in self.approval["repositories"]})
        self.assertEqual(run["managed_baseline_generation"], 1)
        for phase in ("unconfigured", "ungranted"):
            if phase == "ungranted":
                app.apply(owner, "configure_employees", {})
            with self.subTest(phase=phase), self.assertRaises(PlatformError) as blocked:
                app.apply(owner, "start_workflow", {"run": run["key"]})
            self.assertEqual(blocked.exception.status, 403)
            self.assertFalse(app.view(owner)["runs"][run["key"]].get("workflow"))

    def test_export_requires_registered_owner_and_matching_project(self):
        for token, payload, expected in [
                (None, dict(project=self.flow.project), 401), ("operator", dict(project=self.flow.project), 403),
                (self.token, dict(project="P-00000000"), 404),
                (self.token, dict(project=self.flow.project, path="../unexpected"), 400)]:
            status, _, _ = self.request(self.server, "/api/recovery/package", payload, token)
            self.assertEqual(status, expected)

    def test_revoke_and_regrant_during_export_denies_download(self):
        f = self.flow
        user = f.action("invite_member", name="短期管理员", role="owner")
        original = project_recovery.export_repository
        def revoke(*args):
            original(*args)
            for status in ("disabled", "active"):
                f.action("set_member_status", member=user["member"]["id"], status=status)
        with patch.object(project_recovery, "export_repository", revoke):
            status, _, body = self.request(self.server, "/api/recovery/package", {"project": f.project},
                                           user["access_token"])
        self.assertEqual(status, 403)
        self.assertFalse(body.startswith(b"PK"))

    def test_preproduction_transition_during_export_denies_download(self):
        f = self.flow
        store = f.platform.store
        original = project_recovery.export_repository
        def transition(*args):
            original(*args)
            with store.transaction() as db:
                current = store.load(db, f.workspace)
                current["preproduction_environments"] = {f.project: {"releases": {"pending": {"status": "queued"}}}}
                store.save(db, f.workspace, current)
        try:
            with patch.object(project_recovery, "export_repository", transition):
                status, _, body = self.request(self.server, "/api/recovery/package", {"project": f.project}, self.token)
            self.assertEqual(status, 409)
            self.assertFalse(body.startswith(b"PK"))
        finally:
            with store.transaction() as db:
                current = store.load(db, f.workspace)
                current.pop("preproduction_environments", None)
                store.save(db, f.workspace, current)

    def test_misbound_workspace_and_unrestorable_project_name_rejected_before_packaging(self):
        f = self.flow
        store = f.platform.store
        with store.transaction(write=False) as db:
            snapshot = store.load(db, f.workspace)
        invalid = json.loads(json.dumps(snapshot))
        invalid["projects"][f.project]["name"] = "托管\n项目"
        for state in (dict(snapshot, workspace="unrelated"), invalid):
            with patch.object(store, "load", return_value=state), patch.object(project_recovery, "_build") as build:
                status, _, _ = self.request(self.server, "/api/recovery/package", {"project": f.project}, self.token)
                self.assertEqual(status, 409)
                build.assert_not_called()

    def test_archive_digest_scope_and_existing_destination_fail_closed(self):
        data = self.package()
        with self.assertRaises(ValueError):
            project_recovery.restore(data, "0"*64, self.target, "drill")
        for workspace in ("store-demo", self.flow.workspace, "../test"):
            with self.subTest(workspace=workspace), self.assertRaises(ValueError):
                self.restore(data, workspace)
        self.assertFalse(self.target.exists())
        self.target.mkdir()
        with self.assertRaises(ValueError):
            self.restore(data)
        self.assertFalse(list(self.target.iterdir()))

    def test_modified_package_even_with_recomputed_digest_never_publishes(self):
        with zipfile.ZipFile(io.BytesIO(self.package())) as z:
            payload = {n: z.read(n) for n in z.namelist()}
        bundle = next(n for n in payload if n.endswith(".bundle"))
        for kind in ("missing", "extra", "traversal", "broken_git", "wrong_repo", "tampered_artifact"):
            with self.subTest(kind=kind):
                entries = payload.copy()
                if kind == "missing":
                    del entries[bundle]
                elif kind == "extra":
                    entries[".env"] = b"bad"
                elif kind == "traversal":
                    entries["../outside"] = b"bad"
                elif kind == "broken_git":
                    entries[bundle] = b"broken"
                elif kind == "wrong_repo":
                    entries[bundle] = entries[next(n for n in entries if n.endswith(".bundle") and n != bundle)]
                else:
                    entries[next(n for n in entries if n.endswith(".zip"))] = b"broken"
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w") as z:
                    for path, content in entries.items():
                        z.writestr(path, content)
                with self.assertRaises(ValueError):
                    self.restore(out.getvalue())
                self.assertFalse(list(self.target.parent.iterdir()))
