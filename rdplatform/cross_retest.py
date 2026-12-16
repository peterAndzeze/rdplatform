"""Run a consumer's registered acceptance suite against two independently frozen deliveries."""

import re
import subprocess
from collections import defaultdict

from . import access, maintenance, manual_completion, release_evidence, requirement_impact, service_map
from .coordination import commit_group
from .domain import PlatformError, activity, entity, now

PREVIEW, CREATE, EXECUTE = "preview_cross_retest", "create_cross_retest", "execute_cross_retest"
ACTIONS = {PREVIEW, CREATE, EXECUTE}
_digest = release_evidence._digest
CHANGED = "提交组、依赖、权限或复验任务已变化，请刷新后重新核对"


def _scope(state, actor, key):
    source = entity((state or {}).get("runs", {}), key, "交付")
    project = access.project_for_run(state, source)
    access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]),
                   environment="test")
    if source.get("kind") != "tracked" or not source.get("release_policy"):
        raise PlatformError("当前交付没有固定的跨仓验收设计", 409)
    profiles = {end: row for end, row in service_map._directory(state, actor, project).items()
                if access.allowed(state, actor, end[0], environment="test")}
    return source, project, profiles


def _impacts(db, state, actor, project, source, profiles):
    """Group confirmed outgoing edges by consumer requirement, never by scenario ID alone."""
    scenarios = service_map._scenarios(state, actor, profiles)
    risks = release_evidence.failed_contracts(state["workspace"], source)
    frozen = source["release_policy"]["facts"]
    grouped = defaultdict(dict)
    for pair in service_map._pairs(state, project, profiles):
        key, _, value, provider, consumer, fact, _, _ = pair
        if provider[0] != project or fact not in frozen.get(provider[1], ()):
            continue
        row, material = service_map._row(db, state, actor, project, profiles, pair)
        if row["status"] != "confirmed":
            continue
        for scenario in scenarios.get(consumer) or [None]:
            req = scenario["requirement"] if scenario else ""
            links = grouped[consumer[0], req]
            link = links.setdefault(key, {"value": value, "provider": provider[1], "consumer": consumer[1],
                                          "risk": value in risks[provider[1]], "material": material,
                                          "revision": row["revision"], "scenarios": []})
            if scenario:
                link["scenarios"].append(scenario["id"])
    return grouped


def _ready(db, state, actor, run, profiles):
    """A combined script cannot substitute for either project's own gates."""
    if not run or not run.get("commit_group"):
        return "等待交付形成固定提交组"
    req = state["requirements"][run["requirement"]]
    if req["active"] != run["version"] or run["status"] == "superseded":
        return "历史交付仅供查看"
    group = manual_completion._registered_group(state, run)
    if group != run["commit_group"]:
        return "交付提交与登记的 Git 组不一致"
    plan = run.get("requirement_design") or {}
    sheet = state.get("requirement_reviews", {}).get(req["id"], {}).get(str(run["version"]), {})
    frozen = sheet.get("service_context", {}).get("profiles", {})
    if (not plan or plan != sheet.get("plan") or plan.get("status") != "approved"
            or not requirement_impact._intact(plan) or plan.get("catalog_sha256") != _digest(frozen)
            or any(frozen.get(repo) != profiles.get((req["project"], repo)) for repo in access.repositories(run))):
        return "服务核对或批准的设计已变化，请重新确认"
    if (not run.get("release_policy") or (run.get("workflow") or {}).get("status") != "completed"
            or not release_evidence.gate(run)):
        return "等待该组提交通过研发和测试双岗核对"
    return manual_completion.blocker(db, state, run, actor, group)


def _employee(state, scopes):
    for employee in state["agents"]:
        if employee["role"] != "测试":
            continue
        if all(access.employee_allowed(state, employee, pid, repos=repos, environment="test", permission="test")
               for pid, repos in scopes.items()):
            identifier = access.employee_id(employee)
            return {"id": identifier, "name": employee["name"],
                    "generations": {pid: access.grant_generation(state, pid, "employee", identifier)
                                    for pid in scopes}}
    return None


