"""Native project documents, structured blocks and immutable revisions."""
import json
import re
from hashlib import sha256
from uuid import uuid4

from . import access, document_catalog, document_blocks, document_collaboration as collaboration, document_images, maintenance
from . import document_library as library, document_mentions
from .domain import PlatformError, now, seed

GET = "get_document"
SAVE = "save_document"
ACTIONS = {GET, SAVE, document_images.GET, document_images.UPLOAD} | collaboration.ACTIONS | document_catalog.ACTIONS
ACTIONS |= library.ACTIONS | document_mentions.ACTIONS


def initialize(store):
    # Bodies stay out of the workflow state blob and workspace polling responses.
    with store.transaction() as db:
        collaboration.initialize(db)
        document_images.initialize(db)
        document_mentions.initialize(db)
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
        db.execute("""CREATE TABLE IF NOT EXISTS document_save_receipts (
            workspace TEXT, principal TEXT, operation TEXT, id TEXT NOT NULL,
            fingerprint TEXT NOT NULL, version INTEGER NOT NULL,
            PRIMARY KEY(workspace,principal,operation))""")
        library.initialize(db, store)


def _summary(row, actor):
    identifier, project, source, number, title, name, stamp = row
    return {"id": identifier, "project": project, "source": json.loads(source), "version": number,
            "title": title, "updated_by": name, "updated_at": stamp,
            "can_edit": actor.role in {"owner", "editor"}}


SUMMARY_COLUMNS = "d.id,d.project,d.source,v.version,v.title,v.author_name,v.updated_at"
SUMMARY = f"""SELECT {SUMMARY_COLUMNS} FROM project_documents d JOIN document_versions v USING(workspace,id)
    WHERE d.workspace=?"""


def _create_token(db, state, actor, project):
    # Independent of the document tree. A different project, principal or
    # grant generation must not inherit an outstanding creation request.
    claim = [actor.workspace, project, access.subject(db, state, actor, project),
             access.project_repositories(state["projects"][project])]
    return sha256(json.dumps(claim, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def workspace_view(db, state, actor):
    view = library.view(db, state, actor, workspace=True)
    return {**view, "document_create_tokens": {
                project: _create_token(db, state, actor, project) for project in view["document_projects"]},
            "document_unread": document_mentions.unread(db, state, actor)}


def _require(state, actor, project):
    if not isinstance(project, str) or project not in state["projects"]:
        raise PlatformError("项目不存在或超出授权范围", 404)
    access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]))


def _head(db, state, actor, identifier, *, snapshot=None):
    if not isinstance(identifier, str) or not re.fullmatch(r"DOC-[0-9A-F]{16}", identifier):
        raise PlatformError("请选择有效文档", 400)
    key = (actor.workspace, identifier)
    row = db.execute("""SELECT d.project,d.latest,d.source,v.author FROM project_documents d
                        JOIN document_versions v USING(workspace,id)
                        WHERE d.workspace=? AND d.id=? AND v.version=d.latest""", key).fetchone()
    if not row:
        raise PlatformError("文档不存在或超出授权范围", 404)
    project, latest, source, author = row
    _require(state, actor, project)
    trashed = library.is_trashed(db, actor.workspace, identifier)
    if trashed and not (type(snapshot) is int and any(
            row["document"] == identifier and row["version"] == snapshot
            for row in state.get("document_links", {}).values())):
        raise PlatformError("文档已移入回收站，请恢复后再打开", 404)
    return {"id": identifier, "project": project, "version": latest, "latest": latest, "trashed": trashed,
            "source": json.loads(source), "author_id": author}


