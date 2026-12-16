"""Read and adjudicate cross-project service matches without changing delivery scope."""

import re
from collections import defaultdict
from hashlib import sha256

from . import access, document_review, release_evidence, requirement_impact, service_catalog
from .domain import PlatformError, activity, now, text
from .git_workspace import GIT_OBJECT_ID

PREVIEW = "preview_service_map"
REVIEW = "review_service_map"
PAGE_SIZE = 100
MAX_SCENARIOS = 24
KINDS = {"route": "http", "call": "http", "publish": "event", "subscribe": "event"}
DECISIONS = ("confirmed", "dismissed", "pending")
_digest = service_catalog._hash


def _directory(state, actor, anchor):
    # Only work with the full stored projects, never a permission-filtered projection.
    access.require(state, actor, anchor)
    current = state["projects"][anchor]
    access.require(state, actor, anchor, repos=access.project_repositories(current))
    if current["mode"] != "existing" or not current.get("onboarding"):
        raise PlatformError("请先登记存量服务基线", 409)
    profiles = {}
    for key, project in state["projects"].items():
        if project["mode"] != "existing" or not access.allowed(
                state, actor, key, repos=access.project_repositories(project)):
            continue
        snapshot = {s["name"]: s for s in (project.get("onboarding") or {}).get("repos", ())}
        pinned = service_catalog.profiles(state, project)
        for repo in project["repos"]:
            name = repo["name"]
            record = pinned.get(name)
            if (not record or not GIT_OBJECT_ID.fullmatch(record["baseline"])
                    or snapshot[name]["baseline"] != record["baseline"]
                    or repo["baseline"] != record["baseline"]
                    or snapshot[name].get("git_source") != repo.get("git_source")):
                continue
            profiles[key, name] = record
    return profiles


def _scenarios(state, actor, profiles):
    """Suggest retests by task scope, only when the approved version uses this exact profile."""
    index = defaultdict(list)
    involved = {pid for pid, _ in profiles}
    for req in state["requirements"].values():
        pid, version = req["project"], req.get("active")
        if pid not in involved or not version or not document_review.visible_requirement(state, actor, req):
            continue
        sheet = state.get("requirement_reviews", {}).get(req["id"], {}).get(str(version), {})
        plan = sheet.get("plan") or {}
        frozen = sheet.get("service_context", {}).get("profiles")
        if (plan.get("status") != "approved" or not frozen or not requirement_impact._intact(plan)
                or plan.get("catalog_sha256") != _digest(frozen)
                or plan["requirement"] != req["id"] or plan["version"] != version
                or plan["based_on"] != sheet["revision"] - 1):
            continue
        rev = next((r for r in req["revisions"] if r["number"] == version), None)
        if not rev or sha256(rev["source"].encode()).hexdigest() != plan["source_sha256"]:
            continue
        for task in plan["tasks"]:
            repo = task["repo"]
            profile = profiles.get((pid, repo))
            if not profile or profile != frozen.get(repo) or task["baseline"] != profile["baseline"]:
                continue
            items = set(task["items"])
            for clause in plan["clauses"]:
                if clause["kind"] != "scenario" or repo not in clause["repos"] or clause["id"] not in items:
                    continue
                match = release_evidence.SCENARIO.match(clause["text"])
                if match:
                    index[pid, repo].append({"project": pid, "requirement": req["id"], "title": req["title"],
                                             "version": version, "id": match[1].upper(), "repo": repo})
    return index


def _pairs(state, anchor, profiles):
    # A repo may contain several callers of the same endpoint. Keep one reproducible
    # location and bind the decision to *all* the reviewed evidence from each end.
    sources, clients = defaultdict(dict), defaultdict(dict)
    for endpoint, profile in sorted(profiles.items()):
        for row in profile["facts"]:
            kind = row["kind"]
            if kind in KINDS:
                index = sources if kind in ("route", "publish") else clients
                index[KINDS[kind], row["value"]].setdefault(endpoint, row)
    for kind, value in sorted(sources.keys() & clients.keys()):
        upstream, downstream = sources[kind, value], clients[kind, value]
        local_clients = [c for c in downstream if c[0] == anchor]
        for provider in upstream:
            for consumer in downstream if provider[0] == anchor else local_clients:
                if provider[0] == consumer[0]:
                    continue
                key = _digest([state["workspace"], kind, value, provider, consumer])
                yield key, kind, value, provider, consumer, upstream[provider], downstream[consumer], len(upstream) > 1


