import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import IntegrationBinding, RepoBinding


class EmployeeAccessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.owner = Actor("研发负责人", "staffing", "owner")
        self.repos = {}
        bindings = {}
        for repo in ("inventory", "orders"):
            checkout = root / repo
            checkout.mkdir()
            GitWorkspace.git(checkout, "init", "--initial-branch=main")
            self.repos[repo] = checkout
            if repo == "inventory":
                (checkout / "integrate.py").write_text("print('joint check')\n")
                GitWorkspace.git(checkout, "add", "integrate.py")
            self.commit(repo, "print('baseline')\n")
            bindings[(self.owner.workspace, repo)] = RepoBinding(checkout, (sys.executable, "-B", "check.py"))
        integration = {(self.owner.workspace, frozenset(self.repos)):
                       IntegrationBinding("inventory", "integrate.py", "联调")}
        self.platform = Platform(root / "state", bindings, integration_bindings=integration)
        self.model = {"id": "fixture", "label": "测试模型", "model": "fixture", "provider": "local", "base_url": "http://127.0.0.1:12345/v1",
                      "workspaces": [self.owner.workspace]}
        self.platform.models[self.model["id"]] = self.model
        project = self.action("create_project", name="授权测试", mode="existing", repos="inventory,orders")
        self.project = project["id"]
        req = self.action("create_requirement", project=self.project, title="冻结验收", source="# 验收\n检查两个仓库")
        self.action("confirm", requirement=req["id"], version=1)
        run = self.action("start_delivery", requirement=req["id"], version=1)
        self.run = run["key"]
        self.action("configure_employees")

    def action(self, operation, **payload):
        return self.platform.apply(self.owner, operation, payload)

    def delivery(self):
        return self.platform.view(self.owner)["runs"][self.run]

    def grant(self, role, repos=None, environments=None, **rights):
        from rdplatform import access

        employee = next(row for row in self.platform.view(self.owner)["agents"] if row["role"] == role)
        identifier = access.employee_id(employee)
        self.action("set_access_grant", project=self.project, kind="employee", subject=identifier,
                    repos=list(self.repos) if repos is None else repos, environments=environments or {}, **rights)
        return identifier

    def start_test_stage(self):
        for role in ("产品", "业务系统开发", "研发"):
            self.grant(role, write_repos=[])
        for repo in self.repos:
            commit = self.commit(repo, "print('tested the frozen commit')\n")
            self.action("tracked_commit", run=self.run, repo=repo, commit=commit)
        self.action("start_workflow", run=self.run)
        for _ in range(4):
            self.assertEqual(self.platform.dispatch.advance(), (True, None))

    def commit(self, repo, source):
        checkout = self.repos[repo]
        (checkout / "check.py").write_text(source)
        GitWorkspace.git(checkout, "add", "check.py")
        GitWorkspace.git(checkout, "commit", "-m", "Record test script")
        return GitWorkspace.git(checkout, "rev-parse", "HEAD").stdout.strip()

    def test_roster_entry_alone_never_gets_a_handoff(self):
        self.action("start_workflow", run=self.run)
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        record = self.delivery()
        self.assertEqual(record["workflow"]["stages"][0]["status"], "waiting_employee")
        self.assertEqual(record.get("handoffs", []), [])

    def test_handoff_requires_scope_for_every_bound_repository(self):
        self.grant("产品", repos=["orders"])
        self.action("start_workflow", run=self.run)
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        self.assertEqual(self.delivery().get("handoffs", []), [])
        self.grant("产品")
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        packet, = self.delivery()["handoffs"]
        self.assertEqual([item["repo"] for item in packet["snapshot"]["repositories"]], ["inventory", "orders"])

    def test_repository_read_access_does_not_start_test_environment_work(self):
        self.start_test_stage()
        self.grant("测试", environments={"test": ["read"]})
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        self.assertEqual(self.delivery()["workflow"]["stages"][-1]["status"], "waiting_employee")
        self.assertEqual(len(self.delivery()["handoffs"]), 3)

    def test_revoked_tester_cannot_publish_and_replacement_can_finish(self):
        from rdplatform import access
        from rdplatform.domain import PlatformError

        self.start_test_stage()
        original = self.grant("测试", environments={"test": ["test"]})
        _, old_job = self.platform.dispatch.advance()
        outcome = self.platform.dispatch._execute_job(old_job, ())
        self.action("revoke_access_grant", project=self.project, kind="employee", subject=original)
        self.assertFalse(self.platform.dispatch._renew(old_job))
        with self.assertRaises(PlatformError):
            self.platform.dispatch._execute_job(old_job, ())
        self.assertFalse(self.platform.dispatch.finish(old_job, outcome))
        self.assertIsNone(self.delivery()["validation"])

        replacement = {"name": "替补测试工程师", "role": "测试", "soul": "核对回执", "skill": "仓库测试"}
        store = self.platform.store
        with store.transaction() as db:
            state = store.load(db, self.owner.workspace)
            state["agents"].append(replacement)
            store.save(db, self.owner.workspace, state)
        replacement_id = access.employee_id(replacement)
        self.action("set_access_grant", project=self.project, kind="employee", subject=replacement_id,
                    repos=list(self.repos), environments={"test": ["test"]})
        changed, job = self.platform.dispatch.advance()
        self.assertTrue(changed)
        self.assertNotEqual(old_job.lease, job.lease)
        self.assertEqual(self.delivery()["workflow"]["stages"][-1]["assignee"]["id"], replacement_id)
        new_outcome = self.platform.dispatch._execute_job(job, ())
        self.assertTrue(self.platform.dispatch.finish(job, new_outcome))
        self.assertEqual(len(self.delivery()["validation_history"]), 1)

    def test_regrant_cannot_revive_the_revoked_lease(self):
        self.start_test_stage()
        identifier = self.grant("测试", environments={"test": ["test"]})
        _, original = self.platform.dispatch.advance()
        outcome = self.platform.dispatch._execute_job(original, ())
        self.action("revoke_access_grant", project=self.project, kind="employee", subject=identifier)
        self.grant("测试", environments={"test": ["test"]})
        self.assertFalse(self.platform.dispatch.finish(original, outcome))
        changed, current = self.platform.dispatch.advance()
        self.assertTrue(changed)
        self.assertNotEqual(current.lease, original.lease)
        self.assertEqual(len(self.delivery()["handoffs"]), 4)

    def model_task(self):
        project = self.action("create_project", name="单仓模型测试", mode="existing", repos="inventory")
        self.project = project["id"]
        req = self.action("create_requirement", project=self.project, title="模型改动", source="# 验收\n修改输出")
        self.action("confirm", requirement=req["id"], version=1)
        self.run = self.action("start_delivery", requirement=req["id"], version=1)["key"]
        self.grant("产品", repos=["inventory"])
        return {"run": self.run, "development_model": self.model["id"], "source_paths": "check.py"}

    def test_automatic_development_needs_git_write_permission(self):
        payload = self.model_task()
        self.grant("业务系统开发", repos=["inventory"], write_repos=[])
        with (patch("rdplatform.development.isolation_available", return_value=True),
              patch("rdplatform.development.codex_executable", return_value="/fixture/codex")):
            self.action("start_workflow", **payload)
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        self.assertEqual(self.platform.dispatch.advance(), (True, None))
        self.assertEqual(self.delivery()["workflow"]["stages"][1]["status"], "waiting_employee")
        self.assertEqual(len(self.delivery()["handoffs"]), 1)

    def test_revocation_during_model_call_discards_edits_before_writing_git_objects(self):
        payload = self.model_task()
        developer = self.grant("业务系统开发", repos=["inventory"], write_repos=["inventory"])

        def revoke_at_model_return(*args):
            self.action("revoke_access_grant", project=self.project, kind="employee", subject=developer)
            return {"edits": [{"path": "check.py", "old": "baseline", "new": "candidate"}]}, {"request": "fixture"}

        self.platform.development.propose = revoke_at_model_return
        checkout = self.repos["inventory"]
        before = GitWorkspace.git(checkout, "count-objects", "-v").stdout
        with (patch("rdplatform.development.isolation_available", return_value=True),
              patch("rdplatform.development.codex_executable", return_value="/fixture/codex")):
            self.action("start_workflow", **payload)
            self.assertTrue(self.platform.dispatch.tick())
            self.assertTrue(self.platform.dispatch.tick())
            self.assertTrue(self.platform.dispatch.tick())
        self.assertEqual(GitWorkspace.git(checkout, "count-objects", "-v").stdout, before)
        self.assertEqual(GitWorkspace.git(checkout, "for-each-ref", "refs/ai-rd/").stdout, "")
        delivery = self.delivery()
        self.assertIsNone(delivery["tasks"][0]["change"])
        self.assertEqual(delivery["workflow"]["stages"][1]["status"], "waiting_employee")

    def test_regrant_discards_pending_publication_and_its_partial_ref(self):
        self.grant("产品")
        employee = self.grant("业务系统开发", write_repos=list(self.repos))
        paths = "inventory:check.py\norders:check.py"
        with (patch("rdplatform.development.isolation_available", return_value=True),
              patch("rdplatform.development.codex_executable", return_value="/fixture/codex")):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths=paths)
        worker = self.platform.dispatch
        self.assertEqual(worker.advance(), (True, None))
        _, original = worker.advance()
        receipts = [{"repo": task["repo"], "base": task["base"], "check": {"returncode": 0},
                     "commit": self.commit(task["repo"], "print('checked candidate')\n")}
                    for task in original.snapshot["tasks"]]
        result = {"repositories": receipts}
        self.assertTrue(worker._save_publication(original, result))
        first = receipts[0]
        partial_ref = f"refs/ai-rd/{self.owner.workspace}/{self.run}/{first['commit']}"
        checkout = self.repos[first["repo"]]
        GitWorkspace.git(checkout, "update-ref", partial_ref, first["commit"])

        self.action("revoke_access_grant", project=self.project, kind="employee", subject=employee)
        self.grant("业务系统开发", write_repos=list(self.repos))
        self.assertFalse(worker.finish(original, result))
        self.assertEqual(worker.advance(), (True, None))
        changed, current = worker.advance()
        self.assertTrue(changed)
        self.assertNotEqual(current.lease, original.lease)
        self.assertNotIn("publication", current.snapshot)
        self.assertEqual(GitWorkspace.git(checkout, "for-each-ref", "refs/ai-rd/").stdout, "")
        delivery = self.delivery()
        self.assertTrue(all(task["change"] is None for task in delivery["tasks"]))
        self.assertNotIn("publication_pending", delivery["workflow"]["stages"][1])

    def test_candidate_write_rechecks_revocation_after_preflight(self):
        from rdplatform.development import apply_edits

        payload = self.model_task()
        employee = self.grant("业务系统开发", repos=["inventory"], write_repos=["inventory"])
        self.platform.development.propose = lambda *args: ({
            "edits": [{"path": "check.py", "old": "baseline", "new": "candidate"}]}, {"request": "fixture"})
        worker = self.platform.dispatch
        renew = worker._renew
        edits_applied = False

        def mark_edits(*args):
            nonlocal edits_applied
            paths = apply_edits(*args)
            edits_applied = True
            return paths

        def revoke_after_preflight(job):
            allowed = renew(job)
            if allowed and edits_applied:
                self.action("revoke_access_grant", project=self.project, kind="employee", subject=employee)
            return allowed

        checkout = self.repos["inventory"]
        before = GitWorkspace.git(checkout, "count-objects", "-v").stdout
        with (patch("rdplatform.development.isolation_available", return_value=True),
              patch("rdplatform.development.codex_executable", return_value="/fixture/codex"),
              patch("rdplatform.development.apply_edits", side_effect=mark_edits),
              patch.object(worker, "_renew", side_effect=revoke_after_preflight)):
            self.action("start_workflow", **payload)
            self.assertTrue(worker.tick())
            self.assertTrue(worker.tick())
        self.assertTrue(edits_applied)
        self.assertEqual(GitWorkspace.git(checkout, "count-objects", "-v").stdout, before)
