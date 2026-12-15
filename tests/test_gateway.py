"""Real loopback requests, without starting the platform or any external clients."""

import io
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from rdplatform import test_gateway
from rdplatform.domain import PlatformError
from rdplatform.store import Store


OLD = "CG-" + "a" * 64
NEW = "CG-" + "b" * 64


class GatewayTests(unittest.TestCase):
    def listen(self, server):
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def setUp(self):
        self.chosen = OLD
        self.calls = []
        self.upstream = []
        self.slow = Event()
        self.release = Event()
        self.addCleanup(self.release.set)
        case = self

        class Backend(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                case.upstream.append((self.path, self.headers))
                self.send_response({"/redirect": 302, "/error": 500}.get(self.path, 200))
                if self.path == "/redirect":
                    self.send_header("Location", "/unapproved")
                if self.path != "/missing":
                    self.send_header("X-RD-Group", NEW if self.path == "/wrong" else self.server.group)
                if self.path == "/duplicate":
                    self.send_header("X-RD-Group", self.server.group)
                if self.path == "/truncated":
                    self.send_header("Content-Length", "999")
                if self.path == "/bad-length":
                    self.send_header("Content-Length", "one")
                self.send_header("Set-Cookie", "fixture")
                self.end_headers()
                if self.path == "/slow":
                    case.slow.set()
                    for _ in range(30):
                        if case.release.wait(0.1):
                            break
                        try:
                            self.wfile.write(b"a")
                        except OSError:
                            break
                    return
                self.wfile.write(b"abcdef" if self.path == "/large" else self.server.group[-1:].encode())

        self.ports = {}
        for group in (OLD, NEW):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
            server.group = group
            self.ports[group] = self.listen(server)
        self.paths = ["/receipts", "/legacy", "/slow", "/redirect", "/wrong", "/missing",
                      "/duplicate", "/truncated", "/bad-length", "/large", "/error"]
        gateway = test_gateway.make_server(self, "lab", "P-A", self.ports, self.paths)
        self.assertEqual(gateway.server_address[0], "127.0.0.1")
        self.port = self.listen(gateway)

    def route_request(self, workspace, project, forward):
        self.calls.append((workspace, project))
        if not self.chosen:
            raise PlatformError("internal")
        return forward({"group": self.chosen})

    def get(self, path, method="GET", **headers):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=4)) as conn:
            conn.request(method, path, headers=headers)
            with conn.getresponse() as response:
                self.assertIsNone(response.getheader("Set-Cookie"))
                return response.status, response.read()

    def test_only_worker_selects_the_upstream_and_headers_are_not_carried(self):
        self.ports.clear()
        self.assertEqual(self.get("/receipts", Authorization="Bearer fixture", Cookie="fixture",
                                  **{"X-RD-Group": NEW}), (200, b"a"))
        self.chosen = NEW
        self.assertEqual(self.get("/legacy"), (200, b"b"))
        self.assertEqual(self.calls, [("lab", "P-A")] * 2)
        self.assertEqual([path for path, _ in self.upstream], ["/receipts", "/legacy"])
        for field in ("Authorization", "Cookie", "X-RD-Group"):
            self.assertIsNone(self.upstream[0][1].get(field))

    def test_unapproved_requests_do_not_count_toward_the_window(self):
        self.paths.append("/private")
        for path in ("/private", "/legacy?", "//legacy", "/receipts?group=old", "/receipts/../legacy"):
            self.assertEqual(self.get(path)[0], 404, path)
        for headers in ({"Host": "other.invalid"}, {"Origin": "https://other.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.get("/legacy", **headers)[0], 403)
        self.assertGreaterEqual(self.get("/receipts", "POST")[0], 400)
        self.assertEqual(self.get("/legacy", **{"Content-Length": "1"})[0], 400)
        self.assertFalse(self.calls)
        self.assertFalse(self.upstream)

    def test_bad_group_or_incomplete_response_is_a_gateway_error(self):
        with patch.object(test_gateway, "MAX_BYTES", 4):
            for path in ("/wrong", "/missing", "/duplicate", "/large", "/redirect", "/truncated", "/bad-length"):
                self.assertEqual(self.get(path)[0], 502, path)
        self.assertEqual(len(self.upstream), 7)
        self.assertEqual(self.get("/error")[0], 500)
        self.chosen = "CG-" + "0" * 64
        self.assertEqual(self.get("/receipts")[0], 502)
        self.chosen = None
        status, body = self.get("/receipts")
        self.assertEqual(status, 503)
        self.assertNotIn(b"internal", body)
        self.assertEqual(len(self.upstream), 8)

    def test_slow_upstream_has_a_deadline_and_does_not_block_other_requests(self):
        result = []
        with patch.object(test_gateway, "TIMEOUT", 0.3):
            thread = Thread(target=lambda: result.append(self.get("/slow")[0]), daemon=True)
            thread.start()
            self.assertTrue(self.slow.wait(2))
            self.assertEqual(self.get("/legacy"), (200, b"a"))
            thread.join(2)
            self.assertEqual(result, [504])
            self.release.set()

    def test_invalid_or_ambiguous_bindings_are_refused(self):
        for ports in ({OLD: 1}, {OLD: 1, NEW: 1}, {OLD: 1, NEW: True},
                      {OLD: 1, NEW: 0}, {OLD: 1, NEW: 65536}, {OLD: 1, "bad": 2}):
            with self.assertRaises(ValueError):
                test_gateway.make_server(self, "lab", "P-A", ports, self.paths)
        for paths in ([], ["//"], ["http://invalid"], ["/ok", "/ok"], ["/api/../other"], ["/x?"]):
            with self.assertRaises(ValueError):
                test_gateway.make_server(self, "lab", "P-A", self.ports, paths)


class GatewayCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.args = ["--data-dir", tmp.name, "--workspace", "lab", "--project", "P-A", "--port", "0",
                     "--path", "/receipts", "--upstream", OLD + "=8101", "--upstream", NEW + "=8102"]

    def test_unknown_data_dir_or_project_never_becomes_a_new_workspace(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            test_gateway.main(self.args)
        self.assertFalse(list(self.base.iterdir()))
        store = Store(self.base / "platform.sqlite3")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            test_gateway.main(self.args)
        with store.transaction(write=False) as db:
            self.assertFalse(store.workspaces(db))

    def test_command_reads_existing_scope_and_uses_same_store_for_observations(self):
        store = Store(self.base / "platform.sqlite3")
        with store.transaction() as db:
            store.save(db, "lab", {"projects": {"P-A": {}}})
        with patch.object(test_gateway, "make_server") as factory, redirect_stdout(io.StringIO()):
            test_gateway.main(self.args)
        worker = factory.call_args.args[0]
        self.assertEqual(worker.root, self.base.resolve() / "test-environments")
        with worker.store.transaction() as db:
            worker.store.save(db, "lab", {"updated": True})
        with store.transaction(write=False) as db:
            self.assertTrue(store.load(db, "lab")["updated"])
