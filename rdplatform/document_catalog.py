"""Business navigation over authorized projects. Filing has its own history, apart from document edits."""

import json
import unicodedata
from collections import defaultdict
from hashlib import sha256
from uuid import uuid4

from . import access, maintenance
from .domain import PlatformError, now, seed, text

GET = "get_document_catalog"
DOMAIN = "create_document_domain"
SYSTEM = "create_document_system"
CLASSIFY = "classify_document"
PREVIEW = "preview_document_system_change"
APPLY = "apply_document_system_change"
ACTIONS = {GET, DOMAIN, SYSTEM, CLASSIFY, PREVIEW, APPLY}
TYPES = {"requirement": "需求说明", "design": "技术方案", "process": "业务流程", "test": "验收与测试",
         "decision": "决策记录", "guide": "操作手册", "other": "其他"}


def _catalog(state):
    return state.get("document_catalog", {"domains": {}, "systems": {}, "filings": {}})


def _can_read(state, actor, project):
    item = state["projects"].get(project)
    return bool(item and access.allowed(state, actor, project, repos=access.project_repositories(item)))


def _visible(state, actor, system):
    return _can_read(state, actor, system["project"]) and set(system["repos"]) <= set(
        access.project_repositories(state["projects"][system["project"]]))


def _public(state, actor, entry):
    directory = _catalog(state)
    systems = directory["systems"]
    main = systems.get(entry["system"])
    if not main or not _visible(state, actor, main):
        return None
    related = [sid for sid in entry["related"] if sid in systems and _visible(state, actor, systems[sid])]
    # Authorize against today's grants, then project only the visible names as filed.
    names = entry.get("names", directory.get("legacy_names", {}))
    visible = {k: entry[k] for k in ("domain", "system", "type", "revision", "version", "project",
                                     "updated_at", "updated_by", "change") if k in entry}
    return {**visible, "domain_name": directory["domains"][main["domain"]]["name"],
            "system_name": names.get(main["id"], main["name"]), "type_name": TYPES[entry["type"]], "related": related,
            "related_names": [names.get(sid, systems[sid]["name"]) for sid in related],
            "restricted": len(related) != len(entry["related"])}


def history(state, actor, document, version):
    rows = _catalog(state)["filings"].get(document, ())
    return [entry for row in reversed(rows) if row["version"] <= version and (entry := _public(state, actor, row))]


def filing(state, actor, document, *, revision=None):
    rows = _catalog(state)["filings"].get(document, ())
    if not rows:
        return None
    if revision is None:
        return _public(state, actor, rows[-1])
    if type(revision) is int and 1 <= revision <= len(rows):
        return _public(state, actor, rows[revision - 1])
    return None


def inherited_filing(state, actor, link):
    """Keep the requirement link frozen. Resolve redirects only for a new draft."""
    if not link or not link.get("filing_revision"):
        return None
    frozen = filing(state, actor, link["document"], revision=link["filing_revision"])
    if not frozen or frozen["restricted"]:
        return None
    systems = _catalog(state)["systems"]

    def current(key):
        seen = set()
        while key in systems and key not in seen and _visible(state, actor, systems[key]):
            if "merged_into" not in systems[key]:
                return key
            seen.add(key)
            key = systems[key]["merged_into"]
        return None

    main = current(frozen["system"])
    related = {current(sid) for sid in frozen["related"]}
    if not main or None in related:
        return None
    others = sorted(related - {main})
    return {**frozen, "system": main, "system_name": systems[main]["name"], "related": others,
            "related_names": [systems[sid]["name"] for sid in others]}


