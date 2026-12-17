"""System changes are previewed against current content, but never rewrite its evidence."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from rdplatform.domain import PlatformError, REPOS
from tests import test_document_catalog


PREVIEW = "preview_document_system_change"
APPLY = "apply_document_system_change"


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.cat = test_document_catalog.DocumentCatalogTests()
        self.addCleanup(self.cat.doCleanups)
        self.cat.setUp()
        self.review, self.act = self.cat.review, self.cat.act
        self.owner, self.platform = self.review.owner, self.review.platform
        self.orders, self.promo = self.cat.orders, self.cat.promo

    def request(self, system=None, **change):
        return {"proof": self.cat.view()["proof"], "system": system or self.orders, **change}

    def confirm(self, **change):
        request = self.request(**change)
        preview = self.act(PREVIEW, **request)
        return self.act(APPLY, preview=preview["preview"], **request)

    def read(self, doc, actor=None, **kwargs):
        return self.act("get_document", actor, document=doc["id"], **kwargs)

    def tree(self, action, doc):
        self.act(action, document=doc["id"], proof=self.act("get_document_library")["proof"])

    def test_rename_freezes_approved_decision_and_searches_by_new_name(self):
        doc = self.review.draft(catalog=self.cat.choice(type="decision"))
        origin = self.cat.transfer(doc)
        before = self.read(doc)
        request = self.request(name=" 订单中心 ")
        preview = self.act(PREVIEW, **request)
        self.assertEqual((preview["kind"], preview["name"], preview["system"]), ("rename", "订单中心", self.orders))
        self.assertEqual(preview["documents"], [
            {"id": doc["id"], "title": doc["title"], "version": 1, "revision": 1, "links": 1, "trashed": False,
             "before": ["订单履约", "营销权益"], "after": ["订单中心", "营销权益"]}])
        self.assertEqual(self.read(doc), before)
        result = self.act(APPLY, **request, preview=preview["preview"])
        current = self.read(doc)
        for key in ("blocks", "title", "block_ids", "review", "history", "version", "edit_token"):
            self.assertEqual(current[key], before[key])
        new, frozen = current["catalog_history"]
        self.assertEqual(frozen, doc["catalog"])
        self.assertEqual((new["system_name"], new["change"], new["revision"]), ("订单中心", "rename", 2))
        self.assertEqual(result["documents"][0]["catalog"], new)
        self.assertEqual(self.platform.view(self.owner)["document_links"]["REQ-042/2"]["catalog"], origin["catalog"])
        self.act("confirm", requirement="REQ-042", version=2, document_digest=origin["confirmation"])
        self.assertEqual(self.act("search_documents", query="订单中心")["documents"][0]["id"], doc["id"])
        self.cat.reject(409, APPLY, **request, preview=preview["preview"])

    def test_merge_collapses_links_and_migrates_trashed_pages_without_restoring_them(self):
        root = self.review.draft(catalog=self.cat.choice())
        child = self.review.draft(source=None, parent=dict(document=root["id"], version=1, filing=1))
        peer = self.review.draft(catalog=self.cat.choice(system=self.promo, related=[self.orders]))
        untouched = self.review.draft(catalog=self.cat.choice(system=self.promo, related=[]))
        self.tree("trash_document", root)
        request = self.request(target=self.promo)
        preview = self.act(PREVIEW, **request)
        self.assertEqual((preview["kind"], preview["name"], preview["target"]), ("merge", "营销权益", self.promo))
        self.assertEqual(preview["repos"], sorted(REPOS))
        self.assertEqual({r["id"]: r["trashed"] for r in preview["documents"]},
                         {root["id"]: True, child["id"]: True, peer["id"]: False})
        for row in preview["documents"]:
            self.assertEqual(row["after"], ["营销权益"])
        view = self.act(APPLY, **request, preview=preview["preview"])
        only, = view["systems"]
        self.assertEqual((only["id"], only["repos"]), (self.promo, sorted(REPOS)))
        self.cat.reject(404, "get_document", document=root["id"])
        self.tree("restore_document", root)
        for doc in (root, child, peer):
            new, old = self.read(doc)["catalog_history"]
            self.assertEqual(old, doc["catalog"])
            self.assertEqual((new["system"], new["related"], new["change"]), (self.promo, [], "merge"))
        self.assertEqual(self.read(untouched)["catalog_history"], [untouched["catalog"]])
        self.cat.reject(404, PREVIEW, **self.request(name="复用"))
        self.cat.reject(404, "classify_document", document=root["id"], expected_version=1, **self.cat.choice())

    def test_old_requirements_follow_multiple_merges_only_when_inherited(self):
        third = self.cat.register_system("履约中心", "P-01", [REPOS[1]])
        doc = self.review.draft(catalog=self.cat.choice(type="decision"))
        origin = self.cat.transfer(doc)
        self.act("confirm", requirement="REQ-042", version=2, document_digest=origin["confirmation"])
        self.confirm(target=self.promo)
        self.confirm(system=self.promo, target=third)
        self.confirm(system=third, name="门店交易中心")
        new = self.review.draft(source={"requirement": "REQ-042", "version": 2})["catalog"]
        self.assertEqual((new["system"], new["system_name"], new["type"], new["related"]),
                         (third, "门店交易中心", "decision", []))
        link = self.platform.view(self.owner)["document_links"]["REQ-042/2"]
        self.assertEqual(link["catalog"], doc["catalog"])
        self.assertEqual(link["inherited_catalog"]["system_name"], "门店交易中心")
        self.assertEqual(link["inherited_catalog"]["related"], [])
        self.assertEqual([c["system_name"] for c in self.read(doc)["catalog_history"]],
                         ["门店交易中心", "履约中心", "营销权益", "订单履约"])

    def test_revocation_hides_historical_and_live_metadata_in_all_projections(self):
        project, remote = self.cat.another_project()
        editor = self.cat.editor
        self.review.grant(editor, ["cash", "receipt"], project)
        doc = self.review.draft(catalog=self.cat.choice(related=[remote]))
        self.cat.transfer(doc)
        self.confirm(system=remote, name="专属收银")
        target = self.cat.register_system("专属零售", project, ["receipt"])
        self.confirm(system=remote, target=target)
        self.assertEqual(self.read(doc, editor)["catalog"]["related"], [target])
        self.review.grant(editor, ["cash"], project)
        visible = self.read(doc, editor)
        self.assertTrue(all(c["restricted"] for c in visible["catalog_history"]))
        world = self.platform.view(editor)
        self.assertIsNone(world["document_links"]["REQ-042/2"]["inherited_catalog"])
        for result in (visible, self.cat.view(editor), world["document_links"], world["documents"]):
            for hidden in (remote, target, "收银终端", "专属收银", "专属零售"):
                self.assertNotIn(hidden, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.act("search_documents", editor, query="专属")["total"], 0)
        self.cat.reject(403, "classify_document", editor, document=doc["id"], expected_version=1,
                        **self.cat.choice(editor, related=[]))

    def test_concurrent_confirmation_is_single_use(self):
        doc = self.review.draft(catalog=self.cat.choice())
        request = self.request(name="新名称")
        token = self.act(PREVIEW, **request)["preview"]

        def apply(_):
            try:
                self.act(APPLY, **request, preview=token)
                return 200
            except PlatformError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(apply, range(2)), [200, 409])
        self.assertEqual(len(self.read(doc)["catalog_history"]), 2)

    def test_mutations_invalidate_preview_including_freshly_transferred_link(self):
        doc = self.review.draft(catalog=self.cat.choice())

        def changed(op):
            request = self.request(name="订单中心")
            preview = self.act(PREVIEW, **request)["preview"]
            op()
            self.cat.reject(409, APPLY, **request, preview=preview)
            self.assertEqual(self.cat.view()["systems"][0]["name"], "订单履约")

        changed(lambda: self.review.draft(document=doc["id"], title="新标题", expected_version=1))
        changed(lambda: self.cat.transfer(self.read(doc)))
        changed(lambda: self.cat.classify(self.read(doc), type="process"))
        changed(lambda: self.tree("trash_document", doc))
        changed(lambda: self.tree("restore_document", doc))
        changed(lambda: self.cat.register_domain("新业务域"))
        changed(lambda: self.review.grant(self.cat.editor, list(REPOS[:1])))

    def test_owner_only_validation_and_preview_cannot_be_redirected(self):
        _, other = self.cat.another_project()
        other_domain = self.cat.register_domain("其他域")
        outside = self.cat.register_system("项目财务", "P-01", [REPOS[0]], domain=other_domain)
        request = self.request(name="新系统")
        for actor in (self.cat.editor, self.cat.viewer):
            args = {**request, "proof": self.cat.view(actor)["proof"]}
            self.cat.reject(403, PREVIEW, actor, **args)
            self.cat.reject(403, APPLY, actor, **args, preview="fake")
        for target in (other, outside, self.orders):
            self.cat.reject(409, PREVIEW, **self.request(target=target))
        self.cat.reject(400, PREVIEW, **request, target=self.promo)
        self.cat.reject(400, PREVIEW, **self.request(name="非法\n名称"))
        self.cat.reject(409, PREVIEW, **self.request(name=" 营销权益 "))
        self.cat.reject(409, PREVIEW, **self.request(name="订单履约"))
        token = self.act(PREVIEW, **request)["preview"]
        self.cat.reject(409, APPLY, **self.request(name="另一个名称"), preview=token)
        self.cat.reject(409, APPLY, **self.request(target=self.promo), preview=token)
        self.cat.reject(400, APPLY, **request)
        self.cat.reject(409, APPLY, **request, preview=None)
        self.assertEqual(self.cat.view()["proof"], request["proof"])

    def test_empty_system_rename_away_and_back_still_invalidates_preview(self):
        request = self.request(name="空系统新名")
        token = self.act(PREVIEW, **request)["preview"]
        self.confirm(name="暂用名")
        self.confirm(name="订单履约")
        self.cat.reject(409, APPLY, **request, preview=token)

    def test_legacy_filing_no_longer_current_keeps_old_names_across_repeated_renames(self):
        doc = self.review.draft(catalog=self.cat.choice())
        self.cat.classify(doc, system=self.promo, related=[])
        store = self.platform.store
        with store.transaction() as db:
            state = store.load(db, self.owner.workspace)
            rows = state["document_catalog"]["filings"][doc["id"]]
            # Persist the pre-migration schema, which had only IDs, including on historical rows.
            fields = ("domain", "system", "type", "related", "revision", "version", "project", "updated_at", "updated_by")
            rows[:] = [{key: row[key] for key in fields} for row in rows]
            store.save(db, self.owner.workspace, state)
        self.confirm(name="订单一部")
        self.confirm(name="订单二部")
        new, old = self.read(doc)["catalog_history"]
        self.assertEqual(old, doc["catalog"])
        self.assertEqual(new["revision"], 2)

    def test_merge_rejects_repository_union_above_limit(self):
        # Imported projects can exceed the interactive project's eight-repository cap.
        store = self.platform.store
        names = ["repo-%02d" % n for n in range(61)]
        with store.transaction() as db:
            state = store.load(db, self.owner.workspace)
            state["projects"]["P-01"]["repos"].extend({"name": name} for name in names)
            store.save(db, self.owner.workspace, state)
        first = self.cat.register_system("系统甲", "P-01", names[:60])
        second = self.cat.register_system("系统乙", "P-01", names[60:])
        self.cat.reject(409, PREVIEW, **self.request(system=first, target=second))

    def test_private_change_receipts_survive_empty_rename_and_merge_and_exclude_content(self):
        store = self.platform.store

        def receipts():
            with store.transaction(write=False) as db:
                return store.load(db, self.owner.workspace)["document_catalog"].get("changes", [])

        request = self.request(name="订单商户")
        token = self.act(PREVIEW, **request)["preview"]
        self.assertEqual(receipts(), [])
        self.act(APPLY, **request, preview=token)
        self.cat.reject(409, APPLY, **request, preview=token)
        self.review.draft("正文不能出现在变更凭据里", title="文档标题也不用复制", catalog=self.cat.choice())
        self.confirm(target=self.promo)
        rename, merge = receipts()
        self.assertEqual((rename["system"], rename["kind"], rename["old_name"], rename["name"],
                          rename["count"], rename["preview"]),
                         (self.orders, "rename", "订单履约", "订单商户", 0, token))
        self.assertEqual((merge["system"], merge["target"], merge["kind"], merge["old_name"], merge["name"],
                          merge["count"]), (self.orders, self.promo, "merge", "订单商户", "营销权益", 1))
        for receipt in (rename, merge):
            self.assertEqual(receipt["actor"], self.owner.identity)
            self.assertTrue(receipt["updated_at"])
            self.assertNotIn("正文不能", json.dumps(receipt, ensure_ascii=False))
            self.assertNotIn("文档标题", json.dumps(receipt, ensure_ascii=False))
            for actor in (self.owner, self.cat.editor):
                self.assertNotIn(receipt["preview"], json.dumps(self.cat.view(actor)))
