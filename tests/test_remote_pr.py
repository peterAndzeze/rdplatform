import hmac
import json
import os
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPResponse
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from rdplatform import access, maintenance, pr_review_automation, remote_pr, workflow
from rdplatform.checks import isolated_command, isolation_available
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.server import build_server
from rdplatform.tracked import IntegrationBinding
from tests.test_remote_git import GitHTTP


class RemoteCIReceiptTests(unittest.TestCase):
    def test_ci_retries_truncated_transport_but_rejects_complete_invalid_payloads(self):
        config = remote_pr.Publication("http://127.0.0.1:8080", "team/engine", "ai-rd", (19,), None, None)
        cases = [
            (b"Content-Length: 9\r\n\r\n{}", True),
            (b"Transfer-Encoding: chunked\r\n\r\n9\r\n{}", True),
            (b"Content-Length: 1\r\n\r\n{", False),
            (b"Content-Length: 1048577\r\n\r\n{}", False),
        ]
        for payload, temporary in cases:
            with self.subTest(payload=payload):
                connection = Mock()
                connection.makefile.return_value = BytesIO(b"HTTP/1.1 200 OK\r\n" + payload)
                response = HTTPResponse(connection)
                response.begin()
                with patch.object(remote_pr, "build_opener") as opener:
                    opener.return_value.open.return_value = response
                    with self.assertRaises(PlatformError) as error:
                        remote_pr._request(config, "/pulls/4", ci_read=True)
                self.assertEqual(isinstance(error.exception, remote_pr.CIUnavailable), temporary)

    def test_ci_requires_exact_repository_branch_commit_and_trusted_workflow(self):
        context = {"repository": "team/engine", "branch": "ai-rd/eng/test", "commit": "b" * 40,
                   "base": "a" * 40, "target": "main", "pull": 4}
        config = remote_pr.Publication("http://127.0.0.1:8080", "team/engine", "ai-rd", (19,), None, None)
        same_repo = {"full_name": config.repository}
        pull = {"number": 4, "state": "open", "head": {"ref": context["branch"], "sha": context["commit"], "repo": same_repo},
                "base": {"ref": "main", "sha": context["base"], "repo": same_repo}}
        current = {"id": 51, "workflow_id": 19, "run_attempt": 1, "head_sha": context["commit"],
                   "head_branch": context["branch"], "repository": same_repo, "head_repository": same_repo,
                   "event": "push", "status": "completed", "conclusion": "success"}
        stale = {**current, "head_sha": "c" * 40}
        with patch.object(remote_pr, "_request", side_effect=[pull, {"workflow_runs": [stale]}, pull, {"workflow_runs": [current]}]):
            with self.assertRaises(remote_pr.CIPending):
                remote_pr.verify_ci(config, context, lambda: None)
            evidence = remote_pr.verify_ci(config, context, lambda: None)
        self.assertEqual(evidence[0]["head_sha"], context["commit"])
        self.assertEqual(evidence[0]["id"], 51)

        for invalid in (None, {**current, "id": None}, {**current, "run_attempt": True},
                        {**current, "workflow_id": "19"}):
            with self.subTest(invalid=invalid), patch.object(remote_pr, "_request",
                    side_effect=[pull, {"workflow_runs": [stale, {**current, "workflow_id": 20}, invalid]}]):
                with self.assertRaisesRegex(PlatformError, "回执格式不合法") as error:
                    remote_pr.verify_ci(config, context, lambda: None, observations=[])
                self.assertNotIsInstance(error.exception, remote_pr.CIPending)

        with patch.object(remote_pr, "_request", side_effect=[pull, {"workflow_runs": [{**current, "status": []}]}]):
            with self.assertRaisesRegex(PlatformError, "回执状态不合法") as error:
                remote_pr.verify_ci(config, context, lambda: None, observations=[], known={19: current})
            self.assertNotIsInstance(error.exception, remote_pr.CIPending)

        with patch.object(remote_pr, "_request", side_effect=[pull, {"workflow_runs": [current, {
                **current, "run_attempt": 2, "conclusion": "failure"}]}]):
            with self.assertRaises(PlatformError):
                remote_pr.verify_ci(config, context, lambda: None)

        observations = []
        multi = remote_pr.Publication(config.api_url, config.repository, config.branch_prefix, (19, 20), None, None)
        other_failure = {**current, "workflow_id": 20, "conclusion": "failure"}
        with patch.object(remote_pr, "_request", side_effect=[pull, {"workflow_runs": []}, {"workflow_runs": [other_failure]}]):
            with self.assertRaises(remote_pr.CIFailed):
                remote_pr.verify_ci(multi, context, lambda: None, observations=observations)
        self.assertEqual([row["receipt"]["workflow_id"] for row in observations], [20])

        newer = {**current, "run_attempt": 2, "status": "in_progress", "conclusion": None}
        cancelled_earlier = {**current, "conclusion": "cancelled"}
        with patch.object(remote_pr, "_request", side_effect=[pull, {"workflow_runs": [cancelled_earlier]}]):
            with self.assertRaisesRegex(remote_pr.CIPending, "较早或冲突的回执"):
                remote_pr.verify_ci(config, context, lambda: None, known={19: newer})


class ForgeHTTP(GitHTTP):
    def respond(self):
        url = urlsplit(self.path)
        if not url.path.startswith("/api/repos/"):
            return super().respond()
        owner, name, endpoint = url.path.removeprefix("/api/repos/").split("/", 2)
        repo = f"{owner}/{name}"
        query = parse_qs(url.query)
        if self.command == "GET" and (repo, endpoint) in self.server.ci_faults:
            self.server.ci_fault_reads.append((repo, endpoint))
            status = self.server.ci_faults[repo, endpoint]
            if status is not None:
                return self.write_json(status, {})
            self.close_connection = True
            return
        if endpoint == "pulls" and self.command == "GET":
            if callback := self.server.on_pull_lookup:
                self.server.on_pull_lookup = None
                callback()
            value = [self.server.pull(repo, row) for row in self.server.pulls.get(repo, [])
                     if f"{owner}:{row['head']}" == query["head"][0] and row["base"] == query["base"][0]]
            return self.write_json(200, value)
        if endpoint == "pulls" and self.command == "POST":
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            rows = self.server.pulls.setdefault(repo, [])
            row = {"number": len(rows) + 1, **payload}
            rows.append(row)
            if self.server.lose_create_response:
                self.server.lose_create_response = False
                return self.write_json(502, {})
            return self.write_json(201, self.server.pull(repo, row))
        if endpoint.startswith("pulls/comments/"):
            identifier = int(endpoint.rsplit("/", 1)[-1])
            row = self.server.comments.get((repo, identifier))
            if row is None:
                return self.write_json(404, {})
            pull = row["pull"]
            return self.write_json(200, {**row, "id": identifier,
                "pull_request_url": f"http://127.0.0.1:{self.server.server_port}/api/repos/{repo}/pulls/{pull}"})
        if endpoint.startswith("pulls/"):
            row = self.server.pulls[repo][int(endpoint.split("/")[-1]) - 1]
            return self.write_json(200, self.server.pull(repo, row))
        if endpoint == "actions/workflows/7/runs":
            return self.write_json(200, {"workflow_runs": self.server.workflow_runs(repo, query)})
        return self.write_json(404, {})

    def write_json(self, status, value):
        payload = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class Forge(ThreadingHTTPServer):
    def __init__(self, directory, commands, port=0):
        super().__init__(("127.0.0.1", port), ForgeHTTP)
        self.directory = directory
        self.commands = commands
        self.pulls = {}
        self.comments = {}
        self.on_pull_lookup = None
        self.lose_create_response = False
        self.held_ci = False
        self.ci_attempt = 1
        self.ci_output = {}
        self.ci_reads = []
        self.ci_faults = {}
        self.ci_fault_reads = []

    def git(self, repo, *args):
        return GitWorkspace.git(self.directory / (repo + ".git"), *args)

    def pull(self, repo, row):
        sides = {side: {"ref": row[side], "repo": {"full_name": repo},
                         "sha": self.git(repo, "rev-parse", f"refs/heads/{row[side]}").stdout.strip()}
                 for side in ("base", "head")}
        return {**sides, "number": row["number"], "state": "open"}

    def workflow_runs(self, repo, query):
        sha, branch = query["head_sha"][0], query["branch"][0]
        branch_sha = self.git(repo, "rev-parse", f"refs/heads/{branch}").stdout.strip()
        self.ci_reads.append((repo, branch, sha))
        assert sha == branch_sha
        same_repo = {"full_name": repo}
        row = {"id": 101 + list(self.commands).index(repo), "run_attempt": self.ci_attempt, "workflow_id": 7,
               "head_branch": branch, "head_sha": branch_sha, "event": "push",
               "repository": same_repo, "head_repository": same_repo, "status": "completed", "conclusion": "success"}
        if self.held_ci:
            return [{**row, "head_sha": "f" * 40}]
        key = (repo, branch_sha)
        if key not in self.ci_output:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                archive = root / "candidate.zip"
                self.git(repo, "archive", "--format=zip", f"--output={archive}", branch_sha)
                from rdplatform.tracked import TrackedDelivery
                TrackedDelivery.unpack(archive, root / "source")
                source = root / "source"
                scratch = root / "scratch"
                scratch.mkdir()
                command = isolated_command(self.commands[repo], source, scratch)
                env = {"TMPDIR": str(scratch), "HOME": str(scratch), "PATH": "/usr/bin:/bin", "PYTHONUTF8": "1"}
                output = subprocess.run(command, cwd=source, env=env, capture_output=True, text=True, timeout=18)
            self.ci_output[key] = (output.returncode, output.stdout + output.stderr)
        return [{**row, "conclusion": "success" if self.ci_output[key][0] == 0 else "failure"}]


