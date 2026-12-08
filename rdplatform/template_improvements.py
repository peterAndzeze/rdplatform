"""Reviewed delivery events can propose changes to one project template node."""

from copy import deepcopy
from hashlib import sha256
from itertools import islice
from uuid import uuid4

from . import access, delivery_trace, improvement_events, recovery_improvements, templates
from .domain import Actor, PlatformError, now, text


PROPOSE = "propose_template_improvement"
EVALUATE = "evaluate_template_improvement"
APPROVE = "approve_template_improvement"
REJECT = "reject_template_improvement"
ROLLBACK = "rollback_template_improvement"
REVIEW_FOLLOWUP = "review_template_followup"
EDITOR_ACTIONS = {PROPOSE, EVALUATE, REVIEW_FOLLOWUP}
OWNER_ACTIONS = {APPROVE, REJECT, ROLLBACK}
ACTIONS = EDITOR_ACTIONS | OWNER_ACTIONS
POLICY = "test_deploy_policy"
RECOVERY = templates.RECOVERY_HANDOFF
STAGES = {"requirements_review": "product", "integration_review": "review"}


def _actor(actor):
    return {"id": actor.identity, "name": actor.name}


def _ledger(state, project):
    return state.get("template_improvements", {}).get(project, {})


def _workflow_source(state, run, identifier):
    return improvement_events.workflow_source(state, run, identifier) or recovery_improvements.template_source(state, run, identifier)


def _supported(state, run, item):
    frozen = item["source"]
    source = _workflow_source(state, run, frozen["event"])
    if not source or source["revision"] != frozen["revision"]:
        return False
    if frozen["kind"] in {"conversation_rework", "native_recovery"}:
        return frozen == {**source, "event": frozen["event"], "run": run["key"]}
    if baseline := item.get("failure_baseline"):
        return (frozen == {**source, "event": frozen["event"], "run": run["key"]}
                and baseline == _source_failure(state, run, source, baseline["id"]))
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
        if key == RECOVERY and (item := _ledger(state, project).get(node.get("improvement"))):
            scope = item["source"]["native_recovery"]
            node.update(stage=scope["stage"], repositories=scope["repositories"])
        if node.get("improvement") and (node["conflict"] or _suspended(state, project, node["improvement"])):
            node.update(value="manual" if key == POLICY else templates.DEFAULTS[key], suspended=True)
    snapshot["sha256"] = templates.snapshot_sha256(snapshot)
    return snapshot


def scoped_snapshot(snapshot, repositories):
    node = snapshot["nodes"].get(RECOVERY)
    if node and set(node.get("repositories", ())) != set(repositories):
        nodes = {key: row for key, row in snapshot["nodes"].items() if key != RECOVERY}
        snapshot = {**snapshot, "nodes": nodes}
        snapshot["sha256"] = templates.snapshot_sha256(snapshot)
    return snapshot


def scoped_view(state, actor, view):
    override = view["nodes"][RECOVERY]["override"] or {}
    if override:
        project = view["project"]
        item = _ledger(state, project).get(override.get("improvement"))
        source = (item or {}).get("source", {}).get("native_recovery")
        if not source or not access.allowed(state, actor, project, repos=source["repositories"], environment="test"):
            return {**view, "nodes": {key: node for key, node in view["nodes"].items() if key != RECOVERY},
                    "project_history": [row for row in view["project_history"] if row.get("node") != RECOVERY]}
    return view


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


def _source_failure(state, run, source, identifier, *, pr_group=None):
    trace = state.get("delivery_interactions", {}).get(run["key"], {}).get(identifier, {})
    if trace.get("kind") != "check" or trace.get("passed") is not False or trace.get("stage") not in ("review", "test"):
        return None
    suites, commits, outcomes = (trace.get(key) for key in ("suites", "commits", "git_checks"))
    if (not all(isinstance(field, dict) and field for field in (suites, commits, outcomes))
            or set(commits) != set(access.repositories(run)) or not suites.keys() <= outcomes.keys()):
        return None
    if source["kind"] == "friction":
        if source["evidence"][1:2] != [identifier]:
            return None
        eligible = suites.keys()
    elif source["kind"] == "pr_review":
        pr = source["pr"]
        group = pr_group or improvement_events.registered_group(state, run)
        if (not group or group["id"] != pr["group"] or commits.get(pr["repo"]) != pr["head"]
                or commits != {row["repo"]: row["commit"] for row in group["commits"]}
                or trace["group"] not in (None, group["id"])):
            return None
        eligible = {"repo:" + pr["repo"], "integration"}
    else:
        return None
    failing = {name: suite for name, suite in suites.items() if name in eligible and outcomes.get(name) is False}
    if not failing:
        return None
    anchor = {key: trace[key] for key in ("id", "stage", "group", "commits", "suites", "at")}
    if "integration" in suites:
        if not trace.get("integration_script_sha256") or not trace["group"]:
            return None
        anchor["integration_script_sha256"] = trace["integration_script_sha256"]
    return {**anchor, "failing_suites": failing}