def _directory(db, state, actor):
    directory = _catalog(state)
    projects = sorted(pid for pid in state["projects"] if _can_read(state, actor, pid))
    systems = [s for s in directory["systems"].values() if "merged_into" not in s and _visible(state, actor, s)]
    used = {s["domain"] for s in systems}
    domains = [d for d in directory["domains"].values() if actor.role == "owner" or d["id"] in used]
    rows = [{"id": pid, "name": state["projects"][pid]["name"],
             "repos": sorted(access.project_repositories(state["projects"][pid]))} for pid in projects]
    result = {"domains": domains, "systems": systems, "projects": rows, "can_manage": actor.role == "owner",
              "can_edit": actor.role in {"owner", "editor"} and bool(projects),
              "types": [{"id": key, "name": name} for key, name in TYPES.items()]}
    # Pin the actor's membership and both sides' grant generations, even after re-grant.
    revisions = {doc: entries[-1]["revision"] for doc, entries in directory["filings"].items()
                 if entries and entries[-1]["project"] in projects}
    changes = [(key, generation) for key, generation, pid in db.execute("""
        SELECT l.id,l.generation,d.project FROM document_layout l JOIN project_documents d USING(workspace,id)
        WHERE l.workspace=? AND l.generation>0 ORDER BY l.id""", (actor.workspace,)) if pid in projects]
    token = [actor.workspace, actor.identity, actor.role, maintenance.authorization_revision(
        db, actor.workspace, actor.identity), result, revisions, changes,
        [access.grant_generation(state, pid, "member", actor.identity) for pid in projects]]
    result["proof"] = sha256(json.dumps(token, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return result


def _view(db, state, actor):
    from . import documents

    view = _directory(db, state, actor)
    links = defaultdict(list)
    projects = {p["id"] for p in view["projects"]}
    for link in state.get("document_links", {}).values():
        req = state["requirements"][link["requirement"]]
        if req["project"] not in projects:
            continue
        number = link["number"]
        run = state["runs"].get(f"{req['id'].lower()}-v{number}")
        links[link["document"]].append({"requirement": req["id"], "title": req["title"],
                                        "version": number, "document_version": link["version"],
                                        "status": req["revisions"][number - 1]["status"],
                                        "run": run["key"] if run and access.visible_run(state, actor, run) else ""})
    view["documents"] = [{**doc, "links": sorted(links[doc["id"]], key=lambda link: link["version"], reverse=True)}
                         for doc in documents.workspace_view(db, state, actor)["documents"]]
    return view


def _name(payload):
    name = unicodedata.normalize("NFKC", text(payload, "name", 48)).strip()
    if not name or len(name) > 48 or not name.isprintable():
        raise PlatformError("名称必须为 1 至 48 个可见字符", 400)
    return name


def _ids(value, maximum):
    if (not isinstance(value, list) or len(value) > maximum or any(not isinstance(s, str) for s in value)
            or len(set(value)) != len(value)):
        raise PlatformError("请选择不重复的有效条目", 400)
    return sorted(value)


def _register(state, directory, actor, action, payload):
    name = _name(payload)
    if action == DOMAIN:
        if any(d["name"].casefold() == name.casefold() for d in directory["domains"].values()):
            raise PlatformError("空间已有同名业务域", 409)
        key = "BD-" + uuid4().hex[:16].upper()
        directory["domains"][key] = {"id": key, "name": name}
        return
    project, domain = text(payload, "project", 100), text(payload, "domain", 50)
    if domain not in directory["domains"] or not _can_read(state, actor, project):
        raise PlatformError("业务域或项目不可用", 404)
    repos = _ids(payload["repos"], 60)
    if not repos or not set(repos) <= set(access.project_repositories(state["projects"][project])):
        raise PlatformError("系统需要绑定项目内的 1 至 60 个仓库", 400)
    if any(s["domain"] == domain and s["name"].casefold() == name.casefold() for s in directory["systems"].values()):
        raise PlatformError("该业务域已有同名系统", 409)
    key = "SYS-" + uuid4().hex[:16].upper()
    directory["systems"][key] = {"id": key, "domain": domain, "name": name, "project": project, "repos": repos}


def _classify(db, state, directory, actor, payload):
    from . import documents

    head = documents._head(db, state, actor, payload["document"])
    if type(payload["expected_version"]) is not int or payload["expected_version"] != head["version"]:
        raise PlatformError("文档内容已更新，请重新打开后归类", 409)
    main, domain, kind = (text(payload, key, 50) for key in ("system", "domain", "type"))
    related = _ids(payload["related"], 12)
    if kind not in TYPES or main in related:
        raise PlatformError("请选择有效类型，主系统不能重复关联", 400)
    for key in [main, *related]:
        system = directory["systems"].get(key)
        if not system or "merged_into" in system or system["domain"] != domain or not _visible(state, actor, system):
            raise PlatformError("系统不可用或不属于此业务域", 404)
        if key == main and system["project"] != head["project"]:
            raise PlatformError("主系统必须属于文档原项目", 409)
    records = directory["filings"].setdefault(head["id"], [])
    choice = {"domain": domain, "system": main, "type": kind, "related": related}
    if records:
        previous = _public(state, actor, records[-1])
        if previous is None or previous["restricted"]:
            raise PlatformError("当前无权调整全部关联系统，请由有权成员归类", 403)
        if all(previous[k] == v for k, v in choice.items()):
            return
    _append(directory, actor, head, choice)


def _append(directory, actor, head, choice, *, change=None):
    records = directory["filings"][head["id"]]
    names = {sid: directory["systems"][sid]["name"] for sid in [choice["system"], *choice["related"]]}
    records.append({**choice, "revision": len(records) + 1, "version": head["version"], "project": head["project"],
                    "updated_at": now(), "updated_by": actor.name, "names": names,
                    **({"change": change} if change else {})})


def _bind_parent(db, state, actor, identifier, payload):
    from . import document_library, documents

    parent = payload["parent"]
    if (not isinstance(parent, dict) or parent.keys() != {"document", "version", "filing"}
            or type(parent["version"]) is not int or type(parent["filing"]) is not int
            or identifier == parent["document"] or payload.get("source")):
        raise PlatformError("请选择同一项目的父文档", 400)
    head = documents._head(db, state, actor, parent["document"])
    if "parent_token" in payload:
        document_library.check_token(db, state, actor, head, {"edit_token": payload["parent_token"]})
    current = filing(state, actor, head["id"])
    if (head["project"] != payload["project"] or parent["version"] != head["version"]
            or parent["filing"] != (current or {}).get("revision", 0)):
        raise PlatformError("父文档的项目、版本或归类已变化，请重新打开父文档", 409)
    # New children obey the same depth limit as moves.
    parents = state.setdefault("document_parents", {})
    ancestor = head["id"]
    for _ in range(document_library.MAX_DEPTH - 1):
        if ancestor not in parents:
            parents[identifier] = head["id"]
            return current if current and not current["restricted"] else None
        ancestor = parents[ancestor]
    raise PlatformError(f"文档最多支持 {document_library.MAX_DEPTH} 层，请从较上层新建", 400)


def initial_filing(db, state, actor, identifier, payload):
    """First version and its optional filing are committed together, with no unfiled intermediate state."""
    inherited = _bind_parent(db, state, actor, identifier, payload) if "parent" in payload else None
    if "catalog" in payload:
        fields = payload["catalog"]
        if not isinstance(fields, dict) or fields.keys() != {"domain", "system", "type", "related", "proof"}:
            raise PlatformError("请核对文档的业务归属", 400)
        if fields["proof"] != _directory(db, state, actor)["proof"]:
            raise PlatformError("目录或授权已变化，请重新选择归属。正文草稿已保留", 409)
    elif inherited:
        fields = inherited
    elif source := payload.get("source"):
        link = state.get("document_links", {}).get(f"{source['requirement']}/{source['version']}")
        fields = inherited_filing(state, actor, link)
        if not fields:
            return
    else:
        return
    directory = state.setdefault("document_catalog", _catalog(state))
    _classify(db, state, directory, actor, {**fields, "document": identifier, "expected_version": 1})


def apply(store, actor, action, payload):
    from . import documents

    fields = {GET: set(), DOMAIN: {"name", "proof"}, SYSTEM: {"domain", "name", "project", "repos", "proof"},
              CLASSIFY: {"document", "expected_version", "proof", "domain", "system", "type", "related"}}
    if action in (PREVIEW, APPLY):
        fields[action] = {"proof", "system", "target" if "target" in payload else "name"}
        if action == APPLY:
            fields[action].add("preview")
    if payload.keys() != fields[action]:
        raise PlatformError("请使用当前目录的操作参数", 400)
    with store.transaction(write=action not in (GET, PREVIEW)) as db:
        state = store.load(db, actor.workspace) or seed(actor.workspace)
        if action == GET:
            return _view(db, state, maintenance.refresh_actor(db, actor))
        current = maintenance.check_actor(db, actor, owner=action != CLASSIFY, registered=True)
        if payload["proof"] != _directory(db, state, current)["proof"]:
            raise PlatformError("目录、归类或授权已变化，请刷新后重试", 409)
        directory = state.setdefault("document_catalog", _catalog(state))
        if action in (PREVIEW, APPLY):
            from . import document_migration
            plan = document_migration.change(db, state, current, directory, payload, preview=action == PREVIEW)
            if action == PREVIEW:
                return plan
        elif action == CLASSIFY:
            _classify(db, state, directory, current, payload)
        else:
            _register(state, directory, current, action, payload)
        store.save(db, actor.workspace, state)
        if action == CLASSIFY:
            return documents._read(db, state, current, payload["document"])
        return _view(db, state, current)