def _can_run(db, state, subjects, scopes):
    return all(access.execution_allowed(db, state, subjects[pid], pid, repos=repos,
                                        environment="test", permission=permission)
               for pid, repos in scopes.items() for permission in ("read", "test"))


def _binding(tracked, state, source, target):
    if set(access.repositories(source)) & set(access.repositories(target)):
        return None, "仓库别名重叠，无法合并两组提交"
    try:
        config = tracked.integration_config(state["workspace"], source["tasks"] + target["tasks"])
    except (OSError, ValueError, subprocess.SubprocessError, PlatformError):
        return None, "请在服务端为两组仓库登记联合验收脚本"
    if config["repo"] not in access.repositories(target):
        return None, "联合验收脚本必须固定在消费方基线"
    return config, ""


def _row(tracked, db, state, actor, source, project, profiles, consumer, requirement, links, cached=None):
    req = state["requirements"].get(requirement, {})
    version = req.get("active")
    target = state["runs"].get(f"{requirement.lower()}-v{version}", {})
    left, right = source.get("commit_group") or {}, target.get("commit_group") or {}
    scenarios = sorted({case for link in links.values() for case in link["scenarios"]})
    cases = [case for case in target.get("release_policy", {}).get("scenarios", []) if case["id"] in scenarios]
    identifier = _digest([state["workspace"], source["key"], left, consumer, requirement, version, right, links])
    row = {"id": identifier, "project": consumer, "name": state["projects"][consumer]["name"],
           "requirement": requirement, "title": req.get("title", ""), "version": version, "run": target.get("key", ""),
           "group": right.get("id", ""), "source_commits": left.get("commits", []),
           "target_commits": right.get("commits", []), "scenarios": scenarios, "cases": cases,
           "links": [{k: link[k] for k in ("value", "provider", "consumer", "risk")} for link in links.values()],
           "suite": "", "task": "", "employee": "", "receipt": None, "history": [],
           "status": "unavailable", "action": "", "proof": None, "reason": ""}
    task = state.get("cross_retests", {}).get(identifier)
    if task:
        receipts = task["receipts"]
        row.update(task=task["key"], employee=task["employee"]["name"], suite=task["config"]["suite"],
                   history=list(reversed([*task["history"], *receipts[:-1]]))[:5])
        if receipts:
            row.update(receipt=receipts[-1], status="passed" if receipts[-1]["passed"] else "failed")
        else:
            row["status"] = "queued"
    reason = _ready(db, state, actor, source, profiles)
    if not reason:
        reason = _ready(db, state, actor, target, profiles) if scenarios else "消费方缺少已批准并关联该仓库的验收场景"
    if not reason:
        expected = [s["id"] for s in target["release_policy"]["scenarios"]]
        if not set(scenarios) <= set(expected) or len(expected) != len(set(expected)):
            reason = "消费方验收场景与批准设计不一致"
    if reason:
        row["reason"] = reason
        return row, None

    scopes = {project: access.repositories(source), consumer: access.repositories(target)}
    subjects = {pid: access.subject(db, state, actor, pid) for pid in scopes}
    employee = _employee(state, scopes)
    config, error = (cached, "") if cached else _binding(tracked, state, source, target)
    guards = {run["key"]: [run["code_revision"], run["evidence_revision"], release_evidence.gate(run)["sha256"]]
              for run in (source, target)}
    if task and (task["config"] != config or task["guards"] != guards):
        row.update(status="unavailable", reason=error or "联调脚本或原始回执已变化，请重新登记")
        if not config:
            return row, None
    elif row["status"] == "passed":
        return row, None
    if config:
        row["suite"] = config["suite"]
    if employee:
        row["employee"] = employee["name"]
    if error or not employee or not _can_run(db, state, subjects, scopes):
        row["reason"] = error or ("需要同一位测试员工获得两边的测试权限" if not employee else "需要两边的测试执行权限")
        return row, None

    current = (task and task["employee"] == employee and task["guards"] == guards and task["config"] == config
               and _can_run(db, state, task["subjects"], scopes))
    if not current:
        row.update(status="ready", action="create")
        if task:
            row["reason"] = "原任务已失效，请重新登记"
    else:
        row["action"] = "execute"
    row["proof"] = _digest([identifier, row["action"], subjects, employee, guards, config,
                            task["key"] if task else "", task["revision"] if task else 0])
    return row, dict(source=source, target=target, employee=employee, subjects=subjects, config=config, guards=guards)