def _detail(state, profiles, endpoint, fact):
    project, repo = endpoint
    record = profiles[endpoint]
    return {"project": project, "name": state["projects"][project]["name"], "repo": repo,
            "owner": record["owner"], "baseline": record["baseline"], "revision": record["revision"],
            "path": fact["path"], "line": fact["line"]}


def _public(record):
    return {k: record[k] for k in ("status", "reviewer", "at", "note", "revision")}


def _row(db, state, actor, anchor, profiles, pair):
    key, kind, value, provider, consumer, source, client, ambiguous = pair
    history = state.get("service_dependencies", {}).get(key, [])
    latest = history[-1] if history else None
    revision = latest["revision"] if latest else 0
    material = _digest([key, profiles[provider], profiles[consumer]])
    status = latest["status"] if latest else "pending"
    if status != "pending" and latest["material"] != material:
        status = "stale"
    # A read-only viewer receives no write token. A previous role, different
    # reviewer or older service review must not be able to re-use an open form.
    proof = None
    if actor.role == "owner":
        proof = _digest([anchor, material, revision, access.subject(db, state, actor, provider[0]),
                         access.subject(db, state, actor, consumer[0])])
    return {"id": key, "proof": proof, "revision": revision, "kind": kind, "value": value,
            "provider": _detail(state, profiles, provider, source),
            "consumer": _detail(state, profiles, consumer, client), "ambiguous": ambiguous,
            "status": status, "decision": _public(latest) if latest else None,
            "history": [_public(h) for h in reversed(history[:-1])]}, material


def preview(db, state, actor, payload):
    if ("project" not in payload or payload.keys() - {"project", "page", "focus"}
            or ("page" in payload and "focus" in payload)):
        raise PlatformError("请选择当前项目", 400)
    anchor, page = payload["project"], payload.get("page", 1)
    if type(page) is not int or not 1 <= page <= 1_000_000:
        raise PlatformError("请提供有效页码", 400)
    profiles = _directory(state, actor, anchor)
    if "focus" in payload:
        value = text(payload, "focus", 340)
        page = next((pos // PAGE_SIZE + 1 for pos, pair in enumerate(_pairs(state, anchor, profiles))
                     if pair[2] == value), 1)
    scenarios = _scenarios(state, actor, profiles)
    result = {"project": anchor, "name": state["projects"][anchor]["name"], "page": page,
              "can_review": actor.role == "owner", "rows": [], "limited": False, "has_more": False}
    for pos, pair in enumerate(_pairs(state, anchor, profiles)):
        if pos < (page - 1) * PAGE_SIZE:
            continue
        if pos >= page * PAGE_SIZE:
            result["has_more"] = True
            break
        row, _ = _row(db, state, actor, anchor, profiles, pair)
        suggestions = scenarios[pair[3]] + scenarios[pair[4]]
        row["scenarios"] = suggestions[:MAX_SCENARIOS]
        result["limited"] |= len(suggestions) > MAX_SCENARIOS
        result["rows"].append(row)
    return result


def review(db, state, actor, payload):
    if actor.role != "owner":
        raise PlatformError("只有空间负责人可核对跨项目依赖", 403)
    if (payload.keys() != {"project", "id", "proof", "status", "note"} or payload["status"] not in DECISIONS
            or any(not isinstance(payload[k], str) or not re.fullmatch(r"[a-f0-9]{64}", payload[k])
                   for k in ("id", "proof"))):
        raise PlatformError("依赖核对参数无效", 400)
    note = text(payload, "note", 200)
    if "\0" in note:
        raise PlatformError("核对说明含无效字符", 400)
    anchor, status = payload["project"], payload["status"]
    profiles = _directory(state, actor, anchor)
    for pos, pair in enumerate(_pairs(state, anchor, profiles)):
        if pair[0] != payload["id"]:
            continue
        row, material = _row(db, state, actor, anchor, profiles, pair)
        if row["proof"] != payload["proof"]:
            break
        if row["status"] == status or (row["status"] in ("confirmed", "dismissed") and status != "pending"):
            raise PlatformError("请先撤回原决定，再重新核对", 409)
        record = {"at": now(), "by": actor.identity, "reviewer": actor.name, "status": status,
                  "note": note, "material": material, "revision": row["revision"] + 1}
        decisions = state.setdefault("service_dependencies", {})
        decisions[row["id"]] = [*decisions.get(row["id"], [])[-10:], record]
        activity(state, "已核对跨项目依赖", "更新了服务目录中的一项核对决定", anchor, actor=actor)
        return preview(db, state, actor, {"project": anchor, "page": pos // PAGE_SIZE + 1})
    raise PlatformError("服务证据、核对记录或授权已变化，请重新加载后再决定", 409)
