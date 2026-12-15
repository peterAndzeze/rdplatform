"""Project documents, immutable revisions and recoverable, confirmed Feishu copies."""
import json
import re
from uuid import uuid4

from . import access, feishu, maintenance
from .domain import PlatformError, now, seed

GET = "get_document"
SAVE = "save_document"
EXPORT = "export_feishu_document"
ACTIONS = {GET, SAVE, EXPORT}


def initialize(store):
    # Bodies stay out of the workflow state blob and workspace polling responses.
    with store.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS project_documents (
            workspace TEXT, id TEXT, project TEXT NOT NULL, source TEXT NOT NULL, latest INTEGER NOT NULL,
            PRIMARY KEY(workspace,id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS document_versions (
            workspace TEXT, id TEXT, version INTEGER, title TEXT NOT NULL, blocks TEXT NOT NULL,
            author TEXT NOT NULL, author_name TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(workspace,id,version))""")
        db.execute("""CREATE TABLE IF NOT EXISTS feishu_copies (
            workspace TEXT, id TEXT, version INTEGER, destination TEXT NOT NULL, requested_by TEXT NOT NULL,
            remote_id TEXT, revision INTEGER, written INTEGER DEFAULT 0, nonce TEXT, completed TEXT,
            PRIMARY KEY(workspace,id,version))""")


def _summary(row, actor):
    identifier, project, source, number, title, name, stamp, remote, exported = row
    return {"id": identifier, "project": project, "source": json.loads(source), "version": number,
            "title": title, "updated_by": name, "updated_at": stamp,
            "can_edit": actor.role in {"owner", "editor"},
            "feishu": {"url": f"https://www.feishu.cn/docx/{remote}", "version": exported} if remote else None}


SUMMARY = """SELECT d.id,d.project,d.source,v.version,v.title,v.author_name,v.updated_at,f.remote_id,f.version
    FROM project_documents d JOIN document_versions v USING(workspace,id)
    LEFT JOIN feishu_copies f ON f.workspace=d.workspace AND f.id=d.id AND f.version=(
        SELECT max(version) FROM feishu_copies WHERE workspace=d.workspace AND id=d.id
        AND version<=v.version AND completed IS NOT NULL)
    WHERE d.workspace=?"""


def workspace_view(db, state, actor):
    projects = {key for key, item in state["projects"].items()
                if access.allowed(state, actor, key, repos=access.project_repositories(item))}
    rows = db.execute(SUMMARY + " AND v.version=d.latest ORDER BY v.updated_at DESC,v.rowid DESC",
                      (actor.workspace,))
    targets = feishu.targets(actor.workspace) if actor.role == "owner" else {}
    return {"documents": [_summary(row, actor) for row in rows if row[1] in projects],
            "document_projects": sorted(projects) if actor.role in {"owner", "editor"} else [],
            "feishu_projects": {p: t.destination for p, t in targets.items() if p in projects}}


def _require(state, actor, project):
    if not isinstance(project, str) or project not in state["projects"]:
        raise PlatformError("项目不存在或超出授权范围", 404)
    access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]))


def _read(db, state, actor, identifier, version=None):
    if not isinstance(identifier, str) or not re.fullmatch(r"DOC-[0-9A-F]{16}", identifier):
        raise PlatformError("请选择有效文档", 400)
    key = (actor.workspace, identifier)
    metadata = db.execute("SELECT project,latest FROM project_documents WHERE workspace=? AND id=?", key).fetchone()
    if not metadata:
        raise PlatformError("文档不存在或超出授权范围", 404)
    project, latest = metadata
    _require(state, actor, project)
    number = latest if version is None else version
    if type(number) is not int or not 1 <= number <= latest:
        raise PlatformError("找不到指定的文档版本", 404)
    args = (*key, number)
    item = _summary(db.execute(SUMMARY + " AND d.id=? AND v.version=?", args).fetchone(), actor)
    blocks, = db.execute("SELECT blocks FROM document_versions WHERE workspace=? AND id=? AND version=?", args).fetchone()
    history = db.execute("""SELECT version,title,author_name,updated_at FROM document_versions
                            WHERE workspace=? AND id=? ORDER BY version DESC""", key)
    item.update(blocks=json.loads(blocks), latest=latest, history=[
        {"version": v, "title": title, "updated_by": name, "updated_at": stamp} for v, title, name, stamp in history])
    return item


def _content(payload):
    title, blocks = payload.get("title"), payload.get("blocks")
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or
            re.search(r"[\x00-\x1f\ud800-\udfff]", title)):
        raise PlatformError("请输入 1 至 100 字的单行标题", 400)
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 200:
        raise PlatformError("文档应包含 1 至 200 个内容块", 400)
    for block in blocks:
        kind = block.get("type") if isinstance(block, dict) else None
        if (not isinstance(kind, str) or kind not in feishu.TYPES or set(block) - {"text", "type", "checked"}
                or ("checked" in block and (kind != "todo" or type(block["checked"]) is not bool))
                or not isinstance(block.get("text"), str) or len(block["text"]) > 2000
                or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", block["text"])):
            raise PlatformError("请核对内容块类型和正文，每块最多 2,000 字", 400)
    if not any(b["text"].strip() for b in blocks) or sum(len(b["text"]) for b in blocks) > 40000:
        raise PlatformError("请输入正文，全文最多 40,000 字", 400)
    return title.strip(), blocks


def _save(db, state, actor, payload):
    project, current, source = payload.get("project"), payload.get("expected_version"), payload.get("source")
    _require(state, actor, project)
    if type(current) is not int or current < 0:
        raise PlatformError("请指定编辑时的版本", 400)
    if source is not None:
        if (not isinstance(source, dict) or set(source) != {"requirement", "version"}
                or not isinstance(source["requirement"], str) or type(source["version"]) is not int):
            raise PlatformError("请指定关联需求和版本", 400)
        req = state["requirements"].get(source["requirement"])
        if not req or req["project"] != project or not any(r["number"] == source["version"] for r in req["revisions"]):
            raise PlatformError("当前项目中找不到关联的需求版本", 404)
    title, blocks = _content(payload)
    identifier = payload.get("document")
    if identifier is None:
        if current != 0:
            raise PlatformError("新文档的起始版本应为 0", 409)
        identifier = "DOC-" + uuid4().hex[:16].upper()
        db.execute("INSERT INTO project_documents VALUES(?,?,?,?,1)",
                   (actor.workspace, identifier, project, json.dumps(source)))
    else:
        previous = _read(db, state, actor, identifier)
        if previous["project"] != project or previous["source"] != source:
            raise PlatformError("不可更改文档所属项目和原始需求版本", 409)
        if current != previous["version"]:
            raise PlatformError("文档已更新，请保留本地草稿并核对最新版本", 409)
        if (title, blocks) == (previous["title"], previous["blocks"]):
            return previous
        db.execute("UPDATE project_documents SET latest=latest+1 WHERE workspace=? AND id=?",
                   (actor.workspace, identifier))
    db.execute("INSERT INTO document_versions VALUES(?,?,?,?,?,?,?,?)",
               (actor.workspace, identifier, current + 1, title, json.dumps(blocks, ensure_ascii=False),
                actor.identity, actor.name, now()))
    return _read(db, state, actor, identifier)


def _export(store, actor, payload):
    if payload.get("confirmed") is not True or type(payload.get("version")) is not int:
        raise PlatformError("请确认本版标题、正文及目标目录", 400)
    key = (actor.workspace, payload.get("document"), payload["version"])

    def check(db):
        current = maintenance.check_actor(db, actor, owner=True, registered=True)
        state = store.load(db, actor.workspace) or seed(actor.workspace)
        item = _read(db, state, current, key[1])
        target = feishu.targets(actor.workspace).get(item["project"])
        if not target:
            raise PlatformError("当前项目未配置飞书目录，请联系管理员", 409)
        if item["version"] != key[2] or payload.get("destination") != target.destination:
            raise PlatformError("文档版本或目标目录已变化，请重新确认", 409)
        return item, target

    with store.transaction(write=False) as db:
        item, target = check(db)
        if (item["feishu"] or {}).get("version") == key[2]:
            return item
    token = feishu.authenticate(target)
    # Keep network I/O outside SQLite transactions. Persist a claim before create, then
    # fix each batch's revision and UUID, so retries never blindly repeat a remote write.
    while True:
        with store.transaction() as db:
            item, target = check(db)
            row = db.execute("""SELECT destination,remote_id,revision,written,nonce,completed FROM feishu_copies
                                WHERE workspace=? AND id=? AND version=?""", key).fetchone()
            if row is None:
                db.execute("""INSERT INTO feishu_copies(workspace,id,version,destination,requested_by)
                              VALUES(?,?,?,?,?)""", (*key, target.destination, actor.identity))
            else:
                destination, remote, revision, offset, nonce, complete = row
                if complete:
                    return item
                if destination != target.destination or not remote:
                    raise PlatformError("飞书创建结果待核对，请先检查原目录，避免重复创建", 409)
        if row is None:
            try:
                remote, revision = feishu.create(target, token, item["title"])
            except feishu.Refused:
                with store.transaction() as db:
                    db.execute("DELETE FROM feishu_copies WHERE workspace=? AND id=? AND version=? AND remote_id IS NULL", key)
                raise
            except PlatformError:
                raise PlatformError("飞书创建结果未知，请核对原目录，已暂停重复创建", 502) from None
            with store.transaction() as db:
                db.execute("""UPDATE feishu_copies SET remote_id=?,revision=?,nonce=?
                              WHERE workspace=? AND id=? AND version=?""", (remote, revision, str(uuid4()), *key))
            continue
        batch = item["blocks"][offset:offset + feishu.BATCH]
        updated = feishu.append(token, remote, revision, batch, nonce)
        written = offset + len(batch)
        with store.transaction() as db:
            db.execute("""UPDATE feishu_copies SET revision=?,written=?,nonce=?,completed=?
                          WHERE workspace=? AND id=? AND version=? AND nonce=?""",
                       (updated, written, str(uuid4()), now() if written == len(item["blocks"]) else None, *key, nonce))


def apply(store, actor, action, payload):
    if action == EXPORT:
        return _export(store, actor, payload)
    with store.transaction(write=action == SAVE) as db:
        state = store.load(db, actor.workspace) or seed(actor.workspace)
        if action == GET:
            return _read(db, state, maintenance.refresh_actor(db, actor), payload.get("document"), payload.get("version"))
        return _save(db, state, maintenance.check_actor(db, actor), payload)
