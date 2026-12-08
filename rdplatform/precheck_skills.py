"""Project-scoped versions for single-repository retained precheck repair.

Only the trusted native evaluation runner calls record_candidate. Platform
actions may select an existing version for approval or rollback within a write
transaction. They must never accept comparison reports from request payloads.
"""

import json
import re
from copy import deepcopy
from functools import wraps
from hashlib import sha256

from . import access, delivery_trace, improvement_events, maintenance, precheck_compatibility, precheck_evaluation
from . import precheck_profiles
from .domain import PlatformError, activity, entity, now
from .git_workspace import GIT_OBJECT_ID


BASELINE = "baseline"
HASH = re.compile(r"[0-9a-f]{64}\Z")
REPORT_FIELDS = ("protocol_sha256", "requests", "verification", "rejection", "elapsed_ms", "reworks",
                 "first_proposal_verification")


def with_execution_receipts(strategies):
    """Keep the approved structured protocol and label receipts it actually produced."""
    registry = dict(strategies or {})
    strategy = precheck_profiles.STRUCTURED
    active = registry.get(strategy)
    if active is None:
        return registry
    protocol, propose = active
    accepted_protocol, builtin_proposal = precheck_profiles.builtin()[strategy]
    if protocol != accepted_protocol or propose is not builtin_proposal:
        return registry

    @wraps(propose)
    def recorded(*args, **kwargs):
        patch, receipt = propose(*args, **kwargs)
        return patch, {**receipt, "precheck_strategy": strategy}

    registry[strategy] = protocol, recorded
    return registry


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return sha256(encoded).hexdigest()


def _ledger(state, project):
    return state.get("precheck_skills", {}).get(project)


def _protocol(manifest, strategy):
    value = manifest.get(strategy) if isinstance(strategy, str) else None
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise PlatformError("当前服务没有运行这一预检修复协议的固定制品", 409)
    return value


def _pin(version, strategy, protocol, generation):
    return {"version": version, "strategy": strategy, "protocol_sha256": protocol, "generation": generation}


def snapshot(state, project, manifest):
    """Freeze the exact active artifact and activation generation for a new retry."""
    ledger = _ledger(state, project)
    version = ledger["active"] if ledger else BASELINE
    generation = ledger["generation"] if ledger else 0
    if version == BASELINE:
        protocol = _protocol(manifest, BASELINE)
        if ledger and protocol != ledger["baseline_sha256"]:
            raise PlatformError("预检基线制品已变化", 409)
        return _pin(BASELINE, BASELINE, protocol, generation)
    row = entity(ledger["versions"], version, "预检修复版本")
    if row["status"] != "active" or row["protocol_sha256"] != _protocol(manifest, row["strategy"]):
        raise PlatformError("生效的预检修复制品已变化", 409)
    return _pin(version, row["strategy"], row["protocol_sha256"], generation)


def require_current(state, project, pin, manifest):
    current = snapshot(state, project, manifest)
    if pin != current:
        raise PlatformError("预检修复的启用轮次已变化，请重新发起", 409)
    return current


def _owner(db, state, actor, project):
    if actor.workspace != state["workspace"]:
        raise PlatformError("预检修复审批需要当前空间的已登记管理员", 403)
    actor = maintenance.check_actor(db, actor, owner=True, registered=True)
    row = entity(state["projects"], project, "项目")
    repos = access.project_repositories(row)
    access.require(state, actor, project, repos=repos, write_repos=repos, environment="test", permission="test")
    return actor


