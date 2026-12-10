"""Policy-bound quality receipts and human-reviewed local repair authority."""

import json
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from . import access, improvement_events, maintenance, quality_scan
from .coordination import commit_group
from .domain import PlatformError, activity, now, text


REVIEW = "review_quality_gate"
RETRY = "retry_quality_gate"
ACTIONS = {REVIEW, RETRY}
RECEIPTS = "quality_gate_history"
FAILED = "当前提交组未通过安全与质量门禁，请核对质量回执"
INVALID = "固定提交组缺少可核验的质量门禁回执"
AUTHORIZATION_CHANGED = "质量门禁重试的原人员、员工或仓库文件授权已变化"


def freeze(state, run):
    if any(link["requirement"] == run["requirement"] and link["version"] == run["version"]
           for link in state.get("github_issue_links", {}).values()):
        run.setdefault("quality_policy", quality_scan.POLICY)


def group(workspace, run):
    if frozen := run.get("commit_group"):
        return frozen
    tasks = run["tasks"]
    return commit_group(workspace, run["key"], tasks) if len(tasks) == 1 and tasks[0].get("change") else None


def _current(run):
    return next(reversed(run.get(RECEIPTS, ())), None)


def _matches(run, receipt, expected):
    return bool(receipt and expected and receipt.get("policy") == run.get("quality_policy")
                and receipt.get("round") == (run.get("workflow") or {}).get("round")
                and receipt.get("group") == expected["id"] and receipt.get("commits") == expected["commits"])


def deployment_receipt(run):
    receipt = _current(run)
    if "quality_policy" in run and _matches(run, receipt, run.get("commit_group")) and receipt["passed"] is True:
        return {key: receipt[key] for key in ("id", "policy", "group")}


def deployment_passed(run):
    return "quality_policy" not in run or deployment_receipt(run) is not None


def failure(state, run):
    receipt = _current(run)
    return receipt if receipt and receipt["passed"] is False and _matches(run, receipt, group(state["workspace"], run)) else None


