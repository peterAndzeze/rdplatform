import base64
import io
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


class RequirementIntakeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.platform = Platform(directory.name, tracked_repos={})
        self.owner = Actor("Owner", "intake-fixture", "owner", "owner")
        self.editor = Actor("Editor", self.owner.workspace, "editor", "editor")
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.editor))
        self.project = self.action("create_project", name="供应链", mode="existing", repos="stock")["id"]

    def action(self, operation, actor=None, **payload):
        return self.platform.apply(actor or self.owner, operation, payload)

    def preview(self, title, source=None, *, actor=None, **payload):
        if source is not None:
            payload["source"] = source
        return self.action("preview_requirement_intake", actor=actor,
                           **({"project": self.project, "title": title} | payload))

    def accept(self, reviewed, mode, *, actor=None, **payload):
        fields = {key: reviewed[key] for key in ("project", "title", "source", "filename")}
        return self.action("apply_requirement_intake", actor=actor,
                           **(fields | {"preview": reviewed["proof"], "mode": mode} | payload))

    def requirements(self):
        return self.platform.view(self.owner)["requirements"]

    def test_preview_and_create_preserve_docx_source_and_legacy_api(self):
        xml = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
        <w:body><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>验收</w:t></w:r></w:p>
        <w:p><w:r><w:t>保存订单首次受理时间。</w:t></w:r></w:p></w:body></w:document>"""
        document = io.BytesIO()
        with zipfile.ZipFile(document, "w") as archive:
            archive.writestr("word/document.xml", xml)
        docx = base64.b64encode(document.getvalue()).decode()
        before = self.requirements()
        with patch.object(self.platform.store, "save", wraps=self.platform.store.save) as save:
            preview = self.preview("订单时间", filename="订单规则.docx", docx=docx)
        save.assert_not_called()

        self.assertEqual(set(preview), {"project", "title", "source", "filename", "sections", "proof", "matches"})
        self.assertEqual((preview["project"], preview["title"], preview["source"], preview["filename"]),
                         (self.project, "订单时间", "## 验收\n保存订单首次受理时间。", "订单规则.docx"))
        sections = [{"title": "验收", "body": "保存订单首次受理时间。"}]
        self.assertEqual(preview["sections"], [{**sections[0], "start_line": 2, "end_line": 2}])
        self.assertTrue(preview["proof"])
        self.assertEqual(preview["matches"], [])
        self.assertEqual(self.requirements(), before)

        accepted = self.accept(preview, "create")
        saved = self.requirements()[accepted["requirement"]]
        self.assertEqual(accepted, {"requirement": saved["id"], "version": 1, "mode": "create"})
        self.assertIsNone(saved["active"])
        version, = saved["revisions"]
        for field in ("filename", "source"):
            self.assertEqual(version[field], preview[field])
        self.assertEqual(version["sections"], sections)

        legacy = self.action("create_requirement", project=self.project, title="旧入口需求",
                             filename="旧入口.docx", docx=docx)
        self.assertEqual(legacy["revisions"][0]["filename"], "旧入口.docx")
        self.assertEqual(legacy["revisions"][0]["sections"], sections)

    def test_exact_historical_version_has_priority_and_reuse_writes_nothing(self):
        source = "# 规则\n订单回执保留首次受理时间。"
        req = self.action("create_requirement", project=self.project, title="订单回执历史", source=source)["id"]
        self.action("confirm", requirement=req, version=1)
        self.action("revise", requirement=req, source="# 规则\n订单回执只保留最终完成时间。")
        self.action("confirm", requirement=req, version=2)
        self.action("create_requirement", project=self.project, title="待导入标题", source="相同标题但内容不同。")

        before = self.requirements()
        preview = self.preview("待导入标题", source)
        matches = preview["matches"]
        self.assertEqual(set(matches[0]), {"requirement", "title", "version", "status", "kind", "diff", "diff_truncated"})
        self.assertEqual({key: matches[0][key] for key in ("requirement", "version", "status", "kind")},
                         {"requirement": req, "version": 1, "status": "confirmed", "kind": "exact"})
        self.assertTrue(any(row["kind"] == "related" and row["title"] == "待导入标题" for row in matches[1:]))
        with self.assertRaises(PlatformError):
            self.accept(preview, "create")
        with patch.object(self.platform.store, "save", wraps=self.platform.store.save) as save:
            self.assertEqual(self.accept(preview, "reuse", requirement=req),
                             {"requirement": req, "version": 1, "mode": "reuse"})
        save.assert_not_called()
        self.assertEqual(self.requirements(), before)

    def test_related_revision_shows_content_diff_and_does_not_stack_drafts(self):
        title = "库存异常回执"
        original = "# 规则\n回执包含状态。"
        updated = "# 规则\n回执包含状态和原因。"
        req = self.action("create_requirement", project=self.project, title=title, source=original)["id"]
        self.action("confirm", requirement=req, version=1)
        preview = self.preview(title, updated, filename="异常补充.md")

        match, = preview["matches"]
        self.assertEqual((match["requirement"], match["version"], match["kind"]), (req, 1, "related"))
        self.assertIn("-回执包含状态。", match["diff"])
        self.assertIn("+回执包含状态和原因。", match["diff"])
        self.assertIs(match["diff_truncated"], False)
        self.assertEqual(self.accept(preview, "revise", requirement=req),
                         {"requirement": req, "version": 2, "mode": "revise"})
        after = self.requirements()[req]
        self.assertEqual(after["active"], 1)
        self.assertEqual([(row["number"], row["status"]) for row in after["revisions"]],
                         [(1, "confirmed"), (2, "draft")])
        self.assertEqual(after["revisions"][-1]["filename"], "异常补充.md")

        next_preview = self.preview(title, "# 规则\n回执包含状态、原因和检查时间。")
        with self.assertRaises(PlatformError):
            self.accept(next_preview, "revise", requirement=req)
        self.assertEqual(self.requirements()[req], after)

    def test_shared_business_lines_allow_an_independent_requirement(self):
        common = ("下游按确认的订单编号关联原交易。\n"
                  "库存释放成功后为已取消行登记回执。\n"
                  "重复请求只返回之前确认的最终状态。\n"
                  "审计追踪可查看对应服务的提交编号。\n"
                  "处理结束后保留原始确认时间和状态码。")
        first = self.action("create_requirement", project=self.project, title="门店取消订单",
                            source=common + "\n仅由门店操作员发起。")
        preview = self.preview("售后独立流程", common + "\n仅由售后操作员发起。")
        self.assertEqual([(row["requirement"], row["kind"]) for row in preview["matches"]], [(first["id"], "related")])

        created = self.accept(preview, "create")
        self.assertNotEqual(created["requirement"], first["id"])
        self.assertEqual((created["version"], created["mode"]), (1, "create"))
        self.assertEqual(self.requirements()[first["id"]], first)

    def test_intake_respects_project_scope_and_revocation_at_apply(self):
        other = self.action("create_project", name="单独项目", mode="existing", repos="separate")["id"]
        title, source = "盘点规则", "# 验收\n库存对账重复提交只记录一次。"
        hidden = self.action("create_requirement", project=other, title=title, source=source)["id"]
        grant = {"project": self.project, "kind": "member", "subject": self.editor.identity}
        self.action("set_access_grant", **grant, repos=["stock"])
        preview = self.preview(title, source, actor=self.editor)
        self.assertEqual(preview["matches"], [])
        with self.assertRaises(PlatformError) as outside:
            self.preview(title, source, actor=self.editor, project=other)
        self.assertEqual(outside.exception.status, 404)
        with self.assertRaises(PlatformError):
            self.accept(preview, "revise", actor=self.editor, requirement=hidden)

        before = self.requirements()
        self.action("revoke_access_grant", **grant)
        with self.assertRaises(PlatformError) as revoked:
            self.accept(preview, "create", actor=self.editor)
        self.assertEqual(revoked.exception.status, 404)
        self.assertEqual(self.requirements(), before)

    def test_preview_expires_when_a_concurrent_editor_adds_a_related_version(self):
        title = "交班日志"
        original = self.action("create_requirement", project=self.project, title=title, source="记录交班工号。")
        self.action("confirm", requirement=original["id"], version=1)
        preview = self.preview(title, "记录交班工号和最终保存时间。", filename="交班.md")
        self.action("set_access_grant", project=self.project, kind="member", subject=self.editor.identity, repos=["stock"])
        self.action("revise", actor=self.editor, requirement=original["id"], source="记录交班工号和当班小组。")
        self.action("confirm", actor=self.editor, requirement=original["id"], version=2)
        before = self.requirements()

        with self.assertRaises(PlatformError) as outdated:
            self.accept(preview, "create")
        self.assertEqual(outdated.exception.status, 409)
        self.assertEqual(self.requirements(), before)
        refresh = self.preview(title, preview["source"], filename=preview["filename"])
        self.assertNotEqual(refresh["proof"], preview["proof"])
        self.assertTrue(any(row["requirement"] == original["id"] and row["version"] == 2 for row in refresh["matches"]))
        self.assertEqual(self.accept(refresh, "create")["mode"], "create")

    def test_preview_binds_project_title_and_document_before_saving(self):
        preview = self.preview("库存对账", "# 验收\n回执记录对账完成时间。", filename="库存.md")
        another = self.action("create_project", name="其他需求", mode="existing", repos="another")["id"]
        before = self.requirements()
        for changed in ({"project": another}, {"title": "其他标题"}, {"source": "其他文件正文。"},
                        {"filename": "其他.md"}, {"preview": "0" * 64}):
            with self.subTest(changed=changed), self.assertRaises(PlatformError):
                self.accept(preview, "create", **changed)
        self.assertEqual(self.requirements(), before)
