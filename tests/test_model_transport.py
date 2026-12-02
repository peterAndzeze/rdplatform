import json
import os
import socket
import ssl
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import UnixStreamServer
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

from rdplatform import managed_qwen, model_transport, models
from rdplatform.checks import isolation_available


class ModelCatalogTests(unittest.TestCase):
    def test_local_classification_requires_an_explicit_provider_and_literal_loopback(self):
        for address in ("http://127.0.0.1:8080/v1", "http://[::1]:8080/v1"):
            with self.subTest(address=address):
                self.assertTrue(models.is_local(
                    {"provider": "local", "base_url": address}
                ))
                self.assertFalse(models.is_local({"base_url": address}))
        for address in (
            "https://127.0.0.1/v1", "http://localhost/v1", "http://127.1/v1",
            "http://127.0.0.2/v1", "http://2130706433/v1", "http://[::ffff:127.0.0.1]/v1",
            "http://[::1%en0]/v1", "http://127.0.0.1.example.test/v1",
            "http://127.0.0.1@example.test/v1", "http://example.test@127.0.0.1/v1",
            "http://[::1]example.test/v1", "http://127.0.0.1:0/v1",
            "http://127.0.0.1:/v1", "http://127.0.0.1:99999/v1", "http://127.0.0.1/v1?",
            "http://127.0.0.1/v1#x", "http://127.0.0.1/../v1", "http://127.0.0.1//v1",
            "http://127.0.0.1\\@example.test/v1", " http://127.0.0.1/v1",
            "http://127.0.0.1/\nv1",
        ):
            with self.subTest(address=address):
                self.assertFalse(models.is_local({"provider": "local", "base_url": address}))

    def test_opt_in_qwen_catalog_entry_is_tokenless_with_exact_workspace_scope(self):
        with patch.dict(os.environ, {"AI_RD_MODELS_JSON": "[]"}, clear=True):
            self.assertEqual(models.configured_models(), {})
            with patch.dict(os.environ, {"AI_RD_QWEN_URL": "http://127.0.0.1:8080/v1"}):
                entry = models.configured_models().get("local-qwen")
                self.assertIsNotNone(entry)
                self.assertEqual(entry["provider"], "local")
                self.assertEqual(entry["model"], "Qwen2.5-Coder-3B-Instruct-Q4_K_M")
                self.assertEqual(entry["workspaces"], ["store-demo"])
                self.assertNotIn("token_env", entry)
                self.assertEqual(entry.get("runtime"), "managed-qwen")
                self.assertTrue(entry["runtime_dir"].startswith("/"))
                with patch.dict(os.environ, {"AI_RD_QWEN_WORKSPACES": "demo,private"}):
                    self.assertEqual(models.configured_models()["local-qwen"]["workspaces"], ["demo", "private"])

    def test_catalog_rejects_wrong_transport_or_local_credentials(self):
        entry = {"id": "model", "label": "Model", "model": "fixture", "workspaces": ["store-demo"]}
        for connection in (
            {"provider": "local", "base_url": "http://localhost:8080/v1"},
            {"provider": "local", "base_url": "http://127.0.0.1:8080/v1"},
            {"provider": "local", "base_url": "http://127.0.0.1:8080/v1", "token_env": "CLOUD_TOKEN"},
            {"provider": "chat", "base_url": "http://127.0.0.1:8080/v1", "token_env": "CLOUD_TOKEN"},
            {"provider": "chat", "base_url": "https://example.test@other.test/v1", "token_env": "CLOUD_TOKEN"},
            {"provider": "chat", "base_url": "https://example.test./v1", "token_env": "CLOUD_TOKEN"},
        ):
            with self.subTest(connection=connection):
                with patch.dict(os.environ, {"AI_RD_MODELS_JSON": json.dumps([{**entry, **connection}])}, clear=True):
                    with self.assertRaises(ValueError):
                        models.configured_models()
        with patch.dict(os.environ, {"AI_RD_MODELS_JSON": json.dumps([{
            **entry, "base_url": "https://example.test:9443/v1", "token_env": "CLOUD_TOKEN",
        }])}, clear=True):
            self.assertEqual(models.configured_models()["model"]["base_url"], "https://example.test:9443/v1")