def _archived(state, source, affected, rows):
    """A downstream revision cannot hide an earlier failure or re-enable its task."""
    visible = {(pid, link["provider"], link["consumer"], link["value"])
               for (pid, _), links in affected.items() for link in links.values()}
    active = {row["id"] for row in rows}
    for key, task in state.get("cross_retests", {}).items():
        if key in active or task["source"] != source["key"] or not task["receipts"]:
            continue
        old = task["snapshot"]
        if (task["source_group"] != (source.get("commit_group") or {}).get("id")
                or not all((old["project"], link["provider"], link["consumer"], link["value"]) in visible
                           for link in old["links"])):
            continue
        receipt = task["receipts"][-1]
        yield {**old, "task": task["key"], "status": "passed" if receipt["passed"] else "failed",
               "receipt": receipt, "history": list(reversed([*task["history"], *task["receipts"][:-1]]))[:5],
               "proof": None, "action": "", "reason": "依赖或消费方已更新，历史复验仅供查看"}


def _view(platform, db, state, actor, key, *, match=None, cached=None):
    source, project, profiles = _scope(state, actor, key)
    affected = _impacts(db, state, actor, project, source, profiles)
    rows = []
    for (consumer, requirement), links in affected.items():
        row, context = _row(platform.tracked, db, state, actor, source, project, profiles,
                            consumer, requirement, links, cached)
        if match:
            if row["id"] == match["id"]:
                if not context or row["proof"] != match["proof"] or row["action"] != match["action"]:
                    break
                return row, context
        else:
            rows.append(row)
    if match:
        raise PlatformError(CHANGED, 409)
    rows.extend(_archived(state, source, affected, rows))
    return {"run": key, "project": project, "name": state["projects"][project]["name"],
            "group": (source.get("commit_group") or {}).get("id", ""), "rows": rows,
            "message": "" if rows else "没有可见且已确认的下游依赖，请先核对服务与跨项目依赖"}


def _create(state, row, context):
    tasks = state.setdefault("cross_retests", {})
    history = ([row["receipt"]] if row["receipt"] else []) + row["history"]
    snapshot = {k: row[k] for k in ("id", "project", "name", "requirement", "title", "version", "run", "group",
                                    "source_commits", "target_commits", "scenarios", "cases", "links", "suite", "employee")}
    tasks[row["id"]] = {"snapshot": snapshot, "source_group": context["source"]["commit_group"]["id"],
                        "history": list(reversed(history[:5])), "key": "RT-" + row["proof"][:16],
                        "revision": 1, "receipts": [], "created": now(),
                        "source": context["source"]["key"], "target": context["target"]["key"],
                        **{key: context[key] for key in ("config", "guards", "employee", "subjects")}}