@unittest.skipUnless(isolation_available(), "isolated remote Git checks require the macOS sandbox")
class RemotePublicationFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.root.joinpath("team").mkdir()
        self.repos = ("one", "two")
        command = (sys.executable, "-B", "check.py")
        for name in self.repos:
            checkout = self.root / name
            checkout.mkdir()
            GitWorkspace.git(checkout, "init", "--initial-branch=main")
            self.write_sources(checkout, name)
            GitWorkspace.git(checkout, "add", ".")
            GitWorkspace.git(checkout, "commit", "-m", "Test baseline")
            bare = self.root / "team" / (name + ".git")
            GitWorkspace.git(self.root, "clone", "--bare", "--no-local", str(checkout), str(bare))
            GitWorkspace.git(bare, "config", "http.receivepack", "true")
        self.forge = Forge(self.root, {f"team/{name}": command for name in self.repos})
        worker = Thread(target=self.forge.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.forge.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.forge.shutdown)
        url = f"http://127.0.0.1:{self.forge.server_port}"
        settings = [{"workspace": "engineering", "repo": name, "branch": "main", "url": f"{url}/team/{name}.git",
                     "test_command": list(command), "publication": {"api_url": url + "/api",
                         "repository": f"team/{name}", "branch_prefix": "ai-rd", "workflows": [7]}} for name in self.repos]
        with patch.dict(os.environ, {"AI_RD_GIT_REMOTES_JSON": json.dumps(settings), "AI_RD_MODELS_JSON": "[]"}):
            self.platform = Platform(self.root / "state", tracked_repos={},
                development_proposal=self.propose,
                integration_bindings={("engineering", frozenset(self.repos)): IntegrationBinding("two", "joint.py", "固定联调")})
        self.owner = Actor("工程负责人", "engineering", "owner", "engineering-owner")
        maintenance.register_bootstrap(self.platform.store, (self.owner,))
        self.model = "fixture-qwen"
        self.platform.models[self.model] = {"id": self.model, "label": "Fixture", "model": "fixture", "runtime": "managed-qwen", "provider": "local",
             "base_url": "http://127.0.0.1:8795/v1", "workspaces": ["engineering"]}
        self.on_proposal = None
        for name in self.repos:
            self.op("sync_git_repository", repo=name)
        self.project = self.op("create_project", name="工程项目", mode="existing", repos="one,two")["id"]
        self.prepare_delivery()
        for row in self.op("configure_employees"):
            if row["role"] == "业务系统开发":
                self.developer = access.employee_id(row)
            if row["role"] == "研发":
                self.reviewer = access.employee_id(row)
            self.op("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(row),
                    repos=list(self.repos), write_repos=list(self.repos) if row["role"] == "业务系统开发" else [],
                    environments={"test": ["test"]} if row["role"] == "测试" else {})

    def propose(self, model, requirement, base, files):
        if self.on_proposal:
            callback, self.on_proposal = self.on_proposal, None
            callback()
        return {"edits": [{"path": "check.py", "old": "before", "new": "after"}]}, {"request": "qa"}

    def op(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def launch(self):
        self.op("start_workflow", run=self.run, development_model=self.model, publish_pull_requests=True,
                source_paths="one:check.py\ntwo:check.py", dependencies="two:one")

    def drain(self):
        for _ in range(12):
            if not self.platform.dispatch.tick():
                break
        return self.platform.view(self.owner)["runs"][self.run]

    def revoke_and_restore(self):
        self.op("revoke_access_grant", project=self.project, kind="employee", subject=self.developer)
        self.op("set_access_grant", project=self.project, kind="employee", subject=self.developer,
                repos=list(self.repos), write_repos=list(self.repos), environments={})

    def external_refs(self):
        return {name: self.forge.git(f"team/{name}", "for-each-ref", "--format=%(objectname)", "refs/heads/ai-rd").stdout
                for name in self.repos}

    def queue_test_deployment(self):
        self.launch()
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "completed",
                         [step.get("detail") for step in run["workflow"]["stages"]])
        release = self.op("deploy_test", run=self.run)
        return run, release

    def deployment_status(self, release):
        return self.platform.view(self.owner)["test_environments"][self.project]["releases"][release["id"]]


