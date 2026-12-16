"""Project-scoped document trees, personal navigation and current-version search."""
from collections import Counter, defaultdict
from datetime import UTC, datetime
from hashlib import sha256
import json
import unicodedata

from . import access, document_blocks, document_catalog, document_collaboration, maintenance
from .domain import PlatformError, now, text

GET = "get_document_library"
MOVE = "move_document"
TRASH = "trash_document"
RESTORE = "restore_document"
FAVORITE = "favorite_document"
VISIT = "visit_document"
SEARCH = "search_documents"
TREE = {MOVE, TRASH, RESTORE}
ACTIONS = TREE | {GET, FAVORITE, VISIT, SEARCH}
MAX_DEPTH = 12


def initialize(db, store):
    # Parent IDs remain in the original workspace directory. Layout and deletion
    # metadata never change a document version or its requirement provenance.
    db.execute("""CREATE TABLE IF NOT EXISTS document_layout (
        workspace TEXT, id TEXT, position INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
        generation INTEGER NOT NULL DEFAULT 0, trash_root TEXT, trashed_at TEXT, trashed_by TEXT,
        PRIMARY KEY(workspace,id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS document_personal (
        workspace TEXT, principal TEXT, id TEXT, favorite INTEGER NOT NULL DEFAULT 0, visited_at TEXT,
        PRIMARY KEY(workspace,principal,id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS document_search (
        workspace TEXT, id TEXT, version INTEGER NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(workspace,id))""")
    # Assign pre-existing siblings their creation order exactly once.
    missing = db.execute("""SELECT DISTINCT d.workspace FROM project_documents d
                            LEFT JOIN document_layout l USING(workspace,id) WHERE l.id IS NULL""").fetchall()
    for workspace, in missing:
        parents = (store.load(db, workspace) or {}).get("document_parents", {})
        rows = db.execute("""SELECT d.id,d.project,l.position,l.trash_root FROM project_documents d
                             LEFT JOIN document_layout l USING(workspace,id)
                             WHERE d.workspace=? ORDER BY l.position IS NULL,d.rowid""", (workspace,))
        sizes = Counter()
        inserted = []
        for identifier, project, position, root in rows:
            key = project, parents.get(identifier)
            if position is None:
                inserted.append((workspace, identifier, sizes[key]))
            if root is None:
                sizes[key] += 1
        db.executemany("INSERT INTO document_layout(workspace,id,position) VALUES(?,?,?)", inserted)


def created(db, state, actor, identifier, project):
    parents = state.get("document_parents", {})
    rows = db.execute("""SELECT d.id FROM project_documents d JOIN document_layout l USING(workspace,id)
                         WHERE d.workspace=? AND d.project=? AND l.trash_root IS NULL""", (actor.workspace, project))
    position = sum(parents.get(key) == parents.get(identifier) for key, in rows)
    db.execute("INSERT INTO document_layout(workspace,id,position) VALUES(?,?,?)",
               (actor.workspace, identifier, position))


def is_trashed(db, workspace, identifier):
    return db.execute("""SELECT 1 FROM document_layout WHERE workspace=? AND id=? AND trash_root IS NOT NULL""",
                      (workspace, identifier)).fetchone() is not None


