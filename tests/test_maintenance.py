import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError, seed
from rdplatform.platform import Platform
from rdplatform.server import build_server
from rdplatform.store import Store


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "workspace.sqlite3")
        maintenance.initialize(self.store)
        self.owner = Actor("空间管理员", "workbench", "owner", "configured-owner")
        self.editor = Actor("编辑", "workbench", "editor", "configured-editor")
        self.other = Actor("另一位管理员", "other", "owner", "configured-other")
        self.bootstrap = {"owner-secret": self.owner, "editor-secret": self.editor, "other-secret": self.other}
        maintenance.register_bootstrap(self.store, self.bootstrap)

    def apply(self, actor, action, **payload):
        with self.store.transaction() as db:
            state = self.store.load(db, actor.workspace) or seed(actor.workspace)
            result = maintenance.apply(self.store, db, state, actor, action, payload)
            self.store.save(db, actor.workspace, state)
            return result

    def view(self, actor):
        with self.store.transaction(write=False) as db:
            return maintenance.view(db, actor)

    def test_invitation_token_is_stored_as_a_digest_and_member_lists_are_scoped(self):
        invite = self.apply(self.owner, "invite_member", name="研发同事", role="editor")
        token = invite["access_token"]
        member = maintenance.lookup_actor(self.store, token)
        self.assertEqual((member.workspace, member.name, member.role), ("workbench", "研发同事", "editor"))
        self.assertEqual(member.identity, invite["member"]["id"])
        owner_view = self.view(self.owner)
        self.assertEqual({item["id"] for item in owner_view["members"]},
                         {"configured-editor", "configured-owner", member.identity})
        self.assertEqual(self.view(member)["members"], [invite["member"]])
        self.assertEqual([item["id"] for item in self.view(self.other)["members"]], ["configured-other"])
        self.assertIsNone(maintenance.lookup_actor(self.store, "owner-secret"))
        self.assertIsNone(maintenance.lookup_actor(self.store, token + "wrong"))
        raw = self.store.path.read_bytes()
        self.assertNotIn(token.encode(), raw)
        self.assertNotIn(b"owner-secret", raw)
        self.assertIn(hashlib.sha256(token.encode()).digest(), raw)
        self.assertNotIn(token, json.dumps(owner_view))

    def test_bootstrap_reregistration_preserves_role_and_disabled_status(self):
        self.apply(self.owner, "set_member_role", member=self.editor.identity, role="viewer")
        self.assertEqual(maintenance.resolve_actor(self.store, self.editor).role, "viewer")
        self.apply(self.owner, "set_member_status", member=self.editor.identity, status="disabled")
        maintenance.register_bootstrap(self.store, self.bootstrap)
        self.assertIsNone(maintenance.resolve_actor(self.store, self.editor))
        self.apply(self.owner, "set_member_status", member=self.editor.identity, status="active")
        self.assertEqual(maintenance.resolve_actor(self.store, self.editor).role, "viewer")

    def test_final_available_owner_cannot_be_disabled_or_demoted(self):
        for action, payload in (("set_member_role", {"role": "editor"}),
                                ("set_member_status", {"status": "disabled"})):
            with self.subTest(action=action), self.assertRaises(PlatformError) as denied:
                self.apply(self.owner, action, member=self.owner.identity, **payload)
            self.assertEqual(denied.exception.status, 409)
        successor = self.apply(self.owner, "invite_member", name="接任管理员", role="owner")
        self.apply(self.owner, "set_member_role", member=self.owner.identity, role="editor")
        with self.assertRaises(PlatformError) as denied:
            self.apply(self.owner, "rename_workspace", name="陈旧权限无法使用")
        self.assertEqual(denied.exception.status, 403)
        self.assertEqual(maintenance.lookup_actor(self.store, successor["access_token"]).role, "owner")

    def test_removed_bootstrap_owner_cannot_count_toward_owner_minimum(self):
        second = Actor("配置管理员", "workbench", "owner", "configured-second")
        maintenance.register_bootstrap(self.store, {**self.bootstrap, "second-secret": second})
        maintenance.register_bootstrap(self.store, self.bootstrap)
        self.assertIsNone(maintenance.resolve_actor(self.store, second))
        with self.assertRaises(PlatformError) as denied:
            self.apply(self.owner, "set_member_status", member=self.owner.identity, status="disabled")
        self.assertEqual(denied.exception.status, 409)

    def test_concurrent_owner_changes_cannot_both_disable_each_other(self):
        successor = self.apply(self.owner, "invite_member", name="接任管理员", role="owner")
        second = maintenance.lookup_actor(self.store, successor["access_token"])
        ready = Barrier(2)

        def disable(actor, member):
            ready.wait(timeout=5)
            try:
                self.apply(actor, "set_member_status", member=member.identity, status="disabled")
                return 200
            except PlatformError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_attempt = pool.submit(disable, self.owner, second)
            second_attempt = pool.submit(disable, second, self.owner)
            self.assertEqual(sorted([first_attempt.result(), second_attempt.result()]), [200, 401])
        remaining = [actor for actor in (self.owner, second) if maintenance.resolve_actor(self.store, actor)]
        self.assertEqual(len(remaining), 1)

    def test_cross_space_member_write_and_editor_invitation_are_denied(self):
        with self.assertRaises(PlatformError) as outside:
            self.apply(self.owner, "set_member_role", member=self.other.identity, role="editor")
        self.assertEqual(outside.exception.status, 404)
        with self.assertRaises(PlatformError) as editor:
            self.apply(self.editor, "invite_member", name="越权邀请", role="owner")
        self.assertEqual(editor.exception.status, 403)

    def test_creation_makes_empty_space_with_independent_owner_and_audits_creator(self):
        self.apply(self.owner, "rename_workspace", name="日常研发")
        self.assertEqual(self.view(self.editor)["name"], "日常研发")
        created = self.apply(self.owner, "create_workspace", name="新空间", owner_name="新空间管理员")
        new_owner = maintenance.lookup_actor(self.store, created["access_token"])
        self.assertNotEqual(new_owner.identity, self.owner.identity)
        self.assertEqual(new_owner.workspace, created["workspace"])
        self.assertEqual(self.view(new_owner)["name"], "新空间")
        self.assertEqual(self.view(self.owner)["id"], "workbench")
        with self.store.transaction(write=False) as db:
            new_state = self.store.load(db, new_owner.workspace)
            self.assertEqual((new_state["projects"], new_state["requirements"], new_state["runs"]), ({}, {}, {}))
            audit = self.store.load(db, self.owner.workspace)["activity"]
        self.assertEqual([item["actor"]["id"] for item in audit], ["configured-owner", "configured-owner"])
        self.assertNotIn(created["access_token"], json.dumps(audit))

    def test_disabled_invited_member_loses_access_and_existing_identity(self):
        invite = self.apply(self.owner, "invite_member", name="研发同事", role="editor")
        member = maintenance.lookup_actor(self.store, invite["access_token"])
        self.apply(self.owner, "set_member_status", member=member.identity, status="disabled")
        self.assertIsNone(maintenance.lookup_actor(self.store, invite["access_token"]))
        self.assertIsNone(maintenance.resolve_actor(self.store, member))
        with self.store.transaction() as db, self.assertRaises(PlatformError) as denied:
            maintenance.check_actor(db, member)
        self.assertEqual(denied.exception.status, 401)
        self.apply(self.owner, "set_member_status", member=member.identity, status="active")
        self.assertEqual(maintenance.lookup_actor(self.store, invite["access_token"]), member)


class MaintenanceHttpTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.platform = Platform(folder.name, tracked_repos={})
        self.server = build_server(self.platform, 0, {
            "owner-secret": Actor("空间管理员", "store-demo", "owner", "configured-owner"),
        })
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def request(self, path, body=None, *, token=None, cookie=None):
        headers = {"Origin": self.url, "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if cookie:
            headers["Cookie"] = cookie
        encoded = json.dumps(body).encode() if body is not None else None
        return urlopen(Request(self.url + path, data=encoded, headers=headers), timeout=5)

    def owner_action(self, action, **payload):
        with self.request("/api/actions", {"action": action, "payload": payload}, token="owner-secret") as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return json.load(response)["result"]

    def test_dynamic_cookie_observes_changed_role_and_disabled_status(self):
        invite = self.owner_action("invite_member", name="研发同事", role="editor")
        token = invite["access_token"]
        with self.request("/api/session", {"token": token}) as response:
            cookie = response.headers["Set-Cookie"].split(";", 1)[0]
        with self.request("/api/workspace", cookie=cookie) as response:
            view = json.load(response)
        self.assertEqual(view["actor"]["role"], "editor")
        self.assertNotIn(token, json.dumps(view))
        self.assertEqual(view["maintenance"]["members"], [invite["member"]])
        self.assertFalse(any(item.get("kind") == "maintenance" for item in view["activity"]))
        self.owner_action("set_member_role", member=invite["member"]["id"], role="viewer")
        with self.request("/api/workspace", cookie=cookie) as response:
            self.assertEqual(json.load(response)["actor"]["role"], "viewer")
        with self.assertRaises(HTTPError) as denied:
            self.request("/api/actions", {"action": "demo_revision"}, cookie=cookie)
        self.assertEqual(denied.exception.code, 403)
        self.owner_action("set_member_status", member=invite["member"]["id"], status="disabled")
        for scheme in ({"cookie": cookie}, {"token": token}):
            with self.subTest(scheme=next(iter(scheme))), self.assertRaises(HTTPError) as invalid:
                self.request("/api/workspace", **scheme)
            self.assertEqual(invalid.exception.code, 401)

    def test_created_space_bearer_only_sees_new_space(self):
        created = self.owner_action("create_workspace", name="独立空间")
        with self.request("/api/workspace", token=created["access_token"]) as response:
            view = json.load(response)
        self.assertEqual(view["workspace"], created["workspace"])
        self.assertEqual(view["maintenance"]["name"], "独立空间")
        self.assertEqual(view["projects"], {})
        self.assertEqual(view["requirements"], {})
        with self.request("/api/workspace", token="owner-secret") as response:
            original = json.load(response)
        self.assertIn("REQ-042", original["requirements"])
        self.assertNotIn(created["access_token"], json.dumps(original))

    def test_configured_role_downgrade_is_enforced_for_rotated_token(self):
        self.owner_action("invite_member", name="接任管理员", role="owner")
        actor = Actor("改名后的配置用户", "store-demo", "viewer", "configured-owner")
        with build_server(self.platform, 0, {"rotated-secret": actor}) as restarted:
            runner = Thread(target=restarted.serve_forever, daemon=True)
            runner.start()
            self.url = f"http://127.0.0.1:{restarted.server_port}"
            try:
                with self.request("/api/workspace", token="rotated-secret") as response:
                    view = json.load(response)
                self.assertEqual(view["actor"]["role"], "viewer")
                self.assertEqual(view["actor"]["name"], actor.name)
                with self.assertRaises(HTTPError) as denied:
                    self.request("/api/actions", {"action": "demo_revision"}, token="rotated-secret")
                self.assertEqual(denied.exception.code, 403)
            finally:
                restarted.shutdown()
                runner.join(timeout=5)