def _capture(state, run, manifest, max_output_tokens):
    run_key = run["key"]
    req = entity(state["requirements"], run["requirement"], "需求")
    project = req["project"]
    revision = next((row for row in req["revisions"] if row["number"] == run["version"]), None)
    flow = run.get("workflow") or {}
    configuration = flow.get("development") or {}
    step = next((row for row in flow.get("stages", ()) if row["id"] == "development"), {})
    feedback = step.get("precheck_failure") or {}
    receipt = step.get("receipt") or {}
    check = receipt.get("check") or {}
    if (run["kind"] != "tracked" or run.get("status") == "superseded" or req.get("sample")
            or req["active"] != run["version"] or not revision or revision.get("status") != "confirmed"
            or len(run["tasks"]) != 1 or flow.get("status") != "blocked" or step.get("status") != "failed"
            or configuration.get("repositories") or configuration.get("remote_pr") or step.get("publication")
            or not feedback or type(check.get("returncode")) is not int or check["returncode"] != 1
            or not isinstance(check.get("output"), str) or sha256(check["output"].encode()).hexdigest() != feedback.get("check_sha256")):
        raise PlatformError("预检对照需要当前需求的固定失败草稿和真实仓库预检", 409)
    task = run["tasks"][0]
    scope = (task["repo"], task["base"])
    model = configuration.get("model") or {}
    if (task.get("change") or (feedback.get("repo"), feedback.get("base")) != scope
            or (receipt.get("repo"), receipt.get("base")) != scope
            or receipt.get("request") != feedback.get("request") or check.get("suite") != feedback.get("suite")):
        raise PlatformError("预检失败证据与固定仓库、检查或原模型请求不一致", 409)
    anchor = {"repo": task["repo"], "base": task["base"],
              **{key: feedback.get(key) for key in improvement_events.PRECHECK_INPUT_FIELDS}}
    board = state.get("delivery_improvements", {}).get(run_key, {})
    traces = delivery_trace.evidence(state, run)
    matches = []
    for event in board.get("events", {}).values():
        evidence = event["evidence"]
        trace = traces.get(evidence.get("trace")) or {}
        if (event["source"] == improvement_events.MODEL_PRECHECK and event["active"] and event["state"] == "open"
                and all(evidence.get(key) == value for key, value in anchor.items())
                and trace.get("kind") == "model" and trace.get("outcome") == "check_failed"
                and (trace.get("request"), trace.get("repo"), trace.get("model"), trace.get("round"))
                == (feedback.get("request"), task["repo"], model.get("model"), flow["round"])):
            matches.append(event["id"])
    if len(matches) != 1:
        raise PlatformError("找不到唯一有效的原仓库预检失败诊断", 409)
    requirement = {"id": req["id"], "title": req["title"], "version": run["version"], "source": revision["source"]}
    checkpoint = precheck_evaluation.freeze_checkpoint({
        "workspace": state["workspace"], "project": project, "run": run_key, "requirement": req["id"], "version": run["version"],
        "repo": task["repo"], "base": task["base"], "draft": feedback.get("draft_commit"), "paths": configuration.get("paths"),
        "requirement_sha256": _digest(requirement), "command_sha256": feedback.get("command_sha256"),
        "failure_sha256": feedback["check_sha256"], "model": model, "max_calls": 2, "max_output_tokens": max_output_tokens,
    })
    return {"checkpoint": checkpoint, "event": matches[0], "active": snapshot(state, project, manifest),
            "evidence_revision": run.get("evidence_revision", 0), "content_sha256": _digest(revision["source"].strip())}


def freeze_source(db, state, actor, run_key, manifest, *, max_output_tokens):
    """Freeze a native failed run. The runner also checks the actual Git pin and recipe."""
    if actor.workspace != state["workspace"]:
        raise PlatformError("预检修复评测需要当前空间的已登记管理员", 403)
    run = entity(state["runs"], run_key, "真实交付")
    project = access.project_for_run(state, run)
    actor = _owner(db, state, actor, project)
    source = _capture(state, run, manifest, max_output_tokens)
    return {**source, "authority": access.subject(db, state, actor, project)}


def _require_source(db, state, source, manifest):
    checkpoint = source["checkpoint"]
    project = checkpoint["project"]
    authority = source["authority"]
    if (not authority.get("registered") or authority.get("kind") != "member"
            or not access.execution_allowed(db, state, authority, project, repos=(checkpoint["repo"],),
                                            write_repos=(checkpoint["repo"],), environment="test", permission="test")):
        raise PlatformError("预检对照的原发起人项目授权已变化", 403)
    run = entity(state["runs"], checkpoint["run"], "真实交付")
    live = _capture(state, run, manifest, checkpoint["max_output_tokens"])
    if live != {key: value for key, value in source.items() if key not in {"authority", "binding_sha256", "compatibility_sha256"}}:
        raise PlatformError("预检对照的原失败输入或生效协议已变化", 409)


