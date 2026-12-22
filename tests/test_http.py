import json
import tempfile
import unittest
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server


class HttpTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = build_server(Platform(folder.name), 0, {
            "owner-secret": Actor("owner", "store-demo", "owner"),
            "other-secret": Actor("other", "other-space", "viewer"),
        }, demo_token="owner-secret")
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def get(self, path, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return urlopen(Request(self.url + path, headers=headers), timeout=5)

    def test_static_assets_and_cookie_for_loopback_demo(self):
        with self.get("/") as page:
            cookie = page.headers["Set-Cookie"]
            self.assertIn("SameSite=Strict", cookie)
            self.assertNotIn("owner-secret", cookie)
            self.assertIn("研发", page.read().decode())
        with self.get("/app.js") as js:
            self.assertIn("javascript", js.headers["Content-Type"])

    def test_public_shell_serves_navigation_and_flow_assets_without_a_session(self):
        with self.get("/doc-shell.html") as page:
            html = page.read().decode()
        for module in ("workspace", "journey", "product-space", "business-gate", "acceptance-review", "doc-voice"):
            self.assertIn(f'/{module}.css', html)
            for extension, mime in (("js", "javascript"), ("css", "text/css")):
                with self.get(f"/{module}.{extension}") as resource:
                    self.assertIn(mime, resource.headers["Content-Type"])
                    self.assertFalse(resource.headers.get("Set-Cookie"))
                    self.assertTrue(resource.read())

        for module in ("doc-voice-audio", "doc-voice-outline", "doc-voice-qwen"):
            with self.get(f"/{module}.js") as script:
                self.assertIn("javascript", script.headers["Content-Type"])
                self.assertFalse(script.headers.get("Set-Cookie"))
                self.assertTrue(script.read())

    def test_api_requires_authentication_and_filters_workspace(self):
        with self.assertRaises(HTTPError) as denied:
            self.get("/api/workspace")
        with denied.exception:
            self.assertEqual(denied.exception.code, 401)
        with self.get("/api/workspace", "owner-secret") as owner:
            self.assertIn("REQ-042", json.load(owner)["requirements"])
        with self.get("/api/workspace", "other-secret") as other:
            self.assertNotIn("REQ-042", json.load(other)["requirements"])

    def test_cookie_post_requires_same_origin(self):
        body = json.dumps({"action": "demo_revision", "payload": {}}).encode()
        with self.get("/") as page:
            cookie = page.headers["Set-Cookie"].split(";", 1)[0]
        request = Request(self.url + "/api/actions", data=body, headers={
            "Content-Type": "application/json", "Cookie": cookie,
            "Origin": "https://unrelated.invalid",
        })
        with self.assertRaises(HTTPError) as denied:
            urlopen(request, timeout=5)
        with denied.exception:
            self.assertEqual(denied.exception.code, 403)
        request.add_header("Origin", self.url)
        with urlopen(request, timeout=5) as result:
            self.assertEqual(json.load(result)["result"]["number"], 2)
