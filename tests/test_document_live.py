"""Two authorized writers working from one saved version."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError, REPOS
from rdplatform.platform import Platform


def line(text, **options):
    return {"type": "paragraph", "text": text, **options}


class LiveDocumentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.p = Platform(directory.name, tracked_repos={})
        self.a = Actor("产品", "store-demo", "owner", "a")
        self.b = Actor("研发", "store-demo", "editor", "b")
        maintenance.register_bootstrap(self.p.store, [self.a, self.b])
        self.grant(list(REPOS))
        self.initial = self.p.apply(self.a, "save_document", dict(
            project="P-01", expected_version=0, title="部分取消", blocks=[line("订单退券，库存释放")]))

    def grant(self, repos):
        self.p.apply(self.a, "set_access_grant", dict(project="P-01", kind="member", subject="b", repos=repos))

    def change(self, user, block, base=None, live=True):
        base = base or self.initial
        return self.p.apply(user, "save_document", dict(
            document=base["id"], project="P-01", expected_version=base["version"], title=base["title"],
            blocks=[block], block_ids=base["block_ids"], coedit=live))

    def sync(self, user, **opts):
        return self.p.apply(user, "sync_document", dict(document=self.initial["id"], version=1, **opts))

    def test_concurrent_changes_inside_one_block_and_immutable_history(self):
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(self.change, user, line(text)) for user, text in [
                (self.a, "门店订单退券，库存释放"), (self.b, "订单退券，按行库存释放")]]
        first, second = sorted((f.result() for f in results), key=lambda d: d["version"])
        self.assertEqual(second["version"], 3)
        self.assertEqual(second["blocks"], [line("门店订单退券，按行库存释放")])
        self.assertEqual(second["block_ids"], self.initial["block_ids"])
        self.assertEqual(self.sync(self.b)["document"]["blocks"], second["blocks"])
        for version in (self.initial, first):
            old = self.p.apply(self.a, "get_document", dict(document=version["id"], version=version["version"]))
            self.assertEqual(old["blocks"], version["blocks"])

    def test_simultaneous_insert_into_same_gap_and_exact_replay(self):
        first = self.change(self.a, line("订单先退券，库存释放"))
        self.assertEqual(self.change(self.b, first["blocks"][0])["version"], 2)
        self.assertEqual(self.change(self.b, line("订单再退券，库存释放"))["blocks"], [line("订单先再退券，库存释放")])

    def test_disjoint_replacements_and_interior_deletion(self):
        self.change(self.a, line("订单，库存释放"))
        changed = self.change(self.b, line("订单退券，库存归还"))
        self.assertEqual(changed["blocks"], [line("订单，库存归还")])

    def test_overlap_and_legacy_writes_require_review(self):
        self.change(self.a, line("订单解绑，库存释放"))
        for text, live in [("订单作废，库存释放", True), ("订单退券，库存释放完毕", False)]:
            with self.assertRaises(PlatformError) as clash:
                self.change(self.b, line(text), live=live)
            self.assertEqual(clash.exception.status, 409)
        self.assertEqual(self.sync(self.b)["document"]["version"], 2)

    def test_unicode_and_formatting_use_utf16_boundaries(self):
        self.change(self.a, line("🧾订单退券，库存释放"))
        updated = self.change(self.b, line("订单退券，库存释放", marks=[dict(kind="bold", start=2, end=4)]))
        self.assertEqual(updated["blocks"], [line("🧾订单退券，库存释放", marks=[dict(kind="bold", start=4, end=6)])])

    def test_merge_cannot_exceed_block_size(self):
        self.change(self.a, line("首"*1200+"订单退券，库存释放"))
        with self.assertRaises(PlatformError):
            self.change(self.b, line("订单退券，库存释放"+"尾"*1200))
        self.assertEqual(self.sync(self.a)["version"], 2)

    def test_cursor_only_returned_to_current_members_for_exact_version(self):
        caret = dict(block_id=self.initial["block_ids"][0], start=1, end=3)
        self.sync(self.b, cursor=caret)
        delta = self.sync(self.a)
        self.assertEqual(delta["online"][1]["cursor"], caret)
        self.assertNotIn("document", delta)
        with patch("rdplatform.document_collaboration.time", return_value=10**10):
            self.assertEqual(len(self.sync(self.a)["online"]), 1)
        self.sync(self.b, cursor=caret)
        self.grant([])
        self.assertEqual(len(self.sync(self.a)["online"]), 1)
        self.grant(list(REPOS))
        self.assertEqual(len(self.sync(self.a)["online"]), 1)
        self.sync(self.b, cursor=caret)
        self.change(self.a, line("更新"))
        self.assertNotIn("cursor", self.sync(self.a)["online"][1])

    def test_cursor_rejects_untrusted_fields(self):
        good = dict(block_id=self.initial["block_ids"][0], start=0, end=1)
        for bad in [{}, dict(good, name="冒名"), dict(good, block_id="未知"), dict(good, start=-1),
                    dict(good, end=5000), dict(good, start=True)]:
            with self.assertRaises(PlatformError):
                self.sync(self.b, cursor=bad)
        self.assertEqual(len(self.sync(self.a)["online"]), 1)
