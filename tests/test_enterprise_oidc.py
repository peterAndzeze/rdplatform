"""Signed loopback identity provider. No production IdP, tokens or signing keys."""

import base64
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from rdplatform.domain import PlatformError
from rdplatform.enterprise_oidc import Client


def generate(root, name="login", bits=2048):
    private = root / f"{name}.private"
    public = root / f"{name}.pem"
    subprocess.run(["/usr/bin/openssl", "genrsa", "-out", str(private), str(bits)],
                   capture_output=True, check=True, timeout=10)
    subprocess.run(["/usr/bin/openssl", "rsa", "-in", str(private), "-pubout", "-out", str(public)],
                   capture_output=True, check=True, timeout=5)
    return private, public


def encode(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def sign(private, claims, header=None):
    head = header or {"alg": "RS256", "typ": "JWT", "kid": "login"}
    body = claims if isinstance(claims, bytes) else json.dumps(claims).encode()
    data = encode(json.dumps(head).encode()) + "." + encode(body)
    signature = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-sign", str(private)],
                               input=data.encode(), capture_output=True, check=True, timeout=5).stdout
    return data + "." + encode(signature)


class EnterpriseOIDCTests(unittest.TestCase):
    redirect = "http://127.0.0.1:8789/api/sso/callback"

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cls.key, cls.pem = generate(cls.root)
        cls.alternate, cls.other = generate(cls.root, "next")

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                cls.calls.append((self.path, self.headers.get("Authorization"), parse_qs(raw.decode())))
                self.send_response(cls.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(cls.reply)))
                if cls.extra_length:
                    self.send_header("Content-Length", str(len(cls.reply) + 10))
                self.send_header("Location", cls.issuer + "/forbidden")
                self.end_headers()
                if not cls.slow:
                    self.wfile.write(cls.reply)
                    return
                try:
                    for offset in range(0, len(cls.reply), 100):
                        self.wfile.write(cls.reply[offset:offset + 100])
                        self.wfile.flush()
                        time.sleep(.02)
                except OSError:
                    pass

            def do_GET(self):
                cls.calls.append(self.path)
                self.send_error(404)

        provider = HTTPServer(("127.0.0.1", 0), Provider)
        cls.issuer = f"http://127.0.0.1:{provider.server_port}"
        thread = threading.Thread(target=provider.serve_forever, args=(.05,), daemon=True)
        thread.start()
        cls.addClassCleanup(provider.server_close)
        cls.addClassCleanup(thread.join, 2)
        cls.addClassCleanup(provider.shutdown)

    def setUp(self):
        self.config = {"issuer": self.issuer, "client_id": "rd-app", "allow_loopback_http": True,
                       "token_endpoint": self.issuer + "/token", "authorization_endpoint": self.issuer + "/auth",
                       "public_keys": {"login": str(self.pem)}}
        self.new = lambda **overrides: Client.from_config(self.config | overrides)
        self.client = self.new()
        type(self).status, type(self).calls = 200, []
        type(self).extra_length = type(self).slow = False
        self.begin()

    def begin(self):
        url, self.cookie = self.client.start(self.redirect)
        self.assertEqual(url.split("?")[0], self.issuer + "/auth")
        self.params = parse_qs(urlsplit(url).query)
        self.query = {"state": self.params["state"], "code": ["mock-authorization-code"]}
        now = int(time.time())
        self.claims = {"iss": self.issuer, "aud": "rd-app", "sub": "employee-9", "nonce": self.params["nonce"][0],
                       "iat": now, "exp": now + 300, "email": "admin@example.invalid", "role": "owner"}

    def respond(self, token=None, **fields):
        token = token or sign(self.key, self.claims)
        type(self).reply = json.dumps({"id_token": token, "token_type": "Bearer", "access_token": "unused"} | fields).encode()

    def finish(self):
        return self.client.finish(self.query, self.cookie, self.redirect)

    def test_subject_returned_only_after_signed_exchange_with_pkce(self):
        self.assertEqual(self.params["response_type"], ["code"])
        self.assertEqual(self.params["scope"], ["openid"])
        self.assertEqual(self.params["client_id"], ["rd-app"])
        self.assertEqual(self.params["redirect_uri"], [self.redirect])
        self.assertEqual(self.params["code_challenge_method"], ["S256"])
        self.assertNotIn(self.cookie, str(self.params))
        self.respond()
        self.assertEqual(self.finish(), "employee-9")
        path, auth, data = self.calls[0]
        self.assertEqual(path, "/token")
        self.assertIsNone(auth)
        self.assertEqual(data.pop("client_id"), ["rd-app"])
        verifier, = data.pop("code_verifier")
        self.assertGreaterEqual(len(verifier), 43)
        self.assertEqual(self.params["code_challenge"], [encode(hashlib.sha256(verifier.encode()).digest())])
        self.assertEqual(data, {"grant_type": ["authorization_code"], "redirect_uri": [self.redirect],
                                "code": ["mock-authorization-code"]})
        with self.assertRaises(PlatformError):
            self.finish()
        self.assertEqual(len(self.calls), 1)

    def test_reject_invalid_callback_before_contacting_provider(self):
        self.respond()
        for invalid in ({"code": ["a", "b"]}, {"error": ["access_denied"]}, {"state": ["wrong"]},
                        {"state": self.params["state"] * 2}, {"iss": ["other"]}, {"code": [""]}):
            self.begin()
            with self.subTest(invalid=invalid), self.assertRaises(PlatformError):
                self.client.finish(self.query | invalid, self.cookie, self.redirect)
        for cookie, uri in (("wrong", self.redirect), ("", self.redirect + "-other")):
            self.begin()
            with self.assertRaises(PlatformError):
                self.client.finish(self.query, cookie or self.cookie, uri)
        self.begin()
        with patch("rdplatform.enterprise_oidc.time.monotonic", return_value=time.monotonic() + 301):
            with self.assertRaises(PlatformError):
                self.finish()
        self.assertEqual(self.calls, [])

    def test_parallel_replay_consumes_state_once(self):
        self.respond()
        def complete(_):
            try:
                return self.finish()
            except PlatformError:
                return "blocked"
        with ThreadPoolExecutor(max_workers=6) as pool:
            result = list(pool.map(complete, range(6)))
        self.assertEqual(result.count("employee-9"), 1)
        self.assertEqual(result.count("blocked"), 5)
        self.assertEqual(len(self.calls), 1)

    def test_wrong_key_changed_claims_duplicate_claims_and_untrusted_header_fail_closed(self):
        for change in ("wrong_key", "tampered", "duplicate", {"alg": "none"}, {"kid": "other"},
                       {"alg": "HS256"}, {"crit": ["b64"]}, {"jku": self.issuer}, {"typ": "at+jwt"}):
            self.begin()
            header = {"alg": "RS256", "kid": "login"} | (change if isinstance(change, dict) else {})
            claims = self.claims
            if change == "duplicate":
                claims = ('{"sub": "first", ' + json.dumps(claims)[1:]).encode()
            token = sign(self.alternate if change == "wrong_key" else self.key, claims, header)
            if change == "tampered":
                head, _, sig = token.split(".")
                token = ".".join([head, encode(json.dumps(self.claims | {"sub": "admin"}).encode()), sig])
            self.respond(token)
            with self.subTest(change=change), self.assertRaises(PlatformError):
                self.finish()

    def test_issuer_audience_subject_nonce_and_time_are_mandatory(self):
        now = int(time.time())
        for change in ({"iss": self.issuer + "/"}, {"aud": "other"}, {"aud": ["rd-app", "other"], "azp": "rd-app"},
                       {"azp": "other"}, {"nonce": "not-the-current-flow"}, {"exp": now - 2}, {"iat": now + 180},
                       {"iat": now - 600}, {"nbf": now + 120}, {"exp": True}, {"sub": ""}, {"sub": "a\nb"},
                       {"sub": "a" * 256}, {"sub": None}, {"iat": None}):
            self.begin()
            self.respond(sign(self.key, self.claims | change))
            with self.subTest(change=change), self.assertRaises(PlatformError):
                self.finish()

    def test_kid_rotation_pins_key_material_until_configuration_reload(self):
        self.client = self.new(public_keys={"login": str(self.pem), "next": str(self.other)})
        self.begin()
        self.respond(sign(self.alternate, self.claims | {"aud": ["rd-app"], "azp": "rd-app"},
                          {"alg": "RS256", "kid": "next"}))
        self.assertEqual(self.finish(), "employee-9")
        copy = self.root / "temporary.pem"
        copy.write_bytes(self.pem.read_bytes())
        self.client = self.new(public_keys={"login": str(copy)})
        copy.write_bytes(self.other.read_bytes())
        self.begin()
        self.respond(sign(self.alternate, self.claims))
        with self.assertRaises(PlatformError):
            self.finish()

    def test_secret_basic_only_on_pinned_endpoint_never_follow_redirect(self):
        with patch.dict(os.environ, {"OIDC_TEST_CREDENTIAL": "client:password/+"}):
            self.client = self.new(client_secret_env="OIDC_TEST_CREDENTIAL")
            self.begin()
            self.respond()
            type(self).status = 307
            with self.assertRaises(PlatformError) as denied:
                self.finish()
        self.assertNotIn("password", str(denied.exception) + str(self.params))
        self.assertNotIn("mock-authorization-code", str(denied.exception))
        self.assertEqual(len(self.calls), 1)
        path, auth, data = self.calls[0]
        self.assertEqual(path, "/token")
        self.assertEqual(auth, "Basic " + base64.b64encode(b"rd-app:client%3Apassword%2F%2B").decode())
        self.assertNotIn("password", str(data))

    def test_untrusted_token_endpoint_responses_do_not_issue_sessions(self):
        for response in (b"[]", b"{}" * 100000, b'{"error":"secret details"}', b'{"id_token":"bad-token"}',
                         b'{"id_token":"duplicate","id_token":"duplicate"}', b"{" * 5000):
            self.begin()
            type(self).reply = response
            with self.assertRaises(PlatformError) as denied:
                self.finish()
            self.assertNotIn("secret details", str(denied.exception))

    def test_conflicting_token_lengths_and_non_standard_json_cannot_issue_a_session(self):
        self.respond()
        type(self).extra_length = True
        with self.assertRaises(PlatformError):
            self.finish()
        type(self).extra_length = False
        self.begin()
        self.respond(expires_in=float("nan"))
        with self.assertRaises(PlatformError):
            self.finish()

    def test_deadline_applies_to_the_whole_exchange_even_if_each_read_is_prompt(self):
        self.respond()
        type(self).slow = True
        with patch("rdplatform.enterprise_oidc._EXCHANGE_TIMEOUT", .08):
            with self.assertRaises(PlatformError):
                self.finish()

    def test_hash_claims_are_checked_when_present(self):
        self.claims.update(at_hash="invalid", c_hash="invalid")
        self.respond()
        with self.assertRaises(PlatformError):
            self.finish()
        self.begin()
        self.claims.update(at_hash=encode(hashlib.sha256(b"unused").digest()[:16]),
                           c_hash=encode(hashlib.sha256(b"mock-authorization-code").digest()[:16]))
        self.respond()
        self.assertEqual(self.finish(), "employee-9")

    def test_settings_reject_non_https_destinations_unsafe_keys_and_unexpected_fields(self):
        _, weak = generate(self.root, "weak", 1024)
        for change in ({"allow_loopback_http": False}, {"allow_loopback_http": 1}, {"client_id": ""},
                       {"token_endpoint": "http://example.invalid/token"},
                       {"issuer": "https://evil.invalid/\\login"}, {"authorization_endpoint": "https://user@id.invalid/a"},
                       {"issuer": "https://id.example.invalid/a?x=1"}, {"client_secret": "not-an-env-name"},
                       {"client_secret_env": "UNCONFIGURED_ENTERPRISE_TEST_ENV"}, {"public_keys": {}},
                       {"public_keys": {"login": "relative.pem"}}, {"public_keys": {"login": str(self.key)}},
                       {"public_keys": {"login": str(weak)}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.new(**change)
        secure = self.new(allow_loopback_http=False, issuer="https://id.example.invalid",
                          authorization_endpoint="https://id.example.invalid/login",
                          token_endpoint="https://id.example.invalid/token")
        self.assertEqual(secure.issuer, "https://id.example.invalid")
        with self.assertRaises(PlatformError):
            secure.start("http://public.example.invalid/callback")
