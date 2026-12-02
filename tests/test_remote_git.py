import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform


class GitHTTP(BaseHTTPRequestHandler):
    def do_GET(self):
        self.respond()

    def do_POST(self):
        self.respond()

    def log_message(self, *_):
        pass

    def respond(self):
        request = urlsplit(self.path)
        if hook := getattr(self.server, "on_request", None):
            self.server.on_request = None
            hook()
        count = int(self.headers.get("Content-Length", "0"))
        env = {
            "PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": str(self.server.directory),
            "GIT_HTTP_EXPORT_ALL": "1", "REQUEST_METHOD": self.command, "PATH_INFO": request.path,
            "QUERY_STRING": request.query, "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(count), "HTTP_GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
        }
        response = subprocess.run(("git", "http-backend"), env=env, input=self.rfile.read(count),
                                  capture_output=True, check=True, timeout=10)
        header, body = response.stdout.split(b"\r\n\r\n", 1)
        headers = [tuple(line.decode().split(": ", 1)) for line in header.split(b"\r\n")]
        status = next((int(value.split()[0]) for key, value in headers if key.lower() == "status"), 200)
        self.send_response(status)
        for key, value in headers:
            if key.lower() not in {"status", "content-length"}:
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RemoteGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "developer"
        self.source.mkdir()
        GitWorkspace.git(self.source, "init", "--initial-branch=main")
        self.base = self.commit("print('original')\n")
        self.upstream = self.root / "engineering.git"
        GitWorkspace.git(self.root, "clone", "--bare", "--no-local", str(self.source), str(self.upstream))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), GitHTTP)
        self.server.directory = self.root
        worker = Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)
        self.spec = {"workspace": "engineering", "repo": "backend", "branch": "main",
                     "url": f"http://127.0.0.1:{self.server.server_port}/engineering.git",
                     "test_command": [sys.executable, "-B", "check.py"]}
        self.owner = Actor("运营管理员", "engineering", "owner")
        self.refresh_platform()

    def refresh_platform(self):
        with patch.dict(os.environ, AI_RD_GIT_REMOTES_JSON=json.dumps([self.spec])):
            self.platform = Platform(self.root / "state", tracked_repos={})

    def commit(self, text):
        (self.source / "check.py").write_text(text)
        GitWorkspace.git(self.source, "add", "check.py")
        GitWorkspace.git(self.source, "commit", "-m", "Check frozen remote version")
        return GitWorkspace.git(self.source, "rev-parse", "HEAD").stdout.strip()

    def op(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def test_remote_frozen_project_delivery_survives_remote_branch_rewrite_and_restart(self):
        state = self.platform.view(self.owner)
        self.assertEqual(state["remote_git_repositories"][0]["repo"], "backend")
        self.assertNotIn("backend", state["tracked_repositories"])
        self.assertEqual(self.op("sync_git_repository", repo="backend")["commit"], self.base)
        preview = self.op("preview_project", name="现有服务", mode="existing", repos="backend")
        self.assertEqual(preview["repos"][0]["baseline"], self.base)
        self.assertEqual(preview["repos"][0]["git_source"]["branch"], "main")
        project = self.op("create_project", name="现有服务", mode="existing", repos="backend",
                          baseline_commits={"backend": self.base})
        req = self.op("create_requirement", project=project["id"], title="检验远程基线", source="检查回执")
        self.op("confirm", requirement=req["id"], version=1)
        run = self.op("start_delivery", requirement=req["id"], version=1)

        candidate = self.commit("print('real remote candidate')\n")
        GitWorkspace.git(self.upstream, "fetch", str(self.source), "refs/heads/main:refs/heads/main")
        self.assertEqual(self.op("sync_git_repository", repo="backend")["commit"], candidate)
        change = self.op("tracked_commit", run=run["key"], repo="backend", commit=candidate)
        self.assertEqual(change["tasks"][0]["base"], self.base)
        GitWorkspace.git(self.upstream, "update-ref", "refs/heads/main", self.base)
        self.op("sync_git_repository", repo="backend")

        self.refresh_platform()
        status = self.op("tracked_validate", run=run["key"])
        self.assertEqual(status["status"], "tracked_verified")
        self.assertEqual(status["validation"][0]["commit"], candidate)
        self.assertIn("real remote candidate", status["validation"][0]["output"])
        self.assertEqual(GitWorkspace.git(self.upstream, "rev-parse", "refs/heads/main").stdout.strip(), self.base)

    def test_configured_sha256_upstream_pins_and_checks_a_full_candidate_commit(self):
        source = self.root / "source-256"
        upstream = self.root / "engineering-256.git"
        GitWorkspace.git(self.root, "init", "--initial-branch=main", "--object-format=sha256", str(source))
        GitWorkspace.git(self.root, "init", "--bare", "--object-format=sha256", str(upstream))
        self.source = source
        original = self.commit("print('original sha256')\n")
        GitWorkspace.git(upstream, "fetch", str(source), "refs/heads/main:refs/heads/main")
        self.spec.update(url=f"http://127.0.0.1:{self.server.server_port}/engineering-256.git", object_format="sha256")
        self.refresh_platform()
        self.assertEqual(len(original), 64)
        self.assertEqual(self.op("sync_git_repository", repo="backend")["commit"], original)
        project = self.op("create_project", name="现有 SHA-256 服务", mode="existing", repos="backend")
        req = self.op("create_requirement", project=project["id"], title="核对 SHA-256 回执", source="核对固定提交")
        self.op("confirm", requirement=req["id"], version=1)
        run = self.op("start_delivery", requirement=req["id"], version=1)
        candidate = self.commit("print('verified sha256 candidate')\n")
        GitWorkspace.git(upstream, "fetch", str(source), "refs/heads/main:refs/heads/main")
        self.assertEqual(self.op("sync_git_repository", repo="backend")["commit"], candidate)
        self.op("tracked_commit", run=run["key"], repo="backend", commit=candidate)
        checked = self.op("tracked_validate", run=run["key"])
        self.assertEqual(checked["validation"][0]["commit"], candidate)
        self.assertIn("verified sha256 candidate", checked["validation"][0]["output"])

    def test_sync_is_scoped_and_failure_preserves_last_verified_tip(self):
        editor = Actor("协作人", "engineering", "editor")
        with self.assertRaises(PlatformError) as denied:
            self.platform.apply(editor, "sync_git_repository", {"repo": "backend"})
        self.assertEqual(denied.exception.status, 403)
        other = Actor("另一空间", "elsewhere", "owner")
        self.assertEqual(self.platform.view(other)["remote_git_repositories"], [])
        with self.assertRaises(PlatformError):
            self.platform.apply(other, "sync_git_repository", {"repo": "backend"})
        with self.assertRaises(PlatformError):
            self.op("sync_git_repository", repo="backend", url="https://example.invalid")
        self.op("sync_git_repository", repo="backend")
        shutil.move(self.upstream, self.root / "offline.git")
        with self.assertRaises(PlatformError):
            self.op("sync_git_repository", repo="backend")
        self.assertEqual(self.platform.view(self.owner)["remote_git_repositories"][0]["commit"], self.base)

    def test_permission_changed_during_network_read_cannot_publish_the_tip(self):
        controller = Actor("权限管理员", "engineering", "owner")
        maintenance.register_bootstrap(self.platform.store, (self.owner, controller))
        self.op("sync_git_repository", repo="backend")
        self.commit("print('not yet authorized for sync')\n")
        GitWorkspace.git(self.upstream, "fetch", str(self.source), "refs/heads/main:refs/heads/main")

        def revoke_and_restore():
            for status in ("disabled", "active"):
                self.platform.apply(controller, "set_member_status", {"member": self.owner.identity, "status": status})

        self.server.on_request = revoke_and_restore
        with self.assertRaisesRegex(PlatformError, "操作权限已变化"):
            self.op("sync_git_repository", repo="backend")
        self.assertEqual(self.platform.view(self.owner)["remote_git_repositories"][0]["commit"], self.base)

    def test_same_alias_and_commit_cannot_substitute_a_different_origin(self):
        self.op("sync_git_repository", repo="backend")
        preview = self.op("preview_project", name="旧来源", mode="existing", repos="backend")
        shutil.copytree(self.upstream, self.root / "replacement.git")
        self.spec["url"] = self.spec["url"].replace("engineering.git", "replacement.git")
        self.refresh_platform()
        self.assertEqual(self.op("sync_git_repository", repo="backend")["commit"], self.base)
        with self.assertRaisesRegex(PlatformError, "Git 来源已更新"):
            self.op("create_project", name="旧来源", mode="existing", repos="backend",
                    baseline_commits={"backend": self.base}, git_sources={"backend": preview["repos"][0]["git_source"]})
