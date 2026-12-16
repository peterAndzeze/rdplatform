"""Images are immutable native document assets, scoped to the owning project."""
import base64
import json
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from rdplatform import document_blocks, maintenance
from rdplatform.domain import Actor, PlatformError, REPOS
from rdplatform.platform import Platform


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width=1, height=1, pixels=b"\0\1\2\3\4", extra=b""):
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + extra
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def data(raw):
    return base64.b64encode(raw).decode("ascii")


class DocumentImageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.platform = Platform(tmp.name, tracked_repos={})
        self.owner = Actor("产品", "store-demo", "owner", "product")
        self.editor = Actor("研发", "store-demo", "editor", "developer")
        self.viewer = Actor("观察者", "store-demo", "viewer", "observer")
        self.other = Actor("其他", "other", "owner", "product")
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.viewer, self.editor, self.other])
        self.grant(self.editor)
        self.grant(self.viewer)

    def op(self, action, actor=None, **payload):
        return self.platform.apply(actor or self.owner, action, payload)

    def grant(self, user, repos=REPOS):
        self.op("set_access_grant", project="P-01", kind="member", subject=user.identity, repos=list(repos))

    def upload(self, user=None, body=None):
        return self.op("upload_document_image", user, project="P-01", data=data(png()) if body is None else body)

    def get(self, row, actor=None, project="P-01"):
        return self.op("get_document_image", actor, project=project, image=row["image"])

    def save(self, blocks, actor=None, project="P-01", doc=None):
        args = {"title": "过期券规则", "project": project, "expected_version": 0, "blocks": blocks}
        if doc:
            args.update(document=doc["id"], expected_version=doc["version"], block_ids=doc["block_ids"])
        return self.op("save_document", actor, **args)

    def test_staged_private_deduplicated_metadata_removed_and_historical_access(self):
        row = self.upload(self.editor, data(png(extra=chunk(b"tEXt", b"comment\x00private"))))
        self.assertEqual(row, self.upload(self.editor))
        self.assertEqual(self.get(row, self.editor)["data"], data(png()))
        with self.assertRaises(PlatformError):
            self.get(row)
        with self.assertRaises(PlatformError):
            self.save([row])
        doc = self.save([row], self.editor)
        self.assertEqual(doc["blocks"], [row])
        self.assertEqual(self.get(row, self.viewer)["data"], data(png()))
        self.save([{"type": "paragraph", "text": "后续版本移除图片"}], self.editor, doc=doc)
        historical = self.op("get_document", self.viewer, document=doc["id"], version=1)
        self.assertEqual(self.get(historical["blocks"][0], self.viewer)["data"], data(png()))
        self.assertNotIn(row["image"], json.dumps(self.platform.view(self.viewer)))
        self.assertNotIn(data(png()), json.dumps(historical))

    def test_unauthorized_read_upload_and_attach_fail_after_revoke(self):
        row = self.upload()
        self.save([row])
        with self.assertRaises(PlatformError):
            self.upload(self.viewer)
        with self.platform.store.transaction(write=False) as db:
            session = maintenance.session_actor(db, self.editor)
        self.grant(self.editor, REPOS[:1])
        for action in (lambda: self.get(row, session), lambda: self.upload(session), lambda: self.save([row], session)):
            with self.assertRaises(PlatformError):
                action()
        self.op("set_member_status", member=self.editor.identity, status="disabled")
        with self.assertRaises(PlatformError):
            self.upload(session)

    def test_other_workspace_and_project_cannot_access_or_attach_foreign_ids(self):
        row = self.upload()
        self.save([row])
        other = self.op("create_project", name="订单外部", mode="existing", repos="archive")["id"]
        for actor, project in ((self.owner, other), (self.other, "P-01")):
            with self.assertRaises(PlatformError):
                self.get(row, actor, project)
            with self.assertRaises(PlatformError):
                self.save([row], actor, project)

    def test_stale_merge_cannot_link_invalid_id_or_publish_another_upload(self):
        row = self.upload()
        body = {"type": "paragraph", "text": "订单"}
        doc = self.save([row, body])
        self.save([row, dict(body, text="库存")], self.editor, doc=doc)
        staged = self.upload(self.editor)
        with self.assertRaises(PlatformError):
            self.save([staged, body], doc=doc)
        with self.assertRaises(PlatformError):
            self.save([dict(row, image="IMG-" + "0"*32), body], doc=doc)
        merged = self.save([dict(row, width=50), body], doc=doc)
        self.assertTrue(merged["merged"])
        self.assertEqual(merged["blocks"], [dict(row, width=50), dict(body, text="库存")])

    def test_image_data_schema_limits_and_caption_only_description(self):
        row = self.upload()
        captioned = dict(row, text="首次受理时间")
        self.assertEqual(document_blocks.description(captioned), "首次受理时间")
        self.assertNotIn(row["image"], document_blocks.description(row))
        for fields in (dict(width=1), dict(width=101), dict(width=True), dict(image=[]),
                       dict(image="https://example.org/img"), dict(data=data(png())), dict(text="标题\n正文")):
            with self.subTest(fields=fields), self.assertRaises(PlatformError):
                self.save([{**row, **fields}])
        with self.assertRaises(PlatformError):
            self.save([row]*21)

    def test_bad_bytes_and_bounded_decompression(self):
        for invalid in ("broken", None, ["fake"], "X"*1_410_000, data(b"<svg/>"), data(b"example"),
                        data(png(2049)), data(png(height=0)), data(png()[:-1]), data(png()+b"<html>"),
                        data(png(pixels=b"\xff\1\2\3\4")), data(png(pixels=b"\0"*2_000_000)),
                        data(png(extra=chunk(b"IHDR", b""))), data(png()[:-2]+b"aa")):
            with self.assertRaises(PlatformError) as raised:
                self.upload(body=invalid if invalid is not None else {})
            self.assertEqual(raised.exception.status, 400)

    def test_abandoned_upload_pruned_without_touching_saved_images(self):
        kept = self.upload()
        self.save([kept])
        stale = self.upload(body=data(png(pixels=b"\0\0\0\0\0")))
        with patch("rdplatform.document_images.time", return_value=10**10):
            self.assertEqual(self.upload(), kept)
        self.get(kept)
        with self.assertRaises(PlatformError):
            self.get(stale)