def _normalize_report(source, report, protocol):
    comparison = precheck_evaluation.compare(report)
    arms = comparison["arms"]
    if (report["checkpoint"] != source["checkpoint"] or not comparison["eligible"]
            or arms["control"]["protocol_sha256"] != source["active"]["protocol_sha256"]
            or arms["candidate"]["protocol_sha256"] != protocol):
        raise PlatformError("预检修复需要原固定失败及同一对照协议下的真实独立收益", 409)
    recorded = {name: {"checkpoint_digest": source["checkpoint"]["digest"],
                       **{key: arm[key] for key in REPORT_FIELDS if key in arm}}
                for name, arm in arms.items()}
    normalized = {"checkpoint": source["checkpoint"], "arms": recorded}
    identity = comparison["report_sha256"]
    compatibility = precheck_compatibility.validated(source, report.get("compatibility"), arms["candidate"]["verification"])
    if compatibility is not None:
        if not precheck_compatibility.passed(compatibility):
            raise PlatformError("历史兼容检查未通过，无法登记或批准候选", 409)
        normalized["compatibility"] = compatibility
        identity = _digest([identity, compatibility])
    return {"report": normalized, "id": identity,
            "verdict": comparison["verdict"], "reason": comparison["reason"]}


def _request_ids(evidence):
    return [request["request"] for item in evidence for arm in item["report"]["arms"].values() for request in arm["requests"]]


def require_independent_sources(primary, holdout):
    a, b = primary["checkpoint"], holdout["checkpoint"]
    if (a["project"] != b["project"] or a["requirement"] == b["requirement"] or a["draft"] == b["draft"]
            or primary["content_sha256"] == holdout["content_sha256"] or primary["active"] != holdout["active"]
            or (a["model"], a["max_calls"], a["max_output_tokens"]) != (b["model"], b["max_calls"], b["max_output_tokens"])):
        raise PlatformError("独立复测需要同一项目的另一项需求及相同两组修复协议和预算", 409)


def _verify_pair(db, state, manifest, strategy, first, second):
    protocol = _protocol(manifest, strategy)
    require_independent_sources(first[0], second[0])
    evidence = []
    for source, report in (first, second):
        _require_source(db, state, source, manifest)
        evidence.append({"source": source, **_normalize_report(source, report, protocol)})
    ids = _request_ids(evidence)
    if len(set(ids)) != len(ids):
        raise PlatformError("独立复测不能复用原对照的模型请求", 409)
    return evidence


def _public_version(row):
    return deepcopy({key: value for key, value in row.items() if key != "evidence"})


def record_candidate(db, state, actor, manifest, strategy, primary_source, primary_report, independent_source, independent_report):
    """Persist a pending version from two genuine, separately measured native experiments."""
    project = primary_source["checkpoint"]["project"]
    actor = _owner(db, state, actor, project)
    evidence = _verify_pair(db, state, manifest, strategy, (primary_source, primary_report), (independent_source, independent_report))
    identity = _digest(sorted(item["id"] for item in evidence))
    active = primary_source["active"]
    prior = _ledger(state, project)
    for row in (prior or {}).get("versions", {}).values():
        if row["comparison_sha256"] == identity:
            return _public_version(row)
    incoming_requests = set(_request_ids(evidence))
    for entry in state.get("precheck_skills", {}).values():
        if any(incoming_requests.intersection(_request_ids(row["evidence"])) for row in entry["versions"].values()):
            raise PlatformError("已登记的模型请求不能用作另一轮预检对照", 409)
    ledger = state.setdefault("precheck_skills", {}).setdefault(project, {
        "active": BASELINE, "generation": 0, "baseline_sha256": _protocol(manifest, BASELINE), "versions": {}, "history": [],
    })
    version = f"v{len(ledger['versions']) + 1}"
    comparisons = [{"id": item["id"], "run": item["source"]["checkpoint"]["run"], "event": item["source"]["event"],
                    "verdict": item["verdict"], "reason": item["reason"],
                    **({"compatibility": item["report"]["compatibility"]} if "compatibility" in item["report"] else {})}
                   for item in evidence]
    row = {"id": version, "status": "review", "strategy": strategy, "protocol_sha256": _protocol(manifest, strategy),
           "previous": dict(active), "comparison_sha256": identity, "comparisons": comparisons, "created_at": now(),
           "evidence": deepcopy(evidence)}
    ledger["versions"][version] = row
    _history(state, ledger, row, actor, "recorded")
    return _public_version(row)