def _baseline_source(state, run, source):
    if source["kind"] == "friction" and len(source["evidence"]) > 1:
        if baseline := _source_failure(state, run, source, source["evidence"][1]):
            return {**source, "failure_baseline": baseline}
    if source["kind"] == "pr_review":
        group = improvement_events.registered_group(state, run)
        if not group:
            return {**source, "failure_options": []}
        traces = state.get("delivery_interactions", {}).get(run["key"], {})
        choices = (proof for identifier in reversed(traces)
                   if (proof := _source_failure(state, run, source, identifier, pr_group=group)))
        return {**source, "failure_options": list(islice(choices, 20))}
    return source


def _proposal(state, run, actor, project, payload):
    event = text(payload, "event", 32)
    source = _workflow_source(state, run, event)
    if not source:
        raise PlatformError("流程改进事件不存在或超出当前有效范围", 404)
    if type(payload.get("revision")) is not int or payload["revision"] != source["revision"]:
        raise PlatformError("流程改进事件版本已变化，请刷新", 409)
    node = templates._node({"node": payload.get("node")})
    if (node == RECOVERY) != (source["kind"] == "native_recovery"):
        raise PlatformError("已复核的岗位中断仅用于岗位接管指引", 400)
    failure = payload.get("failure", "")
    if not isinstance(failure, str) or (failure and (node not in STAGES or source["kind"] != "pr_review")):
        raise PlatformError("固定失败回执仅可由 PR 岗位交接候选明确选用", 400)
    baseline = None
    if failure:
        baseline = _source_failure(state, run, source, text(payload, "failure", 80))
        if not baseline:
            raise PlatformError("失败回执须来自当前交付的同一组 PR 提交，且覆盖相同仓库的本机 Git 失败", 409)
    elif node in STAGES and source["kind"] == "friction" and len(source["evidence"]) > 1:
        baseline = _source_failure(state, run, source, source["evidence"][1])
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
    if baseline:
        supplied["failure_baseline"] = deepcopy(baseline)
    for prior in ledger.values():
        if (prior["status"] == "submitted" and prior.get("failure_baseline") == baseline
                and all(prior.get(key) == value for key, value in supplied.items())):
            return prior
        if source["kind"] == "conversation_rework" and prior["status"] == "submitted" and prior["source"] == proof:
            raise PlatformError("这组会话返工回执已有待审模板候选", 409)
        if node == RECOVERY and prior["source"] == proof and (
                prior["status"] == "submitted" or override.get("improvement") == prior["id"]):
            raise PlatformError("这组岗位恢复证据已有待审或生效候选", 409)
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


def _independent_fixture(state, run, item, identifier, version):
    source = item["source"].get("native_recovery")
    if source and identifier == source["followup"]["requirement"]:
        return None
    return _fixture(state, run, item["project"], identifier, version)


def _scenario(snapshot, node, stage=None):
    if node == POLICY:
        return {
            "value": snapshot["nodes"][node]["value"],
            "eligible": templates.deployment_default(snapshot, None, eligible=True, versioned=True),
            "ineligible": templates.deployment_default(snapshot, None, eligible=False, versioned=True),
            "legacy": templates.deployment_default(snapshot, None, eligible=True, versioned=False),
            "explicit_manual": templates.deployment_default(snapshot, False, eligible=True, versioned=True),
        }
    if node == RECOVERY:
        frozen = snapshot["nodes"].get(node, {})
        guidance = templates.recovery_guidance(snapshot, stage)
        return {"value": frozen.get("value", templates.DEFAULTS[node]), "handoff": guidance["text"] if guidance else None}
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
    fixture = _independent_fixture(state, run, item, identifier, version)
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
    stage = item["source"].get("native_recovery", {}).get("stage")
    baseline, candidate = _scenario(before, node, stage), _scenario(after, node, stage)
    independent = ({"value": expected, "eligible": expected == "automatic", "ineligible": False,
                    "legacy": False, "explicit_manual": False} if node == POLICY else
                   {"value": expected, "handoff": expected})
    unchanged = all(before["nodes"][key] == after["nodes"][key] for key in before["nodes"] if key != node)
    passed = candidate == independent and unchanged and (
        baseline != candidate or before["nodes"].get(node, {}).get("suspended"))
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
    if node == RECOVERY and actor.identity == item["author"]["id"]:
        raise PlatformError("提交人不能批准自己的岗位接管指引", 403)
    _require_current(state, run, item)
    review = item["evaluations"][-1] if item["evaluations"] else None
    if not review or not review["passed"]:
        raise PlatformError("生效前须通过最近一次独立核对", 409)
    fixture = _independent_fixture(state, run, item, review["requirement"], review["version"])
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
    if action == REVIEW_FOLLOWUP:
        return _review_followup(state, run, actor, payload)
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


