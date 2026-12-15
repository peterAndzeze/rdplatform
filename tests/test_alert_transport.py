"""Signed canary acknowledgements through an isolated test listener."""

import hmac
import json
import os
import unittest
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from unittest.mock import patch

from rdplatform import alert_transport as alerts


CONFIG = "AI_RD_CANARY_CHANNELS_JSON"
TOKEN = "RD_CANARY_TEST_SECRET"
KEY = "测试密钥" * 3
EVENT = "a" * 64
SCOPE = ("lab", "P-A")
PAYLOAD = {"id": EVENT, "workspace": "lab", "project": "P-A", "owner": "测试负责人", "status": "已停止"}
CHANNEL = dict(workspace="lab", project="P-A", owner="测试负责人", url="https://hooks.example/alerts", secret_env=TOKEN)
ACK = json.dumps({"accepted": True, "id": EVENT}, indent=2).encode()


def signed(data):
    return "sha256=" + hmac.digest(KEY.encode(), data, "sha256").hex()


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {TOKEN: KEY}, clear=True))

    def load(self, *rows):
        os.environ[CONFIG] = json.dumps(rows)
        return alerts.configured()

    def test_opt_in_scope_and_key_rotation(self):
        self.assertEqual(alerts.configured(), {})
        original = self.load(CHANNEL)[SCOPE]
        self.assertEqual(original.owner, CHANNEL["owner"])
        self.assertNotIn(KEY, repr(original))
        self.assertRegex(original.fingerprint, r"^[0-9a-f]{64}$")
        self.assertEqual(original, self.load(dict(reversed(list(CHANNEL.items()))))[SCOPE])
        for field, value in (("workspace", "other"), ("project", "P-B"), ("owner", "值班人员"),
                             ("url", "https://hooks.example/v2/alerts")):
            row = dict(CHANNEL, **{field: value})
            current = self.load(row)[row["workspace"], row["project"]]
            self.assertNotEqual(original.fingerprint, current.fingerprint)
        os.environ[TOKEN] = "k" * 32
        self.assertNotEqual(original.fingerprint, self.load(CHANNEL)[SCOPE].fingerprint)

    def test_reject_ambiguous_scopes_unknown_fields_and_invalid_secrets(self):
        for rows in ((CHANNEL, dict(CHANNEL, owner="other")), (dict(CHANNEL, extra="invalid"),),
                     (dict(CHANNEL, workspace="../other"),), (dict(CHANNEL, project=""),),
                     (dict(CHANNEL, owner="bad\nname"),), (dict(CHANNEL, secret_env="UNSET"),)):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.load(*rows)
        for raw in ("{}", "null", "[false]", '[{"workspace":"a","workspace":"b"}]'):
            os.environ[CONFIG] = raw
            with self.assertRaises(ValueError):
                alerts.configured()
        os.environ[TOKEN] = "s" * 31
        with self.assertRaises(ValueError) as caught:
            self.load(CHANNEL)
        self.assertNotIn(os.environ[TOKEN], str(caught.exception))

    def test_only_explicit_fixed_destinations(self):
        for url in ("http://localhost:9000/a", "http://127.0.0.2:80/a", "http://127.0.0.1.other:80/a",
                    "http://[::1]:9000/a", "https://user:password@example/a", "https://example/",
                    "https://example/alerts?", "https://example/a#", "https://example/a?target=other",
                    "https://example/a%3F", "https://example:0/a", "https://example:65536/a",
                    "https://example//b", "https://example/a/../b", "https://example/\na"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.load(dict(CHANNEL, url=url))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        case = self
        self.calls = []
        self.status = 200
        self.body = ACK
        self.signature = signed(ACK)
        self.delay = False
        self.unblock = Event()

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                case.calls.append((self.path, self.headers, data))
                self.send_response(case.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(case.body)))
                if case.status == 307:
                    self.send_header("Location", "/different")
                if case.signature:
                    self.send_header("X-RD-Signature", case.signature)
                self.end_headers()
                if case.delay:
                    case.unblock.wait(2)
                    return
                self.wfile.write(case.body)

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Endpoint))
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(self.unblock.set)
        row = dict(CHANNEL, url=f"http://127.0.0.1:{server.server_port}/alerts")
        self.enterContext(patch.dict(os.environ, {CONFIG: json.dumps([row]), TOKEN: KEY}, clear=True))
        self.channel = alerts.configured()[SCOPE]

    def test_signed_delivery_and_repeat_use_same_bytes_and_idempotency_key(self):
        for self.status in (201, 200):
            self.assertEqual(alerts.send(self.channel, PAYLOAD), sha256(ACK).hexdigest())
            path, headers, data = self.calls[-1]
            self.assertEqual(path, "/alerts")
            self.assertEqual(json.loads(data), PAYLOAD)
            self.assertEqual(headers["X-RD-Signature"], signed(data))
            self.assertEqual(headers["Idempotency-Key"], EVENT)
            self.assertNotIn(KEY, data.decode() + str(headers))
        self.assertEqual(self.calls[0][2], self.calls[1][2])

    def test_invalid_or_revoked_scope_never_sends(self):
        for data in ({}, {"id": "x" * 64}, {"id": 10}, dict(PAYLOAD, workspace="other"),
                     dict(PAYLOAD, project="P-B"), dict(PAYLOAD, owner="other")):
            with self.subTest(data=data), self.assertRaises(alerts.DeliveryError):
                alerts.send(self.channel, data)
        for update in ({TOKEN: "k" * 32}, {CONFIG: "[]"}):
            with patch.dict(os.environ, update), self.assertRaises(alerts.DeliveryError):
                alerts.send(self.channel, PAYLOAD)
        connect = alerts.HTTPConnection.connect

        def revoke(conn):
            connect(conn)
            del os.environ[TOKEN]

        with patch.object(alerts.HTTPConnection, "connect", revoke), self.assertRaises(alerts.DeliveryError):
            alerts.send(self.channel, PAYLOAD)
        self.assertEqual(self.calls, [])

    def test_accept_only_signed_matching_strict_acknowledgements(self):
        for self.signature in ("", signed(b"wrong"), "sha256=" + "a" * 64):
            with self.assertRaises(alerts.DeliveryError):
                alerts.send(self.channel, PAYLOAD)
        for self.body in (b"not JSON", ACK + b" " * 4096, ACK.replace(EVENT.encode(), b"0" * 64),
                          ACK.replace(b"true", b"1"), ACK.replace(b"true", b"false"),
                          ACK.replace(b"{", b'{"accepted":false,'), ACK.replace(b"{", b'{"unexpected":0,')):
            self.signature = signed(self.body)
            with self.assertRaises(alerts.DeliveryError):
                alerts.send(self.channel, PAYLOAD)

    def test_revocation_during_connect_blocks_the_post(self):
        connected = Event()
        connect = alerts.HTTPConnection.connect

        def dial(conn):
            connect(conn)
            connected.set()

        with patch.object(alerts.HTTPConnection, "connect", dial), self.assertRaises(alerts.AuthorityChanged):
            alerts.send(self.channel, PAYLOAD, authorized=lambda: not connected.is_set())
        self.assertTrue(connected.is_set())
        self.assertFalse(self.calls)
        self.assertEqual(alerts.send(self.channel, PAYLOAD, authorized=lambda: True), sha256(ACK).hexdigest())
        self.assertEqual(len(self.calls), 1)

    def test_redirects_and_pending_or_error_responses_are_never_receipts(self):
        for self.status in (202, 307, 500):
            with self.assertRaises(alerts.DeliveryError):
                alerts.send(self.channel, PAYLOAD)
        self.assertEqual([row[0] for row in self.calls], ["/alerts"] * 3)

    def test_timeout_and_network_errors_reveal_no_secrets(self):
        dialed = Event()

        def slow_connect(conn):
            self.unblock.wait(2)
            dialed.set()
            raise TimeoutError

        with patch.object(alerts, "TIMEOUT", 0.2), patch.object(alerts.HTTPConnection, "connect", slow_connect):
            with self.assertRaises(alerts.DeliveryError):
                alerts.send(self.channel, PAYLOAD)
            self.assertFalse(dialed.is_set())
            self.unblock.set()
            self.assertTrue(dialed.wait(2))
            self.unblock.clear()
            self.assertFalse(self.calls)
        self.delay = True
        with patch.object(alerts, "TIMEOUT", 0.2), self.assertRaises(alerts.DeliveryError):
            alerts.send(self.channel, PAYLOAD)
        with patch.object(alerts.HTTPConnection, "connect", side_effect=OSError(KEY)):
            with self.assertRaises(alerts.DeliveryError) as caught:
                alerts.send(self.channel, PAYLOAD)
        self.assertNotIn(KEY, str(caught.exception))