class RemotePublicationTests(RemotePublicationFixture):
    def write_sources(self, checkout, name):
        (checkout / "check.py").write_text("print('before')\n")
        if name == "two":
            (checkout / "joint.py").write_text(
                'import json, sys\n'
                'from pathlib import Path\n'
                'manifest = Path(sys.argv[1])\n'
                'assert all("after" in (manifest.parent / entry["path"] / "check.py").read_text() '
                'for entry in json.loads(manifest.read_text())["repositories"].values())\n'
            )

    def prepare_delivery(self):
        req = self.op("create_requirement", project=self.project, title="记录交付检查状态", source="更新检查输出")
        self.op("confirm", requirement=req["id"], version=1)
        self.run = self.op("start_delivery", requirement=req["id"], version=1)["key"]

    def block_for_model_handoff(self):
        original = self.platform.models[self.model]
        original["runtime_dir"] = "/private/tmp/test-qwen-a"
        self.platform.models["second-qwen"] = {**original, "id": "second-qwen", "label": "B", "model": "fixture-b",
                                               "runtime_dir": "/private/tmp/test-qwen-b"}
        calls = []

        def propose(model, requirement, base, files):
            repo = requirement["repository"]
            calls.append((model["id"], repo))
            if repo == "two" and model["id"] == self.model:
                raise PlatformError("本机模型 A 不可用")
            return self.propose(model, requirement, base, files)

        self.platform.development.propose = propose
        self.launch()
        blocked = self.drain()
        self.assertEqual(blocked["workflow"]["status"], "blocked")
        self.assertEqual(calls, [(self.model, "one"), (self.model, "two")])
        return blocked, calls

    def test_model_handoff_preserves_checked_upstream_and_completes_remote_group(self):
        blocked, calls = self.block_for_model_handoff()
        step = blocked["workflow"]["stages"][1]
        checkpoint = step.get("model_checkpoint", {})
        self.assertEqual(checkpoint.get("next_repository"), "two")
        first = step["receipt"]["repositories"][0]["commit"]
        self.assertEqual(self.external_refs(), {"one": "", "two": ""})
        self.op("switch_development_model", run=self.run, checkpoint=checkpoint["id"], development_model="second-qwen")
        completed = self.drain()
        self.assertEqual(completed["workflow"]["status"], "completed")
        self.assertEqual(calls, [(self.model, "one"), (self.model, "two"), ("second-qwen", "two")])
        self.assertEqual(completed["commit_group"]["commits"][0]["commit"], first)
        self.assertEqual(completed["remote_delivery"]["group"], completed["commit_group"])
        self.assertEqual(completed["workflow"]["stages"][1]["model_handoffs"][0]["to_model"]["id"], "second-qwen")

    def test_model_handoff_rejects_cloud_scope_changes_and_revoked_employee(self):
        blocked, _ = self.block_for_model_handoff()
        checkpoint = blocked["workflow"]["stages"][1].get("model_checkpoint", {}).get("id")
        self.assertIsNotNone(checkpoint)
        args = {"run": self.run, "checkpoint": checkpoint, "development_model": "second-qwen"}
        self.platform.models["cloud"] = {"id": "cloud", "label": "cloud", "provider": "chat",
            "model": "cloud", "base_url": "https://example.test/v1", "token_env": "FAKE_TOKEN", "workspaces": [self.owner.workspace]}
        with self.assertRaises(PlatformError) as cloud:
            self.op("switch_development_model", **{**args, "development_model": "cloud"})
        self.assertEqual(cloud.exception.status, 403)
        with self.assertRaises(PlatformError):
            self.op("switch_development_model", **args, source_paths="two:extra.py")
        self.revoke_and_restore()
        with self.assertRaises(PlatformError) as revoked:
            self.op("switch_development_model", **args)
        self.assertEqual(revoked.exception.status, 403)
        self.assertEqual(self.external_refs(), {"one": "", "two": ""})

    def test_model_handoff_revoked_during_successor_call_cannot_publish(self):
        blocked, calls = self.block_for_model_handoff()
        checkpoint = blocked["workflow"]["stages"][1]["model_checkpoint"]["id"]
        self.op("switch_development_model", run=self.run, checkpoint=checkpoint, development_model="second-qwen")
        self.on_proposal = self.revoke_and_restore
        result = self.drain()
        self.assertEqual(calls[-1], ("second-qwen", "two"))
        self.assertEqual(result["workflow"]["status"], "blocked")
        self.assertFalse(result.get("commit_group"))
        self.assertEqual(self.external_refs(), {"one": "", "two": ""})
        self.assertFalse(self.forge.pulls)

    def test_signed_improvement_events_route_two_repositories_and_reject_unrelated_ci(self):
        self.launch()
        run = self.drain()
        group = run["commit_group"]
        targets = {row["repo"]: row for row in run["remote_delivery"]["repositories"]}
        key = "isolated-improvement-source-secret-for-tests"
        sources = {name: {"workspace": self.owner.workspace, "project": self.project, "repo": name,
                          "remote_repository": targets[name]["repository"], "secret_env": "TEST_EVENT_SECRET"}
                   for name in targets}
        with patch.dict(os.environ, {"AI_RD_IMPROVEMENT_WEBHOOKS_JSON": json.dumps(sources), "TEST_EVENT_SECRET": key}):
            server = build_server(self.platform, 0, {})
            server_worker = Thread(target=server.serve_forever, daemon=True)
            server_worker.start()
            try:
                for name, target in targets.items():
                    repository = {"full_name": target["repository"]}

                    def send(kind, event, *, authenticated=True):
                        raw = json.dumps(event).encode()
                        signature = "sha256=" + hmac.new(key.encode(), raw, sha256).hexdigest()
                        request = Request(f"http://127.0.0.1:{server.server_port}/api/improvement/webhooks/{name}",
                                          data=raw, headers={"Content-Type": "application/json", "X-GitHub-Event": kind,
                                                             "X-Hub-Signature-256": signature if authenticated else signature[:-1]})
                        try:
                            with urlopen(request, timeout=3) as reply:
                                return reply.status, json.load(reply)["status"]
                        except HTTPError as reply:
                            return reply.code, None

                    comment = {"repository": repository, "action": "created",
                               "pull_request": {"number": target["pull"], "head": {"sha": target["commit"], "ref": target["branch"]}},
                               "comment": {"id": 884, "body": "Private text kept in the source PR",
                                           "commit_id": target["commit"], "user": {"type": "User"}}}
                    if name == "one":
                        event_type = "pull_request_review_comment"
                        self.assertEqual(send(event_type, comment, authenticated=False), (401, None))
                        self.assertEqual(send(event_type, comment), (202, "accepted"))
                        self.assertEqual(send(event_type, comment), (202, "duplicate"))
                    job = {"id": 1000, "workflow_id": 7, "run_attempt": 1, "status": "completed",
                           "head_sha": target["commit"], "head_branch": target["branch"], "event": "push",
                           "head_repository": repository, "conclusion": "failure"}
                    ci = {"repository": repository, "action": "completed", "workflow_run": job}
                    self.assertEqual(send("workflow_run", {**ci, "workflow_run": {**job, "workflow_id": 77}}), (202, "ignored"))
                    self.assertEqual(send("workflow_run", {**ci, "workflow_run": {**job, "head_sha": "f" * 40}}), (202, "ignored"))
                    self.assertEqual(send("workflow_run", ci), (202, "accepted"))
                    self.assertEqual(send("workflow_run", ci), (202, "duplicate"))
                    if name == "two":
                        success = {**ci, "workflow_run": {**job, "run_attempt": 2, "conclusion": "success"}}
                        self.assertEqual(send("workflow_run", success), (202, "observed"))
                        self.assertEqual(send("workflow_run", success), (202, "duplicate"))
                        self.assertEqual(send("workflow_run", ci), (202, "duplicate"))
                        earlier = {**ci, "workflow_run": {**job, "id": 999}}
                        self.assertEqual(send("workflow_run", earlier), (202, "accepted"))
                        self.assertEqual(send("workflow_run", earlier), (202, "duplicate"))
            finally:
                server.shutdown()
                server.server_close()
                server_worker.join()

        reviewer = Actor("改进审核人", self.owner.workspace, "editor", "improvement-reviewer")
        maintenance.register_bootstrap(self.platform.store, (self.owner, reviewer))
        self.op("set_access_grant", project=self.project, kind="member", subject=reviewer.identity,
                repos=list(self.repos), environments={"test": ["read"]})
        board = self.platform.view(reviewer)["runs"][self.run]["improvement"]
        self.assertEqual(board["summary"], {"open": 2, "done": 1, "withdrawn": 0})
        recovered = next(row for row in board["children"] if row["repo"] == "two")
        self.assertEqual({row["evidence"]["id"] for row in recovered["events"]}, {999, 1000})
        self.assertTrue(all(row["resolved_by"]["run_attempt"] == 2 for row in recovered["events"]))
        self.assertEqual({row["repo"] for row in board["children"] if row["kind"] == "diagnosis"}, set(self.repos))
        self.assertNotIn("Private text", json.dumps(board))
        triage = next(row for row in board["children"] if row["kind"] == "review")
        classify = {"run": self.run, "child": triage["id"], "revision": triage["revision"],
                    "resolution": "workflow", "reason": "复核 PR 原文后确认属流程规范"}
        self.platform.apply(reviewer, "route_delivery_improvement", classify)
        board = self.platform.view(reviewer)["runs"][self.run]["improvement"]
        self.assertEqual(board["summary"], {"open": 2, "done": 2, "withdrawn": 0})
        row = next(row for row in board["children"] if row["kind"] == "workflow")
        self.assertEqual(row["events"][0]["evidence"]["group"], group["id"])
        self.op("revoke_access_grant", project=self.project, kind="member", subject=reviewer.identity)
        with self.assertRaises(PlatformError) as denied:
            self.platform.apply(reviewer, "resolve_delivery_improvement",
                                {"run": self.run, "child": row["id"], "revision": row["revision"],
                                 "resolution": "done", "reason": "旧会话尝试处理"})
        self.assertIn(denied.exception.status, {403, 404})
        for child in board["children"]:
            if child["status"] == "open":
                self.op("resolve_delivery_improvement", run=self.run, child=child["id"], revision=child["revision"],
                        resolution="done", reason="已核对所列提交与证据")
        self.assertEqual(self.platform.view(self.owner)["runs"][self.run]["improvement"]["status"], "completed")

    def test_verified_ci_arriving_during_open_pr_is_reconciled_after_group_registration(self):
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": "one",
                 "remote_repository": "team/one"}
        events = []

        def receive_during_publication():
            with self.platform.store.transaction(write=False) as db:
                state = self.platform.store.load(db, self.owner.workspace)
                run = state["runs"][self.run]
                self.assertNotIn("remote_delivery", run)
                development = run["workflow"]["stages"][1]
                commit = development["publication"]["repositories"][0]["commit"]
                branch = f"ai-rd/{self.owner.workspace}/{self.run}/{commit}"
            raw = {"repository": {"full_name": "team/one"}, "action": "completed",
                   "workflow_run": {"head_repository": {"full_name": "team/one"}, "head_sha": commit,
                                    "head_branch": branch, "id": 102, "workflow_id": 7, "run_attempt": 1,
                                    "event": "push", "status": "completed", "conclusion": "failure"}}
            events.append(self.platform.receive_improvement_event(scope, "workflow_run", raw))
            events.append(self.platform.receive_improvement_event(scope, "workflow_run", raw))

        self.forge.on_pull_lookup = receive_during_publication
        self.launch()
        run = self.drain()
        self.assertEqual(events, ["queued", "duplicate"])
        item = run["improvement"]["children"][0]["events"][0]
        self.assertEqual(item["evidence"]["group"], run["commit_group"]["id"])
        self.assertEqual(item["evidence"]["pull"], 1)

    def open_review_automation(self, targets):
        self.op("set_access_grant", project=self.project, kind="employee", subject=self.reviewer,
                repos=list(targets), environments={"test": ["read"]})
        self.op("set_pr_review_automation", project=self.project, enabled=True, daily_limit=20, revision=0)

    def submit_review_comment(self, target, identifier, body, *, observed_body=None):
        repo = target["repo"]
        remote = target["repository"]
        self.forge.comments[(remote, identifier)] = {
            "pull": target["pull"], "body": body if observed_body is None else observed_body, "commit_id": target["commit"]}
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": repo,
                 "remote_repository": remote}
        raw = {"repository": {"full_name": remote}, "action": "created", "pull_request": {
            "number": target["pull"], "head": {"sha": target["commit"], "ref": target["branch"]}},
            "comment": {"id": identifier, "body": body, "commit_id": target["commit"], "user": {"type": "User"}}}
        return self.platform.receive_improvement_event(scope, "pull_request_review_comment", raw)

    def test_session_feedback_freezes_original_and_derived_pr_revisions(self):
        self.launch()
        run = self.drain()
        target = run["remote_delivery"]["repositories"][0]
        self.assertEqual(self.submit_review_comment(target, 403, "Original upstream check observation."), "accepted")

        def children():
            return self.platform.view(self.owner)["runs"][self.run]["improvement"]["children"]

        original = next(row for row in children() if row["kind"] == "review")
        self.op("route_delivery_improvement", run=self.run, child=original["id"], revision=original["revision"],
                resolution="diagnosis", reason="检查已登记 PR 回执")
        diagnosis = next(row for row in children() if row["kind"] == "diagnosis")
        self.op("resolve_delivery_improvement", run=self.run, child=diagnosis["id"], revision=diagnosis["revision"],
                resolution="done", reason="复核完毕，保留证据")

        alias = "rd-session"
        source = {"workspace": self.owner.workspace, "project": self.project, "kind": "session", "channel": "dev-session",
                  "secret_env": "ISOLATED_SESSION_KEY"}
        self.platform.conversation_sources = {alias: source}
        payload = {"source": alias, "channel": source["channel"], "action": "created", "message": str(uuid4()),
                   "run": self.run, "version": 1, "grant_revision": 1, "reference": original["events"][0]["id"],
                   "category": "context", "reference_revision": 1}
        self.assertEqual(self.platform.receive_conversation_event(alias, payload), "ignored")
        self.op("set_conversation_source", project=self.project, source=alias, enabled=True, revision=0)
        withdrawal = {key: value for key, value in payload.items() if key not in {"category", "reference", "reference_revision"}}
        self.assertEqual(self.platform.receive_conversation_event(alias, {**withdrawal, "action": "withdrawn"}), "observed")
        self.assertEqual(self.platform.receive_conversation_event(alias, payload), "duplicate")
        self.assertEqual(self.platform.receive_conversation_event(alias, {**payload, "message": str(uuid4())}), "accepted")
        self.assertEqual(self.platform.receive_conversation_event(alias, {**payload, "message": str(uuid4()),
                         "reference": diagnosis["events"][0]["id"]}), "accepted")
        pending = [row for row in children() if row["kind"] == "conversation_review"]
        self.assertEqual(len(pending), 2)
        mixed_turn = {key: value for key, value in payload.items() if key not in {"reference", "reference_revision", "category"}}
        mixed_turn.update(action="turn_fragment", message=str(uuid4()), count=3)
        original_fragment = {**mixed_turn, "index": 1, "role": "tool", "reference": payload["reference"], "reference_revision": 1}
        self.assertEqual(self.platform.receive_conversation_event(alias, original_fragment), "observed")
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": target["repo"],
                 "remote_repository": target["repository"]}
        edit = {"repository": {"full_name": target["repository"]}, "action": "edited", "pull_request": {
            "number": target["pull"], "head": {"sha": target["commit"], "ref": target["branch"]}}, "comment": {
            "id": 403, "body": "Upstream observation revised.", "commit_id": target["commit"],
            "updated_at": "2026-12-02T09:00:00Z", "user": {"type": "User"}}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request_review_comment", edit), "accepted")
        self.assertEqual(self.platform.receive_conversation_event(alias, {**original_fragment,
                         "index": 2, "reference_revision": 2}), "observed")
        self.assertEqual(self.platform.receive_conversation_event(alias, {**mixed_turn,
                         "index": 0, "role": "user", "signal": "correction"}), "observed")
        projection = self.platform.view(self.owner)["runs"][self.run]["conversation_turns"]
        self.assertEqual(projection[0]["status"], "stale")
        self.assertTrue(all(row["events"][0]["withdrawal"] == "reference_changed" for row in children()
                            if row["kind"] == "conversation_review"))
        late = {**payload, "message": str(uuid4())}
        self.assertEqual(self.platform.receive_conversation_event(alias, late), "ignored")
        self.assertEqual(self.platform.receive_conversation_event(alias, {**late, "reference_revision": 2}), "accepted")
        for row in pending:
            with self.assertRaises(PlatformError):
                self.op("route_delivery_improvement", run=self.run, child=row["id"], revision=row["revision"],
                        resolution="workflow", reason="已换版的会话来源")

    def test_review_automation_fetches_frozen_comment_and_routes_only_after_human_confirmation(self):
        self.launch()
        run = self.drain()
        targets = {row["repo"]: row for row in run["remote_delivery"]["repositories"]}
        self.open_review_automation(targets)
        self.platform.models["local-qwen"] = {**self.platform.models[self.model], "id": "local-qwen"}
        policy_body = "Existing orders keep the first accepted timestamp during retries."
        self.assertEqual(self.submit_review_comment(targets["one"], 51, policy_body), "accepted")
        self.assertEqual(self.submit_review_comment(targets["one"], 51, policy_body), "duplicate")
        self.assertEqual(self.submit_review_comment(targets["two"], 52, "Looks good!"), "accepted")
        self.assertEqual(self.submit_review_comment(targets["two"], 53, "Original comment body.",
                                                   observed_body="Edited comment body."), "accepted")

        def chat(model, request, *, authorize, timeout):
            with authorize():
                self.assertEqual(model["id"], "local-qwen")
            self.assertEqual(json.loads(request["messages"][1]["content"]), {"comment": policy_body})
            return {"id": "chatcmpl-qwen-verified", "choices": [{"message": {
                "content": json.dumps({"category": "knowledge", "quote": "first accepted timestamp"})}}]}

        with patch.object(pr_review_automation.model_transport, "chat", side_effect=chat) as transport:
            for _ in range(3):
                self.assertTrue(self.platform.pr_review_automation.tick())
            self.assertFalse(self.platform.pr_review_automation.tick())
            self.assertEqual(transport.call_count, 1)
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        by_id = {child["events"][0]["evidence"]["comment"]: child for child in board["children"]}
        self.assertEqual(by_id[51]["events"][0]["analysis"]["suggestion"]["request"], "chatcmpl-qwen-verified")
        self.assertEqual(by_id[52]["events"][0]["analysis"]["suggestion"]["method"], "rule")
        self.assertEqual(by_id[53]["events"][0]["analysis"]["status"], "handover")
        self.assertEqual({child["kind"] for child in board["children"]}, {"review"})
        self.assertNotIn(policy_body, json.dumps(board))
        with self.platform.store.transaction(write=False) as db:
            self.assertNotIn(policy_body, json.dumps(self.platform.store.load(db, self.owner.workspace)))
        row = by_id[51]
        routed = self.op("route_delivery_improvement", run=self.run, child=row["id"], revision=row["revision"],
                         resolution="knowledge", reason="已核对原始评论")
        self.assertTrue(routed["decisions"][-1]["model_suggestion"]["accepted"])
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        self.assertTrue(any(child["kind"] == "knowledge" and child["repo"] == "one" for child in board["children"]))

    def test_reviewed_pr_knowledge_uses_independent_gate_and_stops_reuse_on_source_edits(self):
        self.launch()
        run = self.drain()
        target = run["remote_delivery"]["repositories"][0]
        reviewer = Actor("知识独立验收员", self.owner.workspace, "editor", "independent-knowledge")
        maintenance.register_bootstrap(self.platform.store, (self.owner, reviewer))
        self.op("set_access_grant", project=self.project, kind="member", subject=reviewer.identity,
                repos=list(self.repos), environments={"test": ["read"]})
        rule = "订单重试以首次受理时间为准。"
        self.submit_review_comment(target, 72, rule)
        review = self.platform.view(self.owner)["runs"][self.run]["improvement"]["children"][0]
        fields = {"run": self.run, "source_kind": "pr_review", "candidate": review["events"][0]["id"],
                  "revision": 1, "category": "project_standard", "title": "订单重试时间",
                  "trigger": "订单重试", "rule": rule, "rationale": "产品评审确认", "boundary": "同一订单重复交付",
                  "reusable": "校对订单重试的规则"}
        with self.assertRaises(PlatformError) as unreviewed:
            self.op("propose_delivery_knowledge", **fields)
        self.assertEqual(unreviewed.exception.status, 404)
        self.op("route_delivery_improvement", run=self.run, child=review["id"], revision=review["revision"],
                reason="审核了业务规则", resolution="knowledge")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        item = next(row for row in board["children"] if row["kind"] == "knowledge")
        event = item["events"][0]
        fields["candidate"] = event["id"]
        code_only = Actor("只读源码编辑者", self.owner.workspace, "editor", "knowledge-code-only")
        maintenance.register_bootstrap(self.platform.store, (self.owner, reviewer, code_only))
        self.op("set_access_grant", project=self.project, kind="member", subject=code_only.identity,
                repos=list(self.repos), environments={})
        with self.assertRaises(PlatformError) as forbidden:
            self.platform.apply(code_only, "propose_delivery_knowledge", fields)
        self.assertEqual(forbidden.exception.status, 403)
        proposed = self.op("propose_delivery_knowledge", **fields)
        self.assertEqual(proposed["source"]["pr"]["group"], run["commit_group"]["id"])
        self.assertEqual(self.op("propose_delivery_knowledge", **fields)["id"], proposed["id"])
        with self.assertRaises(PlatformError):
            self.op("approve_delivery_knowledge", run=self.run, knowledge=proposed["id"])
        req = self.op("create_requirement", project=self.project, title="新订单重试验收", source=rule)
        self.op("confirm", requirement=req["id"], version=1)
        check = {"run": self.run, "knowledge": proposed["id"], "requirement": req["id"], "version": 1,
                 "excerpt": "首次受理时间", "expected_rule": rule, "negative": "商品库存清点", "basis": "独立验收规则"}
        self.assertTrue(self.platform.apply(reviewer, "evaluate_delivery_knowledge", check)["passed"])
        approved = self.op("approve_delivery_knowledge", run=self.run, knowledge=proposed["id"])
        self.assertEqual(approved["version"], 1)
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        self.assertEqual(next(row for row in board["children"] if row["kind"] == "knowledge")["events"][0]["knowledge"],
                         approved["id"])
        later = self.op("start_delivery", requirement=req["id"], version=1)
        self.assertEqual(later["knowledge_snapshot"][0]["id"], approved["id"])
        with self.assertRaises(PlatformError) as wrong_scope:
            self.op("propose_delivery_knowledge", **{**fields, "run": later["key"]})
        self.assertEqual(wrong_scope.exception.status, 404)
        pending = self.op("propose_delivery_knowledge", **{**fields, "rule": "另一个待审规则"})
        self.op("revise", requirement=run["requirement"], source="结束本次交付，修订后续需求。")
        self.op("confirm", requirement=run["requirement"], version=2)

        updated = {"repository": {"full_name": target["repository"]}, "action": "edited",
                   "pull_request": {"number": target["pull"], "head": {"sha": target["commit"], "ref": target["branch"]}},
                   "comment": {"id": 72, "body": "以最后受理时间为准。", "commit_id": target["commit"],
                               "updated_at": "2026-12-02T02:00:00Z", "user": {"type": "User"}}}
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": target["repo"],
                 "remote_repository": target["repository"]}
        prefix = {"repository": {"full_name": target["repository"]}, "pull_request": {
            "number": target["pull"], "head": {"sha": target["commit"], "ref": target["branch"]},
            "base": {"sha": target["base"]}, "updated_at": "2026-12-02T01:59:00Z", "merged": True}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request", {**prefix, "action": "closed"}), "observed")
        self.assertTrue(self.platform.view(self.owner)["runs"][self.run]["knowledge_evolution"]["candidates"][0]["reusable_version"])
        moved = {**prefix, "action": "synchronize", "pull_request": {**prefix["pull_request"], "merged": False,
                 "updated_at": "2026-12-02T02:00:00Z", "head": {**prefix["pull_request"]["head"], "sha": "a" * 40}}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request", moved), "observed")
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request", moved), "duplicate")
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request_review_comment", updated), "ignored")
        with self.assertRaisesRegex(PlatformError, "暂停引用或已停用"):
            self.op("approve_delivery_knowledge", run=self.run, knowledge=approved["id"])
        with self.assertRaisesRegex(PlatformError, "知识来源已变化"):
            self.op("approve_delivery_knowledge", run=self.run, knowledge=pending["id"])
        current = self.platform.view(self.owner)["runs"]
        historical = current[self.run]["knowledge_evolution"]["candidates"][0]
        self.assertEqual(historical["source_status"], "changed")
        self.assertFalse(historical["reusable_version"])
        self.assertEqual(current[later["key"]]["knowledge_snapshot"][0]["id"], approved["id"])
        fresh = self.op("create_requirement", project=self.project, title="另一条订单重试验收", source=rule)
        self.op("confirm", requirement=fresh["id"], version=1)
        self.assertEqual(self.op("start_delivery", requirement=fresh["id"], version=1)["knowledge_snapshot"], [])
        original_board = current[self.run]["improvement"]
        recheck = next(ev for task in original_board["children"] for ev in task["events"]
                       if ev["source"] == "knowledge_source_recheck")
        self.assertEqual(recheck["state"], "open")
        self.assertEqual(recheck["evidence"]["affected_knowledge"], approved["id"])
        reopened = {**prefix, "action": "reopened", "pull_request": {**prefix["pull_request"],
                    "updated_at": "2026-12-02T02:00:59Z", "merged": False}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request", reopened), "observed")
        self.assertFalse(self.platform.view(self.owner)["runs"][self.run]["knowledge_evolution"]["candidates"][0]["reusable_version"])
        updated["comment"].update(body="订单重试必须保持首次受理时间，包含重复回放。",
                                  updated_at="2026-12-02T02:01:00Z")
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request_review_comment", updated), "accepted")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        reopened = next(row for row in board["children"] if row["kind"] == "review")
        self.op("route_delivery_improvement", run=self.run, child=reopened["id"], revision=reopened["revision"],
                reason="涵盖重复回放的新口径", resolution="knowledge")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        refreshed = next(ev for row in board["children"] for ev in row["events"]
                         if ev["source"] == "reviewed_pr_comment" and ev["state"] == "open")
        revised_rule = updated["comment"]["body"]
        revised = self.op("propose_delivery_knowledge", **{**fields, "candidate": refreshed["id"],
                          "revision": refreshed["evidence"]["comment_revision"], "rule": revised_rule})
        fixture = self.op("create_requirement", project=self.project, title="验证重复回放", source=revised_rule)
        self.op("confirm", requirement=fixture["id"], version=1)
        evaluation = self.platform.apply(reviewer, "evaluate_delivery_knowledge",
                                         {**check, "knowledge": revised["id"], "requirement": fixture["id"],
                                          "expected_rule": revised_rule})
        self.assertEqual(evaluation["comparison"], {"baseline": False, "candidate": True})
        self.assertEqual(self.op("approve_delivery_knowledge", run=self.run, knowledge=revised["id"])["version"], 2)
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        finished = next(ev for task in board["children"] for ev in task["events"] if ev["id"] == recheck["id"])
        self.assertEqual(finished["resolved_by"]["knowledge"], revised["id"])
        self.op("rollback_delivery_knowledge", run=self.run, knowledge=revised["id"])
        self.assertEqual(self.op("start_delivery", requirement=fixture["id"], version=1)["knowledge_snapshot"], [])
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        reactivated = next(ev for row in board["children"] for ev in row["events"] if ev["id"] == recheck["id"])
        self.assertEqual(reactivated["state"], "open")
        self.assertEqual(reactivated["last_resolution"]["knowledge"], revised["id"])

    def test_single_repository_uses_the_verified_remote_commit_group_for_knowledge(self):
        project = self.op("create_project", name="单仓评审知识", mode="existing", repos="one")
        self.project = project["id"]
        req = self.op("create_requirement", project=self.project, title="单仓交付需求", source="更新检查输出")
        self.op("confirm", requirement=req["id"], version=1)
        self.run = self.op("start_delivery", requirement=req["id"], version=1)["key"]
        for row in self.op("configure_employees"):
            self.op("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(row),
                    repos=["one"], write_repos=["one"] if row["role"] == "业务系统开发" else [],
                    environments={"test": ["test"]} if row["role"] == "测试" else {})
        self.op("start_workflow", run=self.run, development_model=self.model, publish_pull_requests=True,
                source_paths="check.py")
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "completed")
        self.assertFalse(run.get("commit_group"))
        target, = run["remote_delivery"]["repositories"]
        self.assertEqual(self.submit_review_comment(target, 93, "回执文案使用固定字段。"), "accepted")
        review, = self.platform.view(self.owner)["runs"][self.run]["improvement"]["children"]
        self.op("route_delivery_improvement", run=self.run, child=review["id"], revision=review["revision"],
                reason="确认单仓评审规则", resolution="knowledge")
        candidates = self.platform.view(self.owner)["runs"][self.run]["knowledge_evolution"]["pr_sources"]
        identifier, = candidates
        candidate = self.op("propose_delivery_knowledge", run=self.run, source_kind="pr_review",
                            candidate=identifier, revision=1, category="project_standard",
                            title="单仓回执规则", trigger="单仓回执", rule="回执文案使用固定字段。",
                            rationale="检查读取方按固定字段取值", boundary="单仓的回执", reusable="同一仓后续交付")
        self.assertEqual(candidate["source"]["pr"]["group"], run["remote_delivery"]["group"]["id"])

    def test_reviewed_workflow_event_requires_independent_preview_before_local_template_activation(self):
        self.launch()
        run = self.drain()
        target = run["remote_delivery"]["repositories"][0]
        reviewer = Actor("独立流程核对员", self.owner.workspace, "editor", "workflow-template-reviewer")
        maintenance.register_bootstrap(self.platform.store, (self.owner, reviewer))
        self.op("set_access_grant", project=self.project, kind="member", subject=reviewer.identity,
                repos=list(self.repos), environments={"test": ["read"]})
        self.assertEqual(self.submit_review_comment(target, 104, "Automate test deployments after verified integration."),
                         "accepted")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        child = next(item for item in board["children"] if item["kind"] == "review")
        self.op("route_delivery_improvement", run=self.run, child=child["id"], revision=child["revision"],
                reason="已复核交付流程中的测试部署要求", resolution="workflow")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        derived = next(item for item in board["children"] if item["kind"] == "workflow")["events"][0]
        proposal = self.op("propose_template_improvement", run=self.run, event=derived["id"],
                           revision=1, node="test_deploy_policy", value="automatic", reason="减少联调通过后人工排队")
        args = {"run": self.run, "change": proposal["id"]}
        with self.assertRaisesRegex(PlatformError, "独立"):
            self.op("approve_template_improvement", **args)
        requirement = "两仓联调通过后自动排队测试部署，仍允许明确改选手动部署。"
        fixture = self.op("create_requirement", project=self.project, title="验证联调后自动部署", source=requirement)
        self.op("confirm", requirement=fixture["id"], version=1)
        evaluation = {**args, "requirement": fixture["id"], "version": 1,
                      "expected": "automatic", "reason": "仅在预设联调通过后排队"}
        with self.assertRaisesRegex(PlatformError, "正文"):
            self.platform.apply(reviewer, "evaluate_template_improvement", {**evaluation, "excerpt": "原文中没有的描述"})
        review = self.platform.apply(reviewer, "evaluate_template_improvement", {**evaluation, "excerpt": requirement})
        self.assertTrue(review["passed"])
        self.assertFalse(review["before"]["eligible"])
        self.assertEqual(review["after"]["eligible"], True)
        self.assertEqual(review["after"]["explicit_manual"], False)
        approved = self.op("approve_template_improvement", **args)
        self.assertEqual(approved["status"], "approved")
        view = self.platform.view(self.owner)
        old_hash = view["template_runtime_sha256"][self.project]
        self.assertEqual(view["project_templates"][self.project]["nodes"]["test_deploy_policy"]["effective"], "automatic")
        self.assertEqual(view["runs"][self.run]["workflow"]["template"]["nodes"]["test_deploy_policy"]["value"], "workflow_default")
        later = self.op("start_delivery", requirement=fixture["id"], version=1)
        flow = self.op("start_workflow", run=later["key"], development_model=self.model,
                       source_paths="one:check.py\ntwo:check.py", dependencies="two:one",
                       template_version=1, template_project_revision=1, deploy_to_test=True)
        self.assertTrue(flow["deploy_to_test"])
        self.assertEqual(flow["template"]["nodes"]["test_deploy_policy"]["improvement"], proposal["id"])
        changed = {"repository": {"full_name": target["repository"]}, "action": "edited",
                   "pull_request": {"number": target["pull"], "head": {"sha": target["commit"], "ref": target["branch"]}},
                   "comment": {"id": 104, "body": "Pause automatic deployments pending review.", "commit_id": target["commit"],
                               "updated_at": "2026-12-02T02:01:00Z", "user": {"type": "User"}}}
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": target["repo"],
                 "remote_repository": target["repository"]}
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request_review_comment", changed), "accepted")
        with self.assertRaisesRegex(PlatformError, "停用或待复核"):
            self.op("approve_template_improvement", **args)
        view = self.platform.view(self.owner)
        self.assertTrue(view["runs"][later["key"]]["workflow"]["deploy_to_test"])
        self.assertIn("test_deploy_policy", view["template_suspensions"][self.project])
        recheck = next(event for child in view["runs"][self.run]["improvement"]["children"] for event in child["events"]
                       if event["source"] == "template_source_recheck")
        self.assertEqual(recheck["evidence"]["affected_template"], proposal["id"])
        paused_req = self.op("create_requirement", project=self.project, title="验证模板暂停", source="更新两个仓库的回执")
        self.op("confirm", requirement=paused_req["id"], version=1)
        paused = self.op("start_delivery", requirement=paused_req["id"], version=1)
        outset = {"run": paused["key"], "development_model": self.model,
                  "source_paths": "one:check.py\ntwo:check.py", "dependencies": "two:one",
                  "template_version": 1, "template_project_revision": 1}
        with self.assertRaisesRegex(PlatformError, "模板已变化"):
            self.op("start_workflow", **outset, template_sha256=old_hash)
        with self.assertRaisesRegex(PlatformError, "手动申请"):
            self.op("start_workflow", **outset, deploy_to_test=True)
        paused_flow = self.op("start_workflow", **outset)
        self.assertFalse(paused_flow.get("deploy_to_test"))
        self.assertTrue(paused_flow["template"]["nodes"]["test_deploy_policy"]["suspended"])
        self.op("template_override", project=self.project, node="integration_review", text="保留不相关的联调修订",
                version=1, project_revision=1)
        self.op("rollback_template_improvement", **args, reason="恢复继承的测试策略")
        view = self.platform.view(self.owner)
        self.assertEqual(view["project_templates"][self.project]["nodes"]["test_deploy_policy"]["effective"], "workflow_default")
        self.assertEqual(view["project_templates"][self.project]["nodes"]["integration_review"]["effective"], "保留不相关的联调修订")
        same_event = next(event for child in view["runs"][self.run]["improvement"]["children"] for event in child["events"]
                          if event["id"] == recheck["id"])
        self.assertEqual(same_event["resolved_by"]["action"], "rollback")

    def test_pr_ci_and_stage_receipts_reference_same_group(self):
        self.launch()
        self.forge.held_ci = True
        run = self.drain()
        review = run["workflow"]["stages"][2]
        self.assertEqual(review["status"], "waiting_ci")
        self.assertIsNone(run["validation"])
        self.forge.held_ci = False
        with patch("rdplatform.workflow.time", return_value=review["retry_at"] + 1):
            run = self.drain()
        self.assertEqual(run["workflow"]["status"], "completed", run["workflow"]["stages"])
        for step in run["workflow"]["stages"][2:]:
            self.assertEqual(step["remote_ci"]["group"], run["commit_group"])
            self.assertEqual(len(step["remote_ci"]["repositories"]), 2)
        self.assertEqual([len(rows) for rows in self.forge.pulls.values()], [1, 1])
        self.assertTrue(all(result[0] == 0 for result in self.forge.ci_output.values()))
        viewer = Actor("代码查看者", self.owner.workspace, "viewer", "repo-only-viewer")
        maintenance.register_bootstrap(self.platform.store, (self.owner, viewer))
        self.op("set_access_grant", project=self.project, kind="member", subject=viewer.identity,
                repos=list(self.repos), write_repos=[], environments={})
        scoped = self.platform.view(viewer)["runs"][self.run]
        self.assertNotIn("remote_delivery", scoped)
        self.assertNotIn("workflow", scoped)

    def test_reviewed_pr_template_requires_an_explicit_failure_from_its_own_fixed_git_scope(self):
        self.launch()
        self.assertTrue(self.platform.dispatch.tick())
        self.assertTrue(self.platform.dispatch.tick())
        binding_key = (self.owner.workspace, "one")
        binding = self.platform.tracked.repos[binding_key]
        failing = replace(binding, test_command=(sys.executable, "-B", "-c",
                          'from pathlib import Path; assert "before" in Path("check.py").read_text()'))
        self.platform.tracked.repos[binding_key] = failing
        origin = self.drain()
        self.assertEqual(origin["workflow"]["status"], "blocked")
        red, = [row for row in origin["trace"]["events"] if row["kind"] == "check" and row["passed"] is False]
        self.assertEqual(red["git_checks"], {"repo:one": False, "repo:two": True})
        targets = {row["repo"]: row for row in origin["remote_delivery"]["repositories"]}
        for index, target in enumerate(targets.values(), 200):
            self.assertEqual(self.submit_review_comment(target, index, "Check the original repository receipts."), "accepted")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        for child in (child for child in board["children"] if child["kind"] == "review"):
            self.op("route_delivery_improvement", run=self.run, child=child["id"], revision=child["revision"],
                    resolution="workflow", reason="对照 PR 固定的交付证据")
        sources = self.platform.view(self.owner)["runs"][self.run]["template_improvement"]["sources"]
        eligible, blocked = (next(identifier for identifier, source in sources.items() if source["pr"]["repo"] == name)
                             for name in self.repos)
        self.assertEqual([row["id"] for row in sources[eligible]["failure_options"]], [red["id"]])
        self.assertEqual(sources[blocked]["failure_options"], [])
        value = "核对 PR 原固定提交与各仓测试回执。"
        fields = {"run": self.run, "revision": 1, "node": "requirements_review", "value": value, "reason": "复核 PR 回执"}
        with self.assertRaisesRegex(PlatformError, "失败回执"):
            self.op("propose_template_improvement", **fields, event=blocked, failure=red["id"])
        optional = self.op("propose_template_improvement", **fields, event=eligible)
        self.assertNotIn("failure_baseline", optional)
        candidate = self.op("propose_template_improvement", **fields, event=eligible, failure=red["id"])
        self.assertEqual(candidate["failure_baseline"]["failing_suites"], {"repo:one": binding.suite})
        actor = Actor("独立核对员", self.owner.workspace, "editor", "pr-baseline-reviewer")
        maintenance.register_bootstrap(self.platform.store, (self.owner, actor))
        self.op("set_access_grant", project=self.project, kind="member", subject=actor.identity,
                repos=list(self.repos), environments={"test": ["read"]})
        requirement = self.op("create_requirement", project=self.project, title="PR 指引后续交付", source=value)
        self.op("confirm", requirement=requirement["id"], version=1)
        evidence = self.platform.apply(actor, "evaluate_template_improvement", {
            "run": self.run, "change": candidate["id"], "requirement": requirement["id"], "version": 1,
            "excerpt": value, "expected": value, "reason": "固定独立交接预期"})
        self.assertTrue(evidence["passed"])
        self.op("approve_template_improvement", run=self.run, change=candidate["id"])
        later = self.op("start_delivery", requirement=requirement["id"], version=1)["key"]
        self.platform.tracked.repos[binding_key] = binding
        self.op("start_workflow", run=later, development_model=self.model,
                source_paths="one:check.py\ntwo:check.py", dependencies="two:one")
        self.assertTrue(self.platform.dispatch.tick())
        self.assertTrue(self.platform.dispatch.tick())
        self.platform.tracked.repos[binding_key] = failing
        for _ in range(4):
            self.platform.dispatch.tick()
        view = self.platform.view(self.owner)
        self.assertTrue(any(event["source"] == "template_followup_failure" for child in
                            view["runs"][later]["improvement"]["children"] for event in child["events"]))
        approved = next(row for row in view["runs"][self.run]["template_improvement"]["candidates"]
                        if row["id"] == candidate["id"])
        self.assertEqual((approved["followup"]["comparison"], approved["followup"]["failed"]), ("ready", 1))
        pr = sources[eligible]["pr"]
        target = targets[pr["repo"]]
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": target["repo"],
                 "remote_repository": target["repository"]}
        edit = {"repository": {"full_name": target["repository"]}, "action": "edited",
                "pull_request": {"number": pr["pull"], "head": {"sha": pr["head"], "ref": pr["branch"]}},
                "comment": {"id": pr["comment"], "commit_id": pr["head"], "user": {"type": "User"},
                            "body": "Updated PR evidence scope.", "updated_at": "2026-12-03T00:01:00Z"}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "pull_request_review_comment", edit), "accepted")
        view = self.platform.view(self.owner)
        self.assertIn("requirements_review", view["template_suspensions"][self.project])
        self.assertEqual(view["runs"][later]["workflow"]["template"]["nodes"]["requirements_review"]["value"], value)

    def test_provider_failure_and_rerun_update_same_diagnosis_and_resume_fixed_delivery(self):
        real_runs = self.forge.workflow_runs
        forced_failure = True
        still_running = False
        self.forge.ci_attempt = 2

        def workflow_runs(repo, query):
            rows = real_runs(repo, query)
            if still_running and repo == "team/one":
                return [{**row, "status": "in_progress", "conclusion": None} for row in rows]
            return [{**row, "conclusion": "failure"} for row in rows] if forced_failure and repo == "team/one" else rows

        self.forge.workflow_runs = workflow_runs
        self.launch()
        failed = self.drain()
        review = failed["workflow"]["stages"][2]
        self.assertEqual(review["status"], "waiting_ci")
        group = failed["commit_group"]
        self.assertFalse(failed["test_deployment_eligible"])
        child, = failed["improvement"]["children"]
        event, = child["events"]
        self.assertEqual(event["state"], "open")
        self.assertEqual(event["channels"], ["actions_api"])
        self.assertEqual(event["evidence"]["group"], group["id"])
        target = failed["remote_delivery"]["repositories"][0]
        payload = {"repository": {"full_name": target["repository"]}, "action": "completed", "workflow_run": {
            "head_repository": {"full_name": target["repository"]}, "head_sha": target["commit"], "head_branch": target["branch"],
            "id": event["evidence"]["id"], "workflow_id": 7, "run_attempt": 3, "status": "completed", "event": "push",
            "conclusion": "success"}}
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": target["repo"],
                 "remote_repository": target["repository"]}
        failed_notice = {**payload, "workflow_run": {**payload["workflow_run"], "conclusion": "failure", "run_attempt": 2}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", failed_notice), "observed")
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", failed_notice), "duplicate")
        work = self.platform.view(self.owner)["runs"][self.run]["improvement"]["children"][0]
        self.assertFalse(work["manual_resolution_available"])
        self.assertEqual(work["events"][0]["channels"], ["actions_api", "webhook"])
        with self.assertRaisesRegex(PlatformError, "托管重跑"):
            self.op("resolve_delivery_improvement", run=self.run, child=work["id"], revision=work["revision"],
                    reason="尝试提前结清", resolution="done")
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", payload), "observed")
        reads = len(self.forge.ci_reads)
        still_failed = self.drain()
        self.assertGreater(len(self.forge.ci_reads), reads)
        checkpoint = still_failed["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci")
        self.assertEqual(still_failed["improvement"]["children"][0]["events"][0]["state"], "open")
        forced_failure = False
        for unverified in (1, 2):
            self.forge.ci_attempt = unverified
            with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
                stale = self.drain()
            checkpoint = stale["workflow"]["stages"][2]
            self.assertEqual(checkpoint["status"], "waiting_ci")
            self.assertFalse(stale["test_deployment_eligible"])
        self.forge.ci_attempt = 4
        still_running = True
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
            waiting = self.drain()
        checkpoint = waiting["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci")
        still_running = False
        self.forge.ci_attempt = 3
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
            delayed = self.drain()
        checkpoint = delayed["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci")
        self.assertFalse(delayed["test_deployment_eligible"])

        self.forge.ci_attempt = 4
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
            recovered = self.drain()
        self.assertEqual(recovered["workflow"]["status"], "completed")
        self.assertEqual(recovered["commit_group"], group)
        for step in recovered["workflow"]["stages"][2:]:
            self.assertEqual(step["remote_ci"]["group"], group)
        same, = recovered["improvement"]["children"][0]["events"]
        self.assertEqual(same["id"], event["id"])
        self.assertEqual(same["state"], "done")
        self.assertEqual(same["resolved_by"]["via"], "actions_api")
        self.assertEqual(same["resolved_by"]["run_attempt"], 4)
        late = {**failed_notice, "workflow_run": {**failed_notice["workflow_run"], "run_attempt": 1}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", late), "accepted")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        self.assertEqual(board["summary"]["open"], 0)
        self.assertTrue(all(notice["resolved_by"]["via"] == "actions_api" for notice in board["children"][0]["events"]))

        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            archived = state["delivery_improvements"][self.run]
            archived.pop("ci_api_latest")
            archived.pop("ci_api_successes")
            self.platform.store.save(db, self.owner.workspace, state)
        late["workflow_run"]["id"] -= 1
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", late), "accepted")
        board = self.platform.view(self.owner)["runs"][self.run]["improvement"]
        self.assertEqual(board["summary"]["open"], 0)

    def test_hosted_ci_read_outage_recovers_after_dispatcher_restart(self):
        real_runs = self.forge.workflow_runs

        def workflow_runs(repo, query):
            rows = real_runs(repo, query)
            if repo == "team/one" and self.forge.ci_attempt == 1:
                return [{**row, "conclusion": "failure"} for row in rows]
            return rows

        self.forge.workflow_runs = workflow_runs
        self.launch()
        failed = self.drain()
        checkpoint = failed["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci", failed["workflow"]["stages"])
        group = failed["commit_group"]
        self.forge.ci_faults["team/one", "pulls/1"] = 503
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
            offline = self.drain()
        checkpoint = offline["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci")
        self.assertEqual(offline["improvement"]["ci_attempts"], failed["improvement"]["ci_attempts"])
        self.assertFalse(offline["test_deployment_eligible"])
        target = failed["remote_delivery"]["repositories"][0]
        scope = {"workspace": self.owner.workspace, "project": self.project, "repo": target["repo"],
                 "remote_repository": target["repository"]}
        notice = {"repository": {"full_name": target["repository"]}, "action": "completed", "workflow_run": {
            "head_repository": {"full_name": target["repository"]}, "head_sha": target["commit"], "head_branch": target["branch"],
            "id": 101, "workflow_id": 7, "run_attempt": 2, "status": "completed", "event": "push", "conclusion": "success"}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", notice), "observed")
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", notice), "duplicate")
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] - 1):
            self.assertFalse(self.platform.dispatch.tick())
        self.platform.dispatch = workflow.Dispatcher(self.platform.store, self.platform.tracked, self.platform.development)
        self.forge.ci_faults.clear()
        self.forge.ci_faults["team/one", "actions/workflows/7/runs"] = None
        retried_at = checkpoint["retry_at"] + 1
        with patch("rdplatform.workflow.time", return_value=retried_at):
            offline = self.drain()
        checkpoint = offline["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci")
        self.assertEqual(checkpoint["retry_at"], retried_at + 15)
        self.assertEqual(self.forge.ci_fault_reads, [("team/one", "pulls/1"), ("team/one", "actions/workflows/7/runs")])

        self.forge.ci_faults.clear()
        self.forge.ci_attempt = 2
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
            recovered = self.drain()
        self.assertEqual(recovered["workflow"]["status"], "completed")
        self.assertEqual(recovered["commit_group"], group)
        self.assertEqual(recovered["remote_delivery"], failed["remote_delivery"])
        attempts = recovered["improvement"]["ci_attempts"]["attempts"]
        self.assertEqual([(row["run_attempt"], row["conclusion"], row["group"]) for row in attempts if row["repo"] == "one"],
                         [(2, "success", group["id"]), (1, "failure", group["id"])])
        self.assertEqual(next(row for row in attempts if row["repo"] == "one")["channels"], ["actions_api", "webhook"])
        self.assertEqual(recovered["improvement"]["summary"]["open"], 0)
        self.assertEqual([len(rows) for rows in self.forge.pulls.values()], [1, 1])

    def test_hosted_ci_outage_has_four_automatic_rechecks(self):
        real_runs = self.forge.workflow_runs

        def workflow_runs(repo, query):
            rows = real_runs(repo, query)
            if repo == "team/two" and self.forge.ci_attempt == 1:
                return [{**row, "conclusion": "failure"} for row in rows]
            return rows

        self.forge.workflow_runs = workflow_runs
        self.forge.ci_faults["team/one", "actions/workflows/7/runs"] = 503
        self.launch()
        run = self.drain()
        self.assertEqual(run["improvement"]["ci_attempts"]["attempts"][0]["conclusion"], "failure")
        for delay in (15, 30, 60):
            checkpoint = run["workflow"]["stages"][2]
            self.assertEqual(checkpoint["status"], "waiting_ci")
            before = checkpoint["retry_at"]
            with patch("rdplatform.workflow.time", return_value=before - 1):
                self.assertFalse(self.platform.dispatch.tick())
            with patch("rdplatform.workflow.time", return_value=before):
                run = self.drain()
            self.assertEqual(run["workflow"]["stages"][2]["retry_at"], before + delay)
        checkpoint = run["workflow"]["stages"][2]
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"]):
            blocked = self.drain()
        self.assertEqual(blocked["workflow"]["status"], "blocked")
        self.assertEqual(len(self.forge.ci_fault_reads), 5)
        self.forge.ci_faults.clear()
        self.assertEqual(self.drain()["workflow"]["status"], "blocked")
        self.forge.ci_attempt = 2
        self.op("retry_workflow", run=self.run)
        self.assertEqual(self.drain()["workflow"]["status"], "completed")

    def test_hosted_ci_hard_read_error_blocks_even_if_another_repo_is_offline(self):
        self.forge.ci_faults["team/one", "actions/workflows/7/runs"] = 503
        self.forge.ci_faults["team/two", "pulls/1"] = 403
        self.launch()
        blocked = self.drain()
        self.assertEqual(blocked["workflow"]["status"], "blocked")
        self.assertEqual(self.forge.ci_fault_reads, [("team/one", "actions/workflows/7/runs"), ("team/two", "pulls/1")])
        self.assertNotIn("retry_at", blocked["workflow"]["stages"][2])

    def test_hosted_ci_outage_does_not_resume_after_revocation(self):
        self.forge.ci_faults["team/one", "pulls/1"] = 503
        self.launch()
        waiting = self.drain()
        checkpoint = waiting["workflow"]["stages"][2]
        self.assertEqual(checkpoint["status"], "waiting_ci")
        self.revoke_and_restore()
        self.forge.ci_faults.clear()
        with patch("rdplatform.workflow.time", return_value=checkpoint["retry_at"] + 1):
            blocked = self.drain()
        self.assertEqual(blocked["workflow"]["status"], "blocked")
        self.assertTrue(blocked["workflow"]["remote_authorization_expired"])
        self.assertNotIn("remote_ci", blocked["workflow"]["stages"][2])
        self.assertFalse(blocked["test_deployment_eligible"])

    def request_promotion(self):
        run, test = self.queue_test_deployment()
        for _ in range(3):
            self.platform.test_deployments.tick()
        test = self.deployment_status(test)
        self.assertEqual(test["status"], "passed")
        approver = Actor("预发布审批人", self.owner.workspace, "owner", "promotion-owner")
        maintenance.register_bootstrap(self.platform.store, (self.owner, approver))
        release = self.op("request_preproduction", run=self.run)
        return run, test, release, approver

    def approve_promotion(self, release, approver):
        return self.platform.apply(approver, "approve_preproduction", {"run": self.run, "release": release["id"]})

    def promotion_environment(self):
        return self.platform.view(self.owner)["preproduction_environments"][self.project]

    def test_promotion_preserves_test_ci_evidence_and_rechecks_the_copied_group(self):
        run, test, release, approver = self.request_promotion()
        self.assertFalse(self.platform.preproduction.tick())
        self.assertFalse(release["installed"])
        reads = len(self.forge.ci_reads)
        self.assertEqual(self.approve_promotion(release, approver)["status"], "queued")
        for _ in range(3):
            self.platform.preproduction.tick()
        env = self.promotion_environment()
        release = env["releases"][release["id"]]
        self.assertEqual(release["status"], "passed", release)
        self.assertEqual(env["active"], release["id"])
        self.assertEqual(release["test_release"], test["id"])
        self.assertEqual(release["remote_evidence"]["sha256"], test["remote_evidence"]["sha256"])
        self.assertEqual(release["remote_preflight"]["group"], run["commit_group"])
        self.assertEqual(release["remote_acceptance"]["group"], run["commit_group"])
        self.assertEqual(len(self.forge.ci_reads), reads + 4)
        fields = ("repo", "commit", "artifact_sha256", "tree_sha256")
        self.assertEqual([[row[key] for key in fields] for row in release["installed"]],
                         [[row[key] for key in fields] for row in test["installed"]])
        destination = self.platform.preproduction._release_path(self.owner.workspace, self.project, release)
        manifest = json.loads((destination / "source" / "manifest.json").read_text())
        self.assertEqual(manifest["remote_evidence_sha256"], test["remote_evidence"]["sha256"])
        self.assertEqual(manifest["test_release"], test["id"])
        self.assertEqual(manifest["test_remote_verification_sha256"], release["test_remote_verification_sha256"])

    def test_promotion_approval_expires_if_test_deployment_ci_receipt_changes(self):
        _, test, release, approver = self.request_promotion()
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            source = state["test_environments"][self.project]["releases"][test["id"]]
            source["remote_acceptance"]["repositories"][0]["runs"][0]["run_attempt"] += 1
            self.platform.store.save(db, self.owner.workspace, state)
        self.assertEqual(self.approve_promotion(release, approver)["status"], "obsolete")
        self.assertFalse(self.platform.preproduction.tick())
        replacement = self.op("request_preproduction", run=self.run)
        self.assertNotEqual(replacement["id"], release["id"])

    def test_preproduction_only_approver_can_verify_source_digest_without_test_ci_details(self):
        _, test, release, _ = self.request_promotion()
        approver = Actor("仅预发布审批", self.owner.workspace, "editor", "preprod-only")
        maintenance.register_bootstrap(self.platform.store, (self.owner, approver))
        self.op("set_access_grant", project=self.project, kind="member", subject=approver.identity,
                repos=list(self.repos), write_repos=[], environments={"preproduction": ["read", "approve"]})
        workspace = self.platform.view(approver)
        self.assertNotIn(self.project, workspace["test_environments"])
        pending = workspace["preproduction_environments"][self.project]["releases"][release["id"]]
        approved = self.approve_promotion(release, approver)
        for record in (pending, approved):
            self.assertEqual(record["remote_evidence"], {"sha256": test["remote_evidence"]["sha256"]})
            self.assertNotIn("git_sources", record)
        self.assertEqual(approved["status"], "queued")

    def test_promotion_blocks_before_install_if_pr_head_changes_after_approval(self):
        run, test, release, approver = self.request_promotion()
        self.approve_promotion(release, approver)
        target = run["remote_delivery"]["repositories"][0]
        self.forge.git(target["repository"], "update-ref", "refs/heads/" + target["branch"], target["base"])
        for _ in range(3):
            self.platform.preproduction.tick()
        env = self.promotion_environment()
        release = env["releases"][release["id"]]
        self.assertEqual(release["status"], "failed")
        self.assertFalse(release["installed"])
        self.assertIsNone(env["active"])
        self.assertEqual(self.deployment_status(test)["status"], "passed")

    def test_promotion_restores_previous_artifacts_if_ci_stops_passing_after_install(self):
        _, _, first, approver = self.request_promotion()
        self.approve_promotion(first, approver)
        for _ in range(3):
            self.platform.preproduction.tick()
        self.assertEqual(self.promotion_environment()["active"], first["id"])
        req = self.op("create_requirement", project=self.project, title="下一组检查", source="更新仓库检查回执")
        self.op("confirm", requirement=req["id"], version=1)
        self.run = self.op("start_delivery", requirement=req["id"], version=1)["key"]
        _, test, second, approver = self.request_promotion()
        self.approve_promotion(second, approver)
        for _ in range(2):
            self.platform.preproduction.tick()
        self.assertEqual(self.promotion_environment()["releases"][second["id"]]["status"], "accepting")
        self.forge.held_ci = True
        for _ in range(2):
            self.platform.preproduction.tick()
        env = self.promotion_environment()
        result = env["releases"][second["id"]]
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(result["rollback"]["target"], first["id"])
        self.assertEqual(env["active"], env["healthy"])
        self.assertEqual(env["healthy"], first["id"])
        self.assertEqual(self.deployment_status(test)["status"], "passed")

    def test_test_deployment_keeps_remote_ci_and_rechecks_the_installed_group(self):
        run, release = self.queue_test_deployment()
        reads = len(self.forge.ci_reads)
        for _ in range(4):
            self.platform.test_deployments.tick()
        release = self.deployment_status(release)
        self.assertEqual(release["status"], "passed", release)
        self.assertEqual(release["remote_evidence"]["delivery"]["group"], run["commit_group"])
        self.assertEqual(release["remote_preflight"]["group"], run["commit_group"])
        self.assertEqual(release["remote_acceptance"]["group"], run["commit_group"])
        self.assertEqual(len(self.forge.ci_reads), reads + 4)
        path = self.platform.test_deployments._release_path(self.owner.workspace, self.project, release)
        manifest = json.loads((path / "source" / "manifest.json").read_text())
        self.assertEqual(manifest["remote_evidence_sha256"], release["remote_evidence"]["sha256"])

    def test_pr_head_drift_before_installing_leaves_no_test_artifacts(self):
        run, release = self.queue_test_deployment()
        target = run["remote_delivery"]["repositories"][0]
        self.forge.git(target["repository"], "update-ref", "refs/heads/" + target["branch"], target["base"])
        for _ in range(3):
            self.platform.test_deployments.tick()
        release = self.deployment_status(release)
        self.assertEqual(release["status"], "failed")
        self.assertIn("PR 的仓库、分支、候选或基线提交已变化", release["error"])
        self.assertFalse(release["installed"])

    def test_changed_ci_after_installing_does_not_mark_the_release_healthy(self):
        _, release = self.queue_test_deployment()
        self.forge.ci_attempt = 3
        for _ in range(2):
            self.platform.test_deployments.tick()
        installed = self.deployment_status(release)
        self.assertEqual(installed["status"], "accepting")
        self.assertEqual(installed["remote_preflight"]["repositories"][0]["runs"][0]["run_attempt"], 3)
        self.forge.ci_attempt = 2
        self.platform.test_deployments.tick()
        release = self.deployment_status(release)
        self.assertEqual(release["status"], "failed")
        self.assertFalse(release["acceptance"]["passed"])
        self.assertIn("较早或冲突的回执", release["acceptance"]["error"])
        env = self.platform.view(self.owner)["test_environments"][self.project]
        self.assertIsNone(env["active"])
        self.assertIsNone(env["healthy"])

    def test_changed_ci_after_installing_restores_the_previous_healthy_release(self):
        _, previous = self.queue_test_deployment()
        for _ in range(3):
            self.platform.test_deployments.tick()
        self.assertEqual(self.deployment_status(previous)["status"], "passed")
        req = self.op("create_requirement", project=self.project, title="下一组仓库检查", source="再次更新检查输出")
        self.op("confirm", requirement=req["id"], version=1)
        self.run = self.op("start_delivery", requirement=req["id"], version=1)["key"]
        _, release = self.queue_test_deployment()
        for _ in range(2):
            self.platform.test_deployments.tick()
        self.forge.held_ci = True
        for _ in range(2):
            self.platform.test_deployments.tick()
        current = self.deployment_status(release)
        self.assertEqual(current["status"], "rolled_back")
        self.assertEqual(current["rollback"]["target"], previous["id"])
        env = self.platform.view(self.owner)["test_environments"][self.project]
        self.assertEqual(env["active"], env["healthy"])
        self.assertEqual(env["healthy"], previous["id"])

    def test_test_approval_expires_if_the_recorded_ci_receipt_changes(self):
        self.launch()
        self.assertEqual(self.drain()["workflow"]["status"], "completed")
        approver = Actor("测试审批人", self.owner.workspace, "owner", "approval-owner")
        maintenance.register_bootstrap(self.platform.store, (self.owner, approver))
        request = self.op("request_test_approval", run=self.run)
        self.assertTrue(request.get("remote_evidence_sha256"))
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            run["workflow"]["stages"][3]["remote_ci"]["repositories"][0]["runs"][0]["id"] += 1
            self.platform.store.save(db, self.owner.workspace, state)
        response = self.platform.apply(approver, "approve_test_approval",
                                       {"run": self.run, "approval": request["id"]})
        self.assertEqual(response["status"], "obsolete")

    def test_revocation_during_model_run_blocks_push_even_after_access_is_restored(self):
        self.launch()
        self.on_proposal = self.revoke_and_restore
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertEqual(self.external_refs(), {"one": "", "two": ""})
        self.assertFalse(self.forge.pulls)
        with self.assertRaises(PlatformError) as denied:
            self.op("retry_workflow", run=self.run)
        self.assertEqual(denied.exception.status, 403)

    def test_revocation_after_push_blocks_pr_and_remaining_repository(self):
        self.launch()
        self.forge.on_pull_lookup = self.revoke_and_restore
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "blocked")
        refs = self.external_refs()
        self.assertTrue(refs["one"])
        self.assertFalse(refs["two"])
        self.assertFalse(self.forge.pulls)
        self.assertEqual([row["action"] for row in run["workflow"]["stages"][1]["remote_events"]], ["push"])

    def test_retry_reconciles_lost_create_receipt_without_duplicate_pr(self):
        self.launch()
        self.forge.lose_create_response = True
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "blocked")
        original = self.external_refs()["one"]
        self.assertEqual(len(self.forge.pulls["team/one"]), 1)
        self.op("retry_workflow", run=self.run)
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "completed")
        self.assertEqual(self.external_refs()["one"], original)
        self.assertEqual([len(rows) for rows in self.forge.pulls.values()], [1, 1])