def _execute(platform, actor, key, match, context, slot):
    workspace = actor.workspace
    source, target, config = context["source"], context["target"], context["config"]
    tasks = source["tasks"] + target["tasks"]
    combined = "retest-" + match["id"]
    group = commit_group(workspace, combined, tasks)
    snapshot = {"key": combined, "commit_group": group, "tasks": tasks, "integration": config}

    def current():
        with platform.store.transaction(write=False) as db:
            member = maintenance.check_actor(db, actor)
            state = platform.store.load(db, workspace)
            _view(platform, db, state, member, key, match=match, cached=config)
        return True

    try:
        result = platform.tracked.integrate(workspace, snapshot, slot, is_current=current)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PlatformError("无法读取联合复验的固定 Git 提交或执行脚本", 502) from exc
    if (result["group"] != group["id"] or result["commits"] != group["commits"]
            or result["script_sha256"] != config["sha256"] or result["suite"] != config["suite"]):
        raise PlatformError("联合验收回执与固定输入不符", 409)
    cases, error = release_evidence.parse(result["output"], group["id"], target["release_policy"]["scenarios"])
    if result["returncode"] != 0 or result["passed"] is not True:
        error = "联合验收脚本执行失败"
    # Repository output is untrusted. Retain only validated IDs, booleans and server metadata.
    return {"at": result["at"], "elapsed_ms": result["elapsed_ms"], "group": group["id"],
            "passed": not error, "error": error, "scenarios": cases, "script_sha256": config["sha256"]}


def _save_result(state, row, receipt, actor):
    task = state["cross_retests"][row["id"]]
    receipt["task"] = task["key"]
    task["revision"] += 1
    task["receipts"] = [*task["receipts"][-5:], receipt]
    task["executed_by"] = actor.identity
    group = state["runs"][task["source"]]["commit_group"]["id"]
    failures = state.setdefault("cross_retest_failures", {}).setdefault(group, {})
    # A reused AC number is insufficient. A successful retry must still cover the same
    # consumer, scenario text and reviewed routes/topics, even after a consumer revision.
    target = state["runs"][task["target"]]
    links = sorted((link["provider"], link["consumer"], link["value"]) for link in row["links"])
    cases = {s["id"]: _digest([row["project"], links, s]) for s in target["release_policy"]["scenarios"]}
    existing = set(failures.get(row["requirement"], []))
    if not receipt["passed"]:
        existing.update(cases[key] for key in row["scenarios"])
        existing.update(cases[r["id"]] for r in receipt["scenarios"] if not r["passed"])
    else:
        existing.difference_update(cases[r["id"]] for r in receipt["scenarios"])
    if existing:
        failures[row["requirement"]] = sorted(existing)
    else:
        failures.pop(row["requirement"], None)


def apply(platform, actor, action, payload):
    key = payload.get("run")
    if not isinstance(key, str) or not key or len(key) > 160:
        raise PlatformError("请选择提供方交付", 400)
    if action == PREVIEW:
        if payload.keys() != {"run"}:
            raise PlatformError("查看复验只接受交付标识", 400)
        with platform.store.transaction(write=False) as db:
            member = maintenance.refresh_actor(db, actor)
            return _view(platform, db, platform.store.load(db, actor.workspace), member, key)
    if (payload.keys() != {"run", "id", "proof"} or any(
            not isinstance(payload[k], str) or not re.fullmatch("[0-9a-f]{64}", payload[k]) for k in ("id", "proof"))):
        raise PlatformError("仅接受当前交付的复验标识和核对凭证", 400)
    match = {**payload, "action": "create" if action == CREATE else "execute"}
    with platform.tracked.validation_slot(actor.workspace, key) as slot:
        if slot is None:
            raise PlatformError("已有测试正在进行，请稍后查看回执", 409)
        if action == EXECUTE:
            with platform.store.transaction(write=False) as db:
                member = maintenance.check_actor(db, actor)
                state = platform.store.load(db, actor.workspace)
                _, context = _view(platform, db, state, member, key, match=match)
            receipt = _execute(platform, actor, key, match, context, slot)
        with platform.store.transaction() as db:
            member = maintenance.check_actor(db, actor)
            state = platform.store.load(db, actor.workspace)
            row, context = _view(platform, db, state, member, key, match=match)
            if action == CREATE:
                _create(state, row, context)
                message = "已登记跨项目复验"
            else:
                _save_result(state, row, receipt, member)
                message = "跨项目复验通过" if receipt["passed"] else "跨项目复验未通过"
            activity(state, message, "联合复验记录已更新", key, actor=member)
            platform.store.save(db, actor.workspace, state)
            view = _view(platform, db, state, member, key)
            view["message"] = message
            return view
