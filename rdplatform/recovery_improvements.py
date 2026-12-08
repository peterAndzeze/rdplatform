"""Review operational interruptions against actual Git delivery evidence."""

import re
from hashlib import sha256

from . import access, delivery_trace, improvement_events
from .domain import PlatformError, now, text
from .git_workspace import GIT_OBJECT_ID
from .tracked import GIT_ARCHIVE_RECEIPT_SCHEMA


REVIEW = "review_native_recovery"
FOLLOWUP = "record_native_recovery_followup"
ACTIONS = {REVIEW, FOLLOWUP}
SOURCE = improvement_events.NATIVE_ROLE_INTERRUPTION
KIND = "native_recovery_review"
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
EMPTY_CHECK_ENTRIES = sha256(b"").hexdigest()
VISIBLE_OPTIONS = 20


def _baselines(run):
    return {task["repo"]: task["base"] for task in run["tasks"]}


def _commits(run):
    return {task["repo"]: task["change"]["commit"] for task in run["tasks"] if task.get("change")}


def _native_events(board):
    return (item for item in (board or {}).get("events", {}).values() if item["source"] == SOURCE)


def note_interruption(state, run, step, trace):
    flow = run["workflow"]
    recovery = step["recovery"]
    key = (run["key"], flow["id"], flow["round"], step["id"])
    commits = _commits(run)
    for row in (step.get("publication") or {}).get("repositories", ()):
        commits[row["repo"]] = row["commit"]
    proof = {"trace": trace["id"], "round": flow["round"], "stage": step["id"], "reason": recovery["reason"],
             "automatic_restarts": recovery["automatic_restarts"], "baselines": _baselines(run), "commits": commits}
    if improvement_events._insert(state, run, SOURCE, key, KIND, None, proof):
        event = improvement_events._board(state, run)["events"][improvement_events._id(SOURCE, key)]
        event["native_revision"] = 0


def _digest(value):
    return isinstance(value, str) and FINGERPRINT.fullmatch(value) is not None


def _verified_output(receipt):
    output = receipt.get("output")
    if not isinstance(output, str):
        return False
    try:
        return sha256(output.encode()).hexdigest() == receipt.get("output_sha256")
    except UnicodeError:
        return False


def _verified(state, run):
    flow = run.get("workflow") or {}
    requirement = state["requirements"].get(run["requirement"], {})
    if (run.get("kind") != "tracked" or run["status"] != "tracked_verified" or flow.get("status") != "completed"
            or requirement.get("active") != run["version"]):
        return None
    traces = delivery_trace.evidence(state, run)
    trace = next((traces[key] for key in reversed(traces) if traces[key]["kind"] == "check"
                  and traces[key]["stage"] == "test" and traces[key].get("round") == flow["round"]), None)
    commits = _commits(run)
    if (not trace or trace.get("passed") is not True or not commits or set(commits) != set(_baselines(run))
            or trace["commits"] != commits or not all(GIT_OBJECT_ID.fullmatch(sha) for sha in commits.values())):
        return None
    suites = trace["suites"]
    checks = trace.get("git_checks", {})
    expected_suites = {"repo:" + repo for repo in commits}
    integration = trace.get("integration_script_sha256")
    group = run.get("commit_group")
    if group:
        joint = run.get("integration_validation") or {}
        if (trace["group"] != group["id"] or not _digest(integration) or joint.get("group") != group["id"]
                or joint.get("script_sha256") != integration or joint.get("passed") is not True
                or joint.get("suite") != suites.get("integration") or joint.get("commits") != group["commits"]):
            return None
        expected_suites.add("integration")
    if set(suites) != expected_suites or set(checks) != expected_suites or any(value is not True for value in checks.values()):
        return None
    receipts = run.get("validation") or []
    actual = {row["repo"]: row for row in receipts}
    if len(receipts) != len(commits) or actual.keys() != commits.keys():
        return None
    for repo, row in actual.items():
        if (row.get("input") != "git_archive" or row.get("receipt_schema") != GIT_ARCHIVE_RECEIPT_SCHEMA
                or not _verified_output(row) or row.get("passed") is not True
                or type(row.get("returncode")) is not int or row["returncode"] != 0
                or row.get("commit") != commits[repo] or row.get("suite") != suites["repo:" + repo]
                or not all(_digest(row.get(field)) for field in ("output_sha256", "check_command_sha256", "check_entry_sha256"))):
            return None
    return {"run": run["key"], "trace": trace["id"], "round": flow["round"], "commits": commits, "suites": suites,
            "check_commands": {repo: row["check_command_sha256"] for repo, row in actual.items()},
            "check_entries": {repo: row["check_entry_sha256"] for repo, row in actual.items()},
            "integration_script_sha256": integration,
            "outputs": {repo: row["output_sha256"] for repo, row in actual.items()}, "at": trace["at"]}


