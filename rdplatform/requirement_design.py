"""Versioned requirement review and the approved design used by tracked delivery."""

import json
from copy import deepcopy
from hashlib import sha256

from . import access, document_decisions, maintenance, rule_conflicts, requirement_impact, requirement_review, service_catalog
from .coordination import repository_order
from .domain import PlatformError, activity, entity, now, text
from .git_workspace import GIT_OBJECT_ID


PREVIEW = "preview_requirement_design"
REVIEW = "review_requirement_item"
SAVE = "save_requirement_design"
APPROVE = "approve_requirement_design"
CHANGE_ACTIONS = {REVIEW, SAVE, APPROVE}


def _sheet(state, requirement, version):
    return state.get("requirement_reviews", {}).get(requirement, {}).get(str(version))


def _context(state, actor, payload):
    req = entity(state["requirements"], payload.get("requirement"), "需求")
    project = entity(state["projects"], req["project"], "项目")
    access.require(state, actor, project["id"], repos=access.project_repositories(project))
    number = payload.get("version")
    version = next((row for row in req["revisions"] if type(number) is int and row["number"] == number), None)
    if req.get("sample") or version is None:
        raise PlatformError("此需求版本没有通用需求设计", 404)
    return req, version, project


def _delivery_started(state, req, version):
    return f"{req['id'].lower()}-v{version['number']}" in state["runs"]


def _view(state, actor, req, version, project, sheet, *, include_impact=False, delivery_started=False):
    reviewed = requirement_review.public(req, version, project, sheet)
    link = state.get("document_links", {}).get(f"{req['id']}/{version['number']}")
    if link and link["source_sha256"] == sha256(version["source"].encode()).hexdigest():
        # Suggest only overlapping source lines. Saved decisions and design approval stay explicit.
        repos = access.project_repositories(project)
        for row in reviewed["items"]:
            if row["decision"] != "pending":
                continue
            candidates = [t["repo"] for t in link["tasks"] + link["scenarios"] if t.get("repo") in repos
                          and not t.get("attachment") and t["start_line"] <= row["end_line"] and t["end_line"] >= row["start_line"]]
            row["proposed_repos"] = list(dict.fromkeys(row["proposed_repos"] + candidates))
    plan = (sheet or {}).get("plan")
    latest = req["revisions"][-1]["number"] == version["number"]
    editable = (actor.role in {"editor", "owner"} and latest and not delivery_started
                and (not link or version["status"] == "confirmed")
                and not (plan and plan["status"] == "approved"))
    result = {**reviewed, "requirement": req["id"], "version": version["number"],
              "repo_options": list(access.project_repositories(project)), "editable": editable,
              "can_approve": editable and actor.role == "owner" and req.get("active") == version["number"]
              and all(row["decision"] in {"adopted", "dismissed"} for row in reviewed["items"]),
              "plan": deepcopy(plan)}
    service_catalog.annotate(result, service_catalog.context(state, project, sheet))
    if link and link.get("check") and version["status"] != "draft" and link["source_sha256"] == sha256(version["source"].encode()).hexdigest():
        document_decisions.annotate(result["items"], link, result["repo_options"])
    if include_impact:
        result["impact"] = requirement_impact.project(state, actor, project, req, version, sheet, reviewed)
    return result


def _impact_option(payload):
    flag = payload.get("impact", False)
    if type(flag) is not bool:
        raise PlatformError("请选择是否查看版本影响", 400)
    return flag, {key: value for key, value in payload.items() if key != "impact"}


