"""Block-aware three-way merge, anchored discussion and expiring document presence."""
import json
import re
from time import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from . import access, document_blocks, maintenance
from .domain import PlatformError, now, text

SYNC = "sync_document"
ADD = "add_document_comment"
REPLY = "reply_document_comment"
RESOLVE = "resolve_document_comment"
ACTIONS = {SYNC, ADD, REPLY, RESOLVE}
PRESENCE_SECONDS = 20


def initialize(db):
    # Existing revisions stay immutable, including their original JSON shape for exports.
    db.execute("""CREATE TABLE IF NOT EXISTS document_block_ids (
        workspace TEXT, id TEXT, version INTEGER, ids TEXT NOT NULL,
        PRIMARY KEY(workspace,id,version))""")
    db.execute("""CREATE TABLE IF NOT EXISTS document_comment_events (
        workspace TEXT, id TEXT, seq INTEGER, thread TEXT, version INTEGER,
        author TEXT, author_name TEXT, created_at TEXT, kind TEXT, details TEXT,
        PRIMARY KEY(workspace,id,seq))""")
    db.execute("""CREATE TABLE IF NOT EXISTS document_presence (
        workspace TEXT, id TEXT, principal TEXT, seen INTEGER, membership INTEGER, generation INTEGER,
        PRIMARY KEY(workspace,id,principal))""")


def block_ids(db, key, count):
    row = db.execute("SELECT ids FROM document_block_ids WHERE workspace=? AND id=? AND version=?", key).fetchone()
    if row:
        return json.loads(row[0])
    # Legacy rows can be opened concurrently or in a read-only transaction.
    return [uuid5(NAMESPACE_URL, json.dumps([*key, i])).hex for i in range(count)]


def _ids(payload, base):
    blocks = payload["blocks"]
    if "block_ids" not in payload:
        if base and blocks == base["blocks"]:
            return base["block_ids"]
        # A legacy client gives no reliable mapping after a structural edit.
        return [uuid4().hex for _ in blocks]
    ids = payload["block_ids"]
    available = set(base["block_ids"]) if base else set()
    if not isinstance(ids, list) or len(ids) != len(blocks):
        raise PlatformError("内容块标识数量不匹配", 400)
    result = []
    for identifier in ids:
        if identifier is None:
            identifier = uuid4().hex
        elif not isinstance(identifier, str) or identifier not in available:
            raise PlatformError("内容块标识重复或不属于原始版本", 400)
        else:
            available.remove(identifier)
        result.append(identifier)
    return result


def _choose(original, mine, theirs):
    if mine == original:
        return theirs
    if theirs == original or mine == theirs:
        return mine
    raise PlatformError("文档已更新，双方修改了同一内容或段落顺序，请核对两个版本后保存", 409)


def _merge_order(original, mine, theirs):
    if mine == original or theirs == original or mine == theirs:
        return _choose(original, mine, theirs)

    # Concurrent insertions into distinct gaps are unambiguous when both sides
    # preserve relative order. Never guess where to place a block after a move.
    surviving = set(original) & set(mine) & set(theirs)
    original_ids = set(original)
    additions = {}
    for order in (mine, theirs):
        retained = [key for key in order if key in original_ids]
        if retained != [key for key in original if key in order]:
            raise PlatformError("文档已更新，段落顺序有冲突，请核对两个版本后保存", 409)
        incoming = {}
        left = None
        for key in order:
            if key in original_ids:
                left = key
            else:
                if left in additions or (left is not None and left not in surviving):
                    raise PlatformError("文档已更新，新增位置有冲突，请核对两个版本后保存", 409)
                incoming.setdefault(left, []).append(key)
        additions.update(incoming)
    merged = additions.get(None, [])
    for key in original:
        if key in surviving:
            merged.append(key)
            merged.extend(additions.get(key, ()))
    if not merged:
        raise PlatformError("文档已更新，双方删除了不同段落，请至少保留一个段落", 409)
    return merged


def working_copy(payload, title, base=None, latest=None):
    """Merge independently edited blocks by identity, never by their current index or text."""
    ids = _ids(payload, base)
    if base is latest:
        return title, payload["blocks"], ids
    title = _choose(base["title"], title, latest["title"])
    order = _merge_order(base["block_ids"], ids, latest["block_ids"])
    before = dict(zip(base["block_ids"], base["blocks"]))
    mine = dict(zip(ids, payload["blocks"]))
    theirs = dict(zip(latest["block_ids"], latest["blocks"]))
    # Also compare removed blocks; discarding a concurrent edit is a conflict.
    result = {key: _choose(before.get(key), mine.get(key), theirs.get(key))
              for key in before.keys() | mine.keys() | theirs.keys()}
    return title, [result[key] for key in order], order


