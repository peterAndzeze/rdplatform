import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from rdplatform import knowledge, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


def paragraph(text):
    return {"type": "paragraph", "text": text}


class DocumentCollaborationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.platform = Platform(temp.name, tracked_repos={})
        self.owner = Actor("产品", "store-demo", "owner", "product")
        self.editor = Actor("研发", "store-demo", "editor", "development")
        self.reader = Actor("观察者", "store-demo", "viewer", "reader")
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.editor, self.reader])
        self.repos = ["store-order", "stock-service", "promotion-service"]
        for actor in (self.editor, self.reader):
            self.grant(actor, self.repos)
        self.original = self.op("save_document", project="P-01", title="部分取消",
                                expected_version=0, blocks=[paragraph("退券"), paragraph("库存")])
        self.key = self.original["id"]

    def op(self, action, actor=None, **kw):
        return self.platform.apply(actor or self.owner, action, kw)

    def grant(self, actor, repos):
        self.op("set_access_grant", project="P-01", kind="member", subject=actor.identity, repos=repos)

    def edit(self, doc, actor=None, **changes):
        args = dict(document=doc["id"], project=doc["project"], title=doc["title"], blocks=doc["blocks"],
                    block_ids=doc["block_ids"], expected_version=doc["version"])
        return self.op("save_document", actor, **{**args, **changes})

    def read(self, **kw):
        return self.op("get_document", document=self.key, **kw)

    def sync(self, actor=None, **changes):
        args = dict(document=self.key, version=1, comment_revision=0)
        return self.op("sync_document", actor, **{**args, **changes})

    def comment(self, actor=None, **changes):
        args = dict(document=self.key, version=1, text="请核对过期券")
        return self.op("add_document_comment", actor, **{**args, **changes})

    def test_disjoint_concurrent_changes_preserve_both_versions_and_actors(self):
        with ThreadPoolExecutor(max_workers=2) as clients:
            a = clients.submit(self.edit, self.original, self.owner, blocks=[paragraph("有效才退券"), paragraph("库存")])
            b = clients.submit(self.edit, self.original, self.editor, blocks=[paragraph("退券"), paragraph("释放库存")])
        first, second = sorted([a.result(), b.result()], key=lambda doc: doc["version"])
        self.assertEqual((first["version"], second["version"]), (2, 3))
        self.assertTrue(second["merged"])
        self.assertEqual(second["block_ids"], self.original["block_ids"])
        self.assertEqual({first["author_id"], second["author_id"]}, {"product", "development"})
        self.assertEqual(second["blocks"], [paragraph("有效才退券"), paragraph("释放库存")])
        self.assertEqual(self.read(version=2)["blocks"], first["blocks"])
        self.assertEqual(self.read(version=1)["blocks"], self.original["blocks"])

    def test_title_and_body_merge_but_same_field_and_legacy_writes_conflict(self):
        doc = self.edit(self.original, title="按首次受理时间")
        with self.assertRaisesRegex(PlatformError, "文档已更新"):
            self.edit(self.original, self.editor, title="按券退回时间")
        merged = self.edit(self.original, self.editor, blocks=[paragraph("有效"), paragraph("库存")])
        self.assertEqual(merged["title"], doc["title"])
        with self.assertRaisesRegex(PlatformError, "文档已更新"):
            self.edit(doc, blocks=[paragraph("过期"), paragraph("库存")])
        with self.assertRaisesRegex(PlatformError, "已更新"):
            self.op("save_document", project="P-01", document=self.key, title="旧客户端", expected_version=1,
                    blocks=self.original["blocks"])
        self.assertEqual(self.read()["version"], 3)
        self.assertEqual(self.edit(self.original, self.editor, blocks=merged["blocks"])["version"], 3)

    def test_concurrent_reorder_and_content_update_merge_while_delete_modify_conflicts(self):
        before = self.original
        moved = self.edit(before, block_ids=list(reversed(before["block_ids"])), blocks=list(reversed(before["blocks"])))
        merged = self.edit(before, self.editor, blocks=[paragraph("有效"), paragraph("库存")])
        self.assertEqual(merged["block_ids"], moved["block_ids"])
        self.assertEqual(merged["blocks"], [paragraph("库存"), paragraph("有效")])
        with self.assertRaisesRegex(PlatformError, "已更新"):
            self.edit(moved, block_ids=moved["block_ids"][:1], blocks=moved["blocks"][:1])
        deleted = self.edit(merged, block_ids=merged["block_ids"][1:], blocks=merged["blocks"][1:])
        with self.assertRaisesRegex(PlatformError, "已更新"):
            self.edit(merged, blocks=[paragraph("仅一次"), paragraph("有效")])
        self.assertEqual(self.read()["version"], deleted["version"])

    def test_parallel_insertions_into_distinct_gaps_merge_but_same_gap_needs_review(self):
        a, b = self.original["block_ids"]
        first = self.edit(self.original, blocks=[paragraph("订单")] + self.original["blocks"],
                          block_ids=[None, a, b])
        merged = self.edit(self.original, self.editor, blocks=self.original["blocks"] + [paragraph("营销")],
                           block_ids=[a, b, None])
        self.assertEqual(merged["blocks"], first["blocks"] + [paragraph("营销")])
        self.assertEqual(merged["block_ids"][:3], first["block_ids"])
        with self.assertRaisesRegex(PlatformError, "已更新"):
            self.edit(self.original, blocks=self.original["blocks"] + [paragraph("状态")], block_ids=[a, b, None])
        self.assertEqual(self.read()["version"], 3)

    def test_unchanged_sync_skips_body_history_and_comment_event_bodies(self):
        doc = self.comment()
        row = doc["comments"][0]
        saved = self.op("resolve_document_comment", document=self.key, version=1, comment=row["id"],
                        revision=row["revision"], resolved=True)
        with patch("rdplatform.documents._read", side_effect=AssertionError("unexpected full read")):
            synced = self.sync(comment_revision=saved["comment_revision"])
        self.assertNotIn("document", synced)
        self.assertNotIn("comments", synced)
        self.assertEqual(synced["review"], saved["review"])

    def test_merged_result_revalidated_against_document_size_limit(self):
        full = paragraph("长" * 2000)
        start = self.edit(self.original, blocks=[full] * 19 + [paragraph("部分取消")],
                          block_ids=[None] * 20)
        self.edit(start, block_ids=start["block_ids"] + [None], blocks=start["blocks"] + [paragraph("库存")])
        with self.assertRaises(PlatformError):
            self.edit(start, self.editor, blocks=[full] * 20)
        self.assertEqual(self.read()["version"], 3)

    def test_unrecognised_duplicate_and_malformed_ids_and_versions_rejected(self):
        a, b = self.original["block_ids"]
        other = self.op("save_document", project="P-01", title="另一篇", blocks=[paragraph("引用")], expected_version=0)
        for ids in ([a, a], [a], [a, other["block_ids"][0]], [{}, b], "bad", [True, b]):
            with self.subTest(ids=ids), self.assertRaises(PlatformError):
                self.edit(self.original, block_ids=ids, title="改名")
        for version in (0, True, -1, 2, 10**200):
            with self.assertRaises(PlatformError):
                self.edit(self.original, expected_version=version)
        self.assertEqual(self.read()["version"], 1)

    def test_original_comment_quote_survives_move_change_deletion_without_rebinding(self):
        a, b = self.original["block_ids"]
        first = self.comment(self.editor, block_id=a)
        thread = first["comments"][0]
        self.assertEqual((thread["quote"], thread["anchor"], thread["author"]), ("退券", "current", "研发"))
        moved = self.edit(first, block_ids=[b, a, None], blocks=[paragraph("库存"), paragraph("退券"), paragraph("退券")])
        self.assertEqual(moved["comments"][0]["anchor"], "current")
        changed = self.edit(moved, blocks=[paragraph("库存"), paragraph("过期"), paragraph("退券")])
        self.assertEqual(changed["comments"][0]["anchor"], "changed")
        gone = self.edit(changed, blocks=[paragraph("库存"), paragraph("退券")],
                         block_ids=[b, moved["block_ids"][-1]])
        t = gone["comments"][0]
        self.assertEqual((t["anchor"], t["quote"], t["version"], t["block_id"]), ("deleted", "退券", 1, a))
        self.assertEqual(self.read(version=1)["comments"][0], thread)

    def test_thread_reply_resolve_reopen_and_stale_operations(self):
        first = self.comment()
        row = first["comments"][0]
        self.assertEqual(row["anchor"], "document")
        args = dict(document=self.key, version=1, comment=row["id"], revision=row["revision"])
        reply = self.op("reply_document_comment", self.editor, **args, text="已修改文案")
        row = reply["comments"][0]
        self.assertEqual(row["replies"][0]["author"], self.editor.name)
        with self.assertRaises(PlatformError):
            self.op("resolve_document_comment", **args, resolved=True)
        args["revision"] = row["revision"]
        closed = self.op("resolve_document_comment", **args, resolved=True)
        self.assertTrue(closed["comments"][0]["resolved"])
        args["revision"] = closed["comments"][0]["revision"]
        with self.assertRaises(PlatformError):
            self.op("reply_document_comment", self.editor, **args, text="还有疑问")
        reopened = self.op("resolve_document_comment", self.editor, **args, resolved=False)
        self.assertFalse(reopened["comments"][0]["resolved"])
        self.assertEqual(reopened["version"], 1)
        self.assertEqual(reopened["comment_revision"], 4)
        self.edit(first, title="过期券")
        with self.assertRaises(PlatformError):
            self.comment(version=1)

    def test_thread_scoping_and_input_validation(self):
        for bad in ({"block_id": "unknown"}, {"text": " "}, {"text": "x" * 1001}, {"version": True},
                    {"text": "\ud800"}, {"text": "a\0b"}, {"text": []}, {"block_id": {}}):
            with self.subTest(bad=bad), self.assertRaises(PlatformError):
                self.comment(**bad)
        first = self.comment(text="仅用于本次评审的评论")
        self.assertNotIn("仅用于本次评审的评论", json.dumps(self.platform.view(self.owner), ensure_ascii=False))
        other = self.op("save_document", project="P-01", title="另一篇", blocks=[paragraph("引用")], expected_version=0)
        row = first["comments"][0]
        for key, rev, closed in ((other["id"], 1, True), (self.key, True, True), (self.key, 1, "true")):
            with self.assertRaises(PlatformError):
                self.op("resolve_document_comment", document=key, version=1, comment=row["id"],
                        revision=rev, resolved=closed)
        self.assertFalse(self.read()["comments"][0]["resolved"])

    def test_incremental_sync_presence_expiry_and_revocation(self):
        self.sync(self.editor)
        delta = self.sync()
        self.assertEqual({s["id"] for s in delta["online"]}, {"product", "development"})
        self.assertNotIn("document", delta)
        self.assertNotIn("comments", delta)
        self.assertIn("review", delta)
        self.comment()
        self.assertEqual(self.sync(self.editor)["comments"][0]["text"], "请核对过期券")
        self.assertNotIn("comments", self.sync(comment_revision=1))
        self.edit(self.original, title="部分取消 v2")
        self.assertEqual(self.sync()["document"]["title"], "部分取消 v2")
        self.grant(self.editor, self.repos[:1])
        with self.assertRaises(PlatformError):
            self.sync(self.editor)
        self.assertEqual([p["id"] for p in self.sync()["online"]], ["product"])
        self.grant(self.editor, self.repos)
        self.sync(self.editor)
        with patch("rdplatform.document_collaboration.time", return_value=10**10):
            self.assertEqual([p["id"] for p in self.sync()["online"]], ["product"])

    def test_read_only_and_old_session_cannot_write_or_discover_presence(self):
        self.comment()
        self.assertEqual(len(self.sync(self.reader)["comments"]), 1)
        with self.assertRaises(PlatformError):
            self.comment(self.reader)
        with self.platform.store.transaction(write=False) as db:
            session = maintenance.session_actor(db, self.editor)
        self.op("set_member_status", member=self.editor.identity, status="disabled")
        for try_access in (lambda: self.sync(session), lambda: self.comment(session),
                           lambda: self.edit(self.original, session, title="过期会话"),
                           lambda: self.sync(Actor("产品", "other", "owner", "product"))):
            with self.assertRaises(PlatformError):
                try_access()

    def linked_requirement(self):
        doc = self.original
        key = dict(document=self.key, version=doc["version"])
        result = {"model": "local-qwen", "model_name": "fixture", "tasks": [], "rules": [],
                  "scenarios": [], "questions": [], "usage": {}}
        with patch("rdplatform.document_analysis.analyze", return_value=result):
            analyzed = self.op("analyze_document", **key)
        receipt = dict(**key, digest=analyzed["review"]["digest"], comment_revision=0)
        self.op("approve_document", self.editor, **receipt)
        target = self.op("transfer_document", **receipt)["review"]["target"]
        req = target["requirement"]
        link = self.platform.view(self.owner)["document_links"][req + "/1"]
        self.op("confirm", requirement=req, version=1, document_digest=link["confirmation"])
        return req

    def test_intake_omits_hidden_links_and_stale_previews_cannot_revise_after_regrant(self):
        req = self.linked_requirement()
        intake = dict(project="P-01", title=self.original["title"], source="补充规则")
        full = self.op("preview_requirement_intake", self.editor, **intake)
        self.assertEqual(full["matches"][0]["requirement"], req)
        self.assertIn("-退券", full["matches"][0]["diff"])
        request = dict(**intake, mode="revise", requirement=req, preview=full["proof"])
        self.grant(self.editor, self.repos[:1])
        limited = self.op("preview_requirement_intake", self.editor, **intake)
        self.assertEqual(limited["matches"], [])
        with self.assertRaises(PlatformError):
            self.op("apply_requirement_intake", self.editor, **request)
        self.grant(self.editor, self.repos)
        with self.assertRaises(PlatformError):
            self.op("apply_requirement_intake", self.editor, **request)
        fresh = self.op("preview_requirement_intake", self.editor, **intake)
        request["preview"] = fresh["proof"]
        self.assertEqual(self.op("apply_requirement_intake", self.editor, **request)["version"], 2)

    def test_linked_rules_and_export_follow_scope_without_hiding_unlinked_requirements(self):
        req = self.linked_requirement()
        scope = {"project": "P-01"}
        self.assertIn(req, knowledge.export_html(self.platform, self.reader, scope))
        self.grant(self.reader, self.repos[:1])
        rules = knowledge.query(self.platform, self.reader, scope)["rules"]
        self.assertEqual({r["requirement"] for r in rules}, {"REQ-042"})
        self.assertNotIn(req, knowledge.export_html(self.platform, self.reader, scope))
        for method in (knowledge.query, knowledge.export_html):
            with self.assertRaises(PlatformError) as denied:
                method(self.platform, self.reader, dict(**scope, requirement=req, version=1))
            self.assertEqual(denied.exception.status, 404)
        self.grant(self.reader, self.repos)
        self.assertIn(req, knowledge.export_html(self.platform, self.reader, scope))

    def test_legacy_saved_versions_gain_stable_ids_without_body_changes(self):
        with self.platform.store.transaction() as db:
            db.execute("DELETE FROM document_block_ids")
        old = self.read()
        self.assertEqual(old["block_ids"], self.read()["block_ids"])
        self.assertEqual(old["blocks"], self.original["blocks"])
        self.assertEqual(self.edit(old, title="旧文档重开")["block_ids"], old["block_ids"])