def _stage_restarts(run, stage):
    step = next(row for row in run["workflow"]["stages"] if row["id"] == stage)
    return step.get("recovery", {}).get("automatic_restarts", 0)


def _incident_proof(state, run, event, proof):
    incident = event["evidence"]
    if (not proof or proof["round"] != incident["round"] or _baselines(run) != incident["baselines"]
            or not incident["commits"].items() <= proof["commits"].items()):
        return None
    events = delivery_trace.evidence(state, run)
    origin = events.get(incident["trace"], {})
    if (origin.get("action") != "native_recovery_attention" or origin.get("stage") != incident["stage"]
            or origin.get("round") != incident["round"]):
        return None
    return {**proof, "automatic_restarts": _stage_restarts(run, incident["stage"])}


def observe_verification(state, run):
    board = improvement_events._board(state, run)
    pending = [event for event in _native_events(board) if event["state"] == "open" and not event.get("recovery")]
    if not pending:
        return
    proof = _verified(state, run)
    for event in pending:
        if recovery := _incident_proof(state, run, event, proof):
            event["recovery"] = recovery
            event["native_revision"] += 1
            board["children"][event["child"]]["revision"] += 1


def _actor(actor):
    return {"id": actor.identity, "name": actor.name}


def _followup_proof(state, run, event, other):
    recovery = event["recovery"]
    if (other["requirement"] == run["requirement"] or access.project_for_run(state, other) != access.project_for_run(state, run)):
        return None
    proof = _verified(state, other)
    if (not proof or proof["commits"] == recovery["commits"] or proof["at"] <= event["native_review"]["at"]
            or EMPTY_CHECK_ENTRIES in recovery["check_entries"].values()
            or any(proof[key] != recovery[key] for key in ("suites", "check_commands", "check_entries", "integration_script_sha256"))):
        return None
    return {**proof, "automatic_restarts": _stage_restarts(other, event["evidence"]["stage"])}


def template_source(state, run, identifier):
    board = improvement_events._board(state, run)
    event = (board or {}).get("events", {}).get(identifier)
    if (not event or event["source"] != SOURCE or not event["active"] or event["state"] != "done"
            or (event.get("native_review") or {}).get("resolution") != "verified"):
        return None
    original = event.get("recovery")
    followup = event.get("native_followup")
    other = state["runs"].get(followup["run"]) if followup else None
    if not (original and other and (current := _followup_proof(state, run, event, other))
            and all(followup[key] == value for key, value in current.items())):
        return None
    interruption = event["evidence"]
    traces = delivery_trace.evidence(state, run)
    origin = traces.get(interruption["trace"], {})
    verified = traces.get(original["trace"], {})
    if (origin.get("action") != "native_recovery_attention" or origin.get("stage") != interruption["stage"]
            or origin.get("round") != original["round"] or verified.get("stage") != "test"
            or verified.get("passed") is not True or verified.get("round") != original["round"]
            or verified.get("commits") != original["commits"]):
        return None
    return {"kind": "native_recovery", "revision": event["native_revision"],
            "evidence": [interruption["trace"], original["trace"], followup["trace"]],
            "native_recovery": {"stage": interruption["stage"], "repositories": sorted(original["commits"]),
                                "requirement": run["requirement"], "reviewed_by": event["native_review"]["actor"],
                                "original": {"run": run["key"], "requirement": run["requirement"], "trace": original["trace"]},
                                "followup": {"run": other["key"], "requirement": other["requirement"], "trace": followup["trace"]}}}


def _visible(state, actor, run):
    return access.allowed(state, actor, access.project_for_run(state, run), repos=access.repositories(run), environment="test")


