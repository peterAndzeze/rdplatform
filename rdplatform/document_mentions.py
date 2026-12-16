"""Text anchors and private, workspace-scoped notifications for native document comments."""
import json
import re
from uuid import uuid4

from . import access, document_blocks, maintenance
from .domain import PlatformError, now

MEMBERS = "document_mention_members"
LIST = "document_notifications"
READ = "read_document_notification"
ACTIONS = {MEMBERS, LIST, READ}


def initialize(db):
    # Reference the immutable comment event. Never copy its contents into workspace state.
    db.execute("""CREATE TABLE IF NOT EXISTS document_notifications (
        workspace TEXT NOT NULL, recipient TEXT NOT NULL, notification TEXT NOT NULL,
        id TEXT NOT NULL, seq INTEGER NOT NULL, membership INTEGER NOT NULL, generation INTEGER NOT NULL,
        read_at TEXT, PRIMARY KEY(workspace,recipient,notification),
        UNIQUE(workspace,recipient,id,seq))""")
    db.execute("""CREATE INDEX IF NOT EXISTS document_unread
                  ON document_notifications(workspace,recipient,membership,read_at,id,generation)""")


def _units(value):
    # Match DOM ranges and persisted rich-text marks, including supplementary characters.
    return len(value.encode("utf-16-le")) // 2


def _validate(block, selection):
    if (block and block["type"] in document_blocks.TEXT_TYPES and isinstance(selection, dict)
            and set(selection) == {"start", "end", "quote"}):
        start, end, quote = selection["start"], selection["end"], selection["quote"]
        data = block["text"].encode("utf-16-le")
        if (type(start) is int and type(end) is int and 0 <= start < end <= len(data) // 2
                and isinstance(quote, str) and quote.strip()):
            try:
                if data[2 * start:2 * end].decode("utf-16-le") == quote:
                    return
            except UnicodeDecodeError:
                pass
    raise PlatformError("选区与原文不符，请重新选择完整的文字", 400)


def locate(thread, details, block):
    """Preserve the exact original quote. Never search replacement blocks or guess among repeats."""
    selection = details.get("selection")
    if not selection:
        return
    thread["quote"] = quote = selection["quote"]
    if not block:
        return  # The enclosing block has already been marked deleted.
    old, current = details["block"]["text"], block.get("text", "")
    if block["type"] not in document_blocks.TEXT_TYPES:
        thread["anchor"] = "orphan"
    elif current == old:
        thread.update(anchor="current", selection=selection)
    elif (old.find(quote) == old.rfind(quote) and current.find(quote) >= 0
          and current.find(quote) == current.rfind(quote)):
        start = _units(current[:current.index(quote)])
        thread.update(anchor="relocated", selection={"start": start, "end": start + _units(quote), "quote": quote})
    else:
        thread["anchor"] = "orphan"


def _allowed(state, actor, project):
    item = state["projects"].get(project)
    return item and access.allowed(state, actor, project, repos=access.project_repositories(item))


def _members(db, state, actor, project):
    rows = db.execute("""SELECT principal,name,role,enabled,available FROM workspace_members
                         WHERE workspace=? AND principal<>? AND enabled=1 AND available=1
                         ORDER BY name, principal""", (actor.workspace, actor.identity))
    for row in rows:
        person = maintenance._actor(actor.workspace, row)
        if _allowed(state, person, project):
            yield {"id": person.identity, "name": person.name}


def prepare(db, state, actor, doc, kind, payload, details):
    if "selection" in payload:
        _validate(details.get("block") if kind == "add" else None, payload["selection"])
        details["selection"] = payload["selection"]
    if "mentions" not in payload:
        return
    targets = payload["mentions"]
    if (kind not in {"add", "reply"} or not isinstance(targets, list) or len(targets) > 20
            or any(not isinstance(key, str) for key in targets) or len(set(targets)) != len(targets)):
        raise PlatformError("请从成员列表选择，每条评论最多提醒 20 人", 400)
    if not targets:
        return
    eligible = {member["id"]: member for member in _members(db, state, actor, doc["project"])}
    people = []
    for key in targets:
        member = eligible.get(key)
        if not member:
            raise PlatformError("所选成员已不可用或无权查看文档，请重新选择", 400)
        if not re.search("@" + re.escape(member["name"]) + r"(?![\w])", details["text"]):
            raise PlatformError("请在评论中保留所选成员的 @姓名", 400)
        people.append(member)
    details["mentions"] = people