def _history(state, ledger, row, actor, operation):
    ledger["history"].append({"action": operation, "version": row["id"], "generation": ledger["generation"],
                              "actor": actor.identity, "at": now()})
    activity(state, "单仓预检修复 Skill", f"{row['id']} · {operation}", row["comparisons"][0]["run"], actor=actor)


def _decision(db, state, actor, payload):
    if (not isinstance(payload, dict) or payload.keys() != {"project", "version", "generation"}
            or type(payload["generation"]) is not int):
        raise PlatformError("请选择预检修复版本和当前启用轮次", 400)
    project = payload["project"]
    actor = _owner(db, state, actor, project)
    ledger = entity(state.get("precheck_skills", {}), project, "单仓预检修复 Skill")
    row = entity(ledger["versions"], payload["version"], "预检修复版本")
    if ledger["generation"] != payload["generation"]:
        raise PlatformError("预检修复的启用轮次已变化", 409)
    return project, actor, ledger, row


def approve(db, state, actor, payload, manifest, *, validate_source=None):
    project, actor, ledger, row = _decision(db, state, actor, payload)
    if (row["status"] != "review" or row["previous"] != snapshot(state, project, manifest)
            or row["protocol_sha256"] != _protocol(manifest, row["strategy"])):
        raise PlatformError("预检修复制品或待审批版本已变化", 409)
    pairs = [(item["source"], item["report"]) for item in row["evidence"]]
    evidence = _verify_pair(db, state, manifest, row["strategy"], *pairs)
    if validate_source is not None:
        for source, _ in pairs:
            if not isinstance(source.get("binding_sha256"), str) or not HASH.fullmatch(source["binding_sha256"]):
                raise PlatformError("该预检版本缺少可核对的仓库身份，请重新评测", 409)
            validate_source(db, actor, source)
    if _digest(sorted(item["id"] for item in evidence)) != row["comparison_sha256"]:
        raise PlatformError("待审批预检修复的评测证据已变化", 409)
    previous = ledger["versions"].get(ledger["active"])
    if previous:
        previous["status"] = "inactive"
    row["status"] = "active"
    ledger.update(active=row["id"], generation=ledger["generation"] + 1)
    _history(state, ledger, row, actor, "approved")
    return snapshot(state, project, manifest)


def rollback(db, state, actor, payload, manifest):
    project, actor, ledger, row = _decision(db, state, actor, payload)
    if ledger["active"] != row["id"] or row["status"] != "active":
        raise PlatformError("只有当前启用的预检修复版本可以回退", 409)
    previous = row["previous"]
    version = previous["version"]
    fallback = ledger["versions"].get(version)
    if (previous["protocol_sha256"] != _protocol(manifest, previous["strategy"])
            or (version == BASELINE and previous["protocol_sha256"] != ledger["baseline_sha256"])
            or (version != BASELINE and (not fallback or fallback["status"] != "inactive"
                                         or (fallback["strategy"], fallback["protocol_sha256"])
                                         != (previous["strategy"], previous["protocol_sha256"])))):
        raise PlatformError("无法恢复曾启用的预检修复制品", 409)
    if fallback:
        fallback["status"] = "active"
    row["status"] = "rolled_back"
    ledger.update(active=version, generation=ledger["generation"] + 1)
    _history(state, ledger, row, actor, "rolled_back")
    return snapshot(state, project, manifest)


def _active_after(versions, event):
    if event["action"] == "approved":
        return event["version"]
    if event["action"] == "rolled_back":
        return versions[event["version"]]["previous"]["version"]


