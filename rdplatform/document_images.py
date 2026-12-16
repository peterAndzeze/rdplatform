"""Project-local raster images. Revisions contain opaque references, never image data."""
import base64
from hashlib import sha256
import re
import struct
from time import time
from uuid import uuid4
import zlib

from .domain import PlatformError


UPLOAD = "upload_document_image"
GET = "get_document_image"
MAX_BYTES = 1_048_576
IMAGE_ID = re.compile(r"IMG-[0-9A-F]{32}")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS document_images (
        workspace TEXT, project TEXT, id TEXT, owner TEXT NOT NULL, digest TEXT NOT NULL,
        png BLOB NOT NULL, staged_at INTEGER, PRIMARY KEY(workspace,project,id),
        UNIQUE(workspace,project,owner,digest))""")


def validate(block):
    if (not isinstance(block, dict) or set(block) != {"type", "text", "image", "width"}
            or block["type"] != "image" or not isinstance(block["image"], str)
            or not IMAGE_ID.fullmatch(block["image"]) or type(block["width"]) is not int
            or not 25 <= block["width"] <= 100 or not isinstance(block["text"], str)
            or len(block["text"]) > 2000 or re.search(r"[\x00-\x1f\x7f\x85\u2028\u2029\ud800-\udfff]", block["text"])):
        raise PlatformError("请核对插图、图注和图片宽度", 400)


def description(block):
    return block["text"].strip() or "（图片未填写图注）"


def _png(data):
    """Accept only bounded 8-bit, non-interlaced RGB(A) canvas output. Drop metadata."""
    if not isinstance(data, str) or len(data) > (MAX_BYTES + 2) // 3 * 4:
        raise ValueError
    raw = base64.b64decode(data, validate=True)
    if len(raw) > MAX_BYTES or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError
    result = bytearray(raw[:8])
    encoded = bytearray()
    pos = 8
    stride = height = 0
    while pos + 12 <= len(raw):
        length, kind = struct.unpack_from(">I4s", raw, pos)
        end = pos + 12 + length
        if end > len(raw) or zlib.crc32(raw[pos+4:end-4]) != int.from_bytes(raw[end-4:end], "big"):
            raise ValueError
        body = raw[pos+8:end-4]
        if pos == 8:
            if kind != b"IHDR" or length != 13:
                raise ValueError
            width, height, depth, color, comp, filt, interlace = struct.unpack(">IIBBBBB", body)
            if (not 0 < width <= 2048 or not 0 < height <= 2048 or depth != 8
                    or color not in (2, 6) or comp or filt or interlace):
                raise ValueError
            stride = 1 + width * (4 if color == 6 else 3)
        elif kind == b"IDAT":
            encoded.extend(body)
        elif kind == b"IEND":
            if length or end != len(raw):
                raise ValueError
            decoder = zlib.decompressobj()
            pixels = decoder.decompress(encoded, height * stride + 1)
            if (len(pixels) != height * stride or not decoder.eof or decoder.unused_data
                    or decoder.unconsumed_tail or any(x > 4 for x in pixels[::stride])):
                raise ValueError
            return bytes(result) + raw[pos:end]
        elif kind in {b"sRGB", b"gAMA", b"cHRM", b"pHYs", b"iCCP", b"cICP", b"tEXt"}:
            pos = end
            continue
        else:
            raise ValueError
        result.extend(raw[pos:end])
        pos = end
    raise ValueError


def upload(db, actor, payload):
    if set(payload) != {"project", "data"}:
        raise PlatformError("请提供项目和本地图片", 400)
    try:
        png = _png(payload["data"])
    except (ValueError, zlib.error):
        raise PlatformError("图片格式无效或超限，请在编辑器中重新插入", 400) from None
    project = payload["project"]
    key = actor.workspace, project, actor.identity
    digest = sha256(png).hexdigest()
    stamp = int(time())
    # Discard abandoned uploads only. Saved images are retained for every historical revision.
    db.execute("DELETE FROM document_images WHERE workspace=? AND project=? AND owner=? AND staged_at<?",
               (*key, stamp - 7 * 86400))
    db.execute("""INSERT INTO document_images VALUES (?,?,?,?,?,?,?)
                  ON CONFLICT(workspace,project,owner,digest) DO UPDATE SET staged_at=excluded.staged_at
                  WHERE document_images.staged_at IS NOT NULL""",
               (actor.workspace, project, "IMG-" + uuid4().hex.upper(), actor.identity, digest, png, stamp))
    identifier, = db.execute("SELECT id FROM document_images WHERE workspace=? AND project=? AND owner=? AND digest=?",
                             (*key, digest)).fetchone()
    return {"type": "image", "image": identifier, "text": "", "width": 100}


def get(db, actor, payload):
    identifier = payload.get("image")
    if set(payload) != {"project", "image"} or not isinstance(identifier, str) or not IMAGE_ID.fullmatch(identifier):
        raise PlatformError("请选择有效的图片", 400)
    row = db.execute("""SELECT png FROM document_images WHERE workspace=? AND project=? AND id=?
                        AND (owner=? OR staged_at IS NULL)""",
                     (actor.workspace, payload["project"], identifier, actor.identity)).fetchone()
    if not row:
        raise PlatformError("图片不存在或超出授权范围", 404)
    return {"image": identifier, "data": base64.b64encode(row[0]).decode("ascii")}


def attach(db, actor, project, blocks):
    """Publish references in the same transaction as the final (possibly merged) revision."""
    for identifier in {b["image"] for b in blocks if b["type"] == "image"}:
        key = actor.workspace, project, identifier
        row = db.execute("""SELECT staged_at FROM document_images
                            WHERE workspace=? AND project=? AND id=? AND (owner=? OR staged_at IS NULL)""",
                         (*key, actor.identity)).fetchone()
        if not row:
            raise PlatformError("图片不可用，请在当前项目重新插入图片", 404)
        if row[0] is not None:
            db.execute("UPDATE document_images SET staged_at=NULL WHERE workspace=? AND project=? AND id=?", key)
