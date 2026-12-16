import json
import tempfile
import unittest
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


def paragraph(value):
    return {"type": "paragraph", "text": value}


class DocumentMentionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = temporary.name
        self.platform = Platform(self.folder, tracked_repos={})
        self.owner = Actor("产品", "store-demo", "owner", "alice")
        self.editor = Actor("研发", "store-demo", "editor", "bob")
        self.viewer = Actor("读者", "store-demo", "viewer", "carol")
        self.partial = Actor("受限", "store-demo", "editor", "dan")
        self.other = Actor("研发", "other", "owner", "bob")
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.editor, self.viewer,
                                                            self.partial, self.other])
        self.repos = ["store-order", "stock-service", "promotion-service"]
        for actor in (self.viewer, self.editor):
            self.grant(actor, self.repos)
        self.grant(self.partial, self.repos[:1])
        self.doc = self.op("save_document", project="P-01", title="取消规则", expected_version=0,
                           blocks=[paragraph("🧋门店退券🟡规则"), paragraph("退券与退券")])
        self.key = self.doc["id"]
        self.a, self.b = self.doc["block_ids"]
        self.selection = {"start": 4, "end": 8, "quote": "退券🟡"}

    def op(self, action, actor=None, **payload):
        return self.platform.apply(actor or self.owner, action, payload)

    def grant(self, actor, repos):
        self.op("set_access_grant", project="P-01", kind="member", subject=actor.identity, repos=repos)

    def post(self, **options):
        args = dict(document=self.key, version=1, text="@研发 请核对退款条件", mentions=["bob"],
                    block_id=self.a, selection=self.selection)
        return self.op("add_document_comment", **{**args, **options})

    def save(self, doc, ids, *blocks):
        return self.op("save_document", document=self.key, project="P-01", title="修订",
                       expected_version=doc["version"], block_ids=ids, blocks=list(map(paragraph, blocks)))

    def inbox(self, actor=None):
        return self.op("document_notifications", actor or self.editor)

    def test_utf16_quotes_relocated_only_on_the_same_block_and_never_guessed(self):
        initial = self.post()
        original = initial["comments"][0]
        self.assertEqual(original["selection"], self.selection)
        self.assertEqual(original["quote"], "退券🟡")
        self.assertEqual(original["anchor"], "current")
        moved = self.save(initial, [self.b, self.a], "退券🟡", "新增💡🧋门店退券🟡规则")
        self.assertEqual(moved["comments"][0]["selection"], {"start": 8, "end": 12, "quote": "退券🟡"})
        self.assertEqual(moved["comments"][0]["anchor"], "relocated")
        repeated = self.save(moved, [self.b, self.a], "退券🟡", "退券🟡退券🟡")
        self.assertEqual(repeated["comments"][0]["anchor"], "orphan")
        self.assertNotIn("selection", repeated["comments"][0])
        missing = self.save(repeated, [self.b, self.a], "退券🟡", "新规则")
        self.assertEqual(missing["comments"][0]["anchor"], "orphan")
        deleted = self.save(missing, [self.b, None], "退券🟡", "🧋门店退券🟡规则")
        self.assertEqual(deleted["comments"][0]["anchor"], "deleted")
        self.assertEqual(deleted["comments"][0]["quote"], "退券🟡")
        self.assertNotIn("selection", deleted["comments"][0])
        historical = self.op("get_document", document=self.key, version=1)
        self.assertEqual(historical["comments"], [original])
        self.assertEqual(self.inbox()["notifications"][0]["title"], "修订")

    def test_explicit_offsets_distinguish_repeated_text(self):
        second = {"start": 3, "end": 5, "quote": "退券"}
        doc = self.post(block_id=self.b, selection=second)
        self.assertEqual(doc["comments"][0]["selection"], second)
        changed = self.save(doc, [self.b], "退券")
        self.assertEqual(changed["comments"][0]["anchor"], "orphan")

    def test_invalid_stale_or_forged_ranges_never_leave_comments_or_notifications(self):
        for patch_value in ({"start": True}, {"start": 1}, {"end": 7}, {"end": 14}, {"start": -1},
                            {"start": 8}, {"quote": "伪造"}, {"extra": 1}, {"end": 999**20}):
            with self.subTest(patch_value), self.assertRaises(PlatformError):
                self.post(selection={**self.selection, **patch_value})
        for opts in ({"block_id": None}, {"block_id": self.b}, {"selection": None},
                     {"selection": []}, {"selection": {}}, {"version": 2}):
            with self.subTest(opts), self.assertRaises(PlatformError):
                self.post(**opts)
        self.assertEqual(self.op("get_document", document=self.key)["comment_revision"], 0)
        self.assertFalse(self.inbox()["notifications"])

    def test_member_chooser_and_publish_both_check_workspace_role_and_project_access(self):
        members = self.op("document_mention_members", document=self.key)["members"]
        self.assertEqual({m["id"] for m in members}, {"bob", "carol"})
        for actor in (self.viewer, self.other, self.partial):
            with self.assertRaises(PlatformError):
                self.op("document_mention_members", actor, document=self.key)
        self.op("set_member_status", member=self.viewer.identity, status="disabled")
        self.assertEqual(self.op("document_mention_members", document=self.key)["members"],
                         [{"id": "bob", "name": "研发"}])
        for values in (["alice"], ["dan"], ["carol"], ["bob", "bob"], ["bob", "oops"], [True],
                       [{"name": "研发"}], ["bad"] * 21, "bob", None):
            with self.subTest(values), self.assertRaises(PlatformError):
                self.post(mentions=values, text="@研发 @受限 @产品 @读者")
        for msg in ("请核对", "@研发组 请核对"):
            with self.assertRaises(PlatformError):
                self.post(text=msg)
        self.assertEqual(self.op("get_document", document=self.key)["comments"], [])
        self.post(mentions=[])
        self.assertEqual(self.inbox()["document_unread"], 0)

    def test_replies_and_inbox_are_private_persistent_idempotent_and_body_free_on_heartbeat(self):
        doc = self.post(text="@研发 @读者 请核对退款条件", mentions=["bob", "carol"])
        thread = doc["comments"][0]
        self.assertEqual(thread["mentions"], [{"id": "bob", "name": "研发"}, {"id": "carol", "name": "读者"}])
        item = self.inbox()["notifications"][0]
        self.assertEqual((item["document"], item["thread"], item["author"]), (self.key, thread["id"], "产品"))
        self.assertFalse(item["read"])
        for person in (self.owner, self.other, self.partial, self.viewer):
            with self.assertRaises(PlatformError):
                self.op("read_document_notification", person, notification=item["id"])
        self.assertFalse(self.inbox(self.other)["notifications"])
        for actor in (self.editor, self.viewer):
            view = self.platform.view(actor)
            self.assertEqual(view["document_unread"], 1)
            self.assertNotIn("请核对退款条件", json.dumps(view, ensure_ascii=False))
            delta = self.op("sync_document", actor, document=self.key, version=1, comment_revision=1)
            self.assertEqual(delta["document_unread"], 1)
            self.assertNotIn("comments", delta)
            self.assertNotIn("notifications", delta)
        kwargs = dict(document=self.key, version=1, revision=thread["revision"], comment=thread["id"],
                      text="@产品 已确认", mentions=["alice"])
        with self.assertRaises(PlatformError):
            self.op("reply_document_comment", self.editor, selection=self.selection, **kwargs)
        result = self.op("reply_document_comment", self.editor, **kwargs)
        self.assertEqual(result["comments"][0]["replies"][0]["mentions"], [{"id": "alice", "name": "产品"}])
        with self.assertRaises(PlatformError):
            self.op("reply_document_comment", self.editor, **kwargs)
        reply, = self.inbox(self.owner)["notifications"]
        self.assertEqual((reply["thread"], reply["kind"], reply["text"]), (thread["id"], "reply", "@产品 已确认"))
        for _ in range(2):
            read = self.op("read_document_notification", self.editor, notification=item["id"])
            self.assertTrue(read["notifications"][0]["read"])
            self.assertEqual(read["document_unread"], 0)
        self.platform = Platform(self.folder, tracked_repos={})
        self.assertEqual(self.inbox()["document_unread"], 0)
        self.assertEqual(self.inbox(self.viewer)["document_unread"], 1)

    def test_revoked_or_disabled_recipients_cannot_read_or_recover_an_old_grant(self):
        self.post()
        item = self.inbox()["notifications"][0]
        self.grant(self.editor, self.repos[:1])
        self.assertFalse(self.inbox()["notifications"])
        self.assertEqual(self.platform.view(self.editor)["document_unread"], 0)
        with self.assertRaises(PlatformError):
            self.op("read_document_notification", self.editor, notification=item["id"])
        with self.assertRaises(PlatformError):
            self.post()
        self.grant(self.editor, self.repos)
        self.assertFalse(self.inbox()["notifications"])
        self.post()
        self.assertEqual(self.inbox()["document_unread"], 1)
        with self.platform.store.transaction(write=False) as db:
            session = maintenance.session_actor(db, self.editor)
        self.op("set_member_status", member="bob", status="disabled")
        with self.assertRaises(PlatformError):
            self.inbox(session)
        self.op("set_member_status", member="bob", status="active")
        self.assertFalse(self.inbox()["notifications"])

    def test_trash_hides_mail_and_restoring_document_preserves_unread_state(self):
        self.post()
        item = self.inbox()["notifications"][0]
        self.op("trash_document", document=self.key, proof=self.op("get_document_library")["proof"])
        self.assertFalse(self.inbox()["notifications"])
        self.assertEqual(self.platform.view(self.editor)["document_unread"], 0)
        with self.assertRaises(PlatformError):
            self.op("read_document_notification", self.editor, notification=item["id"])
        self.op("restore_document", document=self.key, proof=self.op("get_document_library")["proof"])
        self.assertEqual(self.inbox()["notifications"], [item])

    def test_failed_delivery_rolls_back_comment_event(self):
        with patch("rdplatform.document_mentions.deliver", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.post()
        self.assertEqual(self.op("get_document", document=self.key)["comment_revision"], 0)
        self.assertFalse(self.inbox()["notifications"])