def _frozen_node(run, item):
    if run["key"] == item["run"]:
        return None
    snapshot = (run.get("workflow") or {}).get("template") or {}
    node = snapshot.get("nodes", {}).get(item["node"], {})
    if node.get("improvement") == item["id"] and not node.get("suspended") and node.get("value") == item["value"]:
        return snapshot


def _accepted_handoff(run, item, snapshot, stages):
    step = next((row for row in stages if row["id"] == STAGES[item["node"]]), None)
    if not step or not step.get("accepted_at") or not (assignee := (step.get("assignee") or {}).get("id")):
        return None
    for package in run.get("handoffs", ()):
        if (package["id"] != step.get("handoff") or package.get("accepted_actor") != assignee
                or not package.get("accepted_at") or package["target_role"] != step["role"]
                or package["next_step"] != item["value"]):
            continue
        frozen = package["snapshot"]
        if (frozen.get("template") == snapshot and frozen["delivery"]["key"] == run["key"]
                and (frozen["requirement"]["id"], frozen["requirement"]["number"]) == (run["requirement"], run["version"])):
            return package["id"]
    return None


def _original_failures(state, item):
    original = item["source"]["conversation"]
    board = state.get("delivery_improvements", {}).get(item["run"])
    if not board:
        return {}
    diagnoses = improvement_events._failure_diagnoses(board, original["failed"])
    intake = board["events"].get(original.get("intake"), {}).get("evidence", {})
    anchor = intake.get("diagnosis_anchor", intake.get("reference"))
    if targeted := next((event for event in diagnoses if event["id"] == anchor), None):
        diagnoses = [targeted]
    suites = {}
    for event in diagnoses:
        repo = board["children"][event["child"]]["repo"]
        suites["repo:" + repo if repo else "integration"] = event["evidence"]["suite"]
    return suites


def _comparison_baseline(state, item):
    if item["source"]["kind"] != "conversation_rework":
        return item.get("failure_baseline")
    original = item["source"]["conversation"]["failed"]
    if not original.get("suites"):
        return None
    prior = state.get("delivery_interactions", {}).get(item["run"], {}).get(original["id"], {})
    script = prior.get("integration_script_sha256")
    if "integration" in original["suites"] and not script:
        return None
    return {**original, "failing_suites": _original_failures(state, item), "integration_script_sha256": script}


def observe_check(state, run, trace, *, integration=None, repositories=()):
    snapshot = run["workflow"].get("template") or {}
    if not snapshot.get("sha256") or type(trace["passed"]) is not bool or not trace["commits"]:
        return
    receipts = {"repo:" + row["repo"]: row for row in repositories
                if row.get("input") == "git_archive" and trace["commits"].get(row["repo"]) == row["commit"]}
    if (integration and integration.get("script_sha256") and integration.get("group") == trace["group"]
            and {row["repo"]: row["commit"] for row in integration["commits"]} == trace["commits"]):
        receipts["integration"] = integration
    for node in snapshot.get("nodes", {}).values():
        item = _ledger(state, snapshot["project"]).get(node.get("improvement"))
        if not item or not item.get("applied_revision") or item["node"] not in STAGES:
            continue
        if not _frozen_node(run, item) or not (handoff := _accepted_handoff(run, item, snapshot, run["workflow"]["stages"])):
            continue
        if not (original := _comparison_baseline(state, item)):
            continue
        suites = original["suites"]
        if (original["stage"] != trace["stage"] or original["commits"].keys() != trace["commits"].keys()
                or not suites or any(receipts.get(key, {}).get("suite") != suite
                                    or type(receipts[key].get("passed")) is not bool for key, suite in suites.items())):
            continue
        if "integration" in suites and original.get("integration_script_sha256") != integration["script_sha256"]:
            continue
        repeated = {key: suite for key, suite in original["failing_suites"].items()
                    if key in suites and receipts[key]["suite"] == suite and receipts[key]["passed"] is False
                    and (key != "integration" or integration.get("failure_kind") == "contract")}
        proof = {key: trace[key] for key in ("at", "round", "stage", "passed", "group", "commits")}
        proof.update(trace=trace["id"], handoff=handoff, suites=suites, template_sha256=snapshot["sha256"])
        if "integration" in suites:
            proof["integration_script_sha256"] = integration["script_sha256"]
        checks = state.setdefault("template_followup", {}).setdefault(run["key"], {}).setdefault(item["id"], {})
        checks[trace["id"]] = proof
        if repeated and item["status"] == "approved":
            current = freeze(state, snapshot["project"])["nodes"][item["node"]]
            if current.get("improvement") == item["id"] and not current.get("suspended"):
                _note_recurrence(state, run, {**proof, "suites": repeated, "change": item["id"], "node": item["node"]})


