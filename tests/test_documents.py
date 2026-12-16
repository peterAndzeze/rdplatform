import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from rdplatform import documents, feishu, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


class DocumentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.platform = Platform(temp.name, tracked_repos={})
        self.owner = Actor("负责人", "store-demo", "owner", "first")
        self.admin = Actor("另一位", "store-demo", "owner", "second")
        self.editor = Actor("编辑", "store-demo", "editor", "third")
        self.reader = Actor("只读", "store-demo", "viewer", "fourth")
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.admin, self.editor, self.reader])
        self.base = dict(project="P-01", source={"requirement": "REQ-042", "version": 1},
                         title="取消规则", blocks=[{"type": "todo", "text": "仅需发送的内容", "checked": True}],
                         expected_version=0)
        self.config = dict(workspace=self.owner.workspace, project="P-01", app_id="cli_fixture",
                           folder_token="scopedFixtureFolder", label="门店文档", app_secret_env="AI_RD_FEISHU_SECRET_STORE")
        env = patch.dict(os.environ, AI_RD_FEISHU_DOCUMENTS_JSON=json.dumps([self.config]),
                         AI_RD_FEISHU_SECRET_STORE="fixture-only")
        env.start()
        self.addCleanup(env.stop)
        # A test must never reach the network, even when a guard fails.
        network = patch("rdplatform.feishu.HTTPSConnection")
        self.http = network.start()
        self.addCleanup(network.stop)

    def op(self, action, actor=None, **kw):
        return self.platform.apply(actor or self.owner, action, kw)

    def create(self, **changes):
        return self.op("save_document", **{**self.base, **changes})

    def export_args(self, doc):
        return dict(document=doc["id"], version=doc["version"], confirmed=True,
                    destination=feishu.targets(self.owner.workspace)["P-01"].destination)

    def legacy_export(self, actor=None, **kw):
        # Keep offline coverage of the retired connector, outside platform actions.
        return documents._export(self.platform.store, actor or self.owner, kw)

    def test_external_document_action_retired_even_for_configured_owner(self):
        doc = self.create()
        with self.assertRaises(PlatformError):
            self.op("export_feishu_document", **self.export_args(doc))
        self.assertNotIn("feishu_projects", self.platform.view(self.owner))
        self.http.assert_not_called()

    def grant(self, actor, repos=("stock-service", "store-order", "promotion-service")):
        self.op("set_access_grant", project="P-01", kind="member", subject=actor.identity, repos=list(repos),
                environments={})

    def test_versions_optimistic_save_noop_restore_and_body_not_in_workspace(self):
        doc = self.create()
        key = doc["id"]
        view = self.platform.view(self.owner)
        self.assertEqual(view["documents"][0]["source"], doc["source"])
        for private in ("仅需发送的内容", "scopedFixtureFolder", "fixture-only", "cli_fixture"):
            self.assertNotIn(private, json.dumps(view, ensure_ascii=False))
        self.assertEqual(self.create(document=key, expected_version=1)["version"], 1)
        self.grant(self.editor)
        second = self.op("save_document", self.editor, **{**self.base, "document": key,
                                                         "expected_version": 1, "title": "修改"})
        self.assertEqual(second["updated_by"], "编辑")
        with self.assertRaisesRegex(PlatformError, "已更新"):
            self.create(document=key, expected_version=1, title="覆盖")
        first = self.op("get_document", document=key, version=1)
        self.assertEqual(first["latest"], 2)
        self.assertEqual(first["title"], self.base["title"])
        third = self.create(document=key, expected_version=2)
        self.assertEqual([h["version"] for h in third["history"]], [3, 2, 1])
        self.assertEqual(self.op("get_document", document=key, version=2)["title"], "修改")

    def test_other_workspace_partial_grants_read_only_and_revoke(self):
        key = self.create()["id"]
        self.grant(self.editor, ("store-order",))
        for actor in (Actor("负责人", "another", "owner", "first"), self.reader, self.editor):
            self.assertFalse(self.platform.view(actor)["documents"])
            with self.assertRaises(PlatformError):
                self.op("get_document", actor, document=key)
        self.grant(self.reader)
        self.assertFalse(self.op("get_document", self.reader, document=key)["can_edit"])
        self.assertEqual(self.platform.view(self.reader)["document_projects"], [])
        with self.assertRaises(PlatformError):
            self.op("save_document", self.reader, **self.base)
        self.grant(self.editor)
        self.assertTrue(self.op("get_document", self.editor, document=key)["can_edit"])
        self.grant(self.editor, ("stock-service",))
        with self.assertRaises(PlatformError):
            self.op("save_document", self.editor, **{**self.base, "document": key, "expected_version": 1})

    def test_source_and_project_cannot_be_spoofed_or_rebound(self):
        other = self.op("create_project", name="其他项目", mode="existing", repos="other")["id"]
        key = self.create()["id"]
        for bad in (dict(project=other), dict(source={"requirement": "REQ-042", "version": 2}),
                    dict(document=key, source=None, expected_version=1),
                    dict(document=key, source=None, project=other, expected_version=1)):
            with self.subTest(bad=bad), self.assertRaises(PlatformError):
                self.create(**bad)

    def test_limits_and_literal_text(self):
        p = {"type": "paragraph", "text": "<b>测试</b>\n## 原文"}
        self.assertEqual(self.create(blocks=[p], source=None)["blocks"], [p])
        for bad in ([{**p, "type": "iframe"}], [{**p, "checked": True}], [None], [], [{**p, "text": "\0"}],
                    [{**p, "text": "一" * 2001}], [p] * 201, [{**p, "text": "一" * 2000}] * 21,
                    [{**p, "html": "额外字段"}], [{**p, "text": "\udfff"}]):
            with self.assertRaises(PlatformError):
                self.create(blocks=bad)
        for invalid in (True, [], "", -1):
            with self.assertRaises(PlatformError):
                self.create(expected_version=invalid)

    def test_export_requires_explicit_owner_confirmation_and_current_target(self):
        doc = self.create()
        self.grant(self.editor)
        args = self.export_args(doc)
        self.assertNotIn("feishu_projects", self.platform.view(self.editor))
        with self.assertRaises(PlatformError):
            self.legacy_export(self.editor, **args)
        for bad in ({"confirmed": 1}, {"version": True}, {"version": 2}, {"destination": "自选目录"}):
            with self.assertRaises(PlatformError):
                self.legacy_export(**{**args, **bad})
        os.environ["AI_RD_FEISHU_DOCUMENTS_JSON"] = json.dumps([{**self.config, "folder_token": "another"}])
        with self.assertRaisesRegex(PlatformError, "变化"):
            self.legacy_export(**args)
        os.environ["AI_RD_FEISHU_DOCUMENTS_JSON"] = "[]"
        with self.assertRaisesRegex(PlatformError, "未配置"):
            self.legacy_export(**args)
        self.http.assert_not_called()

    def test_https_protocol_only_saved_title_body_and_once_per_version(self):
        doc = self.create(blocks=[{"type": t, "text": t} for t in feishu.TYPES] + self.base["blocks"])
        args = self.export_args(doc)
        response = self.http.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = [json.dumps(body).encode() for body in (
            {"code": 0, "tenant_access_token": "fixture"},
            {"code": 0, "data": {"document": {"document_id": "FakeDoc", "revision_id": 1}}},
            {"code": 0, "data": {"children": [{}] * 10, "document_revision_id": 2}})]
        copied = self.legacy_export(**args, title="替换", blocks=[])
        self.assertEqual(copied["feishu"], {"url": "https://www.feishu.cn/docx/FakeDoc", "version": 1})
        self.assertEqual(self.legacy_export(**args), copied)
        self.assertEqual(self.http.call_count, 3)
        self.assertTrue(all(c.args == ("open.feishu.cn",) for c in self.http.call_args_list))
        auth, create, append = [c.args for c in self.http.return_value.request.call_args_list]
        self.assertEqual(auth[1], "/open-apis/auth/v3/tenant_access_token/internal")
        self.assertEqual(json.loads(create[2]), dict(folder_token=self.config["folder_token"], title=doc["title"]))
        self.assertEqual(append[3]["Authorization"], "Bearer fixture")
        children = json.loads(append[2])["children"]
        self.assertEqual(children[-1]["todo"]["style"], {"done": True})
        self.assertNotIn(b"REQ-042", append[2])
        self.assertIn("/FakeDoc/blocks/FakeDoc/children?", append[1])
        self.create(document=doc["id"], expected_version=1, title="新版本")
        with self.assertRaisesRegex(PlatformError, "变化"):
            self.legacy_export(**args)

    def test_partial_write_resumes_same_revision_and_nonce_without_duplicate_create(self):
        args = self.export_args(self.create(blocks=self.base["blocks"] * 41))
        calls = []
        def post(path, body, token=None):
            if path.startswith("auth/"):
                return {"tenant_access_token": "fixture"}
            calls.append(path)
            if path.endswith("documents"):
                return {"data": {"document": {"document_id": "FakeDoc", "revision_id": 1}}}
            if len(calls) == 3:
                raise PlatformError("暂时离线", 502)
            return {"data": {"children": [{}] * len(body["children"]), "document_revision_id": len(calls)}}
        with patch("rdplatform.feishu._post", side_effect=post):
            with self.assertRaises(PlatformError):
                self.legacy_export(**args)
            self.assertNotIn("feishu", self.platform.view(self.owner)["documents"][0])
            self.assertTrue(self.legacy_export(**args)["feishu"])
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[2], calls[3])
        self.assertEqual(parse_qs(urlsplit(calls[2]).query)["document_revision_id"], ["2"])

    def test_unknown_create_result_does_not_trigger_blind_second_create(self):
        args = self.export_args(self.create())
        with patch("rdplatform.feishu.authenticate", return_value="fixture"), patch(
                "rdplatform.feishu.create", side_effect=PlatformError("内部消息", 502)) as create:
            with self.assertRaisesRegex(PlatformError, "结果未知"):
                self.legacy_export(**args)
            with self.assertRaisesRegex(PlatformError, "待核对"):
                self.legacy_export(**args)
            create.assert_called_once()

    def test_revoked_during_create_stops_before_body(self):
        args = self.export_args(self.create())
        with self.platform.store.transaction(write=False) as db:
            session = maintenance.session_actor(db, self.owner)
        def transfer(*_):
            self.op("set_member_role", self.admin, member=self.owner.identity, role="editor")
            return "TestDoc", 1
        with patch("rdplatform.feishu.authenticate", return_value="fixture"), patch(
                "rdplatform.feishu.create", side_effect=transfer), patch("rdplatform.feishu.append") as append:
            with self.assertRaises(PlatformError):
                self.legacy_export(session, **args)
            append.assert_not_called()
        self.assertNotIn("feishu", self.platform.view(self.admin)["documents"][0])
