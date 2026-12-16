import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import knowledge, maintenance, tracked_knowledge
from rdplatform.domain import Actor, PlatformError, REPOS
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.workspace_cleanup import cleanup_workspace


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, folder)
        self.platform = Platform(Path(folder.name), tracked_repos={})
        self.owner = Actor("test owner", "store-demo", "owner")
        self.viewer = Actor("test reader", "store-demo", "viewer")
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.viewer])
        self.platform.apply(self.owner, "set_access_grant", {"project": "P-01", "kind": "member",
                            "subject": self.viewer.identity, "repos": list(REPOS), "environments": {"test": ["read"]}})
        self.case = {"project": "P-01", "requirement": "REQ-042", "version": "2",
                     "environment": "local_verified"}

    def query(self, **params):
        return knowledge.query(self.platform, self.viewer, {**self.case, **params})

    def scenario(self, released=True):
        for action, payload in (
            ("start_delivery", {"requirement": "REQ-042", "version": 1}),
            ("demo_revision", {}),
            ("confirm", {"requirement": "REQ-042", "version": 2}),
            ("start_delivery", {"requirement": "REQ-042", "version": 2}),
            *((action, {"run": "req-042-v2"}) for action in ("run_model", "handoff", "validate", "deploy")),
        ):
            self.platform.apply(self.owner, action, payload)
        if released:
            return self.platform.apply(self.owner, "retry_release", {"run": "req-042-v2"})
        return self.platform.view(self.owner)["runs"]["req-042-v2"]

    def test_verified_query_uses_fixed_git_objects_instead_of_cached_diffs(self):
        run = self.scenario()
        commit = run["test_commits"]["promotion-service"]
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            state["runs"][run["key"]]["tasks"][2]["change"]["diff"] = "cache content that must never be cited"
            self.platform.store.save(db, self.owner.workspace, state)
        repo = self.platform.git.directory(self.owner.workspace, "promotion-service")
        self.platform.git.git(repo, "commit", "--allow-empty", "-m", "Advance the local branch")

        found = self.query(q="coupon_expires_at")
        hit = next(row for row in found["code"] if row["repo"] == "promotion-service")
        self.assertEqual(hit["commit"], commit)
        self.assertEqual(hit["path"], "service.py")
        self.assertEqual(hit["line"], 6)
        self.assertIn('event["accepted_at"] < event["coupon_expires_at"]', hit["content"])
        self.assertEqual(hit["delivery_href"], "#delivery/req-042-v2")

    def test_verified_question_returns_traceable_rule_acceptance_and_release(self):
        run = self.scenario()

        found = self.query(q="过期券")
        rule = next(row for row in found["rules"] if row["title"] == "业务规则")
        self.assertEqual(rule["requirement_href"], "#requirements/REQ-042/2")
        self.assertEqual(rule["source_href"], "#requirements/REQ-042/2/source/2")
        self.assertIn("过期券关闭绑定", rule["body"])
        self.assertTrue(all(row["id"] == "AC-03" for row in found["acceptance"]))
        self.assertEqual({row["stage"] for row in found["acceptance"]}, {"promotion", "integration", "release"})
        self.assertEqual(found["acceptance"][0]["observed"], {"first": "expired", "repeat": None})
        self.assertEqual(found["release"]["status"], "verified")
        self.assertEqual({row["repo"]: row["commit"] for row in found["release"]["artifacts"]}, run["test_commits"])
        self.assertIn("过期", found["diagram"]["steps"][-1]["title"])
        self.assertTrue(found["diagram"]["steps"][-1]["refs"])

    def test_coupon_question_reaches_rule_and_acceptance(self):
        self.scenario()

        found = self.query(q="为什么最后一件取消后优惠券没有返还？")
        self.assertTrue(found["rules"])
        self.assertTrue(found["code"])
        self.assertTrue(found["acceptance"])

    def test_unrelated_term_has_no_case_evidence(self):
        self.scenario()

        found = self.query(q="季度报表")
        self.assertFalse(found["rules"] + found["code"] + found["commits"] + found["acceptance"])
        self.assertIsNone(found["release"])
        self.assertIsNone(found["diagram"])

    def test_v1_scope_cannot_use_v2_evidence(self):
        self.scenario()

        found = self.query(version="1", environment="workspace")
        self.assertTrue(found["rules"])
        self.assertTrue(all(row["version"] == 1 for row in found["rules"] + found["code"]))
        self.assertFalse(found["acceptance"])
        self.assertIsNone(found["release"])
        self.assertIsNone(found["diagram"])
        verified = self.query(version="1")
        self.assertFalse(verified["rules"] + verified["code"] + verified["acceptance"])
        self.assertTrue(verified["gaps"])

    def test_verified_scope_excludes_partial_and_drifted_artifacts(self):
        run = self.scenario(released=False)
        partial = self.query()
        self.assertIsNone(partial["release"])
        self.assertEqual(partial["code"], [])
        self.assertTrue(partial["gaps"])
        self.platform.apply(self.owner, "retry_release", {"run": run["key"]})
        target = self.platform.git.release_folder(self.owner.workspace, run["key"]) / "promotion-service.json"
        target.write_text("{}")
        drifted = self.query()
        self.assertIsNone(drifted["release"])
        self.assertIsNone(drifted["diagram"])
        self.assertTrue(drifted["gaps"])
        exported = knowledge.export_html(self.platform, self.viewer, self.case)
        self.assertNotIn(run["test_commits"]["promotion-service"], exported)

    def test_query_and_export_hide_projects_from_other_workspaces(self):
        self.scenario()
        for entry in (knowledge.query, knowledge.export_html):
            with self.subTest(entry=entry.__name__):
                with self.assertRaises(PlatformError) as denied:
                    entry(self.platform, Actor("other", "other-space", "viewer"),
                          {**self.case, "workspace": "store-demo"})
                self.assertEqual(denied.exception.status, 404)

    def test_an_authorized_project_cannot_read_another_projects_requirement(self):
        project = self.platform.apply(self.owner, "create_project", {
            "name": "库存交接", "mode": "existing", "repos": "branch-inventory",
        })
        with self.assertRaises(PlatformError) as denied:
            self.query(project=project["id"])
        self.assertEqual(denied.exception.status, 404)

    def test_export_contains_its_scoped_diagram_and_escapes_user_content(self):
        run = self.scenario()
        exported = knowledge.export_html(self.platform, self.viewer, {**self.case, "q": "过期券"},
                                         origin="http://127.0.0.1:8789")
        self.assertIn('class="sequence"', exported)
        self.assertIn('href="#acceptance-release"', exported)
        self.assertIn('id="acceptance-release"', exported)
        self.assertIn('href="http://127.0.0.1:8789#requirements/REQ-042/2/source/2"', exported)
        self.assertIn(run["test_commits"]["promotion-service"], exported)
        self.assertNotIn("v1 ·", exported)
        requirement = self.platform.apply(self.owner, "create_requirement", {
            "project": "P-01", "title": "测试标题", "filename": "<script>名字</script>",
            "source": "# 业务规则\n<script>仅当启用门店交班时呈现</script>",
        })
        self.platform.apply(self.owner, "confirm", {"requirement": requirement["id"], "version": 1})
        params = {**self.case, "requirement": requirement["id"], "version": "1", "environment": "workspace"}
        exported = knowledge.export_html(self.platform, self.viewer, params)
        self.assertIn("&lt;script&gt;仅当启用门店交班时呈现&lt;/script&gt;", exported)
        self.assertNotIn("<script>", exported)
        self.assertNotIn(run["test_commits"]["promotion-service"], exported)

    def test_default_scope_searches_confirmed_requirements_in_the_project(self):
        payload = {"project": "P-01", "title": "门店交班", "source": "# 业务规则\n记录交班时间。"}
        requirement = self.platform.apply(self.owner, "create_requirement", payload)
        self.platform.apply(self.owner, "confirm", {"requirement": requirement["id"], "version": 1})
        self.platform.apply(self.owner, "revise", {"requirement": requirement["id"], "source": "草稿交班时间"})
        result = knowledge.query(self.platform, self.viewer, {"project": "P-01", "q": "交班时间"})
        self.assertEqual([(row["requirement"], row["body"]) for row in result["rules"]],
                         [(requirement["id"], "记录交班时间。")])

    def test_all_version_search_keeps_matching_v2_evidence_after_confirming_v3(self):
        run = self.scenario()
        self.platform.apply(self.owner, "revise", {"requirement": "REQ-042", "source": "# 附加规则\n人工审批。"})
        self.platform.apply(self.owner, "confirm", {"requirement": "REQ-042", "version": 3})

        found = self.query(version="", q="过期券")
        self.assertEqual(found["release"]["version"], 2)
        self.assertEqual(found["release"]["artifacts"][-1]["commit"], run["test_commits"]["promotion-service"])
        self.assertTrue(any("更高版本" in gap for gap in found["gaps"]))

    def test_existing_project_can_search_its_platform_managed_case_baseline(self):
        repo = next(iter(REPOS))
        baseline = self.platform.git.ensure(self.owner.workspace, repo)
        project = self.platform.apply(self.owner, "create_project", {"name": "已登记案例仓库", "mode": "existing", "repos": repo})
        result = knowledge.query(self.platform, self.owner, {"project": project["id"],
                                 "environment": "repository_baseline", "q": "项目基线"})
        self.assertEqual([(row["path"], row["commit"]) for row in result["code"]], [("contract.txt", baseline)])


class TrackedKnowledgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, folder)
        root = Path(folder.name).resolve()
        self.owner = Actor("Owner", "engineering", "owner", "source-owner")
        self.viewer = Actor("Reader", "engineering", "viewer", "source-reader")
        self.paths = {name: root / name for name in ("engine", "audit")}
        for repo in self.paths.values():
            repo.mkdir()
            GitWorkspace.git(repo, "init", "--initial-branch=main")
            (repo / "rules.py").write_text('mode = "legacy"\n')
            (repo / "unchanged.py").write_text(f'# Original rule\nlegacy_receipt_rule = "{repo.name}_archive"\n')
            (repo / "binary.dat").write_bytes(b'\0legacy_receipt_rule')
            (repo / "linked").symlink_to("legacy_receipt_rule")
            (repo / "unicode.txt").write_text("ß" * 1000 + " TARGET_KEY\n")
            GitWorkspace.git(repo, "add", ".")
            GitWorkspace.git(repo, "commit", "-m", "Baseline")
        self.platform = Platform(root / "state", tracked_repos={
            (self.owner.workspace, name): RepoBinding(path, ()) for name, path in self.paths.items()})
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.viewer))
        self.project = self.action("create_project", name="通用回执项目", mode="existing", repos="engine,audit")["id"]
        self.requirement = self.action("create_requirement", project=self.project, title="回执标签", source="记录第一版标签")["id"]
        self.action("set_access_grant", project=self.project, kind="member", subject=self.viewer.identity,
                    repos=["engine"], write_repos=[], environments={})
        self.first = self.revision(1, "first_tag")
        self.action("revise", requirement=self.requirement, source="记录第二版标签")
        self.second = self.revision(2, "second_tag")

    def action(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def revision(self, version, name):
        self.action("confirm", requirement=self.requirement, version=version)
        run = self.action("start_delivery", requirement=self.requirement, version=version)["key"]
        for repo, path in self.paths.items():
            (path / "rules.py").write_text(f'mode = "{repo}_{name}"\n')
            GitWorkspace.git(path, "add", ".")
            GitWorkspace.git(path, "commit", "-m", name)
            commit = GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()
            self.action("tracked_commit", run=run, repo=repo, commit=commit)
        return self.platform.view(self.owner)["runs"][run]

    def test_read_actual_recorded_git_lines_after_head_moves_and_ignore_cached_diff(self):
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            row = state["runs"][self.first["key"]]["tasks"][0]["change"]
            row.update(diff="fake_code_never_cite", files=["invented.py"])
            self.platform.store.save(db, self.owner.workspace, state)
        params = {"project": self.project, "requirement": self.requirement, "version": 1, "q": "first_tag"}
        found = knowledge.query(self.platform, self.viewer, params)
        change = self.first["tasks"][0]["change"]
        self.assertEqual([(x["repo"], x["path"], x["line"], x["commit"], x["change"])
                          for x in found["code"]], [("engine", "rules.py", 1, change["commit"], "added")])
        self.assertFalse(found["acceptance"])
        exported = knowledge.export_html(self.platform, self.viewer, params)
        self.assertIn(change["commit"], exported)
        self.assertNotIn("audit_first_tag", exported)
        self.assertNotIn("fake_code_never_cite", exported)

    def test_compare_confirmed_versions_uses_actual_source_shas_and_repo_authority(self):
        params = {"project": self.project, "requirement": self.requirement, "version": 2, "compare_version": 1}
        result = knowledge.query(self.platform, self.viewer, params)
        comparison = result["comparison"]
        self.assertEqual((comparison["from_version"], comparison["to_version"]), (1, 2))
        repo = comparison["repositories"][0]
        self.assertEqual([row["repo"] for row in comparison["repositories"]], ["engine"])
        self.assertEqual(repo["from_commit"], self.first["tasks"][0]["change"]["commit"])
        self.assertEqual(repo["to_commit"], self.second["tasks"][0]["change"]["commit"])
        self.assertEqual([(row["change"], row["content"]) for row in repo["lines"]],
                         [("removed", 'mode = "engine_first_tag"'), ("added", 'mode = "engine_second_tag"')])
        self.assertNotIn("audit_second_tag", knowledge.export_html(self.platform, self.viewer, params))

    def test_search_registered_baseline_without_delivery_uses_frozen_source(self):
        project = self.action("create_project", name="未交付的旧系统", mode="existing", repos="engine,audit")
        self.action("set_access_grant", project=project["id"], kind="member", subject=self.viewer.identity,
                    repos=["engine"], write_repos=[], environments={})
        baseline = next(row["baseline"] for row in project["repos"] if row["name"] == "engine")
        repo = self.paths["engine"]
        (repo / "unchanged.py").write_text('legacy_receipt_rule = "later_commit"\n')
        GitWorkspace.git(repo, "commit", "-am", "Change the rule after onboarding")
        (repo / "unchanged.py").write_text('legacy_receipt_rule = "dirty_workspace"\n')

        params = {"project": project["id"], "environment": "repository_baseline", "q": "legacy_receipt_rule"}
        result = knowledge.query(self.platform, self.viewer, params)
        self.assertEqual([(row["repo"], row["path"], row["line"], row["commit"], row["content"])
                          for row in result["code"]], [("engine", "unchanged.py", 2, baseline,
                                                        'legacy_receipt_rule = "engine_archive"')])
        self.assertEqual([(row["repo"], row["branch"], row["commit"]) for row in result["commits"]],
                         [("engine", "main", baseline)])
        self.assertEqual(result["diagram"]["steps"][0]["refs"][0]["anchor"], result["commits"][0]["anchor"])
        self.assertFalse(result["rules"] or result["acceptance"] or result["release"])
        exported = knowledge.export_html(self.platform, self.viewer, params)
        for value in (baseline, "unchanged.py:2", "engine_archive"):
            self.assertIn(value, exported)
        for value in ("audit_archive", "later_commit", "dirty_workspace"):
            self.assertNotIn(value, exported)
        folded = knowledge.query(self.platform, self.viewer, {**params, "q": "target_key"})
        self.assertIn("TARGET_KEY", folded["code"][0]["content"])
        with patch.object(tracked_knowledge, "BASELINE_MAX_TREE_BYTES", 60):
            limited = knowledge.query(self.platform, self.viewer, params)
        self.assertFalse(limited["code"])
        self.assertTrue(any("扫描上限" in gap for gap in limited["gaps"]))

    def test_baseline_read_and_export_recheck_repo_grants(self):
        params = {"project": self.project, "environment": "repository_baseline", "q": "legacy_receipt_rule"}
        for entry in (knowledge.query, knowledge.export_html):
            with self.assertRaises(PlatformError) as denied:
                entry(self.platform, self.viewer, {**params, "repo": "audit"})
            self.assertEqual(denied.exception.status, 403)
        self.action("revoke_access_grant", project=self.project, kind="member", subject=self.viewer.identity)
        for entry in (knowledge.query, knowledge.export_html):
            with self.assertRaises(PlatformError) as denied:
                entry(self.platform, self.viewer, {**params, "repo": "engine"})
            self.assertEqual(denied.exception.status, 404)

    def test_baseline_discards_result_when_a_grant_changes_during_git_scan(self):
        scan = tracked_knowledge._baseline_lines

        def revoke_then_scan(*args):
            self.action("revoke_access_grant", project=self.project, kind="member", subject=self.viewer.identity)
            return scan(*args)

        with patch.object(tracked_knowledge, "_baseline_lines", side_effect=revoke_then_scan):
            with self.assertRaises(PlatformError) as denied:
                knowledge.query(self.platform, self.viewer, {"project": self.project, "environment": "repository_baseline",
                                                             "repo": "engine", "q": "legacy_receipt_rule"})
        self.assertEqual(denied.exception.status, 404)

    def test_test_and_preproduction_knowledge_require_independent_access(self):
        for environment in ("test_verified", "preproduction_verified"):
            with self.subTest(environment=environment), self.assertRaises(PlatformError) as denied:
                knowledge.query(self.platform, self.viewer, {"project": self.project, "environment": environment})
            self.assertEqual(denied.exception.status, 403)