def _note_recurrence(state, run, proof):
    source = improvement_events.TEMPLATE_FOLLOWUP_FAILURE
    key = (proof["change"], proof["stage"], proof["commits"])
    if improvement_events._insert(state, run, source, key, "workflow", None, proof):
        return
    board = improvement_events._board(state, run)
    event = board["events"][improvement_events._id(source, key)]
    review = event.get("followup_review") or {}
    if event["state"] == "done" and review.get("resolution") == "verified":
        event.setdefault("followup_history", []).append({**review, "failure": event["evidence"]})
        del event["followup_review"]
        event.update(evidence=proof, at=proof["at"])
        improvement_events._assign(board, event, "workflow", None)


def _current_run(state, run):
    return (run.get("status") != "superseded" and
            state["requirements"][run["requirement"]]["active"] == run["version"])


def _recovery(state, run, event):
    if not event["active"] or event["state"] != "open" or not _current_run(state, run):
        return None
    failure = event["evidence"]
    traces = state.get("delivery_interactions", {}).get(run["key"], {})
    timeline = [row for row in traces.values() if row["kind"] == "check" and row["stage"] == failure["stage"]]
    if not timeline or not any(row["id"] == failure["trace"] and row["passed"] is False for row in timeline[:-1]):
        return None
    latest = timeline[-1]
    if latest["passed"] is not True:
        return None
    receipts = state.get("template_followup", {}).get(run["key"], {}).get(failure["change"], {})
    proof = receipts.get(latest["id"])
    flow = run.get("workflow") or {}
    commits = {task["repo"]: (task.get("change") or {}).get("commit") for task in run["tasks"]}
    if (not proof or proof["passed"] is not True or proof["round"] != flow.get("round")
            or flow.get("code_revision") != run.get("code_revision", 0)
            or proof["commits"] != latest["commits"] or proof["commits"] != commits
            or commits.keys() != failure["commits"].keys()
            or proof["template_sha256"] != failure["template_sha256"]
            or proof["template_sha256"] != (flow.get("template") or {}).get("sha256")
            or proof.get("integration_script_sha256") != failure.get("integration_script_sha256")
            or not failure["suites"].items() <= proof["suites"].items()):
        return None
    affected = commits if "integration" in failure["suites"] else [key.removeprefix("repo:") for key in failure["suites"]]
    changed = any(commits[repo] != failure["commits"][repo] for repo in affected)
    return {**proof, "kind": "changed_commit" if changed else "rerun"}


def present_recoveries(state, run, board):
    for child in board["children"]:
        for event in child["events"]:
            if event["source"] == improvement_events.TEMPLATE_FOLLOWUP_FAILURE and (proof := _recovery(state, run, event)):
                event["recovery"] = proof
    return board


def _review_followup(state, run, actor, payload):
    board = improvement_events._board(state, run)
    identifier = text(payload, "event", 32)
    child_id = text(payload, "child", 32)
    event = (board or {}).get("events", {}).get(identifier)
    if not event or event["source"] != improvement_events.TEMPLATE_FOLLOWUP_FAILURE or event["child"] != child_id:
        raise PlatformError("同套件失败事件不存在或超出当前交付范围", 404)
    revision = payload.get("revision")
    if type(revision) is not int or revision < 1:
        raise PlatformError("复核任务版本无效", 400)
    resolution = payload.get("resolution")
    if resolution not in ("verified", "dismiss"):
        raise PlatformError("请选择复核结论", 400)
    reason = _reason(payload)
    requested = text(payload, "recovery", 80) if resolution == "verified" else None
    if resolution == "dismiss" and payload.get("recovery"):
        raise PlatformError("无需跟进的结论不可附通过回执", 400)
    if previous := event.get("followup_review"):
        if ((previous["actor"]["id"], previous["revision"], previous["resolution"], previous["reason"],
             (previous.get("recovery") or {}).get("trace")) == (actor.identity, revision, resolution, reason, requested)):
            return event
        raise PlatformError("该失败事件已复核", 409)
    if not _current_run(state, run):
        raise PlatformError("当前需求版本已变化，历史失败复核记录仅供查看", 409)
    if not event["active"] or event["state"] != "open" or board["children"][child_id]["revision"] != revision:
        raise PlatformError("复核事件状态已变化，请刷新后处理", 409)
    review = {"actor": _actor(actor), "revision": revision, "resolution": resolution, "reason": reason, "at": now()}
    if resolution == "verified":
        proof = _recovery(state, run, event)
        if not proof or proof["trace"] != requested:
            raise PlatformError("当前提交与轮次缺少同阶段、同套件的有效通过回执，请刷新后核对", 409)
        review["recovery"] = proof
    event["followup_review"] = review
    improvement_events._resolve_event(board, event, {"action": REVIEW_FOLLOWUP})
    return event