def _read(db, state, actor, identifier, version=None):
    from . import document_review

    head = _head(db, state, actor, identifier, snapshot=version)
    latest = head["latest"]
    key = (actor.workspace, identifier)
    number = latest if version is None else version
    if type(number) is not int or not 1 <= number <= latest:
        raise PlatformError("找不到指定的文档版本", 404)
    args = (*key, number)
    item = _summary(db.execute(SUMMARY + " AND d.id=? AND v.version=?", args).fetchone(), actor)
    blocks, author = db.execute("SELECT blocks,author FROM document_versions WHERE workspace=? AND id=? AND version=?", args).fetchone()
    history = db.execute("""SELECT version,title,author_name,updated_at FROM document_versions
                            WHERE workspace=? AND id=? ORDER BY version DESC""", key)
    item.update(blocks=json.loads(blocks), author_id=author, latest=latest, history=[
        {"version": v, "title": title, "updated_by": name, "updated_at": stamp} for v, title, name, stamp in history])
    item["block_ids"] = collaboration.block_ids(db, args, len(item["blocks"]))
    item["parent"] = state.get("document_parents", {}).get(identifier)
    item["catalog_history"] = document_catalog.history(state, actor, identifier, number)
    item["catalog"] = next(iter(item["catalog_history"]), None)
    item.update(collaboration.discussion(db, key, item))
    item["review"] = document_review.view(db, state, actor, item)
    if head["trashed"]:
        # The requirement explicitly links to this immutable snapshot. Do not
        # expose a live edit token or titles of other revisions via history.
        item.update(trashed=True, can_edit=False, parent=None,
                    history=[entry for entry in item["history"] if entry["version"] == number])
        item["review"].update(can_analyze=False, can_transfer=False, can_approve=False,
                              reason="原文档在回收站中，仅可查阅关联版本。")
    else:
        item.update(library.details(db, actor, identifier), edit_token=library.edit_token(db, state, actor, head))
    return item


def _content(payload):
    title, blocks = payload.get("title"), payload.get("blocks")
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or
            re.search(r"[\x00-\x1f\ud800-\udfff]", title)):
        raise PlatformError("请输入 1 至 100 字的单行标题", 400)
    document_blocks.validate(blocks)
    return title.strip(), blocks


def _save(db_store, db, state, actor, payload):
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
    merged = False
    if identifier is None:
        if current != 0:
            raise PlatformError("新文档的起始版本应为 0", 409)
        title, blocks, ids = collaboration.working_copy(payload, title)
        identifier = "DOC-" + uuid4().hex[:16].upper()
        db.execute("INSERT INTO project_documents VALUES(?,?,?,?,1)",
                   (actor.workspace, identifier, project, json.dumps(source)))
    else:
        if "catalog" in payload or "parent" in payload:
            raise PlatformError("已有文档请使用单独的归类操作", 400)
        previous = _read(db, state, actor, identifier)
        library.check_token(db, state, actor, previous, payload)
        if previous["project"] != project or previous["source"] != source:
            raise PlatformError("不可更改文档所属项目和原始需求版本", 409)
        merged = current != previous["version"]
        if merged and ("block_ids" not in payload or not 1 <= current < previous["version"]):
            raise PlatformError("文档已更新，请保留本地草稿并核对最新版本", 409)
        base = _read(db, state, actor, identifier, current) if merged else previous
        title, blocks, ids = collaboration.working_copy(payload, title, base, previous)
        if merged:
            current = previous["version"]
            _content({"title": title, "blocks": blocks})
        if (title, blocks, ids) == (previous["title"], previous["blocks"], previous["block_ids"]):
            return previous
        db.execute("UPDATE project_documents SET latest=latest+1 WHERE workspace=? AND id=?",
                   (actor.workspace, identifier))
    document_images.attach(db, actor, project, blocks)
    db.execute("INSERT INTO document_versions VALUES(?,?,?,?,?,?,?,?)",
               (actor.workspace, identifier, current + 1, title, json.dumps(blocks, ensure_ascii=False),
                actor.identity, actor.name, now()))
    db.execute("INSERT INTO document_block_ids VALUES(?,?,?,?)",
               (actor.workspace, identifier, current + 1, json.dumps(ids)))
    library.index_content(db, actor.workspace, identifier, current + 1, blocks)
    if not current:
        document_catalog.initial_filing(db, state, actor, identifier, payload)
        library.created(db, state, actor, identifier, project)
        if "parent" in payload or identifier in state.get("document_catalog", {}).get("filings", {}):
            # The directory ledger lives in the workspace. Content remains in document_versions.
            db_store.save(db, actor.workspace, state)
    item = _read(db, state, actor, identifier)
    if merged:
        item["merged"] = True
    return item


def _offline_scope(db, state, actor, payload):
    project = payload.get("project")
    _require(state, actor, project)
    identifier = payload.get("document")
    if identifier is None:
        if payload.get("create_token") != _create_token(db, state, actor, project):
            raise PlatformError("新建文档的项目授权已变化，请重新核对权限", 409)
    else:
        head = _head(db, state, actor, identifier)
        if head["project"] != project or not payload.get("edit_token"):
            raise PlatformError("请重新打开文档确认编辑权限", 409)
        library.check_token(db, state, actor, head, payload)