def _configuration_sha256(run):
    configuration = run["workflow"].get("development")
    tasks = [{key: task.get(key) for key in ("repo", "base", "managed_repo", "git_source")} for task in run["tasks"]]
    return sha256(json.dumps([configuration, tasks], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def capture_developer(run, employee, lease):
    if not run.get("quality_policy") or run["workflow"].get("quality_retry"):
        return
    run["workflow"]["quality_source"] = {"configuration_sha256": _configuration_sha256(run),
        "employee": {"id": employee.identity, "name": employee.name, "role": "业务系统开发", "kind": "employee",
                     "generation": lease["access_generation"]}}


def _authorized(db, state, run, authority):
    flow = run.get("workflow", {})
    source = flow.get("quality_source") or {}
    original = flow.get("quality_authority") or {}
    model = (flow.get("development") or {}).get("model", {})
    if (not source or not original.get("registered") or model.get("transport") != "managed-qwen"
            or source["configuration_sha256"] != _configuration_sha256(run)):
        return False
    project = access.project_for_run(state, run)
    repos = access.repositories(run)
    return (access.execution_allowed(db, state, original, project, repos=repos, write_repos=repos)
            and access.execution_allowed(db, state, source["employee"], project, repos=repos, write_repos=repos)
            and access.execution_allowed(db, state, authority, project, repos=repos, write_repos=repos, environment="test"))


def retry_authorized(db, state, run):
    flow = run.get("workflow", {})
    retry = flow.get("quality_retry")
    return not retry or (retry["round"] == flow["round"] and _authorized(db, state, run, retry["authority"]))


def require_retry(db, state, run):
    if not retry_authorized(db, state, run):
        raise PlatformError(AUTHORIZATION_CHANGED, 403)


def _findings_in_scope(run, receipt):
    configuration = run["workflow"].get("development") or {}
    if plan := configuration.get("repositories"):
        paths = {entry["repo"]: entry["paths"] for entry in plan}
    else:
        paths = {run["tasks"][0]["repo"]: configuration.get("paths", ())}
    return not receipt.get("findings_truncated") and all(
        row["line"] > 0 and row["path"] in paths.get(row["repo"], ()) for row in receipt["findings"]
    )


def prepare_retry(db, state, run, actor, payload):
    actor = maintenance.check_actor(db, actor, owner=True, registered=True)
    receipt = failure(state, run)
    if (payload.keys() != {"run", "gate"} or not receipt or receipt["id"] != payload.get("gate")
            or not receipt.get("review") or run["workflow"]["status"] != "blocked"):
        raise PlatformError("请选择当前失败提交组中已人工复核的质量门禁", 409)
    authority = access.subject(db, state, actor, access.project_for_run(state, run))
    if not _authorized(db, state, run, authority):
        raise PlatformError(AUTHORIZATION_CHANGED, 403)
    if not _findings_in_scope(run, receipt):
        raise PlatformError("质量发现超出原授权文件或扫描范围，须先修正范围依据", 409)
    return {"gate": receipt["id"], "authority": authority, "round": run["workflow"]["round"] + 1}


def review(db, state, run, actor, payload):
    actor = maintenance.check_actor(db, actor, registered=True)
    receipt = failure(state, run)
    if payload.keys() != {"run", "gate", "reason"} or not receipt or receipt["id"] != payload.get("gate"):
        raise PlatformError("请选择当前失败提交组的质量门禁回执", 409)
    reason = text(payload, "reason", 500)
    user = {"id": actor.identity, "name": actor.name}
    if previous := receipt.get("review"):
        if previous["actor"] == user and previous["reason"] == reason:
            return receipt
        raise PlatformError("该质量回执已经人工复核", 409)
    result = {"actor": user, "reason": reason, "at": now()}
    receipt["review"] = result
    improvement_events.review_quality_failure(state, run, receipt, result)
    activity(state, "质量门禁失败已人工复核", receipt["id"], run["key"], actor=actor)
    return receipt


def _valid_checks(result, repositories):
    checks, findings = result.get("checks"), result.get("findings")
    if not isinstance(checks, list) or len(checks) != len(repositories) or not isinstance(findings, list):
        return False
    if any(not isinstance(row, dict) or not isinstance(row.get("repo"), str) or type(row.get("passed")) is not bool
           for row in checks):
        return False
    return ({row["repo"] for row in checks} == repositories and type(result.get("passed")) is bool
            and result["passed"] == all(row["passed"] for row in checks)
            and (not findings if result["passed"] else bool(findings))
            and all(isinstance(row, dict) and row.keys() == {"repo", "path", "line", "rule", "message"}
                    and isinstance(row["repo"], str) and row["repo"] in repositories
                    and all(isinstance(row[field], str) for field in ("path", "rule", "message"))
                    and type(row["line"]) is int and row["line"] >= 0 for row in findings))


def record(state, run, result):
    expected = group(state["workspace"], run)
    if (not expected or expected != commit_group(state["workspace"], run["key"], run["tasks"])
            or not isinstance(result, dict) or result.get("input") != "git_archive"
            or result.get("policy") != run["quality_policy"] or result.get("group") != expected["id"]
            or not isinstance(result.get("at"), str)
            or result.get("commits") != expected["commits"] or not _valid_checks(result, set(access.repositories(run)))):
        return None
    flow = run["workflow"]
    retry = flow.get("quality_retry")
    history = run.setdefault(RECEIPTS, [])
    predecessor = next((row for row in history if retry and row["id"] == retry["gate"]), None)
    if retry and (not predecessor or predecessor["group"] == expected["id"]):
        return None
    record = {**deepcopy(result), "id": "QG-" + uuid4().hex, "round": flow["round"]}
    if predecessor:
        record["retry_of"] = predecessor["id"]
    history.append(record)
    flow.pop("quality_retry", None)
    if not record["passed"]:
        improvement_events.note_quality_failure(state, run, record)
    elif predecessor:
        earlier = {row["id"]: row for row in history[:-1]}
        while predecessor:
            predecessor["replacement"] = {"gate": record["id"], "group": record["group"], "at": record["at"]}
            improvement_events.finish_quality_failure(state, run, predecessor, record)
            predecessor = earlier.get(predecessor.get("retry_of"))
    return record


def feedback(run):
    retry = run["workflow"].get("quality_retry")
    if retry:
        record = next(row for row in run[RECEIPTS] if row["id"] == retry["gate"])
        return {"gate": record["id"], "group": record["group"], "findings": deepcopy(record["findings"])}


def view(db, state, run, actor):
    if not run.get("quality_policy"):
        return None
    current = _current(run)
    flow = run.get("workflow") or {}
    blocked = failure(state, run)
    registered = maintenance.authorization_revision(db, actor.workspace, actor.identity) is not None
    actionable = bool(registered and run["status"] != "superseded" and flow.get("status") == "blocked" and blocked)
    can_review = bool(actionable and actor.role in {"owner", "editor"} and not blocked.get("review"))
    can_retry = bool(actionable and actor.role == "owner" and blocked.get("review") and _findings_in_scope(run, blocked)
                     and _authorized(db, state, run, access.subject(db, state, actor, access.project_for_run(state, run))))
    status = "retrying" if flow.get("quality_retry") else "pending"
    if blocked:
        status = "reviewed" if blocked.get("review") else "failed"
    elif current and current["passed"] and _matches(run, current, group(state["workspace"], run)):
        status = "passed"
    return {"policy": run["quality_policy"], "status": status, "current": current,
            "history": run.get(RECEIPTS, []), "can_review": can_review, "can_retry": can_retry}