def _verified_use(state, run, versions, activations):
    flow = run.get("workflow") or {}
    if run.get("kind") != "tracked" or len(run["tasks"]) != 1 or len(run.get("validation") or ()) != 1:
        return None
    step = next((row for row in flow.get("stages", ()) if row["id"] == "development"), {})
    receipt = step.get("receipt") or {}
    pin = receipt.get("precheck_skill") or {}
    generation, version = pin.get("generation"), pin.get("version")
    entry = versions.get(version)
    if (step.get("status") != "completed" or not entry or type(generation) is not int
            or activations.get(generation) != version
            or receipt.get("precheck_strategy") != entry["strategy"]
            or pin != _pin(version, entry["strategy"], entry["protocol_sha256"], generation)):
        return None

    task, = run["tasks"]
    tested, = run["validation"]
    repo, base = task["repo"], task["base"]
    change = task.get("change") or {}
    commit, request = receipt.get("commit"), delivery_trace.request_id(receipt.get("request"))
    check = receipt.get("check") or {}
    failure = receipt.get("precheck_input") or {}
    suite = failure.get("suite")
    if (not isinstance(commit, str) or not GIT_OBJECT_ID.fullmatch(commit) or not request or not suite
            or request == failure.get("request") or not all(failure.get(key) for key in improvement_events.PRECHECK_INPUT_FIELDS)
            or (receipt.get("repo"), receipt.get("base"), check.get("suite")) != (repo, base, suite)
            or type(check.get("returncode")) is not int or check["returncode"] != 0
            or (change.get("commit"), change.get("candidate_ref")) != (commit, f"refs/ai-rd/{state['workspace']}/{run['key']}/{commit}")
            or (tested.get("repo"), tested.get("commit"), tested.get("input"), tested.get("suite")) != (repo, commit, "git_archive", suite)
            or tested.get("passed") is not True or type(tested.get("returncode")) is not int or tested["returncode"] != 0):
        return None

    board = state.get("delivery_improvements", {}).get(run["key"], {})
    recovery = step.get("precheck_recovery") or {}
    event = board.get("events", {}).get(recovery.get("event")) or {}
    evidence, resolution = event.get("evidence") or {}, event.get("resolved_by") or {}
    commits = {repo: commit}
    if ((recovery.get("commit"), recovery.get("request")) != (commit, request)
            or (event.get("source"), event.get("state"), event.get("active")) != (improvement_events.MODEL_PRECHECK, "done", True)
            or (evidence.get("repo"), evidence.get("base")) != (repo, base)
            or any(evidence.get(key) != failure[key] for key in improvement_events.PRECHECK_INPUT_FIELDS)
            or (resolution.get("request"), resolution.get("commits")) != (request, commits)):
        return None
    trace = delivery_trace.evidence(state, run).get(resolution.get("trace")) or {}
    if ((trace.get("kind"), trace.get("stage"), trace.get("round"), trace.get("commits"))
            != ("check", "test", flow["round"], commits)
            or trace.get("passed") is not True or trace.get("git_checks", {}).get("repo:" + repo) is not True):
        return None
    return version, {"run": run["key"], "requirement": run["requirement"], "requirement_version": run["version"],
                     "generation": generation, "repo": repo, "commit": commit, "event": event["id"],
                     "trace": trace["id"], "request": request, "verified_at": trace["at"]}


def public(state, actor, project, manifest):
    ledger = _ledger(state, project)
    row = state["projects"].get(project)
    if (not ledger or not row or actor.workspace != state["workspace"]
            or not access.allowed(state, actor, project, repos=access.project_repositories(row), environment="test")):
        return None
    visible = {key: {**_public_version(version), "available": manifest.get(version["strategy"]) == version["protocol_sha256"], "usage": []}
               for key, version in ledger["versions"].items() if access.allowed(
                   state, actor, project, repos={item["source"]["checkpoint"]["repo"] for item in version["evidence"]},
                   environment="test")}
    history, activations = [], {}
    for event in ledger["history"]:
        target = _active_after(ledger["versions"], event)
        if target is not None:
            activations[event["generation"]] = target
        if event["version"] in visible:
            history.append({**event, **({"active_after": target} if target is not None else {})})

    for key, job in state.get("precheck_evaluations", {}).get(project, {}).items():
        version = visible.get(job.get("pending_version"))
        if (job["status"] == "completed" and version and "evaluation" not in version
                and job["protocol"] == version["protocol_sha256"] and job["strategy"] == version["strategy"]
                and access.allowed(state, actor, project, repos={case["repo"] for case in job["cases"]}, environment="test")):
            version["evaluation"] = key

    if activations and visible:
        for run in state["runs"].values():
            if (access.project_for_run(state, run) == project
                    and access.allowed(state, actor, project, repos=access.repositories(run), environment="test")
                    and (use := _verified_use(state, run, visible, activations))):
                version, proof = use
                visible[version]["usage"].append(proof)
        for version in visible.values():
            version["usage"].sort(key=lambda use: (use["verified_at"], use["run"]), reverse=True)
    return {"active": ledger["active"], "generation": ledger["generation"],
            "history": history, "versions": visible}
