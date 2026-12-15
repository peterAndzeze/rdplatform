import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import access, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from tests.workspace_cleanup import cleanup_workspace
from rdplatform.platform import Platform
from rdplatform.tracked import IntegrationBinding, RepoBinding


SOURCE = ("# 业务规则\n库存服务发出取消事件。\n\n"
          "## 验收\n订单服务收到取消事件后保存唯一回执。\n\n"
          "## 待澄清\n超时后是否继续受理？")


class RequirementDesignTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, folder)
        root = Path(folder.name)
        self.author = Actor("Fixture author", "requirement-design-fixture", "owner", "author")
        self.approver = Actor("Fixture independent approval", self.author.workspace, "owner", "simulation-approver")
        self.editor = Actor("Fixture editor", self.author.workspace, "editor", "editor")
        self.proposals = []
        self.bases = {}
        self.repositories = {}
        # The protected checks use the interpreter admitted by the macOS isolation profile.
        self.check_python = "/usr/bin/python3" if sys.platform == "darwin" else sys.executable
        bindings = {}
        for repo in ("inventory", "orders", "marketing"):
            directory = root / repo
            directory.mkdir()
            GitWorkspace.git(directory, "init", "--initial-branch=main")
            (directory / "api.py").write_text("VALUE = 'baseline'\n")
            (directory / "check.py").write_text("from api import VALUE\nassert VALUE == 'checked'\n")
            if repo == "orders":
                (directory / "integrate.py").write_text(
                    "import json, sys\nfrom pathlib import Path\n"
                    "manifest = Path(sys.argv[1])\n"
                    "repos = json.loads(manifest.read_text())['repositories']\n"
                    "assert set(repos) == {'inventory', 'orders'}\n"
                    "for repo in repos.values():\n"
                    "    assert (manifest.parent / repo['path'] / 'api.py').read_text() == \"VALUE = 'checked'\\n\"\n"
                )
            GitWorkspace.git(directory, "add", ".")
            GitWorkspace.git(directory, "commit", "-m", f"Design fixture baseline for {repo}")
            self.bases[repo] = GitWorkspace.git(directory, "rev-parse", "HEAD").stdout.strip()
            self.repositories[repo] = directory
            bindings[(self.author.workspace, repo)] = RepoBinding(directory, (self.check_python, "-B", "check.py"))

        integration = {(self.author.workspace, frozenset(("inventory", "orders"))):
                       IntegrationBinding("orders", "integrate.py", "design-fixture")}
        self.platform = Platform(root / "state", bindings, self.propose, integration)
        self.platform.models["codex"] = {"id": "codex", "provider": "local", "base_url": "http://127.0.0.1:12345/v1",
                                         "model": "fixture", "label": "Design fixture", "workspaces": [self.author.workspace]}
        maintenance.register_bootstrap(self.platform.store, (self.author, self.approver, self.editor))
        self.project = self.action("create_project", name="设计验收", mode="existing",
                                   repos="orders,marketing,inventory")["id"]
        self.requirement = self.action("create_requirement", project=self.project, title="订单取消回执", source=SOURCE)["id"]
        self.action("confirm", requirement=self.requirement, version=1)

    def action(self, operation, actor=None, **payload):
        return self.platform.apply(actor or self.author, operation, payload)

    def propose(self, _model, requirement, _base, _files):
        self.proposals.append(requirement)
        return {"edits": [{"path": "api.py", "old": "'baseline'", "new": "'checked'"}]}, {
            "request": "design-fixture-" + requirement["repository"],
        }

    def design(self, operation="preview_requirement_design", actor=None, **payload):
        return self.action(operation, actor=actor, **({"requirement": self.requirement, "version": 1} | payload))

    @staticmethod
    def item(sheet, line):
        return next(row for row in sheet["items"] if row["start_line"] == line)

    def review(self, sheet, line, decision, **payload):
        return self.design("review_requirement_item", version=sheet["version"], expected_revision=sheet["revision"],
                           item=self.item(sheet, line)["id"], decision=decision, **payload)

    def save(self, sheet, dependencies="orders:inventory"):
        return self.design("save_requirement_design", version=sheet["version"], expected_revision=sheet["revision"],
                           dependencies=dependencies, compatibility="旧订单事件保持可读取", release="先库存，再订单")

    def approve(self, sheet, **payload):
        fields = {"version": sheet["version"], "expected_revision": sheet["revision"], "plan_sha256": sheet["plan"]["sha256"]}
        return self.design("approve_requirement_design", **({"actor": self.approver} | fields | payload))

    def reviewed_sheet(self, version=1):
        sheet = self.review(self.design(version=version), 2, "adopted", repos=["inventory"])
        sheet = self.review(sheet, 5, "adopted", repos=["orders"])
        return self.review(sheet, 8, "dismissed", note="超时策略沿用既有产品规则")

    def test_preview_includes_reviewable_source_items_and_repo_options(self):
        with patch.object(self.platform.store, "save", wraps=self.platform.store.save) as save:
            view = self.design()
        save.assert_not_called()
        self.assertEqual(set(view), {"requirement", "version", "revision", "repo_options", "editable", "can_approve", "items", "plan"})
        self.assertEqual((view["requirement"], view["version"], view["editable"]), (self.requirement, 1, True))
        self.assertEqual(len(view["repo_options"]), 3)
        source = SOURCE.splitlines()
        for line in (2, 5, 8):
            item = self.item(view, line)
            self.assertTrue(item["id"])
            self.assertEqual(item["text"], source[line - 1])
            self.assertEqual(item["end_line"], line)
        self.assertEqual([row["id"] for row in view["items"]], [row["id"] for row in self.design()["items"]])

    def test_clarifications_and_concurrent_reviews_prevent_stale_approval(self):
        initial = self.design()
        first = self.review(initial, 2, "adopted", repos=["inventory"])
        with self.assertRaises(PlatformError) as stale_review:
            self.review(initial, 5, "adopted", repos=["orders"])
        self.assertEqual(stale_review.exception.status, 409)
        unresolved = self.review(first, 8, "dismissed", note="旧规则继续适用")
        pending = self.save(unresolved, dependencies="")
        with self.assertRaises(PlatformError) as pending_approval:
            self.approve(pending)
        self.assertEqual(pending_approval.exception.status, 409)
        self.assertEqual(self.design(), pending)

        second = self.review(pending, 5, "adopted", repos=["orders"])
        clarify = self.review(second, 8, "clarify", note="需确定超时策略")
        with self.assertRaises(PlatformError):
            self.save(clarify)
        self.assertEqual(self.design(), clarify)

        reviewed = self.review(clarify, 8, "dismissed", note="旧规则继续适用")
        for dependencies in ("orders:inventory\ninventory:orders", "orders:marketing"):
            with self.subTest(dependencies=dependencies), self.assertRaises(PlatformError):
                self.save(reviewed, dependencies)
        saved = self.save(reviewed)
        plan = saved["plan"]
        self.assertEqual(plan["based_on"], saved["revision"])
        self.assertRegex(plan["sha256"], r"^[0-9a-f]{64}$")
        with self.assertRaises(PlatformError):
            self.approve(saved, plan_sha256="0" * 64)

        changed = self.review(saved, 8, "dismissed", note="产品复核确认沿用原策略")
        self.assertEqual(changed["plan"]["sha256"], plan["sha256"])
        self.assertLess(changed["plan"]["based_on"], changed["revision"])
        for state in (saved, changed):
            with self.assertRaises(PlatformError):
                self.approve(state)
        refreshed = self.save(changed)
        approved = self.approve(refreshed)
        self.assertEqual((approved["plan"]["status"], approved["plan"]["based_on"]), ("approved", refreshed["revision"]))
        self.assertGreater(approved["revision"], refreshed["revision"])

    def test_non_owner_and_other_project_cannot_approve(self):
        saved = self.save(self.reviewed_sheet())
        grant = {"project": self.project, "kind": "member", "subject": self.editor.identity}
        self.action("set_access_grant", **grant, repos=["inventory"])
        with self.assertRaises(PlatformError) as partial:
            self.design(actor=self.editor)
        self.assertEqual(partial.exception.status, 403)
        self.action("set_access_grant", **grant, repos=["inventory", "orders", "marketing"])
        editor = self.design(actor=self.editor)
        self.assertTrue(editor["editable"])
        self.assertFalse(editor["can_approve"])
        with self.assertRaises(PlatformError) as denied:
            self.approve(saved, actor=self.editor)
        self.assertEqual(denied.exception.status, 403)

        outside = self.action("create_project", name="不同项目", mode="existing", repos="inventory")["id"]
        hidden = self.action("create_requirement", project=outside, title="另一项目条款", source=SOURCE)["id"]
        self.action("confirm", requirement=hidden, version=1)
        with self.assertRaises(PlatformError) as hidden_view:
            self.design(actor=self.editor, requirement=hidden)
        self.assertEqual(hidden_view.exception.status, 404)
        with self.assertRaises(PlatformError):
            self.design("review_requirement_item", actor=self.editor, requirement=hidden,
                        expected_revision=saved["revision"], item=self.item(saved, 2)["id"],
                        decision="adopted", repos=["inventory"])
        self.assertEqual(self.design(), saved)

    def test_approved_design_keeps_exact_repo_bases_and_drives_native_workflow(self):
        if sys.platform != "darwin":
            self.skipTest("native development checks use macOS isolation")
        saved = self.save(self.reviewed_sheet())
        tasks = saved["plan"]["tasks"]
        self.assertEqual(tasks, [
            {"repo": "inventory", "baseline": self.bases["inventory"], "requires": [], "items": [self.item(saved, 2)["id"]]},
            {"repo": "orders", "baseline": self.bases["orders"], "requires": ["inventory"], "items": [self.item(saved, 5)["id"]]},
        ])
        approved = self.approve(saved)
        plan = approved["plan"]
        self.assertEqual(plan["approved_by"], {"id": self.approver.identity, "name": self.approver.name})
        self.assertTrue(plan["approved_at"])
        self.assertEqual(plan["sha256"], saved["plan"]["sha256"])

        for name in ("inventory", "orders"):
            repo = self.repositories[name]
            (repo / "README.md").write_text("Unrelated change after approval.\n")
            GitWorkspace.git(repo, "add", "README.md")
            GitWorkspace.git(repo, "commit", "-m", "Advance branch after design approval")
            self.assertNotEqual(GitWorkspace.git(repo, "rev-parse", "HEAD").stdout.strip(), self.bases[name])

        with self.assertRaises(PlatformError):
            self.action("start_delivery", requirement=self.requirement, version=1, design_sha256="0" * 64)
        with self.assertRaises(PlatformError):
            self.action("start_delivery", requirement=self.requirement, version=1, design_sha256=plan["sha256"],
                        baselines={"inventory": "f" * 40, "orders": self.bases["orders"]})
        run = self.action("start_delivery", requirement=self.requirement, version=1, design_sha256=plan["sha256"])
        self.assertEqual(run["requirement_design"]["sha256"], plan["sha256"])
        self.assertEqual([(row["id"], row["text"], row["start_line"]) for row in run["requirement_design"]["clauses"]],
                         [(self.item(saved, line)["id"], SOURCE.splitlines()[line - 1], line) for line in (2, 5)])
        self.assertEqual({row["repo"]: row["base"] for row in run["tasks"]},
                         {row["repo"]: row["baseline"] for row in tasks})
        repos = ["inventory", "orders"]
        for employee in self.action("configure_employees"):
            role = employee["role"]
            self.action("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                        repos=repos, write_repos=repos if role == "业务系统开发" else [],
                        environments={"test": ["test"]} if role == "测试" else {})
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"), \
             patch("rdplatform.tracked.sys", SimpleNamespace(executable=self.check_python)):
            with self.assertRaises(PlatformError) as overridden:
                self.action("start_workflow", run=run["key"], development_model="codex",
                            source_paths="orders:api.py\ninventory:api.py", dependencies="inventory:orders")
            self.assertEqual(overridden.exception.status, 409)
            self.action("start_workflow", run=run["key"], development_model="codex",
                        source_paths="orders:api.py\ninventory:api.py")
            for _ in range(12):
                if not self.platform.dispatch.tick():
                    break

        verified = self.platform.view(self.author)["runs"][run["key"]]
        self.assertEqual((verified["status"], verified["workflow"]["status"]),
                         ("tracked_verified", "completed"), verified["workflow"]["stages"])
        self.assertEqual([proposal["repository"] for proposal in self.proposals], repos)
        for proposal in self.proposals:
            self.assertIn(plan["sha256"], proposal["source"])
            self.assertIn("库存服务发出取消事件。", proposal["source"])
            self.assertIn("订单服务收到取消事件后保存唯一回执。", proposal["source"])
            self.assertNotIn("超时后是否继续受理？", proposal["source"])
        commits = {row["repo"]: row["change"]["commit"] for row in verified["tasks"]}
        self.assertEqual(self.proposals[1]["checked_dependencies"]["inventory"]["commit"], commits["inventory"])
        self.assertEqual(verified["integration_review"]["commits"], verified["integration_validation"]["commits"])
        self.assertEqual(verified["requirement_design"], run["requirement_design"])

    def test_design_approval_requires_the_active_confirmed_version(self):
        self.action("revise", requirement=self.requirement,
                    source=SOURCE.replace("库存服务发出取消事件。", "库存服务按新回执版本发出取消事件。"))
        saved = self.save(self.reviewed_sheet(version=2))
        self.assertFalse(saved["can_approve"])
        with self.assertRaises(PlatformError) as unconfirmed:
            self.approve(saved)
        self.assertEqual(unconfirmed.exception.status, 409)
        self.assertEqual(self.design(version=2), saved)
        self.action("confirm", requirement=self.requirement, version=2)
        confirmed = self.design(version=2)
        self.assertTrue(confirmed["can_approve"])
        self.assertEqual(self.approve(confirmed)["plan"]["status"], "approved")

    def test_confirming_new_requirement_preserves_historical_design_and_legacy_delivery(self):
        approved = self.approve(self.save(self.reviewed_sheet()))
        plan = approved["plan"]
        old_run = self.action("start_delivery", requirement=self.requirement, version=1, design_sha256=plan["sha256"])
        self.action("revise", requirement=self.requirement, source=SOURCE + "\n记录已登记的确认时间。")
        self.action("confirm", requirement=self.requirement, version=2)
        historic = self.design()
        self.assertEqual(historic["plan"], plan)
        self.assertFalse(historic["editable"])
        self.assertFalse(historic["can_approve"])
        with self.assertRaises(PlatformError):
            self.approve(historic)
        self.assertFalse(self.design(version=2)["plan"])
        self.assertEqual(self.platform.view(self.author)["runs"][old_run["key"]]["requirement_design"],
                         old_run["requirement_design"])
        grant = {"project": self.project, "kind": "member", "subject": self.editor.identity}
        self.action("set_access_grant", **grant, repos=["inventory", "orders"], environments={"test": ["read"]})
        self.assertNotIn("requirement_design", self.platform.view(self.editor)["runs"][old_run["key"]])
        self.action("set_access_grant", **grant, repos=list(self.bases), environments={"test": ["read"]})
        self.assertEqual(self.platform.view(self.editor)["runs"][old_run["key"]]["requirement_design"],
                         old_run["requirement_design"])

        legacy = self.action("start_delivery", requirement=self.requirement, version=2)
        self.assertNotIn("requirement_design", legacy)
        self.assertEqual({task["repo"] for task in legacy["tasks"]}, set(self.bases))
        started = self.design(version=2)
        self.assertFalse(started["editable"])
        with self.assertRaises(PlatformError) as after_start:
            self.review(started, 2, "adopted", repos=["inventory"])
        self.assertEqual(after_start.exception.status, 409)