def present_event(state, run, event, actor, visible_runs=()):
    entry = dict(event)
    if recovery := event.get("recovery"):
        entry["recovery_current"] = _incident_proof(state, run, event, _verified(state, run)) == recovery
    if followup := event.get("native_followup"):
        target = state["runs"].get(followup["run"])
        if target and _visible(state, actor, target):
            proof = _followup_proof(state, run, event, target)
            entry["followup_current"] = bool(proof and all(followup[key] == value for key, value in proof.items()))
        else:
            entry.pop("native_followup")
            entry["followup_unavailable"] = True
    elif (event.get("native_review") or {}).get("resolution") == "verified":
        options = []
        for target in reversed(visible_runs):
            if _visible(state, actor, target) and (proof := _followup_proof(state, run, event, target)):
                requirement = state["requirements"][target["requirement"]]
                options.append({key: proof[key] for key in ("run", "trace", "automatic_restarts")} |
                               {"requirement": requirement["id"], "title": requirement["title"]})
                if len(options) == VISIBLE_OPTIONS:
                    break
        entry["followup_options"] = options
    return entry


def present_board(state, run, board, actor, visible_runs):
    for child in board["children"]:
        if child["kind"] == KIND:
            child["events"] = [present_event(state, run, item, actor, visible_runs) for item in child["events"]]
    return board


def apply(state, run, actor, action, payload):
    extra = {"resolution", "reason"} if action == REVIEW else {"followup", "trace"}
    if set(payload) != {"run", "event", "revision", *extra}:
        raise PlatformError("岗位恢复复核须提供当前事件和完整证据", 400)
    board = improvement_events._board(state, run)
    event = (board or {}).get("events", {}).get(text(payload, "event", 32))
    if not event or event["source"] != SOURCE:
        raise PlatformError("岗位中断事件不存在或超出当前交付范围", 404)
    revision = payload["revision"]
    if type(revision) is not int or revision < 0:
        raise PlatformError("岗位中断复核版本无效", 400)
    if action == REVIEW:
        decision = {"resolution": payload.get("resolution"), "reason": text(payload, "reason", 400), "actor": _actor(actor)}
        if decision["resolution"] not in ("verified", "dismiss") or not decision["reason"].isprintable():
            raise PlatformError("请选择复核结论并记录单行依据", 400)
        if previous := event.get("native_review"):
            if all(previous[key] == value for key, value in decision.items()):
                return present_event(state, run, event, actor)
            raise PlatformError("该岗位中断已有复核结果", 409)
        if revision != event["native_revision"] or event["state"] != "open":
            raise PlatformError("岗位中断证据已变化，请刷新", 409)
        if decision["resolution"] == "verified":
            proof = _incident_proof(state, run, event, _verified(state, run))
            if proof is None or proof != event.get("recovery"):
                raise PlatformError("确认恢复须核对原交付同轮次的固定 Git 通过回执", 409)
        event["native_review"] = {**decision, "at": now()}
        improvement_events._resolve_event(board, event, {"trace": event["recovery"]["trace"]}
                                          if decision["resolution"] == "verified" else {})
    else:
        if (event.get("native_review") or {}).get("resolution") != "verified":
            raise PlatformError("请先复核原交付的有效恢复回执", 409)
        target = state["runs"].get(text(payload, "followup", 80))
        if (not target or access.project_for_run(state, target) != access.project_for_run(state, run)
                or not _visible(state, actor, target)):
            raise PlatformError("后续交付不存在或超出当前授权范围", 404)
        proof = _followup_proof(state, run, event, target)
        if not proof or proof["trace"] != payload.get("trace"):
            raise PlatformError("请选择另一条已验收需求更新的 Git 提交与适用的同套件回执", 409)
        if previous := event.get("native_followup"):
            if previous["recorded_by"] == _actor(actor) and all(previous[key] == value for key, value in proof.items()):
                return present_event(state, run, event, actor)
            raise PlatformError("该岗位中断已有后续交付证据", 409)
        if revision != event["native_revision"]:
            raise PlatformError("岗位中断证据已变化，请刷新", 409)
        event["native_followup"] = {**proof, "recorded_by": _actor(actor), "recorded_at": now()}
        board["children"][event["child"]]["revision"] += 1
    event["native_revision"] += 1
    return present_event(state, run, event, actor)
