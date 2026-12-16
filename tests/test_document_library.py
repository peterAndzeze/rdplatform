"""Library changes are independent of versioned content and its review trail."""
from concurrent.futures import ThreadPoolExecutor
import json
import unittest

from rdplatform import documents, maintenance
from rdplatform.domain import Actor, PlatformError, REPOS
from tests import test_document_review
from tests.test_document_blocks import diagram
from tests.test_document_images import data, png


class DocumentLibraryTests(unittest.TestCase):
    def setUp(self):
        self.review = test_document_review.DocumentReviewTests()
        self.addCleanup(self.review.doCleanups)
        self.review.setUp()
        self.platform = self.review.platform
        self.owner, self.editor, self.reader = self.review.owner, self.review.reviewer, self.review.other
        self.op = self.review.act

    def view(self, actor=None):
        return self.op("get_document_library", actor)

    def create(self, title, parent=None, **kwargs):
        if parent:
            kwargs["parent"] = dict(document=parent["id"], version=parent["version"], filing=0)
        return self.review.draft("正文", source=None, title=title, **kwargs)

    def move(self, source, target=None, position="inside", actor=None):
        return self.op("move_document", actor, document=source["id"], target=target and target["id"],
                       position=position, proof=self.view(actor)["proof"])

    def tree(self, action, source, actor=None):
        return self.op(action, actor, document=source["id"], proof=self.view(actor)["proof"])

    def reject(self, status, action, actor=None, **kwargs):
        with self.assertRaises(PlatformError) as error:
            self.op(action, actor, **kwargs)
        self.assertEqual(error.exception.status, status, f"{action} {error.exception}")

    def order(self, collection, parent=None):
        rows = sorted((doc for doc in collection["documents"] if doc["parent"] == (parent and parent["id"])
                       and doc["project"] == "P-01"), key=lambda row: row["position"])
        self.assertEqual([row["position"] for row in rows], list(range(len(rows))))
        return [doc["title"] for doc in rows]

    def test_reorder_and_reparent_are_durable_and_preserve_versions(self):
        a, b, c = [self.create(name) for name in "甲乙丙"]
        sub = self.create("子", b)
        self.assertEqual(self.order(self.move(c, a, "before")), list("丙甲乙"))
        self.assertEqual(self.order(self.move(a, b, "after", self.editor)), list("丙乙甲"))
        self.assertEqual(self.order(self.move(b, c)), list("丙甲"))
        other = self.create("旁", c)
        self.assertEqual(self.order(self.move(b, other, "after"), c), list("旁乙"))
        self.assertEqual(self.order(self.move(b, position="root")), list("丙甲乙"))
        documents.initialize(self.platform.store)
        self.assertEqual(self.order(self.platform.view(self.reader)), list("丙甲乙"))
        self.assertEqual(self.order(self.op("get_document_catalog"), b), ["子"])
        # No text revisions for catalog-only actions, including descendant edits.
        self.assertEqual(self.op("get_document", document=sub["id"]), sub)
        self.assertEqual(self.op("get_document", document=b["id"])["version"], 1)

    def test_descendant_cycle_cross_project_self_and_depth_of_entire_subtree(self):
        a = self.create("原始")
        b = self.create("下级", a)
        c = self.create("末级", b)
        other = self.op("create_project", name="另一个", mode="existing", repos="checkout")["id"]
        foreign = self.create("隔离", project=other)
        for target in (a, b, c, foreign):
            for position in ("before", "after", "inside"):
                self.reject(409, "move_document", document=a["id"], proof=self.view()["proof"],
                            target=target["id"], position=position)
        for target, position in ((b["id"], "root"), (None, "inside"), (None, [])):
            self.reject(400, "move_document", document=a["id"], proof=self.view()["proof"], target=target,
                        position=position)
        chain = None
        for i in range(10):
            chain = self.create(f"层{i+1}", chain)
        self.reject(400, "move_document", document=a["id"], target=chain["id"], proof=self.view()["proof"],
                    position="inside")
        self.move(b, chain)
        with self.assertRaises(PlatformError):
            self.create("第13层", c)
        self.assertEqual(self.order(self.view(), chain), ["下级"])

    def test_concurrent_moves_use_a_shared_revision_and_stale_forms_cannot_delete_new_children(self):
        a, b, c = [self.create(name) for name in "甲乙丙"]
        previous = self.view()["proof"]
        self.reject(409, "trash_document", self.editor, document=a["id"], proof=previous)

        def submit(doc):
            try:
                self.op("move_document", document=doc["id"], target=a["id"], position="inside", proof=previous)
                return 200
            except PlatformError as error:
                return error.status

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(submit, (b, c))), [200, 409])
        proof = self.view()["proof"]
        self.create("新增", a)
        self.reject(409, "trash_document", document=a["id"], proof=proof)
        self.assertEqual(self.view()["trash"], [])
        self.assertEqual(len(self.order(self.view(), a)), 2)

    def test_old_layout_is_backfilled_once_with_creation_order_and_parent_scope(self):
        a, b = [self.create(name) for name in "甲乙"]
        self.create("一", a)
        self.create("二", a)
        # Simulate opening a database from before positional metadata existed.
        with self.platform.store.transaction() as db:
            db.execute("DROP TABLE document_layout")
        documents.initialize(self.platform.store)
        self.assertEqual(self.order(self.view()), list("甲乙"))
        self.assertEqual(self.order(self.view(), a), list("一二"))
        self.move(a, b, "after")
        self.tree("trash_document", b)
        documents.initialize(self.platform.store)
        self.assertEqual(self.order(self.tree("restore_document", b)), list("乙甲"))

    def test_visits_are_explicit_recent_and_actor_private_including_readers(self):
        a, b = [self.create(name) for name in "甲乙"]
        principal = self.reader
        proof = self.platform.view(principal)["document_proof"]
        self.op("get_document", principal, document=a["id"])
        self.op("sync_document", principal, document=b["id"], version=1)
        self.op("search_documents", principal, query="正文")
        self.assertFalse(self.view(principal)["recent"])
        self.reject(400, "get_document", principal, document=a["id"], visit=1)
        self.reject(400, "favorite_document", principal, document=b["id"], favorite=1)
        self.op("visit_document", principal, document=b["id"])
        visited = self.op("get_document", principal, document=a["id"], visit=True)
        self.assertTrue(visited["visited_at"])
        seen = self.op("favorite_document", principal, document=a["id"], favorite=True)
        self.assertEqual(seen["recent"], [a["id"], b["id"]])
        self.assertEqual(seen["favorites"], [a["id"]])
        self.assertEqual(seen["proof"], proof)
        self.assertTrue(self.op("get_document", principal, document=a["id"])["favorite"])
        self.assertFalse(self.view()["favorites"])
        self.assertFalse(self.view(self.editor)["recent"])
        self.op("get_document", principal, document=b["id"], visit=True)
        seen = self.op("favorite_document", principal, document=a["id"], favorite=False)
        self.assertEqual(seen["recent"], [b["id"], a["id"]])
        self.assertFalse(seen["favorites"])

    def test_trash_is_a_single_reversible_operation_no_write_or_stale_poll(self):
        a = self.create("目录")
        b = self.create("子页", a)
        c = self.create("末页", b)
        key = c["id"]
        self.op("favorite_document", self.reader, document=key, favorite=True)
        self.op("visit_document", self.reader, document=key)
        note = self.op("add_document_comment", document=key, version=1, text="保留")
        self.op("sync_document", self.editor, document=key, version=1)
        removed = self.tree("trash_document", a, self.editor)
        self.assertEqual((removed["trash"][0]["descendant_count"], removed["trash"][0]["trashed_by"]),
                         (2, self.editor.name))
        self.assertFalse(self.platform.view(self.owner)["documents"])
        self.assertFalse(self.view(self.reader)["favorites"])
        self.assertFalse(self.view(self.reader)["recent"])
        self.assertFalse(self.op("get_document_catalog")["documents"])
        self.assertEqual(self.op("search_documents", query="正文")["total"], 0)
        request = dict(document=key, version=1, edit_token=c["edit_token"])
        save = dict(project="P-01", document=key, title="旧写入", blocks=c["blocks"], expected_version=1,
                    edit_token=c["edit_token"])
        for action, kwargs in [
                ("get_document", {"version": 1}), ("sync_document", {}), ("add_document_comment", {}),
                ("analyze_document", {"version": 1}), ("favorite_document", {"favorite": True}),
                ("visit_document", {}), ("restore_document", {"proof": self.view()["proof"]})]:
            self.reject(404, action, document=key, **kwargs)
        self.reject(404, "save_document", **save)
        with self.assertRaises(PlatformError):
            self.create("不能新建", c)
        self.reject(403, "restore_document", self.reader, proof=self.view(self.reader)["proof"], document=a["id"])
        self.tree("restore_document", a)
        restored = self.op("get_document", document=key)
        self.assertEqual(restored["comments"], note["comments"])
        self.assertEqual(restored["version"], 1)
        self.assertNotEqual(restored["edit_token"], c["edit_token"])
        self.assertEqual(self.view(self.reader)["favorites"], [key])
        self.assertEqual(self.view(self.reader)["recent"], [key])
        self.reject(409, "save_document", **save)
        self.reject(409, "sync_document", **request)
        self.reject(409, "add_document_comment", **request, text="过期")
        for action in ("reply_document_comment", "resolve_document_comment"):
            self.reject(409, action, **request, comment=note["comments"][0]["id"], revision=1)
        self.assertEqual(len(self.op("sync_document", document=key, version=1,
                                     edit_token=restored["edit_token"])["online"]), 1)
        self.reject(409, "trash_document", proof=removed["proof"], document=a["id"])

    def test_separate_trash_roots_and_restore_to_top_if_original_parent_was_removed(self):
        a = self.create("父页")
        b = self.create("子页", a)
        self.create("末页", b)
        self.tree("trash_document", b)
        removed = self.tree("trash_document", a)
        self.assertCountEqual([d["descendant_count"] for d in removed["trash"]], [1, 0])
        self.assertEqual(self.order(self.tree("restore_document", b)), ["子页"])
        self.assertEqual(self.order(self.tree("restore_document", a)), ["父页", "子页"])
        self.assertEqual(self.order(self.view(), b), ["末页"])

    def test_only_explicit_requirement_snapshot_remains_readable_when_trashed(self):
        doc = self.review.draft()
        self.review.transfer(self.review.approve(self.review.analyze(doc)))
        confirmed = self.platform.view(self.owner)["document_links"]["REQ-042/2"]
        self.op("confirm", requirement="REQ-042", version=2, document_digest=confirmed["confirmation"])
        self.review.draft(document=doc["id"], expected_version=1, title="无关联的新标题")
        self.tree("trash_document", doc)
        self.reject(404, "get_document", document=doc["id"])
        self.reject(404, "get_document", document=doc["id"], version=2)
        snapshot = self.op("get_document", document=doc["id"], version=1, visit=True)
        self.assertTrue(snapshot["trashed"])
        self.assertFalse(snapshot["can_edit"])
        self.assertFalse(snapshot["review"]["can_analyze"])
        self.assertEqual(snapshot["blocks"], doc["blocks"])
        self.assertNotIn("edit_token", snapshot)
        self.assertNotIn("无关联的新标题", json.dumps(snapshot, ensure_ascii=False))
        self.assertEqual(self.platform.view(self.owner)["document_links"]["REQ-042/2"]["digest"], confirmed["digest"])
        self.assertFalse(self.tree("restore_document", doc)["recent"])

    def test_search_latest_literal_body_table_diagram_and_caption_with_exact_block_links(self):
        image = self.op("upload_document_image", project="P-01", data=data(png()))
        flow = diagram()
        flow["text"] = "退款流程总览"
        flow["drawing"]["edges"][1]["label"] = "超过有效期"
        blocks = [{"type": "paragraph", "text": "前" * 120 + "ＲｅｆＵＮＤ 100%<x>_a" + "后" * 120},
                  {"type": "table", "text": "", "rows": [["验收项", "操作"], ["AC-03", "拒绝重复提交"]]},
                  flow, dict(image, text="订单确认页截图")]
        a = self.create("交易", blocks=blocks)
        for index, value in ((0, "refund"), (0, "%<x>_a"), (1, "AC-03"), (1, "拒绝重复提"),
                             (2, "退款流程"), (2, "关闭绑定"), (2, "超过有效期"), (3, "确认页截图")):
            hit, = self.op("search_documents", self.reader, query=value)["documents"]
            self.assertIn(value.casefold(), hit["snippet"].casefold())
            self.assertLess(len(hit["snippet"]), 120)
            self.assertEqual(hit["block_id"], a["block_ids"][index])
            self.assertNotIn("blocks", hit)
        for query in ("ellipse", "fromPort", image["image"], ".*"):
            self.assertEqual(self.op("search_documents", query=query)["total"], 0)
        b = self.create("拒绝重复提交")
        hits = self.op("search_documents", query="拒绝重复提交", project="P-01")["documents"]
        self.assertEqual([doc["id"] for doc in hits], [b["id"], a["id"]])
        self.assertIsNone(hits[0]["block_id"])
        self.create("改版", document=a["id"], expected_version=1)
        self.assertEqual(self.op("search_documents", query="AC-03")["total"], 0)
        self.assertNotIn("拒绝重复提交", json.dumps(self.op("get_document", document=a["id"]), ensure_ascii=False))
        for query in ("", ["订单"], True, "x"*101, "\0", "\ud800"):
            self.reject(400, "search_documents", query=query)

    def test_restricted_projects_and_systems_never_appear_in_search_or_recycle_bin(self):
        domain = self.op("create_document_domain", name="交易业务", proof=self.op("get_document_catalog")["proof"])
        domain_id = domain["domains"][0]["id"]
        other = self.op("create_project", name="专属项目", mode="existing", repos="checkout")["id"]
        visible = self.op("create_document_system", project="P-01", domain=domain_id, name="履约主系统",
                          repos=[REPOS[0]], proof=self.op("get_document_catalog")["proof"])
        hidden = self.op("create_document_system", project=other, domain=domain_id, name="收银专属终端",
                         repos=["checkout"], proof=visible["proof"])
        doc = self.review.draft(catalog=dict(domain=domain_id, system=visible["systems"][0]["id"], type="decision",
                                            related=[hidden["systems"][1]["id"]], proof=hidden["proof"]))
        restricted = self.create("收银专属草稿", project=other)
        for query in ("交易业务", "履约主系统", "决策记录", "REQ-042"):
            hit, = self.op("search_documents", self.editor, query=query)["documents"]
            self.assertEqual(hit["id"], doc["id"])
            self.assertNotIn("收银专属", json.dumps(hit, ensure_ascii=False))
        self.assertEqual(self.op("search_documents", query="专属")["total"], 2)
        self.assertEqual(self.op("search_documents", self.editor, query="专属")["total"], 0)
        self.reject(404, "search_documents", self.editor, query="专属", project=other)
        self.tree("trash_document", restricted)
        self.assertFalse(self.view(self.editor)["trash"])
        self.assertNotIn(restricted["id"], json.dumps(self.view(self.editor)))

    def test_revoke_regrant_and_stale_session_invalidate_proofs_and_edit_tokens(self):
        a = self.create("曾可见")
        key = a["id"]
        with self.platform.store.transaction(write=False) as db:
            actor = maintenance.session_actor(db, self.editor)
        existing = self.op("get_document", actor, document=key, visit=True)
        saved = self.op("favorite_document", actor, document=key, favorite=True)
        self.reject(403, "trash_document", self.reader, document=key, proof=self.view(self.reader)["proof"])
        self.reject(403, "move_document", self.reader, document=key, proof=self.view(self.reader)["proof"],
                    target=None, position="root")
        self.review.grant(self.editor, REPOS[:1])
        for view in (self.view(actor), self.platform.view(actor), self.op("search_documents", actor, query="曾可见")):
            self.assertNotIn(key, json.dumps(view))
        self.reject(403, "visit_document", actor, document=key)
        self.reject(403, "favorite_document", actor, document=key, favorite=False)
        self.reject(403, "get_document", actor, document=key, visit=True)
        self.review.grant(self.editor, REPOS)
        self.reject(409, "trash_document", actor, document=key, proof=saved["proof"])
        self.reject(409, "save_document", actor, project="P-01", document=key, expected_version=1,
                    blocks=a["blocks"], title="不应写入", edit_token=existing["edit_token"])
        self.reject(409, "sync_document", actor, document=key, version=1, edit_token=a["edit_token"])
        self.op("set_member_status", member=self.editor.identity, status="disabled")
        self.reject(401, "search_documents", actor, query="曾可见")
        self.reject(401, "get_document_library", actor)
        self.reject(401, "visit_document", actor, document=key)
        self.reject(401, "get_document_library", Actor("同名", "another", "owner", self.editor.identity))

    def test_save_refreshes_matching_tree_proof_only_and_edit_token_survives_regular_moves(self):
        before = self.platform.view(self.owner)["document_proof"]
        doc = self.create("新建", document_proof=before)
        self.assertEqual(doc["document_proof"], self.view()["proof"])
        self.assertNotEqual(doc["document_proof"], before)
        target = self.create("新增父级")
        self.move(doc, target)
        updated = self.create("正文修订", document=doc["id"], expected_version=1, edit_token=doc["edit_token"],
                              document_proof=doc["document_proof"])
        self.assertEqual(updated["parent"], target["id"])
        self.assertEqual(updated["position"], 0)
        self.assertNotIn("document_proof", updated)
        self.assertEqual(updated["edit_token"], doc["edit_token"])
        self.reject(409, "trash_document", document=doc["id"], proof=doc["document_proof"])

    def test_restore_invalidates_filing_proof_and_new_child_edit_session(self):
        parent = self.create("父级")
        previous = self.op("get_document_catalog")["proof"]
        self.tree("trash_document", parent)
        self.tree("restore_document", parent)
        self.assertNotEqual(self.op("get_document_catalog")["proof"], previous)
        self.reject(409, "classify_document", document=parent["id"], expected_version=1, proof=previous,
                    domain="旧域", system="旧系统", type="other", related=[])
        with self.assertRaises(PlatformError) as rejected:
            self.create("旧文档", parent, parent_token=parent["edit_token"])
        self.assertEqual(rejected.exception.status, 409)
        current = self.op("get_document", document=parent["id"])
        child = self.create("恢复后", current, parent_token=current["edit_token"])
        self.assertEqual(child["parent"], parent["id"])
        self.assertEqual(self.order(self.view(), parent), ["恢复后"])

    def test_latest_normalized_search_uses_legacy_body_when_index_missing(self):
        doc = self.create("规则", blocks=[{"type": "paragraph", "text": "订单已提交"}])
        with self.platform.store.transaction() as db:
            db.execute("DELETE FROM document_search WHERE workspace=? AND id=?", (self.owner.workspace, doc["id"]))
        self.assertEqual(self.op("search_documents", query="订单已提交")["total"], 1)
        self.create("规则", document=doc["id"], expected_version=1,
                    blocks=[{"type": "paragraph", "text": "订单已关闭"}])
        self.assertEqual(self.op("search_documents", query="订单已提交")["total"], 0)
        self.assertEqual(self.op("search_documents", query="订单已关闭")["total"], 1)