def _digest(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def edit_token(db, state, actor, head):
    generation, = db.execute("SELECT generation FROM document_layout WHERE workspace=? AND id=?",
                             (actor.workspace, head["id"])).fetchone()
    # Independent of text versions: concurrent edits can still be merged, but a
    # stale tab cannot resume writing after a delete/restore or revoke/regrant.
    return _digest([actor.workspace, head["id"], generation, access.subject(db, state, actor, head["project"])])


def check_token(db, state, actor, head, payload):
    if "edit_token" in payload and payload["edit_token"] != (head.get("edit_token") or edit_token(db, state, actor, head)):
        raise PlatformError("文档状态或编辑授权已变化，请先保留草稿并重新打开文档", 409)


def details(db, actor, identifier):
    position, favorite, stamp = db.execute("""SELECT l.position,p.favorite,p.visited_at FROM document_layout l
        LEFT JOIN document_personal p ON p.workspace=l.workspace AND p.id=l.id AND p.principal=?
        WHERE l.workspace=? AND l.id=?""", (actor.identity, actor.workspace, identifier)).fetchone()
    return {"position": position, "favorite": bool(favorite), "visited_at": stamp}


def visit(db, actor, identifier):
    stamp = datetime.now(UTC).isoformat(timespec="microseconds")
    db.execute("""INSERT INTO document_personal(workspace,principal,id,visited_at) VALUES(?,?,?,?)
                  ON CONFLICT(workspace,principal,id) DO UPDATE SET visited_at=excluded.visited_at""",
               (actor.workspace, actor.identity, identifier, stamp))
    return stamp


def _projects(state, actor):
    return {key for key, row in state["projects"].items()
            if access.allowed(state, actor, key, repos=access.project_repositories(row))}


def proof(db, state, actor):
    # Include every visible node, since deleting one page can delete its
    # descendants too. Personal navigation has no effect on a shared tree.
    projects = _projects(state, actor)
    grants = [(pid, access.grant_generation(state, pid, "member", actor.identity),
               access.project_repositories(state["projects"][pid])) for pid in sorted(projects)]
    rows = db.execute("""SELECT d.id,d.project,d.latest,l.revision FROM project_documents d
                         JOIN document_layout l USING(workspace,id) WHERE d.workspace=? ORDER BY d.id""",
                      (actor.workspace,))
    return _digest([actor.workspace, actor.identity, actor.role,
                    maintenance.authorization_revision(db, actor.workspace, actor.identity), grants,
                    [row for row in rows if row[1] in projects]])


def view(db, state, actor, *, workspace=False):
    from . import documents

    projects = _projects(state, actor)
    parents = state.get("document_parents", {})
    rows = db.execute(f"""SELECT {documents.SUMMARY_COLUMNS},l.position,p.favorite,p.visited_at,
                                 l.trash_root,l.trashed_at,l.trashed_by
        FROM project_documents d JOIN document_versions v USING(workspace,id)
        JOIN document_layout l USING(workspace,id)
        LEFT JOIN document_personal p ON p.workspace=d.workspace AND p.id=d.id AND p.principal=?
        WHERE d.workspace=? AND v.version=d.latest AND (l.trash_root IS NULL OR ?)
        ORDER BY v.updated_at DESC,v.rowid DESC""", (actor.identity, actor.workspace, not workspace))
    active, trash, sizes = [], [], Counter()
    for row in rows:
        identifier, project = row[:2]
        if project not in projects:
            continue
        position, favorite, stamp, root, deleted_at, deleted_by = row[7:]
        if root and root != identifier:
            sizes[root] += 1
            continue
        item = documents._summary(row[:7], actor)
        item.update(parent=parents.get(identifier), position=position, favorite=bool(favorite), visited_at=stamp,
                    catalog=document_catalog.filing(state, actor, identifier))
        if root:
            trash.append(dict(item, trashed_at=deleted_at, trashed_by=deleted_by))
        else:
            active.append(item)
    token = proof(db, state, actor)
    if workspace:
        return {"documents": active, "document_proof": token,
                "document_projects": sorted(projects) if actor.role in {"owner", "editor"} else []}
    for item in trash:
        item["descendant_count"] = sizes[item["id"]]
    recent = sorted((doc for doc in active if doc["visited_at"]), key=lambda doc: doc["visited_at"], reverse=True)
    return {"documents": active, "proof": token, "favorites": [doc["id"] for doc in active if doc["favorite"]],
            "recent": [doc["id"] for doc in recent[:30]],
            "trash": sorted(trash, key=lambda doc: doc["trashed_at"], reverse=True)}


def _subtree(nodes, identifier):
    children = defaultdict(list)
    for key, row in nodes.items():
        children[row["parent"]].append(key)
    found, level, height = set(), [identifier], 0
    while level:
        if found.intersection(level):
            raise PlatformError("文档目录存在循环，请核对父级")
        found.update(level)
        height += 1
        level = [child for key in level for child in children[key]]
    return found, height


def _fits(nodes, parent, height):
    while parent and height <= MAX_DEPTH:
        height += 1
        parent = nodes[parent]["parent"]
    return height <= MAX_DEPTH


def _siblings(nodes, parent, omit):
    return [row["id"] for row in sorted((n for n in nodes.values() if n["parent"] == parent and n["id"] != omit),
                                         key=lambda n: n["position"])]


def _reorder(db, workspace, siblings):
    db.executemany("UPDATE document_layout SET position=? WHERE workspace=? AND id=?",
                   ((i, workspace, key) for i, key in enumerate(siblings)))


def _change_tree(store, db, state, actor, action, payload):
    current = view(db, state, actor)
    if current["proof"] != payload["proof"]:
        raise PlatformError("文档、目录或授权已变化，请刷新后核对")
    identifier = payload["document"]
    rows = current["trash"] if action == RESTORE else current["documents"]
    item = next((doc for doc in rows if doc["id"] == identifier), None)
    if not item:
        raise PlatformError("文档不存在或超出授权范围", 404)
    nodes = {doc["id"]: doc for doc in current["documents"] if doc["project"] == item["project"]}
    workspace = actor.workspace
    parents = state.setdefault("document_parents", {})
    old = item["parent"]
    if action == RESTORE:
        # Separately removed descendants retain their own tombstones. If the
        # original parent is missing or too deep now, restore at project root.
        group = {key: {"parent": parents.get(key)} for key, in db.execute(
            "SELECT id FROM document_layout WHERE workspace=? AND trash_root=?", (workspace, identifier))}
        _, height = _subtree(group, identifier)
        parent = old if old in nodes and _fits(nodes, old, height) else None
        siblings = _siblings(nodes, parent, identifier)
        index = item["position"] if old == parent else len(siblings)
        db.execute("""UPDATE document_layout SET trash_root=NULL,trashed_at=NULL,trashed_by=NULL,
                      generation=generation+1,revision=revision+1 WHERE workspace=? AND trash_root=?""",
                   (workspace, identifier))
    else:
        branch, height = _subtree(nodes, identifier)
        if action == TRASH:
            stamp = now()
            db.executemany("""UPDATE document_layout SET trash_root=?,trashed_at=?,trashed_by=?,
                              generation=generation+1,revision=revision+1 WHERE workspace=? AND id=?""",
                           ((identifier, stamp, actor.name, workspace, key) for key in branch))
            db.executemany("DELETE FROM document_presence WHERE workspace=? AND id=?",
                           ((workspace, key) for key in branch))
            db.executemany("DELETE FROM document_cursors WHERE workspace=? AND id=?",
                           ((workspace, key) for key in branch))
            _reorder(db, workspace, _siblings(nodes, old, identifier))
            return
        target, position = payload["target"], payload["position"]
        if position not in ("before", "after", "inside", "root") or (position == "root") != (target is None):
            raise PlatformError("请选择有效的移动位置", 400)
        if target is not None and (not isinstance(target, str) or target not in nodes):
            raise PlatformError("只能移动到当前项目的可用文档", 409)
        if target in branch:
            raise PlatformError("不能将文档移到自身或子页中", 409)
        parent = nodes[target]["parent"] if position in ("before", "after") else target
        if not _fits(nodes, parent, height):
            raise PlatformError(f"含子页最多支持 {MAX_DEPTH} 层", 400)
        siblings = _siblings(nodes, parent, identifier)
        index = siblings.index(target) + (position == "after") if position in ("before", "after") else len(siblings)
        if parent != old:
            _reorder(db, workspace, _siblings(nodes, old, identifier))
        db.execute("UPDATE document_layout SET revision=revision+1 WHERE workspace=? AND id=?", (workspace, identifier))
    siblings.insert(index, identifier)
    _reorder(db, workspace, siblings)
    if parent != old:
        if parent is None:
            parents.pop(identifier, None)
        else:
            parents[identifier] = parent
        store.save(db, workspace, state)


def _plain(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _snippet(value, query):
    line = _plain(value)
    folded = line.casefold()
    index = folded.find(query)
    if index < 0:
        return None
    if len(folded) != len(line):
        # A case fold can turn one character (e.g. ß) into several letters.
        offset = 0
        for i, char in enumerate(line):
            offset += len(char.casefold())
            if offset > index:
                index = i
                break
    start, stop = max(0, index - 30), index + len(query) + 50
    return ("…" if start else "") + line[start:stop] + ("…" if len(line) > stop else "")


def _content(block):
    # Match visible content, never serialized keys, object IDs or style names.
    if block["type"] == "table":
        return " ".join(cell for row in block["rows"] for cell in row)
    if block["type"] == "drawing":
        graph = block["drawing"]
        return " ".join([block["text"], *(obj["label"] for row in ("nodes", "edges") for obj in graph[row])])
    return block["text"]


def index_content(db, workspace, identifier, version, blocks):
    # Only a compact, normalized copy of the current visible text. Newlines
    # prevent substring matches that span unrelated blocks.
    body = "\n".join(_plain(_content(block)).casefold() for block in blocks)
    db.execute("INSERT OR REPLACE INTO document_search VALUES(?,?,?,?)", (workspace, identifier, version, body))


def _candidates(db, workspace, docs, query):
    # Exclude known misses before decoding rich bodies. Legacy or out-of-date
    # rows always fall back to the authoritative revision. Bound SQL parameters.
    versions = {doc["id"]: doc["version"] for doc in docs}
    keys = list(versions)
    for start in range(0, len(keys), 400):
        batch = keys[start:start + 400]
        marks = ",".join("?" for _ in batch)
        misses = db.execute(f"""SELECT id,version FROM document_search
            WHERE workspace=? AND id IN ({marks}) AND instr(body,?)=0""", (workspace, *batch, query))
        for key, version in misses:
            if versions[key] == version:
                del versions[key]
    return versions


def _match(db, state, actor, doc, query, candidates):
    if hit := _snippet(doc["title"], query):
        return 0, hit, None
    if doc["id"] in candidates:
        key = actor.workspace, doc["id"], doc["version"]
        raw, = db.execute("SELECT blocks FROM document_versions WHERE workspace=? AND id=? AND version=?", key).fetchone()
        blocks = json.loads(raw)
        for index, block in enumerate(blocks):
            if hit := _snippet(_content(block), query):
                return 1, hit, document_collaboration.block_ids(db, key, len(blocks))[index]
    catalog = doc["catalog"] or {}
    for value in (state["projects"][doc["project"]]["name"], (doc["source"] or {}).get("requirement", ""),
                  catalog.get("domain_name", ""), catalog.get("system_name", ""), catalog.get("type_name", ""),
                  *catalog.get("related_names", ())):
        if hit := _snippet(value, query):
            return 2, hit, None
    return None


def _search(db, state, actor, payload):
    from . import documents

    if set(payload) - {"query", "project"}:
        raise PlatformError("请提供搜索内容和可选的项目", 400)
    query = _plain(text(payload, "query", 100)).casefold()
    if not query or document_blocks.INVALID_TEXT.search(query):
        raise PlatformError("请输入有效搜索内容", 400)
    if "project" in payload:
        documents._require(state, actor, payload["project"])
    matches = [[], [], []]
    total = 0
    docs = [doc for doc in view(db, state, actor, workspace=True)["documents"]
            if "project" not in payload or payload["project"] == doc["project"]]
    candidates = _candidates(db, actor.workspace, docs, query)
    for doc in docs:
        if hit := _match(db, state, actor, doc, query, candidates):
            rank, snippet, block_id = hit
            total += 1
            if len(matches[rank]) < 100:
                matches[rank].append(dict(doc, snippet=snippet, block_id=block_id))
    return {"documents": [item for group in matches for item in group][:100], "total": total}


def apply(store, db, state, actor, action, payload):
    from . import documents

    if action in TREE:
        actor = maintenance.check_actor(db, actor, registered=True)
    else:
        actor = maintenance.refresh_actor(db, actor, registered=True)
    if action == SEARCH:
        return _search(db, state, actor, payload)
    fields = {GET: set(), MOVE: {"document", "proof", "target", "position"}, TRASH: {"document", "proof"},
              RESTORE: {"document", "proof"}, FAVORITE: {"document", "favorite"}, VISIT: {"document"}}
    if payload.keys() != fields[action]:
        raise PlatformError("请使用当前文档库的操作参数", 400)
    if action in TREE:
        _change_tree(store, db, state, actor, action, payload)
    if action in (FAVORITE, VISIT):
        identifier = documents._head(db, state, actor, payload["document"])["id"]
        if action == VISIT:
            visit(db, actor, identifier)
        elif type(payload["favorite"]) is not bool:
            raise PlatformError("请指定收藏或取消收藏", 400)
        else:
            db.execute("""INSERT INTO document_personal(workspace,principal,id,favorite) VALUES(?,?,?,?)
                          ON CONFLICT(workspace,principal,id) DO UPDATE SET favorite=excluded.favorite""",
                       (actor.workspace, actor.identity, identifier, payload["favorite"]))
    return view(db, state, actor)
