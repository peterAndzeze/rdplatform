"""A separate loopback identity server exercises the RP without production secrets."""

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.enterprise_directory import Directory
from rdplatform.platform import Platform
from rdplatform.server import build_server
from tests.test_enterprise_oidc import generate, sign, encode


class IdentityHarness:
    def __init__(self, root):
        self.key, pem = generate(root)
        self.sub = "employee-42"
        self.owner = Actor("空间管理员", "store-demo", "owner", "independent-local")
        self.token = secrets.token_urlsafe(40)
        self.secret = secrets.token_urlsafe(40)
        self.member = dict(sub=self.sub, name="门店研发", group="engineering", department="门店", position="开发", active=True)
        self.codes = {}
        harness = self

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                params = parse_qs(urlsplit(self.path).query)
                if (params.get("code_challenge_method") != ["S256"] or params.get("client_id") != ["platform"]
                        or params.get("redirect_uri") != [harness.origin + "/api/enterprise/callback"]):
                    return self.send_error(400)
                code = secrets.token_urlsafe(24)
                harness.codes[code] = (params, harness.sub)
                self.send_response(302)
                self.send_header("Location", params["redirect_uri"][0] + "?" + urlencode(
                    {"code": code, "state": params["state"][0]}))
                self.end_headers()

            def do_POST(self):
                body = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                entry = harness.codes.pop(body["code"][0], None)
                if not entry:
                    return self.send_error(400)
                params, subject = entry
                challenge = encode(hashlib.sha256(body["code_verifier"][0].encode()).digest())
                if (params["code_challenge"] != [challenge] or body["redirect_uri"] != params["redirect_uri"]
                        or body["client_id"] != ["platform"]):
                    return self.send_error(400)
                now = int(time.time())
                token = sign(harness.key, dict(iss=harness.issuer, aud="platform", iat=now, exp=now+90,
                                                nonce=params["nonce"][0], sub=subject, role="owner"))
                output = json.dumps(dict(access_token=secrets.token_urlsafe(30), token_type="Bearer", id_token=token)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(output)))
                self.end_headers()
                self.wfile.write(output)

        self.provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.issuer = f"http://127.0.0.1:{self.provider.server_port}"
        self.config = dict(workspace=self.owner.workspace, label="企业统一登录", sync_secret_env="ORG_FEED_KEY",
                           groups={"engineering": {"role": "editor", "grants": [
                               dict(project="P-01", repos=["store-order"], write_repos=["store-order"],
                                    environments={"test": ["test"]})]}, "ops": {"role": "viewer", "grants": []}},
                           oidc=dict(issuer=self.issuer, client_id="platform", authorization_endpoint=self.issuer + "/auth",
                                     token_endpoint=self.issuer + "/token", allow_loopback_http=True,
                                     public_keys={"login": str(pem)}))
        self.p = Platform(root/"work", tracked_repos={})
        with patch.dict(os.environ, ORG_FEED_KEY=self.secret, AI_RD_ENTERPRISE_JSON=json.dumps(self.config)):
            self.server = build_server(self.p, 0, {self.token: self.owner})
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        for server in (self.server, self.provider):
            threading.Thread(target=server.serve_forever, args=(.03,), daemon=True).start()

    def close(self):
        for instance in (self.server, self.provider):
            instance.shutdown()
            instance.server_close()

    def request(self, route, *, data=None, cookie="", headers=None, provider=False):
        conn = HTTPConnection("127.0.0.1", (self.provider if provider else self.server).server_port, timeout=8)
        try:
            params = {"Content-Type": "application/json", "Origin": self.origin, "Cookie": cookie, **(headers or {})}
            conn.request("GET" if data is None else "POST", route, data, params)
            response = conn.getresponse()
            cookies = [v for k,v in response.getheaders() if k.lower()=="set-cookie"]
            return response.status, response.getheader("Location"), cookies, response.read()
        finally:
            conn.close()

    def sync(self, version, people, *, stamp=None, key=None, **extra):
        raw = json.dumps(dict({"workspace": self.owner.workspace, "issuer": self.issuer, "complete": True,
                               "members": people, "version": version}, **extra)).encode()
        stamp = str(int(time.time()) if stamp is None else stamp)
        signature = hmac.digest((key or self.secret).encode(), stamp.encode()+b"."+raw, "sha256").hex()
        return self.request("/api/enterprise/directory", data=raw,
                            headers={"X-RD-Timestamp": stamp, "X-RD-Signature": "sha256="+signature})[0]

    def begin(self):
        status, location, cookies, _ = self.request("/api/enterprise/start")
        assert status == 302 and location.startswith(self.issuer+"/auth?")
        assert "HttpOnly" in cookies[0] and "SameSite=Lax" in cookies[0]
        captured = self.request(location.removeprefix(self.issuer), provider=True)
        assert captured[0] == 302
        return captured[1].removeprefix(self.origin), cookies[0].split(";")[0]

    def login(self):
        path, cookie = self.begin()
        status, location, cookies, _ = self.request(path, cookie=cookie)
        assert status == 302 and location == "/"
        return next(c for c in cookies if c.startswith("rd_session_")).split(";")[0]


class EnterpriseLoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))

    def setUp(self):
        self.h = IdentityHarness(Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.root))))
        self.addCleanup(self.h.close)
        self.person = self.h.member
        self.assertEqual(self.h.sync(1, [self.person]), 200)

    def test_signed_snapshot_requires_complete_matching_scope_freshness_and_secret(self):
        for kwargs, status in [({"stamp": 0}, 401), ({"key": "wrong"}, 401), ({"complete": False}, 400),
                               ({"workspace": "other"}, 403), ({"issuer": "wrong"}, 403)]:
            self.assertEqual(self.h.sync(2, [], **kwargs), status)
        self.assertEqual(self.h.sync(1, [self.person]), 200)
        self.assertEqual(self.h.sync(1, []), 409)
        self.assertEqual(self.h.request("/api/enterprise/directory", data=b"{}")[0], 401)
        self.assertEqual(self.h.request("/api/enterprise/login")[0], 200)

    def test_browser_callback_replay_or_directory_change_before_exchange_denied(self):
        for mode in ("wrong_browser", "removed", "stale"):
            with self.subTest(mode=mode):
                path, cookie = self.h.begin()
                if mode == "wrong_browser":
                    cookie = ""
                elif mode == "removed":
                    self.h.sync(2, [])
                else:
                    self.h.sync(3, [self.person])
                self.assertEqual(self.h.request(path, cookie=cookie)[1], "/#login/enterprise-error")
        path, cookie = self.h.begin()
        self.assertEqual(self.h.request(path, cookie=cookie)[1], "/")
        self.assertEqual(self.h.request(path, cookie=cookie)[1], "/#login/enterprise-error")
        self.h.sub = "unknown"
        path, cookie = self.h.begin()
        self.assertEqual(self.h.request(path, cookie=cookie)[1], "/#login/enterprise-error")

    def test_transfer_departure_and_restore_reject_old_sessions_including_writes(self):
        before = self.h.login()
        workspace = self.h.request("/api/workspace", cookie=before)
        self.assertEqual(json.loads(workspace[3])["actor"]["role"], "editor")
        self.assertEqual(self.h.sync(2, [self.person | {"department": "运营"}]), 200)
        self.assertEqual(self.h.request("/api/workspace", cookie=before)[0], 401)
        after = self.h.login()
        self.assertEqual(self.h.sync(3, []), 200)
        self.assertEqual(self.h.sync(4, [self.person]), 200)
        for cookie in [before, after]:
            self.assertEqual(self.h.request("/api/actions", data=b'{"action":"demo_revision"}', cookie=cookie)[0], 401)
            self.assertEqual(self.h.request("/api/knowledge/export?project=P-01", cookie=cookie)[0], 401)
        self.assertEqual(self.h.request("/api/workspace", cookie=self.h.login())[0], 200)

    def test_removing_enterprise_config_never_reopens_demo_access(self):
        from rdplatform.server import DEMO
        for _ in range(2):
            with build_server(self.h.p, 0, {"test-demo": DEMO}, "test-demo") as service:
                thread = threading.Thread(target=service.serve_forever, args=(.02,))
                thread.start()
                conn = HTTPConnection("127.0.0.1", service.server_port, timeout=3)
                try:
                    conn.request("GET", "/")
                    self.assertIsNone(conn.getresponse().getheader("Set-Cookie"))
                    conn.close()
                    conn.request("GET", "/api/workspace", headers={"Authorization":"Bearer test-demo"})
                    self.assertEqual(conn.getresponse().status, 401)
                finally:
                    conn.close()
                    service.shutdown()
                    thread.join(2)

    def test_logout_removes_cookie_and_revokes_server_session(self):
        cookie = self.h.login()
        self.assertEqual(self.h.request("/api/logout", data=b"{}", cookie=cookie, headers={"Origin":"https://wrong.example"})[0], 403)
        status, _, cookies, _ = self.h.request("/api/logout", data=b"{}", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", cookies[0])
        self.assertEqual(self.h.request("/api/workspace", cookie=cookie)[0], 401)


class ManagedOwnerTests(unittest.TestCase):
    def setUp(self):
        self.p = Platform(self.enterContext(tempfile.TemporaryDirectory()), tracked_repos={})
        self.source = Directory("store-demo", "https://sso.example", "组织",
                                {"admin": dict(role="owner", grants=[])}, ["a", "b"])
        self.source.sync(self.p.store, dict(version=1, members=[
            dict(sub=s, department="平台", position="主管", name=s, group="admin", active=True)
            for s in ("a", "b")]))
        self.a = self.source.login(self.p.store, "a")
        self.b = self.source.login(self.p.store, "b")

    def test_directory_owner_can_suspend_peer_but_must_keep_an_administrator(self):
        self.p.apply(self.a, "set_member_status", dict(member=self.b.identity, status="disabled"))
        with self.assertRaises(PlatformError) as exc:
            self.p.apply(self.a, "set_member_status", dict(member=self.a.identity, status="disabled"))
        self.assertEqual(exc.exception.status, 409)
        with self.assertRaises(PlatformError):
            self.p.view(self.b)

    def test_directory_owner_cannot_issue_unmanaged_tokens_or_administer_local_identities(self):
        root = Actor("本地管理员", self.a.workspace, "owner", "local")
        maintenance.register_bootstrap(self.p.store, [root, Actor("本地人员", self.a.workspace, "viewer", "reader")])
        for action, payload in [
            ("invite_member", dict(name="本地", role="owner")),
            ("create_workspace", dict(name="本地")),
            ("set_member_role", dict(member="reader", role="editor")),
            ("set_member_status", dict(member="local", status="disabled")),
            ("set_access_grant", dict(kind="member", subject="reader", project="P-01", repos=["store-order"])),
        ]:
            with self.subTest(action=action):
                with self.assertRaises(PlatformError) as exc:
                    self.p.apply(self.a, action, payload)
                self.assertEqual(exc.exception.status, 403)
