import tempfile
import base64
import io
import zipfile
import unittest
from unittest.mock import patch
from pathlib import Path

from rdplatform.platform import Actor, Platform, PlatformError


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.platform = Platform(self.root)
        self.owner = Actor("owner", "store-demo", "owner")

    def do(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def to_v2(self):
        v1 = self.do("start_delivery", requirement="REQ-042", version=1)
        self.do("demo_revision")
        self.do("confirm", requirement="REQ-042", version=2)
        v2 = self.do("start_delivery", requirement="REQ-042", version=2)
        self.assertEqual(v1["tasks"][0]["change"]["commit"], v2["tasks"][0]["change"]["commit"])
        return v1, v2

    def test_delivery_switch_late_receipts_and_recovery_survive_restart(self):
        v1, v2 = self.to_v2()
        self.do("observe_receipt", run=v1["key"], receipt="CI-late", message="原提交结果")
        state = self.platform.view(self.owner)
        self.assertEqual(state["runs"][v1["key"]]["receipts"][0]["id"], "CI-late")
        self.assertEqual(state["runs"][v2["key"]]["receipts"], [])
        self.assertEqual(state["runs"][v1["key"]]["status"], "superseded")
        paused = self.do("run_model", run=v2["key"])
        commit = paused["checkpoint"]["commit"]
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(len(commit), 40)
        self.platform = Platform(self.root)
        resumed = self.do("handoff", run=v2["key"])
        self.assertEqual(resumed["checkpoint"]["commit"], commit)
        self.assertEqual(resumed["checkpoint"]["review"], paused["checkpoint"]["review"])
        self.assertEqual([x["model"] for x in resumed["model_history"]], ["A", "B"])
        self.assertEqual(resumed["tasks"][2]["verification"]["case"], "AC-03")
        self.assertTrue(resumed["tasks"][2]["verification"]["passed"])
        self.assertEqual(self.do("handoff", run=v2["key"])["model_history"], resumed["model_history"])
        self.assertTrue(all(x["passed"] for x in self.do("validate", run=v2["key"])["tests"]))

    def test_release_stays_closed_on_partial_failure_and_reuses_receipts(self):
        _, v2 = self.to_v2()
        key = v2["key"]
        with self.assertRaises(PlatformError):
            self.do("deploy", run=key)
        for action in ("run_model", "handoff", "validate"):
            self.do(action, run=key)
        broken = self.do("deploy", run=key)["release"]
        self.assertFalse(broken["flag_open"])
        self.assertEqual(broken["status"], "partial")
        self.assertEqual(broken["services"]["promotion-service"]["state"], "failed")
        recovered = self.do("retry_release", run=key)["release"]
        self.assertEqual(recovered["status"], "verified")
        self.assertTrue(recovered["flag_open"])
        self.assertEqual(recovered["services"]["stock-service"], broken["services"]["stock-service"])

    def test_real_install_error_is_recoverable_without_opening_the_flag(self):
        _, v2 = self.to_v2()
        key = v2["key"]
        for action in ("run_model", "handoff", "validate"):
            self.do(action, run=key)
        install = self.platform.git.install

        def interrupted(namespace, run_key, change):
            if change["repo"] == "store-order":
                raise OSError("controlled test interruption")
            return install(namespace, run_key, change)

        with patch.object(self.platform.git, "install", side_effect=interrupted):
            broken = self.do("deploy", run=key)["release"]
        self.assertFalse(broken["flag_open"])
        self.assertEqual(broken["services"]["stock-service"]["state"], "installed")
        self.assertEqual(broken["services"]["store-order"]["state"], "failed")
        self.platform = Platform(self.root)
        self.assertTrue(self.do("retry_release", run=key)["release"]["flag_open"])

    def test_acceptance_uses_executable_git_artifacts_from_three_commits(self):
        _, v2 = self.to_v2()
        for action in ("run_model", "handoff"):
            self.do(action, run=v2["key"])
        run = self.do("validate", run=v2["key"])
        commits = {task["repo"]: task["change"]["commit"] for task in run["tasks"]}
        self.assertEqual(run["test_commits"], commits)
        self.assertTrue(all("service.py" in task["change"]["diff"] for task in run["tasks"]))

    def test_scope_and_template_conflicts(self):
        other = Actor("other", "other-space", "owner")
        self.assertFalse(self.platform.view(other)["requirements"])
        with self.assertRaises(PlatformError) as denied:
            self.platform.apply(other, "confirm", {"requirement": "REQ-042", "version": 1})
        self.assertEqual(denied.exception.status, 404)
        with self.assertRaises(PlatformError) as forbidden:
            self.platform.apply(Actor("viewer", "store-demo", "viewer"), "demo_revision", {})
        self.assertEqual(forbidden.exception.status, 403)
        self.do("template_override", version=1, text="项目必须核对券和库存")
        rev = self.do("publish_template", version=1, text="全局调整联调校验")
        self.assertEqual(rev["effective"], "项目必须核对券和库存")
        self.assertTrue(rev["conflict"])
        with self.assertRaises(PlatformError):
            self.do("template_override", version=1, text="已过时的编辑")
        resolved = self.do("resolve_template", version=2, choice="global")
        self.assertEqual(resolved["effective"], "全局调整联调校验")
        self.assertFalse(resolved["conflict"])

    def test_evolution_is_measured_and_needs_configured_approval(self):
        _, v2 = self.to_v2()
        for action in ("run_model", "handoff", "validate"):
            self.do(action, run=v2["key"])
        self.assertEqual(self.do("explore", run=v2["key"])["status"], "candidate")
        with self.assertRaises(PlatformError):
            self.do("promote_skill")
        result = self.do("evaluate_skill")
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["evaluation"]["candidate_passed"], 5)
        self.assertEqual(self.do("promote_skill")["status"], "active")
        used = self.do("run_skill", run=v2["key"])
        self.assertEqual(used["version"], "v1")
        self.assertEqual(used["findings"], ["cancel-1024/coupon:missing"])
        self.assertEqual(self.do("rollback_skill")["status"], "rolled_back")
        self.assertEqual(self.do("run_skill", run=v2["key"])["findings"], [])

    def test_release_flag_stays_closed_when_saving_recovery_fails(self):
        _, v2 = self.to_v2()
        key = v2["key"]
        for action in ("run_model", "handoff", "validate", "deploy"):
            self.do(action, run=key)
        with patch.object(self.platform.store, "save", side_effect=RuntimeError("commit interrupted")):
            with self.assertRaises(RuntimeError):
                self.do("retry_release", run=key)
        self.platform = Platform(self.root)
        self.assertFalse(self.platform.view(self.owner)["runs"][key]["release"]["flag_open"])
        self.assertTrue(self.do("retry_release", run=key)["release"]["flag_open"])

    def test_named_repositories_do_not_alias_and_template_is_project_scoped(self):
        shared = "a" * 55
        project = self.do("create_project", name="新项目", mode="new", repos=f"{shared}x,{shared}y")
        paths = list((self.root / "repos" / "store-demo").glob(project["id"].lower() + "-*"))
        self.assertEqual(len(paths), 2)
        self.assertNotEqual(project["repos"][0]["baseline"], project["repos"][1]["baseline"])
        self.do("template_override", project=project["id"], version=1, text="新项目覆盖")
        views = self.platform.view(self.owner)["project_templates"]
        self.assertEqual(views[project["id"]]["effective"], "新项目覆盖")
        self.assertNotEqual(views["P-01"]["effective"], "新项目覆盖")

    def test_docx_import_preserves_sections_and_original_file_name(self):
        xml = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
        <w:body><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>验收</w:t></w:r></w:p>
        <w:p><w:r><w:t>应保存交班时间。</w:t></w:r></w:p></w:body></w:document>"""
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("word/document.xml", xml)
        docx = base64.b64encode(stream.getvalue()).decode()
        req = self.do("create_requirement", project="P-01", title="交班校验",
                      filename="需求.docx", docx=docx)
        rev = req["revisions"][0]
        self.assertEqual(rev["filename"], "需求.docx")
        self.assertEqual(rev["sections"], [{"title": "验收", "body": "应保存交班时间。"}])

    def test_documents_and_project_are_durable(self):
        project = self.do("create_project", name="供应链", mode="new", repos="supplier,stock")
        req = self.do("create_requirement", project=project["id"], title="新需求",
                      source="# 规则\n操作须有员工身份\n## 验收\n无身份时返回拒绝。")
        self.assertEqual(req["revisions"][0]["sections"][1]["title"], "验收")
        Platform(self.root).apply(self.owner, "confirm", {"requirement": req["id"], "version": 1})
        saved = self.platform.view(self.owner)["requirements"][req["id"]]
        self.assertEqual(saved["active"], 1)
