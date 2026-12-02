import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.development import _local_requirement, _local_source_excerpt, _repair_regions, propose
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


class LocalSourceExcerptTests(unittest.TestCase):
    def test_repair_uses_the_current_faulty_region_instead_of_the_original_insertion_anchor(self):
        original = 'return {"data": value}\n'
        current = 'return {"data": value, "lines": len(log.splitlines())}\n'
        region = ', "lines": len(log.splitlines())'
        self.assertEqual(_repair_regions(original, current), [region])
        qwen = {"id": "fixture", "model": "fixture", "provider": "local", "base_url": "http://127.0.0.1:12345/v1"}
        request = {"source": 'Add lines next to `"data": value`.',
                   "repair": {"attempt": 1, "guidance": [], "regions": {"app.py": [region]}}}
        with patch("rdplatform.model_transport.chat", return_value={"choices": [{"message": {"content": '{"edits":[]}'}}]}) as chat:
            propose(qwen, request, "a" * 40, {"app.py": current})
        payload = chat.call_args.args[1]
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["edits"]["items"]["properties"]["old"]["enum"], [region])

    def test_short_inline_code_does_not_hide_a_long_exact_edit_anchor(self):
        anchor = "output = check_result()"
        source = f"'{anchor}'\n" + "obsolete = False\n" * 1_000
        qwen = {"id": "fixture", "model": "fixture", "provider": "local", "base_url": "http://127.0.0.1:12345/v1"}
        request = {"source": f"Use `out` and `x` when editing `{anchor}` in the receipt."}
        with patch("rdplatform.model_transport.chat", return_value={"choices": [{"message": {"content": '{"edits":[]}'}}]}) as chat:
            propose(qwen, request, "a" * 40, {"receipt.py": source})
        import json
        payload = json.loads(chat.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(payload["exact_source_anchors"], {"receipt.py": [anchor]})
        self.assertLess(len(payload["files"]["receipt.py"]), len(source))

    def test_downstream_focus_preserves_shared_acceptance_and_checked_commit(self):
        requirement = {"repository": "consumer", "checked_dependencies": {"producer": {"commit": "abc"}},
                       "source": "# Shared\n## producer\nProducer details\n## consumer\nConsumer details\n## Acceptance\nKeep compatibility"}
        focused = _local_requirement(requirement)
        self.assertNotIn("Producer details", focused["source"])
        self.assertIn("Consumer details", focused["source"])
        self.assertIn("Keep compatibility", focused["source"])
        self.assertEqual(focused["checked_dependencies"], requirement["checked_dependencies"])

    def test_long_file_with_exact_anchor_keeps_header_and_surrounding_code(self):
        anchor = "output = check_result()"
        filler = ("irrelevant = False\n" * 1_000)
        source = f"import sys\n{filler}result = 1\n{anchor}\nreturn output\n{filler}"
        excerpt = _local_source_excerpt(source, {anchor})
        self.assertIn("import sys", excerpt)
        self.assertIn(f"result = 1\n{anchor}\nreturn output", excerpt)
        self.assertLess(len(excerpt), len(source) // 2)
        self.assertEqual(_local_source_excerpt(source, {"irrelevant = False"}), source)


class ModelApprovalTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        GitWorkspace.git(self.repo, "init", "--initial-branch=main")
        (self.repo / "app.py").write_text("version = 1\n")
        (self.repo / "extra.py").write_text("private = True\n")
        GitWorkspace.git(self.repo, "add", ".")
        GitWorkspace.git(self.repo, "commit", "-m", "Initialize")
        self.owner = Actor("Owner", "engineering", "owner", "owner")
        self.approver = Actor("Approval Admin", "engineering", "owner", "approver")
        self.platform = Platform(root / "state", {("engineering", "private-repo"):
                                 RepoBinding(self.repo, ("/usr/bin/true",))})
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.approver])
        self.platform.models.clear()
        self.platform.models.update({
            "local-qwen": {"id": "local-qwen", "provider": "local", "label": "Qwen local", "model": "qwen",
                     "workspaces": ["engineering"], "base_url": "http://127.0.0.1:12345/v1"},
            "cloud": {"id": "cloud", "provider": "chat", "label": "Cloud", "model": "exact-model",
                      "workspaces": ["engineering"], "base_url": "https://model.example.invalid/v1",
                      "token_env": "AI_RD_APPROVAL_FIXTURE_TOKEN"},
        })
        token = patch.dict("os.environ", {"AI_RD_APPROVAL_FIXTURE_TOKEN": "fixture"})
        token.start()
        self.addCleanup(token.stop)
        isolation = patch("rdplatform.development.isolation_available", return_value=True)
        isolation.start()
        self.addCleanup(isolation.stop)
        project = self.do("create_project", name="Private", mode="existing", repos="private-repo")
        self.project = project["id"]
        req = self.do("create_requirement", project=self.project, title="Do work", source="Update version")
        self.requirement = req["id"]
        self.do("confirm", requirement=self.requirement, version=1)
        self.run = self.do("start_delivery", requirement=self.requirement, version=1)["key"]

    def do(self, action, actor=None, **payload):
        return self.platform.apply(actor or self.owner, action, payload)

    def request(self, **updates):
        payload = {"run": self.run, "development_model": "cloud", "source_paths": "app.py", **updates}
        return self.do("request_model_approval", **payload)

    def approve(self, request, actor=None):
        return self.do("approve_model_approval", actor or self.approver, run=self.run, approval=request["id"])

    def grant_worker(self):
        for row in self.do("configure_employees"):
            self.do("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(row),
                    repos=["private-repo"], write_repos=["private-repo"])

    def test_default_is_local_and_absence_cannot_pick_cloud(self):
        qwen = self.platform.models.pop("local-qwen")
        with self.assertRaisesRegex(PlatformError, "本机"):
            self.do("start_workflow", run=self.run, source_paths="app.py")
        self.platform.models["local-qwen"] = qwen
        flow = self.do("start_workflow", run=self.run, source_paths="app.py")
        self.assertEqual(flow["development"]["model"]["id"], "local-qwen")

    def test_workspace_invite_cannot_mint_a_second_external_approval_identity(self):
        result = self.do("invite_member", name="Another account", role="owner")
        actor = maintenance.lookup_actor(self.platform.store, result["access_token"])
        request = self.request()
        with self.assertRaisesRegex(PlatformError, "独立配置"):
            self.approve(request, actor)
        with self.assertRaisesRegex(PlatformError, "独立配置"):
            self.do("request_model_approval", actor, run=self.run, development_model="cloud", source_paths="app.py")
        self.assertEqual(self.do("revoke_model_approval", actor, run=self.run, approval=request["id"])["status"], "revoked")

    def test_external_approval_requires_separate_admin_and_matches_exact_files(self):
        args = {"run": self.run, "development_model": "cloud", "source_paths": "app.py"}
        with self.assertRaisesRegex(PlatformError, "审批"):
            self.do("start_workflow", **args)
        request = self.request()
        with self.assertRaisesRegex(PlatformError, "自己"):
            self.approve(request, self.owner)
        manifest = self.approve(request)["manifest"]
        self.assertEqual(manifest["model"]["endpoint"], "https://model.example.invalid/v1")
        self.assertEqual(manifest["repositories"][0]["files"][0]["path"], "app.py")
        args["model_approval"] = request["id"]
        with self.assertRaisesRegex(PlatformError, "范围"):
            self.do("start_workflow", **{**args, "source_paths": "app.py\nextra.py"})
        self.assertEqual(self.do("start_workflow", **args)["development"]["model"]["id"], "cloud")

    def test_revocation_while_queued_blocks_before_transport(self):
        self.grant_worker()
        request = self.approve(self.request())
        self.do("start_workflow", run=self.run, development_model="cloud", source_paths="app.py",
                model_approval=request["id"])
        self.do("revoke_model_approval", run=self.run, approval=request["id"])
        with patch.object(self.platform.development, "propose") as transport:
            self.platform.dispatch.tick()
            self.platform.dispatch.tick()
            transport.assert_not_called()
        run = self.platform.view(self.owner)["runs"][self.run]
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertIsNone(run["tasks"][0]["change"])

    def test_destination_change_or_requirement_revision_invalidates_approval(self):
        record = self.approve(self.request())
        config = {"run": self.run, "development_model": "cloud", "source_paths": "app.py",
                  "model_approval": record["id"]}
        model = self.platform.models["cloud"]
        original = model["base_url"]
        model["base_url"] = "https://changed.example.invalid/v1"
        with self.assertRaisesRegex(PlatformError, "范围"):
            self.do("start_workflow", **config)
        self.assertFalse(self.platform.view(self.owner)["runs"][self.run]["model_approvals"][0]["usable"])
        model["base_url"] = original
        self.do("revise", requirement=self.requirement, source="Changed requirement")
        self.do("confirm", requirement=self.requirement, version=2)
        config["run"] = self.do("start_delivery", requirement=self.requirement, version=2)["key"]
        with self.assertRaisesRegex(PlatformError, "审批"):
            self.do("start_workflow", **config)

    def test_external_body_is_checked_and_revocation_cannot_publish_response(self):
        self.grant_worker()
        record = self.approve(self.request())
        self.do("start_workflow", run=self.run, development_model="cloud", source_paths="app.py",
                model_approval=record["id"])

        def fake_sender(model, outgoing, base, files, *, authorize):
            self.assertEqual(set(outgoing), {"id", "source", "title", "version", "repository"})
            self.assertEqual(files, {"app.py": "version = 1\n"})
            with authorize():
                pass
            self.do("revoke_model_approval", run=self.run, approval=record["id"])
            return {"edits": [{"path": "app.py", "old": "1", "new": "2"}]}, {"request": "fixture"}

        with patch.object(self.platform.development, "propose", side_effect=fake_sender):
            self.platform.dispatch.tick()
            self.platform.dispatch.tick()
        run = self.platform.view(self.owner)["runs"][self.run]
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertIsNone(run["tasks"][0]["change"])
        refs = GitWorkspace.git(self.repo, "for-each-ref", "--format=%(refname)", "refs/ai-rd").stdout
        self.assertFalse(refs.strip())

    def test_send_guard_rejects_changed_bytes(self):
        self.grant_worker()
        record = self.approve(self.request())
        self.do("start_workflow", run=self.run, development_model="cloud", source_paths="app.py",
                model_approval=record["id"])

        def modified(model, outgoing, base, files, *, authorize):
            files["app.py"] = "changed = 'not approved'\n"
            with authorize():
                self.fail("must not begin sending mismatched bytes")

        with patch.object(self.platform.development, "propose", side_effect=modified):
            self.platform.dispatch.tick()
            self.platform.dispatch.tick()
        step = self.platform.view(self.owner)["runs"][self.run]["workflow"]["stages"][1]
        self.assertIn("超出已批准范围", step["detail"])

    def test_unavailable_local_model_never_calls_configured_external_model(self):
        self.grant_worker()
        self.do("start_workflow", run=self.run, source_paths="app.py")
        with patch("rdplatform.model_transport.chat", side_effect=ConnectionRefusedError) as call:
            self.platform.dispatch.tick()
            self.platform.dispatch.tick()
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[0]["id"], "local-qwen")
        step = self.platform.view(self.owner)["runs"][self.run]["workflow"]["stages"][1]
        self.assertIn("本机模型不可用", step["detail"])
        self.assertEqual(step["status"], "failed")
