"""Project-authorized filing, independent content revisions and frozen requirement links."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from rdplatform.domain import Actor, CASE_V2, PlatformError, REPOS
from tests import test_document_review
from tests.test_document_blocks import diagram


class DocumentCatalogTests(unittest.TestCase):
    def setUp(self):
        self.review = test_document_review.DocumentReviewTests()
        self.addCleanup(self.review.doCleanups)
        self.review.setUp()
        self.act = self.review.act
        self.editor = self.review.reviewer
        self.viewer = self.review.other
        self.domain = self.register_domain("门店交易")
        self.orders = self.register_system("订单履约", "P-01", list(REPOS[:2]))
        self.promo = self.register_system("营销权益", "P-01", [REPOS[2]])

    def view(self, actor=None):
        return self.act("get_document_catalog", actor)

    def register_domain(self, name):
        view = self.act("create_document_domain", name=name, proof=self.view()["proof"])
        return next(row["id"] for row in view["domains"] if row["name"] == name)

    def register_system(self, name, project, repos, domain=None):
        view = self.act("create_document_system", domain=domain or self.domain, name=name, project=project,
                        repos=repos, proof=self.view()["proof"])
        return next(row["id"] for row in view["systems"] if row["name"] == name and row["project"] == project)

    def another_project(self):
        project = self.act("create_project", name="关联项目", repos="cash,receipt", mode="existing")["id"]
        return project, self.register_system("收银终端", project, ["cash"])

    def choice(self, actor=None, **changes):
        return {"domain": self.domain, "system": self.orders, "type": "requirement", "related": [self.promo],
                "proof": self.view(actor)["proof"], **changes}

    def classify(self, doc, actor=None, **changes):
        return self.act("classify_document", actor, document=doc["id"], expected_version=doc["version"],
                        **self.choice(actor, **changes))

    def reject(self, status, action, actor=None, **payload):
        with self.assertRaises(PlatformError) as error:
            self.act(action, actor, **payload)
        self.assertEqual(error.exception.status, status)

    def transfer(self, doc):
        self.review.transfer(self.review.approve(self.review.analyze(doc)))
        return self.review.platform.view(self.review.owner)["document_links"]["REQ-042/2"]

    def test_catalog_is_scoped_and_management_checks_normalized_names_and_repositories(self):
        self.assertFalse(self.view(self.editor)["can_manage"])
        self.reject(403, "create_document_domain", self.editor, name="新域", proof=self.view(self.editor)["proof"])
        key = self.register_domain("CRM")
        proof = self.view()["proof"]
        self.reject(409, "create_document_domain", name=" ｃｒｍ ", proof=proof)
        self.reject(400, "create_document_domain", name="无\n效", proof=proof)
        self.reject(409, "create_document_system", domain=self.domain, name=" 订单履约 ", project="P-01",
                    repos=[REPOS[0]], proof=proof)
        for repos in ([], ["cash"], [REPOS[0], REPOS[0]], [None]):
            self.reject(400, "create_document_system", domain=key, name="门店", project="P-01", repos=repos, proof=proof)
        self.assertNotIn(key, {d["id"] for d in self.view(self.viewer)["domains"]})
        other = self.view(Actor("管理员", "another-space", "owner", "product"))
        self.assertEqual((other["domains"], other["systems"], other["documents"]), ([], [], []))

    def test_classification_has_its_own_revision_and_does_not_rewrite_old_drawings(self):
        first = self.review.draft(source=None, blocks=[diagram()])
        self.assertIsNone(first["catalog"])
        classified = self.classify(first)
        for key in ("version", "blocks", "block_ids", "history", "review"):
            self.assertEqual(classified[key], first[key])
        same = self.classify(first, self.editor)
        self.assertEqual(same["catalog_history"], [classified["catalog"]])
        changed = diagram()
        changed["drawing"]["nodes"][2]["label"] = "已过期，关闭绑定"
        latest = self.review.draft(source=None, document=first["id"], expected_version=1, blocks=[changed],
                                   block_ids=first["block_ids"])
        self.assertEqual(latest["catalog"], classified["catalog"])
        renewed = self.classify(latest, self.editor, type="process")
        self.assertEqual([(r["revision"], r["version"], r["type"]) for r in renewed["catalog_history"]],
                         [(2, 2, "process"), (1, 1, "requirement")])
        old = self.act("get_document", self.viewer, document=first["id"], version=1)
        self.assertEqual(old["catalog_history"], [classified["catalog"]])
        self.assertEqual(old["blocks"], [diagram()])
        self.assertNotIn("blocks", self.view(self.viewer)["documents"][0])

    def test_concurrent_filing_and_stale_content_or_borrowed_proof_cannot_overwrite(self):
        doc = self.review.draft()
        target = dict(document=doc["id"], expected_version=1)
        self.reject(403, "classify_document", self.viewer, **target, **self.choice(self.viewer))
        self.reject(409, "classify_document", self.editor, **target, **self.choice())
        options = [self.choice(type="test"), self.choice(type="design")]

        def submit(option):
            try:
                self.act("classify_document", **target, **option)
                return 200
            except PlatformError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(submit, options), [200, 409])
        current = self.review.draft(**target, title="补充验收说明")
        self.assertEqual(len(current["catalog_history"]), 1)
        self.reject(409, "classify_document", **target, **self.choice())
        self.reject(400, "classify_document", **target, **self.choice(revision=2))

    def test_classification_rejects_cross_domain_and_wrong_primary_project(self):
        project, related = self.another_project()
        domain = self.register_domain("履约以外")
        foreign = self.register_system("配送", project, ["cash"], domain=domain)
        doc = self.review.draft()
        for code, change in ((400, {"related": [self.orders]}), (400, {"related": [related, related]}),
                             (400, {"type": "fix"}), (404, {"related": [foreign]}),
                             (409, {"system": related, "related": []})):
            self.reject(code, "classify_document", document=doc["id"], expected_version=1, **self.choice(**change))
        self.assertIsNone(self.view()["documents"][0]["catalog"])

    def test_revocation_hides_related_metadata_and_regrant_invalidates_old_forms(self):
        project, related = self.another_project()
        self.review.grant(self.editor, ["cash", "receipt"], project)
        second = self.review.draft("收银专属内容", title="收银专属文档", project=project, source=None)
        doc = self.classify(self.review.draft(), related=[related])
        old = self.choice(self.editor, type="design", related=[related])
        self.review.grant(self.editor, ["cash"], project)
        current = self.act("get_document", self.editor, document=doc["id"])
        self.assertTrue(current["catalog"]["restricted"])
        self.assertEqual(current["catalog"]["related"], [])
        for view in (self.view(self.editor), current, self.review.platform.view(self.editor)["documents"]):
            data = json.dumps(view, ensure_ascii=False)
            for hidden in (related, "收银终端", second["id"], "收银专属文档"):
                self.assertNotIn(hidden, data)
        target = dict(document=doc["id"], expected_version=1)
        self.reject(403, "classify_document", self.editor, **target, **self.choice(self.editor, related=[]))
        self.review.grant(self.editor, ["cash", "receipt"], project)
        self.reject(409, "classify_document", self.editor, **target, **old)
        refreshed = self.classify(doc, self.editor, type="design", related=[related])
        self.assertEqual(refreshed["catalog"]["revision"], 2)
        self.assertEqual(refreshed["catalog"]["related_names"], ["收银终端"])

    def test_creation_with_catalog_is_atomic_and_invalid_filing_leaves_no_document(self):
        _, other = self.another_project()
        old = self.choice()
        self.register_domain("独立业务")
        for invalid in (old, self.choice(system=other), self.choice(related=[self.orders]), self.choice(type="bad")):
            with self.assertRaises(PlatformError):
                self.review.draft(catalog=invalid)
            self.assertEqual(self.view()["documents"], [])
        with self.review.platform.store.transaction(write=False) as db:
            for table in ("project_documents", "document_versions", "document_block_ids"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        saved = self.review.draft(catalog=self.choice())
        self.assertEqual((saved["version"], saved["catalog"]["revision"]), (1, 1))
        self.assertEqual(self.view()["documents"][0]["catalog"], saved["catalog"])

    def test_transferred_version_freezes_filing_and_links_distinguish_source_from_target(self):
        doc = self.classify(self.review.draft())
        first = self.transfer(doc)
        newer = self.review.draft(document=doc["id"], title="重新核对", expected_version=1)
        self.reject(409, "confirm", requirement="REQ-042", version=2, document_digest=first["confirmation"])
        transferred = self.transfer(newer)
        self.assertNotEqual(first["confirmation"], transferred["confirmation"])
        self.reject(409, "confirm", requirement="REQ-042", version=2, document_digest=first["confirmation"])
        self.act("confirm", requirement="REQ-042", version=2, document_digest=transferred["confirmation"])
        run = self.act("start_delivery", requirement="REQ-042", version=2)
        self.classify(newer, type="design")
        final = self.review.draft(document=doc["id"], title="后续改稿", expected_version=2)
        self.assertEqual(final["catalog"]["revision"], 2)
        frozen = self.review.platform.view(self.review.owner)["document_links"]["REQ-042/2"]
        self.assertEqual(frozen["catalog"], doc["catalog"])
        self.assertEqual(frozen["version"], 2)
        item, = self.view()["documents"]
        self.assertEqual(item["source"], {"requirement": "REQ-042", "version": 1})
        link, = item["links"]
        self.assertEqual((link["version"], link["document_version"], link["status"], link["run"]),
                         (2, 2, "confirmed", run["key"]))
        self.assertEqual(item["version"], 3)

    def test_inherit_authorized_frozen_filing_only_and_allow_explicit_override(self):
        project, related = self.another_project()
        self.review.grant(self.editor, ["cash", "receipt"], project)
        doc = self.classify(self.review.draft(), related=[related])
        link = self.transfer(doc)
        self.act("confirm", requirement="REQ-042", version=2, document_digest=link["confirmation"])
        self.classify(doc, type="process", related=[])
        origin = {"requirement": "REQ-042", "version": 2}
        inherited = self.review.draft(source=origin)
        self.assertEqual(inherited["catalog"]["type"], "requirement")
        self.assertEqual(inherited["catalog"]["related"], [related])
        explicit = self.review.draft(source=origin, catalog=self.choice(type="test"))
        self.assertEqual(explicit["catalog"]["type"], "test")
        self.review.grant(self.editor, ["cash"], project)
        hidden = self.review.platform.view(self.editor)["document_links"]["REQ-042/2"]
        self.assertTrue(hidden["catalog"]["restricted"])
        self.assertNotIn(related, json.dumps(hidden))
        limited = self.act("save_document", self.editor, project="P-01", title="门店验收",
                           blocks=[{"type": "paragraph", "text": CASE_V2}], source=origin, expected_version=0)
        self.assertIsNone(limited["catalog"])
        self.assertIsNone(self.act("get_document", document=limited["id"])["catalog"])
        for call in self.review.ai.call_args_list:
            self.assertEqual(set(call.args[2]), {"title", "blocks"})
            self.assertEqual(call.args[3], list(REPOS))

    def test_child_page_inherits_current_filing_without_following_future_edits(self):
        top = self.review.draft(catalog=self.choice())
        parent = dict(document=top["id"], version=1, filing=1)
        child = self.review.draft(source=None, parent=parent, title="库存释放协议")
        self.assertEqual(child["parent"], top["id"])
        self.assertEqual(child["catalog"]["related"], [self.promo])
        self.assertEqual(child["catalog"]["system"], self.orders)
        found = next(d for d in self.view(self.viewer)["documents"] if d["id"] == child["id"])
        self.assertEqual(found["parent"], top["id"])
        self.classify(top, type="design")
        self.assertEqual(self.act("get_document", document=child["id"])["catalog"]["type"], "requirement")
        self.reject(409, "save_document", parent=parent, project="P-01", title="过期",
                    expected_version=0, blocks=child["blocks"])
        self.assertEqual(len(self.view()["documents"]), 2)

    def test_parent_binding_cannot_cross_project_or_create_a_cycle(self):
        top = self.review.draft()
        other, _ = self.another_project()
        parent = dict(document=top["id"], version=1, filing=0)
        self.reject(409, "save_document", parent=parent, project=other, title="跨项目子页",
                    expected_version=0, blocks=top["blocks"])
        self.reject(400, "save_document", document=top["id"], source=top["source"], parent=parent,
                    project="P-01", title="自引用", expected_version=1, blocks=top["blocks"])
        self.assertEqual(len(self.view()["documents"]), 1)