def followup(state, item, visible_runs):
    summary = dict.fromkeys(("frozen", "accepted", "checked", "passed", "failed",
                             "pending_review", "verified_recovery", "dismissed_review"), 0)
    checks = []
    for run in visible_runs:
        if not (snapshot := _frozen_node(run, item)):
            continue
        summary["frozen"] += 1
        flow = run["workflow"]
        if any(_accepted_handoff(run, item, snapshot, entry["stages"]) for entry in (flow, *flow["history"])):
            summary["accepted"] += 1
        receipts = state.get("template_followup", {}).get(run["key"], {}).get(item["id"], {})
        summary["checked"] += bool(receipts)
        summary["passed"] += any(row["passed"] for row in receipts.values())
        summary["failed"] += any(not row["passed"] for row in receipts.values())
        checks.extend({**row, "run": run["key"], "requirement": run["requirement"], "version": run["version"]}
                      for row in receipts.values())
        board = improvement_events._board(state, run) or {}
        for event in board.get("events", {}).values():
            if event["source"] != improvement_events.TEMPLATE_FOLLOWUP_FAILURE or event["evidence"]["change"] != item["id"]:
                continue
            summary["pending_review"] += event["state"] == "open" and event["active"]
            resolution = (event.get("followup_review") or {}).get("resolution")
            summary["verified_recovery"] += resolution == "verified"
            summary["dismissed_review"] += resolution == "dismiss"
    comparison = "ready" if _comparison_baseline(state, item) else "missing_baseline"
    return {**summary, "comparison": comparison,
            "checks": sorted(reversed(checks), key=lambda row: row["at"], reverse=True)[:20]}


def recovery_usage(state, item, visible_runs):
    summary = dict.fromkeys(("frozen", "guided", "acknowledged"), 0)
    examples = []
    stage = item["source"]["native_recovery"]["stage"]
    for run in visible_runs:
        if not (snapshot := _frozen_node(run, item)):
            continue
        summary["frozen"] += 1
        records = [row for row in delivery_trace.evidence(state, run).values() if row["kind"] == "operation"
                   and row.get("checkpoint") == snapshot["sha256"] and row.get("stage") == stage]
        shown = next((row for row in reversed(records) if row["action"] == "native_recovery_attention"), None)
        acknowledged = next((row for row in reversed(records) if row["action"] == "native_recovery_guidance_acknowledged"), None)
        summary["guided"] += shown is not None
        summary["acknowledged"] += acknowledged is not None
        if row := acknowledged or shown:
            examples.append({"run": run["key"], "stage": stage, "trace": row["id"], "at": row["at"],
                             "acknowledged_by": acknowledged["actor"] if acknowledged else None})
    return {**summary, "examples": sorted(examples, key=lambda row: row["at"], reverse=True)[:20]}


def public(state, run, *, visible_followups=()):
    project = access.project_for_run(state, run)
    board = improvement_events._board(state, run)
    if not board:
        return None
    sources = {identifier: _baseline_source(state, run, source) for identifier in board["events"]
               if (source := _workflow_source(state, run, identifier))}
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
        if item.get("applied_revision") and item["node"] in STAGES:
            candidates[-1]["followup"] = followup(state, item, visible_followups)
        if item.get("applied_revision") and item["node"] == RECOVERY:
            candidates[-1]["recovery_usage"] = recovery_usage(state, item, visible_followups)
    targets = [{"id": req["id"], "title": req["title"], "version": req["active"]}
               for req in state["requirements"].values() if req["project"] == project and req["id"] != run["requirement"]
               and req["active"] is not None]
    return {"candidates": candidates, "sources": sources, "nodes": templates.SCHEMA, "targets": targets}
