"""Reviewed delivery events can propose changes to one project template node."""

from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from . import access, improvement_events, templates
from .domain import Actor, PlatformError, now, text


PROPOSE = "propose_template_improvement"
EVALUATE = "evaluate_template_improvement"
APPROVE = "approve_template_improvement"
REJECT = "reject_template_improvement"
ROLLBACK = "rollback_template_improvement"
EDITOR_ACTIONS = {PROPOSE, EVALUATE}
OWNER_ACTIONS = {APPROVE, REJECT, ROLLBACK}
ACTIONS = EDITOR_ACTIONS | OWNER_ACTIONS
POLICY = "test_deploy_policy"
STAGES = {"requirements_review": "product", "integration_review": "review"}


def _actor(actor):
    return {"id": actor.identity, "name": actor.name}


def _ledger(state, project):
    return state.get("template_improvements", {}).get(project, {})


def _supported(state, run, item):
    frozen = item["source"]
    source = improvement_events.workflow_source(state, run, frozen["event"])
    if not source or source["revision"] != frozen["revision"]:
        return False
    if frozen["kind"] == "conversation_rework":
        return frozen == {**source, "event": frozen["event"], "run": run["key"]}
    return True


def _active(view, item):
    override = view["nodes"][item["node"]]["override"] or {}
    return override.get("improvement") == item["id"]


def _suspended(state, project, identifier):
    item = _ledger(state, project).get(identifier)
    run = state["runs"].get(item["run"]) if item else None
    return not run or not _supported(state, run, item)


def freeze(state, project):
    snapshot = templates.freeze(state, project)
    for key, node in snapshot["nodes"].items():
        if node.get("improvement") and (node["conflict"] or _suspended(state, project, node["improvement"])):
            node.update(value="manual" if key == POLICY else templates.DEFAULTS[key], suspended=True)
    snapshot["sha256"] = templates.snapshot_sha256(snapshot)
    return snapshot


def _baseline(state, project, node):
    view = templates.view(state, project)
    return {key: view[key] for key in ("version", "inherited_version", "project_revision")} | {
        "node": view["nodes"][node], "runtime_sha256": freeze(state, project)["sha256"]}


def _require_current(state, run, item):
    if not _supported(state, run, item):
        raise PlatformError("改进事件来源已变化，请依据新的复核结果重提", 409)
    if item["before"] != _baseline(state, item["project"], item["node"]):
        raise PlatformError("模板基线已变化，请从当前版本重提", 409)


def _node_value(value, node):
    normalized = templates._value({"text": value}, node)
    try:
        normalized.encode("utf-8")
    except UnicodeEncodeError as error:
        raise PlatformError("模板内容须为有效的 UTF-8 文本", 400) from error
    return normalized


def _proposal(state, run, actor, project, payload):
    event = text(payload, "event", 32)
    source = improvement_events.workflow_source(state, run, event)
    if not source:
        raise PlatformError("流程改进事件不存在或超出当前有效范围", 404)
    if type(payload.get("revision")) is not int or payload["revision"] != source["revision"]:
        raise PlatformError("流程改进事件版本已变化，请刷新", 409)
    node = templates._node({"node": payload.get("node")})
    if source["kind"] == "conversation_rework":
        if node not in STAGES:
            raise PlatformError("会话返工证据可用于需求评审或联调评审指引", 400)
        board = improvement_events._board(state, run)
        if board["events"][event]["state"] != "open":
            raise PlatformError("该会话返工来源已完成改进", 409)
    value = _node_value(payload.get("value"), node)
    reason = _reason(payload)
    before = _baseline(state, project, node)
    override = before["node"]["override"] or {}
    suspended = override.get("improvement") and (
        before["node"]["conflict"] or _suspended(state, project, override["improvement"]))
    if before["node"]["conflict"] and not suspended:
        raise PlatformError("请先核对该节点的继承冲突", 409)
    if before["node"]["effective"] == value and not suspended:
        raise PlatformError("候选值与当前值相同", 409)
    ledger = state.setdefault("template_improvements", {}).setdefault(project, {})
    proof = deepcopy({**source, "event": event, "run": run["key"]})
    supplied = {"source": proof, "node": node, "value": value, "reason": reason, "before": before, "author": _actor(actor)}
    for prior in ledger.values():
        if prior["status"] == "submitted" and all(prior[key] == value for key, value in supplied.items()):
            return prior
        if source["kind"] == "conversation_rework" and prior["status"] == "submitted" and prior["source"] == proof:
            raise PlatformError("这组会话返工回执已有待审模板候选", 409)
    record = {**supplied, "id": "TC-" + uuid4().hex, "project": project, "run": run["key"], "status": "submitted",
              "evaluations": [], "at": now()}
    ledger[record["id"]] = record
    return record


