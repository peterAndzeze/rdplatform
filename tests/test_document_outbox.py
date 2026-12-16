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

    def create_args(self):
        return dict(project="P-01", title="离线新建", expected_version=0, source=None, coedit=False,
                    blocks=[{"type":"paragraph", "text":"只创建一次"}], mutation_id=str(uuid4()),
                    create_token=self.p.view(self.other)["document_create_tokens"]["P-01"])

    def test_racing_create_and_lost_response_use_one_document(self):
        args = self.create_args()
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda i: self.p.apply(self.other, "save_document", dict(args, document_proof=str(i))), range(5)))
        self.assertEqual(len({row["id"] for row in results}), 1)
        self.assertEqual(sum(bool(row.get("replayed")) for row in results), 4)
        self.assertEqual(len(self.p.view(self.other)["documents"]), 2)
        first = results[0]
        self.p.apply(self.owner, "save_document", dict(project="P-01", document=first["id"], title="最新", expected_version=1,
            blocks=first["blocks"], block_ids=first["block_ids"]))
        replay = self.p.apply(self.other, "save_document", args)
        self.assertEqual((replay["id"], replay["title"], replay["version"], replay["latest"]),
                         (first["id"], "离线新建", 1, 2))
        for change in ({"title":"另一篇"}, {"create_token":None}, {"project":"bad"}):
            with self.assertRaises(PlatformError):
                self.p.apply(self.other, "save_document", dict(args, **change))

    def test_regrant_blocks_stale_creation_upload_and_receipt(self):
        from tests.test_document_images import data, png
        args = self.create_args()
        first = self.p.apply(self.other, "save_document", args)
        image = dict(project="P-01", data=data(png()), create_token=args["create_token"])
        uploaded = self.p.apply(self.other, "upload_document_image", image)
        existing = dict(project="P-01", data=data(png()), document=first["id"], edit_token=first["edit_token"])
        self.assertEqual(uploaded, self.p.apply(self.other, "upload_document_image", existing))
        self.grant([])
        self.grant(list(REPOS))
        for body in [image, existing, dict(existing, edit_token=None), dict(image, document=first["id"])]:
            with self.assertRaises(PlatformError):
                self.p.apply(self.other, "upload_document_image", body)
        for body in [args, dict(args, mutation_id=str(uuid4()))]:
            with self.assertRaises(PlatformError):
                self.p.apply(self.other, "save_document", body)
        self.assertNotEqual(self.create_args()["create_token"], args["create_token"])
        self.assertEqual(len(self.p.view(self.other)["documents"]), 2)
