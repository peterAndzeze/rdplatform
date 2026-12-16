"""Idempotency of an existing editor's uncertain save, including concurrent retries."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError, REPOS
from rdplatform.platform import Platform


class SaveReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.p = Platform(temp.name, tracked_repos={})
        self.owner = Actor("林岚", "store-demo", "owner", "lead")
        self.other = Actor("季明", "store-demo", "editor", "dev")
        maintenance.register_bootstrap(self.p.store, [self.owner, self.other])
        self.grant(list(REPOS))
        doc = self.p.apply(self.owner, "save_document", dict(project="P-01", expected_version=0, title="订单",
                         blocks=[{"type": "paragraph", "text": "确认"}]))
        self.key = doc["id"]
        self.payload = dict(document=self.key, project="P-01", title=doc["title"], expected_version=1,
                            source=None, coedit=True, mutation_id=str(uuid4()), edit_token=self.read()["edit_token"],
                            blocks=[*doc["blocks"], {"type":"paragraph", "text":"释放库存"}],
                            block_ids=[doc["block_ids"][0], None])

    def grant(self, repos):
        self.p.apply(self.owner, "set_access_grant", dict(project="P-01", kind="member", subject="dev", repos=repos))

    def read(self, actor=None):
        return self.p.apply(actor or self.other, "get_document", dict(document=self.key))

    def publish(self, **changes):
        return self.p.apply(self.other, "save_document", {**self.payload, **changes})

    def test_racing_requests_allocate_one_revision_and_one_block(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda i: self.publish(document_proof=str(i)), range(4)))
        self.assertEqual({r["version"] for r in results}, {2})
        self.assertEqual(len({r["block_ids"][1] for r in results}), 1)
        self.assertEqual(self.read()["version"], 2)
        self.assertEqual(sum(bool(r.get("replayed")) for r in results), 3)

    def test_lost_reply_replays_original_receipt_after_another_author_writes(self):
        saved = self.publish()
        other = self.read(self.owner)
        latest = self.p.apply(self.owner, "save_document", dict(project="P-01", expected_version=2,
            document=self.key, blocks=[*other["blocks"], {"type":"paragraph","text":"解绑"}],
            block_ids=[*other["block_ids"],None], title="修订"))
        replay = self.publish()
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["version"], 2)
        self.assertEqual(replay["latest"], 3)
        self.assertEqual(replay["block_ids"], saved["block_ids"])
        self.assertEqual(self.read()["blocks"], latest["blocks"])

    def test_operation_id_is_bound_to_content_and_auth(self):
        self.publish()
        for options in [{"title":"替换"}, {"edit_token":None}, {"mutation_id":[]}, {"mutation_id":"bad"}]:
            with self.assertRaises(PlatformError):
                self.publish(**options)
        self.grant([])
        with self.assertRaises(PlatformError):
            self.publish()
        self.grant(list(REPOS))
        with self.assertRaises(PlatformError):
            self.publish()
        self.assertEqual(self.read()["version"], 2)

    def test_failed_payload_never_reserves_a_receipt(self):
        with self.assertRaises(PlatformError):
            self.publish(blocks=[])
        self.assertEqual(self.publish()["version"],2)