def _save_once(store, db, state, actor, payload):
    """Bind an uncertain save to one immutable result in the same write transaction."""
    if "mutation_id" not in payload:
        return _save(store, db, state, actor, payload)
    operation = payload["mutation_id"]
    if not isinstance(operation, str) or not re.fullmatch(
            r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", operation):
        raise PlatformError("保存编号无效，请重新核对草稿", 400)
    identifier = payload.get("document")
    _offline_scope(db, state, actor, payload)
    key = actor.workspace, actor.identity, operation
    # A directory refresh is unrelated to the content of the retry.
    body = {k: v for k, v in payload.items() if k != "document_proof"}
    digest = sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    receipt = db.execute("""SELECT id,fingerprint,version FROM document_save_receipts
                            WHERE workspace=? AND principal=? AND operation=?""", key).fetchone()
    if receipt:
        if receipt[1] != digest or identifier is not None and receipt[0] != identifier:
            raise PlatformError("同一保存编号的内容已变化，请核对本地草稿", 409)
        # Never replay other authors' intervening changes as this user's ack.
        # The editor fetches the newer head by version after acknowledging.
        if identifier is None:
            generation, = db.execute("SELECT generation FROM document_layout WHERE workspace=? AND id=?",
                                     (actor.workspace, receipt[0])).fetchone()
            if generation:
                raise PlatformError("首次创建后文档状态已变化，请重新打开文档", 409)
        saved = _read(db, state, actor, receipt[0], receipt[2])
        saved["replayed"] = True
        return saved
    saved = _save(store, db, state, actor, payload)
    db.execute("INSERT INTO document_save_receipts VALUES(?,?,?,?,?,?)",
               (*key, saved["id"], digest, saved["version"]))
    return saved


def _export(store, actor, payload):
    """Historical connector fixture for offline regression only. No action dispatches here."""
    from . import feishu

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
        copy = db.execute("""SELECT remote_id FROM feishu_copies
                             WHERE workspace=? AND id=? AND version=? AND completed IS NOT NULL""",
                          key).fetchone()
        item["feishu"] = {"url": f"https://www.feishu.cn/docx/{copy[0]}", "version": key[2]} if copy else None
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
    if action not in ACTIONS:
        raise PlatformError("未知文档操作", 400)
    if action in document_catalog.ACTIONS:
        return document_catalog.apply(store, actor, action, payload)
    visiting = action == GET and payload.get("visit") is True
    reading = action in {GET, document_images.GET, library.GET, library.SEARCH} and not visiting
    with store.transaction(write=not reading) as db:
        state = store.load(db, actor.workspace) or seed(actor.workspace)
        if action in library.ACTIONS:
            return library.apply(store, db, state, actor, action, payload)
        if action in {document_images.GET, document_images.UPLOAD}:
            reading = action == document_images.GET
            check = maintenance.refresh_actor if reading else maintenance.check_actor
            current = check(db, actor, registered=True)
            _require(state, current, payload.get("project"))
            if not reading and ({"document", "create_token", "edit_token"} & payload.keys()):
                _offline_scope(db, state, current, payload)
                payload = {k: v for k, v in payload.items() if k not in {"document", "edit_token", "create_token"}}
            return (document_images.get if reading else document_images.upload)(db, current, payload)
        if action in document_mentions.ACTIONS:
            return document_mentions.apply(db, state, maintenance.refresh_actor(db, actor), action, payload, _head)
        if action == GET:
            if type(payload.get("visit", False)) is not bool:
                raise PlatformError("请指定是否记录访问", 400)
            actor = maintenance.refresh_actor(db, actor, registered=visiting)
            item = _read(db, state, actor, payload.get("document"), payload.get("version"))
            if visiting and not item.get("trashed"):
                item["visited_at"] = library.visit(db, actor, item["id"])
            return item
        if action == collaboration.SYNC:
            actor = maintenance.refresh_actor(db, actor)
            head = _head(db, state, actor, payload.get("document"))
            library.check_token(db, state, actor, head, payload)
            return collaboration.sync(db, state, actor, head, payload, _read)
        actor = maintenance.check_actor(db, actor)
        if action == SAVE:
            matched = "document_proof" in payload and payload["document_proof"] == library.proof(db, state, actor)
            result = _save_once(store, db, state, actor, payload)
            if matched:
                result["document_proof"] = library.proof(db, state, actor)
            return result
        item = _read(db, state, actor, payload.get("document"))
        library.check_token(db, state, actor, item, payload)
        collaboration.comment(db, actor, item, action, payload, state)
        return _read(db, state, actor, item["id"])