def _fixture(state, run, project, identifier, version):
    requirement = state["requirements"].get(identifier)
    if not requirement or requirement["project"] != project or identifier == run["requirement"]:
        return None
    if type(version) is not int or requirement["active"] != version:
        return None
    return next((rev for rev in requirement["revisions"] if rev["number"] == version and rev["status"] == "confirmed"), None)


def _scenario(snapshot, node):
    if node == POLICY:
        return {
            "value": snapshot["nodes"][node]["value"],
            "eligible": templates.deployment_default(snapshot, None, eligible=True, versioned=True),
            "ineligible": templates.deployment_default(snapshot, None, eligible=False, versioned=True),
            "legacy": templates.deployment_default(snapshot, None, eligible=True, versioned=False),
            "explicit_manual": templates.deployment_default(snapshot, False, eligible=True, versioned=True),
        }
    step = STAGES[node]
    return {"value": snapshot["nodes"][node]["value"],
            "handoff": templates.handoff_guidance(snapshot, step, None)}


def _override_args(item):
    return {"project": item["project"], "node": item["node"], "text": item["value"],
            "version": item["before"]["version"], "project_revision": item["before"]["project_revision"]}


def _evaluate(state, run, actor, item, payload):
    if item["status"] != "submitted":
        raise PlatformError("只有待审模板候选可独立核对", 409)
    if actor.identity == item["author"]["id"]:
        raise PlatformError("提交人不能为自己的模板候选做独立核对", 403)
    _require_current(state, run, item)
    project, node = item["project"], item["node"]
    identifier, version = text(payload, "requirement", 64), payload.get("version")
    fixture = _fixture(state, run, project, identifier, version)
    if not fixture:
        raise PlatformError("请选择同项目另一条当前已确认的需求", 400)
    excerpt = text(payload, "excerpt", 240)
    if excerpt not in fixture["source"]:
        raise PlatformError("核对片段须来自所选需求版本的正文", 400)
    expected = _node_value(payload.get("expected"), node)
    reason = _reason(payload)
    before = freeze(state, project)
    isolated = {**state, "template": deepcopy(state["template"]), "activity": []}
    preview_actor = Actor("模板预览", actor.workspace, "owner", actor.identity)
    templates.override(isolated, preview_actor, _override_args(item), improvement=item["id"])
    after = freeze(isolated, project)
    baseline, candidate = _scenario(before, node), _scenario(after, node)
    independent = ({"value": expected, "eligible": expected == "automatic", "ineligible": False,
                    "legacy": False, "explicit_manual": False} if node == POLICY else
                   {"value": expected, "handoff": expected})
    unchanged = all(before["nodes"][key] == after["nodes"][key] for key in before["nodes"] if key != node)
    passed = candidate == independent and unchanged and (
        baseline != candidate or before["nodes"][node].get("suspended"))
    details = {"requirement": identifier, "version": version, "source_sha256": sha256(fixture["source"].encode()).hexdigest(),
               "excerpt": excerpt, "by": _actor(actor), "reason": reason, "expected": independent,
               "before": baseline, "after": candidate, "untouched_nodes": unchanged, "passed": bool(passed)}
    if item["evaluations"] and all(item["evaluations"][-1][key] == value for key, value in details.items()):
        return item["evaluations"][-1]
    result = {**details, "at": now()}
    item["evaluations"].append(result)
    return result


def _reason(payload):
    reason = text(payload, "reason", 400)
    if not reason.isprintable():
        raise PlatformError("处理依据须为可保存的单行文本", 400)
    return reason


def _close_recheck(state, item, proof):
    origin = state["runs"][item["run"]]
    board = improvement_events._board(state, origin)
    identifier = improvement_events._id("template_source_recheck", item["id"])
    event = (board or {}).get("events", {}).get(identifier)
    if event and event["state"] == "open":
        improvement_events._resolve_event(board, event, proof)