def preview(state, actor, payload):
    include_impact, payload = _impact_option(payload)
    if payload.keys() != {"requirement", "version"}:
        raise PlatformError("请选择需求和要核对的版本", 400)
    req, version, project = _context(state, actor, payload)
    return _view(state, actor, req, version, project, _sheet(state, req["id"], version["number"]),
                 include_impact=include_impact, delivery_started=_delivery_started(state, req, version))


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _draft(req, version, project, sheet, *, dependencies, compatibility, release, based_on, link=None, rules=()):
    items = requirement_review.public(req, version, project, sheet)["items"]
    if any(row["decision"] == "clarify" or (row["kind"] == "clarification" and row["decision"] == "pending")
           for row in items):
        raise PlatformError("请先处理待澄清条款，再保存设计", 409)
    adopted = [row for row in items if row["decision"] == "adopted"]
    repo_items = {}
    for row in adopted:
        for name in row["repos"]:
            repo_items.setdefault(name, []).append(row["id"])
    if not repo_items:
        raise PlatformError("请先采纳至少一条条款并指定涉及仓库", 409)

    repos = {row["name"]: row for row in project["repos"]}
    order = repository_order((name for name in repos if name in repo_items), dependencies)
    if set(order) != set(repo_items):
        raise PlatformError("条款的仓库绑定已变化，请重新核对", 409)
    tasks = [{"repo": name, "baseline": repos[name]["baseline"], "requires": needs, "items": repo_items[name],
              **({"git_source": deepcopy(repos[name]["git_source"])} if repos[name].get("git_source") is not None else {})}
             for name, needs in order.items()]
    if link and link.get("check"):
        if link["source_sha256"] != sha256(version["source"].encode()).hexdigest():
            raise PlatformError("已核对的文档与需求原文不一致，请重新核对")
        document_decisions.annotate(adopted, link, repos)
    fields = ("id", "kind", "text", "start_line", "end_line", "repos", "note", "document_notes")
    clauses = [{key: row[key] for key in fields if key in row} for row in adopted]
    details = {"requirement": req["id"], "version": version["number"],
               "source_sha256": sha256(version["source"].encode()).hexdigest(),
               "based_on": based_on, "tasks": tasks, "clauses": clauses, "compatibility": compatibility, "release": release}
    if rules:
        for c in rules:
            if not any(c.get("proposal", c["new"]) in row["text"] and row["repos"]
                       and (not c.get("lines") or row["start_line"] <= c["lines"][-1] <= row["end_line"])
                       for row in clauses):
                raise PlatformError("请先采纳并分配已裁决的业务条款")
        for row in clauses:
            row["text"] = rule_conflicts.effective(row["text"], rules, start_line=row["start_line"])
        details["rulings"] = rule_conflicts.required(rules)
    if sheet.get("service_context"):
        details["catalog_sha256"] = sheet["service_context"]["sha256"]
    return {**details, "sha256": _digest(details), "status": "draft"}


def dependency_text(plan):
    return "\n".join(f"{task['repo']}:{upstream}" for task in plan["tasks"] for upstream in task["requires"])


def change(db, state, actor, action, payload, *, rules=()):
    include_impact, payload = _impact_option(payload)
    req, version, project = _context(state, actor, payload)
    if req["revisions"][-1]["number"] != version["number"]:
        raise PlatformError("请在最新需求版本核对或审查设计", 409)
    link = state.get("document_links", {}).get(f"{req['id']}/{version['number']}")
    if link and version.get("status") != "confirmed":
        raise PlatformError("请先确认文档转入的需求，再核对条款和设计", 409)
    if _delivery_started(state, req, version):
        raise PlatformError("本版本已启动交付，请在新需求版本调整设计", 409)
    sheet = _sheet(state, req["id"], version["number"])
    if sheet is None:
        sheet = {"revision": 0, "decisions": {}, "service_context": service_catalog.context(state, project, None)}
    expected = payload.get("expected_revision")
    if type(expected) is not int or expected != sheet["revision"]:
        raise PlatformError("需求核对记录已变化，请重新打开", 409)
    plan = sheet.get("plan")
    if plan and plan["status"] == "approved":
        raise PlatformError("此设计已批准，请用新需求版本调整", 409)

    if action == REVIEW:
        if payload.pop("catalog_sha256", None) != sheet.get("service_context", {}).get("sha256"):
            raise PlatformError("服务证据已更新，请重新核对条款", 409)
        requirement_review.review(req, version, project, sheet, actor, payload)
        label = "需求条款已核对"
    elif action == SAVE:
        if payload.keys() != {"requirement", "version", "expected_revision", "dependencies", "compatibility", "release"}:
            raise PlatformError("请提供依赖、兼容性与发布说明", 400)
        sheet["plan"] = _draft(req, version, project, sheet, dependencies=payload["dependencies"],
                               compatibility=text(payload, "compatibility", 1000), release=text(payload, "release", 1000),
                               based_on=expected + 1, link=link, rules=rules)
        sheet["revision"] += 1
        label = "需求设计待审批"
    else:
        actor = maintenance.check_actor(db, actor, owner=True, registered=True)
        if payload.keys() != {"requirement", "version", "expected_revision", "plan_sha256"}:
            raise PlatformError("请选择当前待审批设计", 400)
        if (req.get("active") != version["number"] or not plan or plan["based_on"] != expected
                or plan["sha256"] != payload["plan_sha256"]):
            raise PlatformError("请确认需求并重新核对当前设计草案", 409)
        if any(row["decision"] not in {"adopted", "dismissed"}
               for row in requirement_review.public(req, version, project, sheet)["items"]):
            raise PlatformError("请逐条完成需求核对，再批准设计", 409)
        fresh = _draft(req, version, project, sheet, dependencies=dependency_text(plan), compatibility=plan["compatibility"],
                       release=plan["release"], based_on=expected, link=link, rules=rules)
        if fresh["sha256"] != plan["sha256"]:
            raise PlatformError("仓库、条款或设计依据已变化，请重新保存设计", 409)
        sheet["plan"] = {**fresh, "status": "approved", "approved_by": {"id": actor.identity, "name": actor.name},
                         "approved_at": now()}
        sheet["revision"] += 1
        label = "需求设计已批准"

    state.setdefault("requirement_reviews", {}).setdefault(req["id"], {})[str(version["number"])] = sheet
    activity(state, label, f"{req['id']} · v{version['number']}", req["id"], actor=actor)
    return _view(state, actor, req, version, project, sheet, include_impact=include_impact)