def discussion(db, key, doc):
    """Replay events up to the selected revision; never attach a quote to a replacement block."""
    blocks = dict(zip(doc["block_ids"], doc["blocks"]))
    events = db.execute("""SELECT seq,thread,version,author,author_name,created_at,kind,details
                           FROM document_comment_events WHERE workspace=? AND id=? AND version<=? ORDER BY seq""",
                        (*key, doc["version"]))
    threads = {}
    seq = 0
    for seq, thread, version, author, name, at, kind, details in events:
        info = {"author": name, "author_id": author, "at": at, "version": version}
        value = json.loads(details)
        if kind == "add":
            identifier, source = value["block_id"], value["block"]
            if identifier is None:
                anchor = "document"
            elif identifier not in blocks:
                anchor = "deleted"
            else:
                anchor = "current" if blocks[identifier] == source else "changed"
            threads[thread] = {**info, "id": thread, "block_id": identifier, "anchor": anchor,
                               "quote": document_blocks.description(source) if source else "", "text": value["text"],
                               "resolved": False, "replies": []}
        elif kind == "reply":
            threads[thread]["replies"].append({**info, "text": value["text"]})
        else:
            threads[thread].update(resolved=kind == "resolve", decision=info)
        threads[thread]["revision"] = seq
    return {"comment_revision": seq, "comments": list(threads.values())}


def comment(db, actor, doc, action, payload):
    version = payload.get("version")
    if type(version) is not int or version != doc["version"]:
        raise PlatformError("文档已更新，请核对最新内容后再处理评论", 409)
    details = {}
    if action in (ADD, REPLY):
        message = text(payload, "text", 1000)
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", message):
            raise PlatformError("评论包含无效字符", 400)
        details["text"] = message
    if action == ADD:
        identifier = payload.get("block_id")
        ids = doc["block_ids"]
        if identifier is not None and identifier not in ids:
            raise PlatformError("评论指向的段落不属于当前版本", 400)
        details.update(block_id=identifier, block=doc["blocks"][ids.index(identifier)] if identifier else None)
        kind, thread = "add", uuid4().hex
    else:
        thread = text(payload, "comment", 64)
        row = next((item for item in doc["comments"] if item["id"] == thread), None)
        if not row:
            raise PlatformError("当前文档中找不到此评论", 404)
        if type(payload.get("revision")) is not int or payload["revision"] != row["revision"]:
            raise PlatformError("这条评论已有更新，请核对后再操作", 409)
        if action == REPLY:
            if row["resolved"]:
                raise PlatformError("这条评论已解决，请先重新打开", 409)
            kind = "reply"
        else:
            if type(payload.get("resolved")) is not bool or payload["resolved"] == row["resolved"]:
                raise PlatformError("请选择有效的评论处理状态", 400)
            kind = "resolve" if payload["resolved"] else "reopen"
    db.execute("INSERT INTO document_comment_events VALUES(?,?,?,?,?,?,?,?,?,?)",
               (actor.workspace, doc["id"], doc["comment_revision"] + 1, thread, version, actor.identity,
                actor.name, now(), kind, json.dumps(details, ensure_ascii=False)))


def _presence(db, state, actor, doc):
    key = actor.workspace, doc["id"]
    project = doc["project"]
    repos = access.project_repositories(state["projects"][project])
    stamp = int(time())
    db.execute("DELETE FROM document_presence WHERE workspace=? AND id=? AND seen<=?",
               (*key, stamp - PRESENCE_SECONDS))
    current = access.subject(db, state, actor, project)
    db.execute("INSERT OR REPLACE INTO document_presence VALUES(?,?,?,?,?,?)",
               (*key, actor.identity, stamp, current["membership_revision"], current["generation"]))
    online = [{"id": actor.identity, "name": actor.name}]
    rows = db.execute("""SELECT principal,membership,generation FROM document_presence
                         WHERE workspace=? AND id=? AND principal<>? ORDER BY principal""", (*key, actor.identity))
    for principal, revision, generation in rows:
        # Do not advertise identities after revocation, even during the heartbeat window.
        member = maintenance._actor(actor.workspace, maintenance._member(db, actor.workspace, principal))
        if (member and maintenance.authorization_revision(db, actor.workspace, principal) == revision
                and access.grant_generation(state, project, "member", principal) == generation
                and access.allowed(state, member, project, repos=repos)):
            online.append({"id": principal, "name": member.name})
    return online


def sync(db, state, actor, head, payload, read):
    from . import document_review

    key = actor.workspace, head["id"]
    version, revision = payload.get("version"), payload.get("comment_revision", 0)
    if type(version) is not int or type(revision) is not int or min(version, revision) < 0:
        raise PlatformError("请提供文档与评论版本", 400)
    latest, = db.execute("SELECT coalesce(max(seq),0) FROM document_comment_events WHERE workspace=? AND id=?", key).fetchone()
    result = {"version": head["version"], "comment_revision": latest, "online": _presence(db, state, actor, head)}
    if version != head["version"] or revision != latest:
        doc = read(db, state, actor, head["id"])
        if version != doc["version"]:
            result["document"] = doc
        if revision != latest:
            result["comments"] = doc["comments"]
        result["review"] = doc["review"]
    else:
        # No body, history, quotes or messages needed on an unchanged poll.
        statuses = db.execute("""SELECT thread,kind FROM document_comment_events
                                 WHERE workspace=? AND id=? AND kind<>'reply' ORDER BY seq""", key)
        head.update(comment_revision=latest, comments=[{"resolved": value == "resolve"}
                                                       for value in dict(statuses).values()])
        result["review"] = document_review.view(db, state, actor, head)
    return result
