import sys
import unittest

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding
from tests import test_recovery_improvements as fixtures


NODE = "recovery_handoff"
GUIDE = "负责人接管前核对固定 Git 提交与当前仓库授权，并按原范围恢复测试。"
EXCERPT = "接管岗位须复核 Git 证据和仓库授权。"


@unittest.skipUnless(sys.platform == "darwin", "native delivery checks use macOS isolation")
class RecoveryGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.RecoveryImprovementTests()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.approver = Actor("具名模板模拟审批人", self.fx.owner.workspace, "owner", "guidance-approver")
        maintenance.register_bootstrap(
            self.fx.platform.store, (self.fx.owner, self.fx.editor, self.approver)
        )

    def action(self, operation, **payload):
        return self.fx.action(operation, **payload)

    def confirmed_incident(self, *, followup=True):
        run, _ = self.fx.make_delivery("指导来源需求")
        self.fx.exhaust(run)
        self.fx.recover(run)
        incident, = self.fx.incidents(run)
        self.fx.review(run, incident)
        if not followup:
            return run, self.fx.incidents(run)[0], None
        other, _ = self.fx.make_delivery("已验收后续需求")
        trace = self.fx.execute_test(self.fx.take_test(other))
        incident, = self.fx.incidents(run)
        self.fx.bind(run, incident, other, trace["id"])
        return run, self.fx.incidents(run)[0], other

    def proposal(self, run, incident, *, node=NODE):
        return self.action("propose_template_improvement", run=run, event=incident["id"],
                           revision=incident["native_revision"], node=node, value=GUIDE,
                           reason="从已复核中断和独立验收沉淀测试岗位指引")

    def third_requirement(self):
        requirement = self.action(
            "create_requirement", project=self.fx.project, title="恢复指引独立核对",
            source=f"# 验收\n{EXCERPT}",
        )
        self.action("confirm", requirement=requirement["id"], version=1)
        return requirement["id"]

    def evaluate(self, run, change, requirement, *, actor=None, excerpt=EXCERPT):
        return self.action("evaluate_template_improvement", actor=actor or self.fx.editor, run=run,
                           change=change["id"], requirement=requirement,
                           version=1, expected=GUIDE, excerpt=excerpt,
                           reason="对照独立已确认需求中的岗位恢复约束")

    def view_change(self, run, change):
        board = self.fx.run_view(run)["template_improvement"]
        return next(row for row in board["candidates"] if row["id"] == change["id"])

    def approve_guidance(self):
        run, incident, followup = self.confirmed_incident()
        change = self.proposal(run, incident)
        self.assertTrue(self.evaluate(run, change, self.third_requirement())["passed"])
        approved = self.action("approve_template_improvement", actor=self.approver, run=run, change=change["id"])
        self.assertEqual(approved["status"], "approved")
        return run, change, followup

    def test_recovery_source_requires_real_followup_and_separate_evaluation_and_approval(self):
        origin, incident, _ = self.confirmed_incident(followup=False)
        with self.assertRaises(PlatformError) as unsourced:
            self.proposal(origin, incident)
        self.assertEqual(unsourced.exception.status, 404)

        followup, _ = self.fx.make_delivery("独立复测可比提交")
        trace = self.fx.execute_test(self.fx.take_test(followup))
        self.fx.bind(origin, incident, followup, trace["id"])
        incident, = self.fx.incidents(origin)
        sources = self.fx.run_view(origin).get("template_improvement", {}).get("sources", {})
        self.assertIn(incident["id"], sources)
        self.assertEqual(sources[incident["id"]]["kind"], "native_recovery")
        with self.assertRaises(PlatformError):
            self.proposal(origin, incident, node="test_deploy_policy")

        candidate = self.proposal(origin, incident)
        self.assertEqual(self.proposal(origin, incident)["id"], candidate["id"])
        self.assertEqual(candidate["node"], NODE)
        self.assertEqual(candidate["status"], "submitted")
        with self.assertRaises(PlatformError) as no_evaluation:
            self.action("approve_template_improvement", actor=self.approver, run=origin, change=candidate["id"])
        self.assertEqual(no_evaluation.exception.status, 409)

        followup_req = self.fx.run_view(followup)["requirement"]
        with self.assertRaises(PlatformError) as reused:
            self.evaluate(origin, candidate, followup_req, excerpt="验证 独立复测可比提交 的固定 Git 快照。")
        self.assertIn(reused.exception.status, (400, 409))
        independent = self.third_requirement()
        with self.assertRaises(PlatformError) as self_evaluated:
            self.evaluate(origin, candidate, independent, actor=self.fx.owner)
        self.assertEqual(self_evaluated.exception.status, 403)
        evaluation = self.evaluate(origin, candidate, independent)
        self.assertTrue(evaluation["passed"])
        self.assertEqual(evaluation["requirement"], independent)
        with self.assertRaises(PlatformError) as self_approved:
            self.action("approve_template_improvement", run=origin, change=candidate["id"])
        self.assertEqual(self_approved.exception.status, 403)
        approved = self.action("approve_template_improvement", actor=self.approver, run=origin, change=candidate["id"])
        self.assertEqual(approved["status"], "approved")

    def test_runtime_requires_matching_frozen_guidance_ack_and_preserves_existing_runs_after_rollback(self):
        origin, change, _ = self.approve_guidance()
        template = self.fx.platform.view(self.fx.owner)["project_templates"][self.fx.project]
        with self.assertRaises(PlatformError) as bypass:
            self.action("resolve_template", project=self.fx.project, node=NODE, choice="global",
                        version=template["version"], project_revision=template["project_revision"])
        self.assertIn(bypass.exception.status, (403, 409))
        guided, commit = self.fx.make_delivery("指引启用后的交付")
        workflow = self.fx.run_view(guided)["workflow"]
        snapshot = workflow["template"]
        self.assertEqual(snapshot["nodes"][NODE]["improvement"], change["id"])
        self.assertTrue(all(not step.get("recovery") for step in workflow["stages"]))
        self.fx.exhaust(guided)
        guidance = self.fx.run_view(guided)["workflow"]["stages"][-1]["recovery"]["guidance"]
        self.assertEqual(
            {key: guidance[key] for key in ("text", "change", "template_sha256", "stage")},
            {"text": GUIDE, "change": change["id"], "template_sha256": snapshot["sha256"], "stage": "test"},
        )
        bad_payloads = (
            {},
            {"guidance_sha256": "0" * 64},
            {"guidance_sha256": snapshot["sha256"], "source_paths": "check.py"},
        )
        for fields in bad_payloads:
            with self.subTest(fields=fields), self.assertRaises(PlatformError):
                self.action("retry_workflow", run=guided, **fields)
        with self.assertRaises(PlatformError) as wrong_role:
            self.action("retry_workflow", actor=self.fx.editor, run=guided, guidance_sha256=snapshot["sha256"])
        self.assertEqual(wrong_role.exception.status, 403)

        self.action("rollback_template_improvement", actor=self.approver, run=origin, change=change["id"],
                    reason="验证回退后的新交付改用原指引")
        self.action("retry_workflow", run=guided, guidance_sha256=snapshot["sha256"])
        test_job = self.fx.take_test(guided)
        trace = self.fx.execute_test(test_job)
        self.assertEqual(trace["commits"], {"orders": commit})
        finished = self.fx.run_view(guided)
        self.assertEqual(finished["workflow"]["template"], snapshot)
        acknowledged = finished["workflow"]["stages"][-1]["recovery"]["guidance"]
        self.assertEqual(acknowledged["acknowledged_by"]["id"], self.fx.owner.identity)

        fresh, _ = self.fx.make_delivery("回退后的新交付")
        new_node = self.fx.run_view(fresh)["workflow"]["template"]["nodes"].get(NODE, {})
        self.assertNotEqual(new_node.get("improvement"), change["id"])
        ledger = self.view_change(origin, change)
        self.assertEqual(ledger["status"], "rolled_back")
        usage = ledger["recovery_usage"]
        self.assertEqual((usage["frozen"], usage["guided"], usage["acknowledged"]), (1, 1, 1))
        self.assertEqual(usage["examples"][0]["run"], guided)

    def test_changed_followup_invalidates_new_guidance_without_rewriting_existing_snapshot(self):
        origin, change, followup = self.approve_guidance()
        guided, _ = self.fx.make_delivery("证据失效前的交付")
        before = self.fx.run_view(guided)["workflow"]["template"]
        self.assertEqual(before["nodes"][NODE]["improvement"], change["id"])

        requirement = self.fx.run_view(followup)["requirement"]
        revision = self.action("revise", requirement=requirement, source="# 验收\n版本变化需要重新固定交付证据。")
        self.action("confirm", requirement=requirement, version=revision["number"])
        ledger = self.view_change(origin, change)
        self.assertFalse(ledger["source_current"])
        self.assertTrue(ledger["suspended"])
        fresh, _ = self.fx.make_delivery("证据失效后的交付")
        node = self.fx.run_view(fresh)["workflow"]["template"]["nodes"].get(NODE, {})
        self.assertTrue(node.get("suspended") or node.get("improvement") != change["id"])
        self.assertEqual(self.fx.run_view(guided)["workflow"]["template"], before)

    def test_template_guidance_cannot_be_written_through_generic_settings(self):
        view = self.fx.platform.view(self.fx.owner)["project_templates"][self.fx.project]
        for action in ("publish_template", "template_override"):
            with self.subTest(action=action), self.assertRaises(PlatformError) as direct:
                self.action(action, project=self.fx.project, node=NODE, text=GUIDE, version=view["version"],
                            project_revision=view["project_revision"])
            self.assertIn(direct.exception.status, (403, 409))

    def test_project_members_without_source_repository_or_test_access_cannot_read_guidance(self):
        self.approve_guidance()
        editor = self.fx.editor
        self.assertIn(GUIDE, repr(self.fx.platform.view(editor)))
        for repositories, environments in ((["orders"], {}), ([], {"test": ["read"]})):
            with self.subTest(repositories=repositories, environments=environments):
                self.action("set_access_grant", project=self.fx.project, kind="member", subject=editor.identity,
                            repos=repositories, environments=environments)
                workspace = self.fx.platform.view(editor)
                self.assertIn(self.fx.project, workspace["projects"])
                self.assertFalse(GUIDE in repr(workspace), "工作空间读取暴露了无权查看的接管指引")
                view = workspace["project_templates"][self.fx.project]
                updated = self.action(
                    "template_override", actor=editor, project=self.fx.project, node="integration_review",
                    text=f"按当前项目授权独立更新联调 v{view['project_revision']}",
                    version=view["version"], project_revision=view["project_revision"],
                )
                self.assertFalse(GUIDE in repr(updated), "修改其他模板节点的回执暴露了无权查看的接管指引")

    def test_approved_recovery_guidance_does_not_enter_another_repository_subset(self):
        self.approve_guidance()
        repo = self.fx.repo.parent / "archive"
        repo.mkdir()
        GitWorkspace.git(repo, "init", "--initial-branch=main")
        (repo / "archive.py").write_text("VERSION = 1\n", encoding="utf-8")
        GitWorkspace.git(repo, "add", "archive.py")
        GitWorkspace.git(repo, "commit", "-m", "初始归档服务")
        self.fx.platform.tracked.repos[(self.fx.owner.workspace, "archive")] = RepoBinding(repo, ())
        registration = self.action("create_project", name="归档仓库绑定夹具", mode="existing", repos="archive")
        with self.fx.platform.store.transaction() as db:
            state = self.fx.platform.store.load(db, self.fx.owner.workspace)
            state["projects"][self.fx.project]["repos"].extend(registration["repos"])
            self.fx.platform.store.save(db, self.fx.owner.workspace, state)

        requirement = self.action("create_requirement", project=self.fx.project, title="归档交付运维",
                                  source="# 业务规则\narchive 保存审计记录。")
        fields = {"requirement": requirement["id"], "version": 1}
        self.action("confirm", **fields)
        draft = self.action("preview_requirement_design", **fields)
        reviewed = self.action("review_requirement_item", **fields, expected_revision=draft["revision"],
                               item=draft["items"][0]["id"], decision="adopted", repos=["archive"])
        design = self.action("save_requirement_design", **fields, expected_revision=reviewed["revision"],
                             dependencies="", compatibility="归档协议沿用原有契约", release="单独发布归档仓库")
        plan = self.action("approve_requirement_design", actor=self.approver, **fields,
                           expected_revision=design["revision"], plan_sha256=design["plan"]["sha256"])["plan"]
        run = self.action("start_delivery", **fields, design_sha256=plan["sha256"])
        self.assertEqual([task["repo"] for task in run["tasks"]], ["archive"])
        preview_sha = self.fx.platform.view(self.fx.owner)["template_runtime_sha256"][self.fx.project]
        result = self.action("start_workflow", run=run["key"], template_sha256=preview_sha)
        self.assertNotIn(NODE, result["template"]["nodes"])


if __name__ == "__main__":
    unittest.main()