class ModelTransportTests(unittest.TestCase):
    def setUp(self):
        requests = []
        response_allowed = Event()
        self.requests = requests
        self.response_allowed = response_allowed

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), body))
                if self.path.startswith("/redirect/"):
                    self.send_response(307)
                    self.send_header("Location", "/unintended")
                    self.end_headers()
                    return
                if self.path.startswith("/requires-release/") and not response_allowed.wait(2):
                    self.send_error(408)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"OK"}}]}')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.model = {
            "provider": "local", "model": "fixture", "workspaces": ["store-demo"],
            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
        }

    def test_local_chat_ignores_proxies_and_does_not_resolve_dns_or_send_credentials(self):
        payload = {"model": "fixture", "messages": [{"role": "user", "content": "local fixture"}]}
        with patch.dict(os.environ, {
            "HTTP_PROXY": "http://192.0.2.2:8000", "http_proxy": "http://192.0.2.2:8000",
            "NO_PROXY": "", "no_proxy": "",
        }), patch.object(socket, "getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")):
            self.assertEqual(model_transport.chat(self.model, payload)["choices"][0]["message"]["content"], "OK")
        self.assertEqual(self.requests, [("/v1/chat/completions", None, payload)])

    def test_builtin_qwen_never_uses_the_tcp_listener_at_its_logical_url(self):
        with TemporaryDirectory() as directory:
            model = {**self.model, "id": "local-qwen", "runtime": "managed-qwen", "runtime_dir": directory}
            with self.assertRaises(OSError):
                model_transport.chat(model, {"content": "fixture"})
        self.assertEqual(self.requests, [])

    def test_ipv6_loopback_without_a_port_connects_to_the_literal_address(self):
        model = {**self.model, "base_url": "http://[::1]/v1"}
        with patch.object(socket, "socket") as socket_factory:
            connection = socket_factory.return_value
            connection.connect.side_effect = ConnectionRefusedError
            with self.assertRaises(ConnectionRefusedError):
                model_transport.chat(model, {"content": "fixture"})
        socket_factory.assert_called_once_with(socket.AF_INET6, socket.SOCK_STREAM)
        connection.connect.assert_called_once_with(("::1", 80))

    def test_chat_does_not_follow_redirects_with_payload(self):
        model = {**self.model, "base_url": self.model["base_url"].replace("/v1", "/redirect")}
        with self.assertRaises(model_transport.ModelHTTPError) as error:
            model_transport.chat(model, {"content": "test payload"})
        self.assertEqual(error.exception.code, 307)
        self.assertEqual([request[0] for request in self.requests], ["/redirect/chat/completions"])

    def test_transport_releases_authorization_before_reading_the_response(self):
        model = {**self.model, "base_url": self.model["base_url"].replace("/v1", "/requires-release")}

        @contextmanager
        def authorize():
            yield
            self.response_allowed.set()

        self.assertEqual(model_transport.chat(model, {"content": "fixture"}, authorize=authorize, timeout=3)
                         ["choices"][0]["message"]["content"], "OK")
        self.assertEqual(len(self.requests), 1)

    def test_rejected_authorization_never_writes_the_request(self):

        @contextmanager
        def deny():
            raise PermissionError("blocked")
            yield

        with self.assertRaises(PermissionError):
            model_transport.chat(self.model, {"content": "fixture"}, authorize=deny)
        self.assertEqual(self.requests, [])

    def test_remote_chat_without_authorization_fails_before_connecting(self):
        model = {**self.model, "provider": "chat", "base_url": "https://example.test/v1",
                 "token_env": "AI_RD_TEST_TOKEN"}
        with patch.dict(os.environ, {"AI_RD_TEST_TOKEN": "fixture"}), patch.object(
            socket, "getaddrinfo", side_effect=AssertionError("unauthorized connection")
        ):
            with self.assertRaises(PermissionError):
                model_transport.chat(model, {"content": "fixture"})

    def test_remote_does_not_fall_back_to_plaintext_when_tls_fails(self):
        model = {**self.model, "provider": "chat", "base_url": self.model["base_url"].replace("http:", "https:"),
                 "token_env": "AI_RD_TEST_TOKEN"}

        @contextmanager
        def authorize():
            yield

        with patch.dict(os.environ, {"AI_RD_TEST_TOKEN": "fixture",
                                     "HTTPS_PROXY": "http://192.0.2.2:8000", "NO_PROXY": ""}):
            with self.assertRaises(ssl.SSLError):
                model_transport.chat(model, {"content": "fixture"}, authorize=authorize, timeout=2)
        self.assertEqual(self.requests, [])

    def test_local_probe_only_sends_the_fixed_fixture_in_an_allowed_workspace(self):
        with self.assertRaises(PermissionError):
            models.probe_model(self.model, "other-space")
        self.assertEqual(models.probe_model(self.model, "store-demo"), "OK")
        self.assertEqual(self.requests, [("/v1/chat/completions", None, {
            "model": "fixture", "messages": [{"role": "user", "content": "Reply with OK only."}], "max_tokens": 16,
        })])