def deliver(db, state, actor, doc, details):
    for member in details.get("mentions", ()):
        key = member["id"]
        db.execute("""INSERT INTO document_notifications
            (workspace,recipient,notification,id,seq,membership,generation) VALUES (?,?,?,?,?,?,?)""",
                   (actor.workspace, key, uuid4().hex, doc["id"], doc["comment_revision"] + 1,
                    maintenance.authorization_revision(db, actor.workspace, key),
                    access.grant_generation(state, doc["project"], "member", key)))


def _scope(db, actor):
    return actor.workspace, actor.identity, maintenance.authorization_revision(db, actor.workspace, actor.identity)


def _visible(db, state, actor, document, project, generation):
    from . import document_library

    return (_allowed(state, actor, project)
            and access.grant_generation(state, project, "member", actor.identity) == generation
            and not document_library.is_trashed(db, actor.workspace, document))


def unread(db, state, actor):
    # Called on heartbeats. Do not load document bodies, titles or comment text.
    groups = db.execute("""SELECT n.id,d.project,n.generation,count(*) FROM document_notifications n
                           JOIN project_documents d USING(workspace,id)
                           WHERE n.workspace=? AND n.recipient=? AND n.membership=? AND n.read_at IS NULL
                           GROUP BY n.id,n.generation""", _scope(db, actor))
    return sum(count for key, project, generation, count in groups if _visible(db, state, actor, key, project, generation))


def apply(db, state, actor, action, payload, head):
    if action == MEMBERS:
        if actor.role not in {"owner", "editor"}:
            raise PlatformError("只有文档编辑者可选择提醒成员", 403)
        doc = head(db, state, actor, payload.get("document"))
        return {"members": list(_members(db, state, actor, doc["project"]))}

    scope = _scope(db, actor)
    if action == READ:
        key = payload.get("notification")
        row = db.execute("""SELECT n.id,d.project,n.generation FROM document_notifications n
                            JOIN project_documents d USING(workspace,id)
                            WHERE n.workspace=? AND n.recipient=? AND n.membership=? AND n.notification=?""",
                         (*scope, key)).fetchone() if isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key) else None
        if not row or not _visible(db, state, actor, *row):
            raise PlatformError("提醒不存在或已不可见", 404)
        db.execute("""UPDATE document_notifications SET read_at=?
                      WHERE workspace=? AND recipient=? AND membership=? AND notification=? AND read_at IS NULL""",
                   (now(), *scope, key))

    rows = db.execute("""SELECT n.id,d.project,n.generation,n.notification,n.read_at,e.thread,v.title,
                                e.author_name,e.created_at,e.kind,e.details
                         FROM document_notifications n JOIN project_documents d USING(workspace,id)
                         JOIN document_versions v ON v.workspace=n.workspace AND v.id=n.id AND v.version=d.latest
                         JOIN document_comment_events e ON e.workspace=n.workspace AND e.id=n.id AND e.seq=n.seq
                         WHERE n.workspace=? AND n.recipient=? AND n.membership=?
                         ORDER BY n.read_at IS NOT NULL, n.rowid DESC""", scope)
    notifications = []
    visible = {}
    for key, project, generation, notification, read_at, thread, title, author, at, kind, details in rows:
        if (key, generation) not in visible:
            visible[key, generation] = _visible(db, state, actor, key, project, generation)
        if visible[key, generation]:
            notifications.append({"id": notification, "document": key, "thread": thread, "title": title,
                                  "text": json.loads(details)["text"], "author": author, "at": at,
                                  "kind": kind, "read": read_at is not None})
    return {"document_unread": sum(not row["read"] for row in notifications), "notifications": notifications}
