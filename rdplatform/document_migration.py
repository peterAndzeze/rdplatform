"""Preview and record directory changes without editing document versions or review links."""

import json
from collections import defaultdict
from hashlib import sha256

from . import access, document_catalog as catalog
from .domain import PlatformError, now, text


def _operation(state, actor, systems, payload):
    def active(field):
        entry = systems.get(text(payload, field, 50))
        if not entry or "merged_into" in entry or not catalog._visible(state, actor, entry):
            raise PlatformError("当前系统不可用，请重新选择", 404)
        return entry

    source = active("system")
    if "target" in payload:
        target = active("target")
        if (target["id"] == source["id"] or source["domain"] != target["domain"]
                or source["project"] != target["project"]):
            raise PlatformError("合并目标必须是同一业务域和项目下的另一个系统", 409)
        repos = sorted(set(source["repos"]) | set(target["repos"]))
        if len(repos) > 60:
            raise PlatformError("合并后的系统最多绑定 60 个仓库", 409)
        return {"kind": "merge", "system": source["id"], "target": target["id"],
                "name": target["name"], "repos": repos}

    name = catalog._name(payload)
    if name == source["name"]:
        raise PlatformError("系统名称没有变化", 409)
    if any(s["domain"] == source["domain"] and s["id"] != source["id"]
           and s["name"].casefold() == name.casefold() for s in systems.values()):
        raise PlatformError("该业务域已有同名系统", 409)
    return {"kind": "rename", "system": source["id"], "name": name, "repos": source["repos"]}


def _choice(entry, plan):
    source = plan["system"]
    target = plan.get("target", source)
    main = target if entry["system"] == source else entry["system"]
    related = {target if sid == source else sid for sid in entry["related"]}
    return {"domain": entry["domain"], "type": entry["type"], "system": main, "related": sorted(related - {main})}


def _plan(db, state, actor, directory, payload):
    systems = directory["systems"]
    plan = _operation(state, actor, systems, payload)
    source = plan["system"]
    affected = {key: rows[-1] for key, rows in directory["filings"].items()
                if rows and source in (rows[-1]["system"], *rows[-1]["related"])}
    links = defaultdict(list)
    for key, link in state.get("document_links", {}).items():
        if link["document"] in affected:
            req = state["requirements"][link["requirement"]]
            links[link["document"]].append((key, link, req["revisions"][link["number"] - 1]["status"]))

    # The ordinary library suppresses trashed children. Include them here so that
    # restoring a subtree cannot resurrect a retired system.
    heads = db.execute("""
        SELECT d.id,d.project,d.latest,v.title,l.trash_root,l.revision
        FROM project_documents d JOIN document_layout l USING(workspace,id)
        JOIN document_versions v USING(workspace,id)
        WHERE d.workspace=? AND v.version=d.latest ORDER BY d.id""", (actor.workspace,))
    documents, revisions = [], []
    for key, project, version, title, trash, revision in heads:
        if key not in affected:
            continue
        row = affected[key]
        before = catalog._public(state, actor, row)
        if not before or before["restricted"] or project != row["project"]:
            raise PlatformError("文档或关联系统已不可用，请核对归属后重试", 409)
        choice = _choice(row, plan)
        names = [plan["name"] if sid == source else systems[sid]["name"]
                 for sid in [choice["system"], *choice["related"]]]
        documents.append({"id": key, "title": title, "version": version, "revision": row["revision"],
                          "trashed": trash is not None, "links": len(links[key]),
                          "before": [before["system_name"], *before["related_names"]], "after": names})
        revisions.append((key, revision, trash, row))
    if len(documents) != len(affected):
        raise PlatformError("文档清单不完整，请核对归属后重试", 409)
    plan["documents"] = documents
    members = db.execute("""SELECT principal,auth_revision FROM workspace_members
        WHERE workspace=? ORDER BY principal""", (actor.workspace,))
    evidence = [payload["proof"], plan, revisions, links, list(members), access.matrix(state).get("generations")]
    plan["preview"] = sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return plan


def change(db, state, actor, directory, payload, *, preview):
    # The caller holds a single write transaction for revalidation and commit.
    plan = _plan(db, state, actor, directory, payload)
    if preview:
        return plan
    if plan["preview"] != payload["preview"]:
        raise PlatformError("预览后文档、归属、需求关联或授权已变化，请重新预览", 409)

    systems = directory["systems"]
    source = systems[plan["system"]]
    # A private receipt also covers changes to systems with no filed documents.
    directory.setdefault("changes", []).append({
        "updated_at": now(), "actor": actor.identity, "updated_by": actor.name, "kind": plan["kind"],
        "system": source["id"], "target": plan.get("target", source["id"]),
        "old_name": source["name"], "name": plan["name"], "count": len(plan["documents"]),
        "preview": plan["preview"]})
    if plan["kind"] == "merge":
        systems[plan["target"]]["repos"] = plan["repos"]
        source["merged_into"] = plan["target"]
    else:
        # Legacy filing rows only contain IDs. All of them predate the first rename.
        directory.setdefault("legacy_names", {}).setdefault(source["id"], source["name"])
        source["name"] = plan["name"]
        # Even a rename away and back on a system with no documents ages out old proofs.
        source["revision"] = source.get("revision", 0) + 1
    for doc in plan["documents"]:
        row = directory["filings"][doc["id"]][-1]
        head = {"id": doc["id"], "project": row["project"], "version": doc["version"]}
        catalog._append(directory, actor, head, _choice(row, plan), change=plan["kind"])