@unittest.skipUnless(isolation_available(), "managed Qwen verifies macOS Unix socket credentials")
class ManagedQwenTransportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.received = received = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"choices":[]}')

            def log_message(self, *args):
                pass

        socket_path = self.directory / "qwen.sock"
        server = UnixStreamServer(str(socket_path), Receiver)
        socket_path.chmod(0o600)
        ready = Thread(target=server.serve_forever, daemon=True)
        ready.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.model = {
            "id": "local-qwen", "provider": "local", "runtime": "managed-qwen",
            "runtime_dir": str(self.directory), "base_url": "http://127.0.0.1:18089/v1",
        }

    def test_managed_chat_writes_to_the_registered_peer(self):
        managed_qwen.record_process(self.directory, os.getpid())
        self.assertEqual(model_transport.chat(self.model, {"content": "fixture"}), {"choices": []})
        self.assertEqual([json.loads(item) for item in self.received], [{"content": "fixture"}])

    def test_managed_chat_rejects_a_peer_running_different_weights_before_sending(self):
        managed_qwen.record_process(self.directory, os.getpid())
        different = {**self.model, "model": "Qwen2.5-Coder-0.5B-Instruct-Q4_K_M"}
        with self.assertRaises(PermissionError):
            model_transport.chat(different, {"content": "private fixture"})
        self.assertEqual(self.received, [])

    def test_replacement_peer_or_reused_pid_receives_no_request_bytes(self):
        actual = managed_qwen.process_identity(os.getpid())
        for recorded in (
            {**actual, "pid": os.getpid() + 1},
            {**actual, "started": [actual["started"][0] - 1, actual["started"][1]]},
        ):
            with self.subTest(recorded=recorded):
                record_path = self.directory / "process.json"
                record_path.write_text(json.dumps(recorded))
                record_path.chmod(0o600)
                with self.assertRaises(PermissionError):
                    model_transport.chat(self.model, {"content": "fixture"})
                self.assertEqual(self.received, [])


class LocalRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(isolation_available(), "runtime launcher requires the macOS process sandbox")
    def test_start_rejects_weights_that_do_not_match_the_pinned_digest(self):
        from rdplatform import local_runtime

        with TemporaryDirectory() as scratch:
            weights = Path(scratch) / "model.gguf"
            weights.write_bytes(b"GGUF fixture")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                local_runtime.start(Path("/usr/bin/true"), weights, 18089)
