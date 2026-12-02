import json
import os
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

from rdplatform.integrations import post_json
from rdplatform.models import probe_model


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        requests = []
        self.requests = requests

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), body))
                if self.path == "/redirect":
                    self.send_response(307)
                    self.send_header("Location", "/unintended")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                result = {"choices": [{"message": {"content": "OK"}}]}
                self.wfile.write(json.dumps(result).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Receiver)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def test_compatible_model_probe_respects_namespace_scope(self):
        model = {"workspaces": ["store-demo"], "model": "example", "base_url": self.url + "/v1",
                 "token_env": "AI_RD_TEST_TOKEN"}
        with patch.dict(os.environ, {"AI_RD_TEST_TOKEN": "test-key"}):
            with self.assertRaises(PermissionError):
                probe_model(model, "other-space")
            self.assertEqual(probe_model(model, "store-demo"), "OK")
        self.assertEqual(len(self.requests), 1)

    def test_redirect_does_not_forward_credentials(self):
        from urllib.error import HTTPError
        with self.assertRaises(HTTPError) as error:
            post_json(self.url, "/redirect", "test-key", {})
        with error.exception:
            self.assertEqual(error.exception.code, 307)
        self.assertEqual([request[0] for request in self.requests], ["/redirect"])