def _decide(state, run, actor, item, action, payload):
    project, node = item["project"], item["node"]
    if action == ROLLBACK:
        reason = _reason(payload)
        if item["status"] == "rolled_back":
            return item
        current = templates.view(state, project)
        selected = current["nodes"][node]
        original = item["before"]["node"]
        if item["status"] != "approved" or selected["override"] != item["applied_override"] or (
                selected["inherited"] != original["inherited"]):
            raise PlatformError("该节点已有后续修改或继承变化，请核对后再回退", 409)
        templates.restore_override(state, actor, project, node, original["override"])
        item.update(status="rolled_back", rollback={"by": _actor(actor), "at": now(), "reason": reason})
        _close_recheck(state, item, {"template_change": item["id"], "action": "rollback"})
        reconcile(state, project)
        return item
    if action == REJECT:
        reason = _reason(payload)
        if item["status"] == "rejected" and item["decision"]["reason"] == reason:
            return item
        if item["status"] != "submitted":
            raise PlatformError("该模板候选已结束", 409)
        item.update(status="rejected", decision={"by": _actor(actor), "at": now(), "reason": reason})
        return item
    if item["status"] == "approved":
        if (not _active(templates.view(state, project), item) or not _supported(state, run, item)
                or freeze(state, project)["nodes"][node].get("suspended")):
            raise PlatformError("该模板变更当前已停用或待复核", 409)
        return item
    if item["status"] != "submitted":
        raise PlatformError("该模板候选已结束", 409)
    _require_current(state, run, item)
    review = item["evaluations"][-1] if item["evaluations"] else None
    if not review or not review["passed"]:
        raise PlatformError("生效前须通过最近一次独立核对", 409)
    fixture = _fixture(state, run, project, review["requirement"], review["version"])
    if not fixture or sha256(fixture["source"].encode()).hexdigest() != review["source_sha256"]:
        raise PlatformError("独立核对所用需求版本已变化", 409)
    after = templates.override(state, actor, _override_args(item), improvement=item["id"])
    item.update(status="approved", applied_override=after["nodes"][node]["override"],
                applied_revision=after["project_revision"], decision={"by": _actor(actor), "at": now()})
    improvement_events.finish_template_source(state, run, item["source"]["event"], item["id"])
    prior = (item["before"]["node"]["override"] or {}).get("improvement")
    if previous := _ledger(state, project).get(prior):
        _close_recheck(state, previous, {"template_change": item["id"], "action": "replacement"})
    return item


def apply(state, run, actor, action, payload):
    project = access.project_for_run(state, run)
    if action == PROPOSE:
        return _proposal(state, run, actor, project, payload)
    item = _ledger(state, project).get(text(payload, "change", 40))
    if not item or item["run"] != run["key"]:
        raise PlatformError("模板候选不存在或超出当前交付范围", 404)
    if action == EVALUATE:
        return _evaluate(state, run, actor, item, payload)
    return _decide(state, run, actor, item, action, payload)


def reconcile(state, project):
    ledger = _ledger(state, project)
    if not ledger:
        return
    current = templates.view(state, project)
    for item in ledger.values():
        if item["status"] != "approved":
            continue
        if not _active(current, item):
            _close_recheck(state, item, {"template_change": item["id"], "action": "manual_template_change"})
            continue
        run = state["runs"][item["run"]]
        conflict = current["nodes"][item["node"]]["conflict"]
        if _supported(state, run, item) and not conflict:
            continue
        source = item["source"]
        board = improvement_events._board(state, run)
        identifier = improvement_events._id("template_source_recheck", item["id"])
        recorded = board["events"].get(identifier)
        repo = (source.get("pr") or {}).get("repo")
        if not recorded:
            improvement_events._insert(state, run, "template_source_recheck", item["id"], "workflow", repo,
                                       {"affected_template": item["id"], "node": item["node"], "source": source["event"],
                                        "reason": "template_conflict" if conflict else "source_changed"})
        elif recorded["state"] == "done" and (recorded.get("resolved_by") or {}).get("action") in {
                "replacement", "rollback", "manual_template_change"}:
            recorded["last_resolution"] = recorded["resolved_by"]
            improvement_events._assign(board, recorded, "workflow", repo)


def public(state, run):
    project = access.project_for_run(state, run)
    board = improvement_events._board(state, run)
    if not board:
        return None
    sources = {identifier: source for identifier in (board or {}).get("events", {})
               if (source := improvement_events.workflow_source(state, run, identifier))}
    items = [item for item in _ledger(state, project).values() if item["run"] == run["key"]]
    if not sources and not items:
        return None
    current = templates.view(state, project)
    runtime = freeze(state, project)
    candidates = []
    for item in items[-60:]:
        active = _active(current, item)
        current_source = _supported(state, run, item)
        candidates.append({**item, "active": active, "source_current": current_source,
                           "suspended": active and bool(runtime["nodes"][item["node"]].get("suspended")),
                           "usable": item["status"] == "submitted" and current_source
                           and item["before"] == _baseline(state, project, item["node"]),
                           "can_rollback": active and current["nodes"][item["node"]]["override"] == item.get("applied_override")
                           and current["nodes"][item["node"]]["inherited"] == item["before"]["node"]["inherited"]})
    targets = [{"id": req["id"], "title": req["title"], "version": req["active"]}
               for req in state["requirements"].values() if req["project"] == project and req["id"] != run["requirement"]
               and req["active"] is not None]
    return {"candidates": candidates, "sources": sources, "nodes": templates.SCHEMA, "targets": targets}