def for_delivery(state, req, payload):
    sheet = _sheet(state, req["id"], req["active"])
    plan = (sheet or {}).get("plan")
    requested = payload.get("design_sha256")
    if sheet is None and requested is None:
        if f"{req['id']}/{req['active']}" in state.get("document_links", {}):
            raise PlatformError("请先核对文档中的建议仓库并审批需求设计，再启动交付", 409)
        return None
    if not plan or plan["status"] != "approved" or (requested is not None and requested != plan["sha256"]):
        raise PlatformError("请先审批当前需求版本的设计，再启动交付", 409)
    project = state["projects"][req["project"]]
    repos = {row["name"]: row for row in project["repos"]}
    for task in plan["tasks"]:
        repo = repos.get(task["repo"])
        if (not repo or task["baseline"] != repo["baseline"] or not GIT_OBJECT_ID.fullmatch(task["baseline"])
                or task.get("git_source") != repo.get("git_source")):
            raise PlatformError("设计的仓库基线或来源已变化，请在新需求版本重新核对", 409)
    return deepcopy(plan)


def delivery_requirement(state, run):
    req = state["requirements"][run["requirement"]]
    version = next(row for row in req["revisions"] if row["number"] == run["version"])
    source = version["source"]
    if plan := run.get("requirement_design"):
        def quote(value):
            return "\n".join("> " + line for line in value.splitlines())

        def paragraph(clause):
            lines = f"原文第 {clause['start_line']}–{clause['end_line']} 行\n" + quote(clause["text"])
            if clause.get("document_notes"):
                lines += "\n文档核对依据\n" + quote("\n".join(clause["document_notes"]))
            return lines + ("\n核对结论\n" + quote(clause["note"]) if clause["note"] else "")

        clauses = {item["id"]: item for item in plan["clauses"]}
        parts = [f"# 已批准的需求设计\n设计摘要 {plan['sha256']}\n\n兼容性\n{quote(plan['compatibility'])}"]
        global_notes = [paragraph(row) for row in clauses.values() if not row["repos"]]
        if global_notes:
            parts.append("## 已确认的澄清结论\n" + "\n\n".join(global_notes))
        for task in plan["tasks"]:
            parts.append(f"## {task['repo']}\n" + "\n\n".join(paragraph(clauses[item]) for item in task["items"]))
        source = "\n\n".join(parts)
    return {"id": req["id"], "title": req["title"], "version": version["number"], "source": source}