class ContractPublicationTests(RemotePublicationFixture):
    def write_sources(self, checkout, name):
        if name == "one":
            source = '''MODE = "before"

def register(router):
    @router.post("/orders/cancel")
    def cancel(units):
        return 5 - units if MODE in {"after", "broken"} else 0
'''
        else:
            source = '''MODE = "before"

def cancel(client, deployed):
    units = 4 if deployed and MODE == "broken" else 3
    return client.post("/orders/cancel", units)
'''
            # Exit zero in both cases. Only the group-bound AC result can trigger recovery.
            (checkout / "joint.py").write_text('''import json, runpy, sys
from pathlib import Path
from types import SimpleNamespace

path = Path(sys.argv[1])
manifest = json.loads(path.read_text())
modules = {repo: runpy.run_path(str(path.parent / item["path"] / "check.py"))
           for repo, item in manifest["repositories"].items()}
routes = {}
router = SimpleNamespace(post=lambda url: lambda handler: routes.setdefault(url, handler))
client = SimpleNamespace(post=lambda url, units: routes[url](units))
modules["one"]["register"](router)
remaining = modules["two"]["cancel"](client, "environment" in manifest)
print(json.dumps({"group": manifest["group"], "scenarios": [{"id": "AC-03", "passed": remaining == 2}]}))
''')
        (checkout / "check.py").write_text(source)

    def prepare_delivery(self):
        for name in self.repos:
            scan = self.op("preview_service_catalog", project=self.project, repo=name)
            self.assertEqual([(row["kind"], row["value"]) for row in scan["candidates"]],
                             [("route" if name == "one" else "call", "POST /orders/cancel")])
            self.op("review_service_catalog", project=self.project, repo=name,
                    expected_revision=scan["revision"], proof=scan["proof"], owner="订单组",
                    environment="测试集群", data_scope="订单行", selected=[row["id"] for row in scan["candidates"]])
        self.start_reviewed_delivery("订单部分取消")

    def start_reviewed_delivery(self, title):
        req = self.op("create_requirement", project=self.project, title=title,
                      source="# 验收\n- AC-03 POST /orders/cancel 五件取消三件后剩余两件")["id"]
        self.op("confirm", requirement=req, version=1)
        args = {"requirement": req, "version": 1, "impact": True}
        view = self.op("preview_requirement_design", **args)
        item, = view["items"]
        self.assertCountEqual(item["proposed_repos"], self.repos)
        view = self.op("review_requirement_item", **args, expected_revision=view["revision"], item=item["id"],
                       catalog_sha256=view["catalog"]["sha256"], repos=item["proposed_repos"], decision="adopted")
        self.assertEqual(view["catalog"]["dependencies"], ["two:one"])
        draft = self.op("save_requirement_design", **args, expected_revision=view["revision"],
                        dependencies="two:one", compatibility="保留原取消接口", release="双仓同步发布")
        design = draft["plan"]["sha256"]
        self.op("approve_requirement_design", **args, expected_revision=draft["revision"], plan_sha256=design)
        run = self.op("start_delivery", requirement=req, version=1, design_sha256=design)
        self.run = run["key"]
        preview = self.platform.view(self.owner)["runs"][self.run]["release_evidence"]
        self.assertIsNone(preview["group"])
        self.assertEqual([row["id"] for row in preview["scenarios"]], ["AC-03"])

    def test_same_group_release_and_failed_scenario_restores_verified_pair(self):
        run, previous = self.queue_test_deployment()
        for _ in range(3):
            self.platform.test_deployments.tick()
        previous = self.deployment_status(previous)
        self.assertEqual(previous["status"], "passed", previous)
        group = run["commit_group"]
        commits = {row["repo"]: row["commit"] for row in group["commits"]}
        self.assertCountEqual(commits, self.repos)
        self.assertEqual(previous["group"], group)
        self.assertEqual(previous["remote_evidence"]["delivery"]["group"], group)
        self.assertEqual(previous["remote_acceptance"]["group"], group)
        self.assertEqual({row["repo"]: row["commit"] for row in previous["installed"]}, commits)
        self.assertEqual([len(rows) for rows in self.forge.pulls.values()], [1, 1])
        for step in run["workflow"]["stages"][2:]:
            self.assertEqual(step["remote_ci"]["group"], group)
            self.assertEqual({row["repo"]: receipt["head_sha"] for row in step["remote_ci"]["repositories"]
                              for receipt in row["runs"] if receipt["conclusion"] == "success"}, commits)
        evidence = self.platform.view(self.owner)["runs"][self.run]["release_evidence"]
        self.assertTrue(evidence["passed"], evidence)
        self.assertEqual(evidence["group"], group["id"])
        self.assertEqual({row["repo"]: row["commit"] for row in evidence["repositories"]}, commits)
        for repo in evidence["repositories"]:
            self.assertGreater(repo["pull"], 0)
            self.assertCountEqual([row["stage"] for row in repo["ci"]], ["review", "test"])
        self.assertCountEqual([(row["repo"], row["kind"], row["passed"]) for row in evidence["contracts"]],
                              [("one", "route", True), ("two", "call", True)])
        scenario, = evidence["scenarios"]
        self.assertEqual(scenario["id"], "AC-03")
        self.assertTrue(all(scenario[stage] is True for stage in ("review", "test", "deployment")))
        self.assertEqual(evidence["releases"][0]["id"], previous["id"])

        self.start_reviewed_delivery("测试环境取消数量校验")
        self.platform.development.propose = lambda *_: (
            {"edits": [{"path": "check.py", "old": "before", "new": "broken"}]}, {"request": "qa"})
        second, release = self.queue_test_deployment()
        self.assertNotEqual(group["id"], second["commit_group"]["id"])
        for _ in range(4):
            self.platform.test_deployments.tick()
        current = self.deployment_status(release)
        self.assertEqual(current["status"], "rolled_back", current)
        self.assertEqual(current["acceptance"]["group"], second["commit_group"]["id"])
        self.assertEqual(current["acceptance"]["checks"][0]["returncode"], 0)
        self.assertFalse(current["acceptance"]["passed"])
        self.assertFalse(current["acceptance"]["scenarios"][0]["passed"])
        self.assertEqual(current["rollback"]["target"], previous["id"])
        self.assertEqual(current["rollback"]["group"], group["id"])
        self.assertTrue(current["rollback"]["receipt"]["scenarios"][0]["passed"])
        state = self.platform.view(self.owner)
        env = state["test_environments"][self.project]
        self.assertEqual(env["active"], previous["id"])
        self.assertEqual(env["healthy"], previous["id"])
        recovery = state["runs"][self.run]["release_evidence"]
        self.assertEqual(recovery["releases"][0]["rollback"],
                         {"target": previous["id"], "group": group["id"], "passed": True})
        self.assertIs(recovery["scenarios"][0]["deployment"], False)
        self.assertCountEqual([(row["stage"], row["group"]) for row in recovery["history"]],
                              [(stage, second["commit_group"]["id"]) for stage in ("review", "test")])

    def test_renaming_both_ends_still_breaks_the_reviewed_contract(self):
        # The repositories agree with each other, but the previously approved endpoint disappeared.
        self.platform.development.propose = lambda *_: (
            {"edits": [{"path": "check.py", "old": "before", "new": "after"},
                       {"path": "check.py", "old": "/orders/cancel", "new": "/orders/refund"}]},
            {"request": "qa"})
        self.launch()
        run = self.drain()
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertTrue(run.get("commit_group"), [step.get("detail") for step in run["workflow"]["stages"]])
        self.assertFalse(run["test_deployment_eligible"])
        evidence = run["release_evidence"]
        self.assertIs(evidence["passed"], False)
        self.assertTrue(evidence["error"])
        self.assertIs(evidence["scenarios"][0]["review"], True)
        self.assertCountEqual([(row["repo"], row["value"], row["passed"]) for row in evidence["contracts"]],
                              [(repo, "POST /orders/cancel", False) for repo in self.repos])
        with self.assertRaises(PlatformError):
            self.op("deploy_test", run=self.run)
