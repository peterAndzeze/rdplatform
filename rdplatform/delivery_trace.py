"""Minimal interaction evidence, scoped to one fixed-version Git delivery."""

from collections import Counter
from hashlib import sha256
from uuid import UUID, uuid4

from . import improvement_events
from .domain import PlatformError, now, text


FEEDBACK = "record_delivery_feedback"
CATEGORIES = {"correction", "context", "progress"}
KINDS = ("operation", "feedback", "model", "check")
VISIBLE_EVENTS = 100


def _records(state, run):
    return state.setdefault("delivery_interactions", {}).setdefault(run["key"], {})


def evidence(state, run):
    return state.get("delivery_interactions", {}).get(run["key"], {})


def _evidence_id(kind, *parts):
    digest = sha256("\0".join(parts).encode()).hexdigest()
    return f"{kind}-{digest}"


def _record(state, run, actor, kind, details, *, identifier=None):
    identifier = identifier or f"{kind}-{uuid4().hex}"
    events = _records(state, run)
    if identifier not in events:
        events[identifier] = {"id": identifier, "kind": kind, "at": now(),
                              "round": (run.get("workflow") or {}).get("round"),
                              "actor": {"id": actor.identity, "name": actor.name}, **details}
    return events[identifier]


def feedback(state, run, actor, payload):
    category = text(payload, "category", 16)
    if category not in CATEGORIES:
        raise PlatformError("请选择交付反馈类型", 400)
    raw = text(payload, "submission", 36)
    try:
        submission = UUID(raw)
    except ValueError as error:
        raise PlatformError("反馈标识无效", 400) from error
    if str(submission) != raw:
        raise PlatformError("反馈标识无效", 400)
    note = text(payload, "note", 400)
    try:
        note.encode()
    except UnicodeError as error:
        raise PlatformError("反馈说明须为可保存的文本", 400) from error
    reference = payload.get("reference", "")
    if not isinstance(reference, str) or len(reference) > 80:
        raise PlatformError("交付轨迹引用无效", 400)
    events = _records(state, run)
    if reference and reference not in events:
        raise PlatformError("引用不属于当前交付", 404)
    details = {"category": category, "note": note, "reference": reference}
    identifier = _evidence_id("feedback", actor.identity, run["key"], raw)
    if (previous := events.get(identifier)) and any(previous[key] != value for key, value in details.items()):
        raise PlatformError("此反馈已经保存，内容变更需使用新的反馈标识", 409)
    return _record(state, run, actor, "feedback", details, identifier=identifier)


def operation(state, run, actor, action, *, stage=None, checkpoint=None, dispatch=None):
    details = {"action": action, "stage": stage, "checkpoint": checkpoint}
    if dispatch is not None:
        details.update(round=dispatch["round"], executor=dispatch["executor"])
    return _record(state, run, actor, "operation", details)


def models(state, run, actor, receipt):
    if not receipt:
        return
    configured = run["workflow"].get("development", {}).get("model", {}).get("model", "")
    repositories = receipt.get("repositories", [receipt])
    failed = receipt.get("patch_retry") or {}
    if failure := failed.get("model_receipt") or receipt.get("model_receipt"):
        repositories = [*repositories, {**failure, "repo": failed.get("repository") or failure.get("repo"),
                                        "rejected": True}]
    for row in repositories:
        model = row.get("model") or configured
        repo = row.get("repo") or ""
        for attempt in row.get("repair_calls", [])[:-1]:
            outcome = "truncated" if attempt.get("finish_reason") == "length" else "rejected"
            _model(state, run, actor, model, repo, attempt.get("request"), outcome, attempt)
        if row.get("truncated_request"):
            _model(state, run, actor, model, repo, row["truncated_request"], "truncated", row.get("truncation") or {})
        if request := row.get("request"):
            check = row.get("check")
            returncode = check.get("returncode") if isinstance(check, dict) else None
            if row.get("finish_reason") == "length":
                outcome = "truncated"
            elif row.get("rejected"):
                outcome = "rejected"
            elif type(returncode) is int and returncode != 0:
                outcome = "check_failed"
            else:
                outcome = "recorded"
            _model(state, run, actor, model, repo, request, outcome, row)


def _model(state, run, actor, model, repo, request, outcome, receipt):
    request = request_id(request)
    if request is None:
        return
    model = model if isinstance(model, str) and model.isprintable() else ""
    repo = repo if isinstance(repo, str) and repo.isprintable() else ""
    identifier = _evidence_id("model", run["key"], model, repo, request)
    data = {"repo": repo, "model": model, "request": request, "outcome": outcome,
            "commit": receipt.get("commit"), "retry_of": request_id(receipt.get("truncated_request"))}
    for key in ("input_tokens", "output_tokens"):
        if type(receipt.get(key)) is int:
            data[key] = receipt[key]
    if receipt.get("patch_mode") == "approved_literal":
        data["patch_mode"] = "approved_literal"
    if receipt.get("knowledge_versions"):
        data["knowledge_versions"] = receipt["knowledge_versions"]
    if receipt.get("precheck_input"):
        data["precheck_input"] = receipt["precheck_input"]
    if receipt.get("precheck_attempts"):
        data["precheck_attempts"] = [
            {key: attempt[key] for key in ("ordinal", "request", "status", "input_tokens", "output_tokens", "finish_reason")
             if key in attempt} for attempt in receipt["precheck_attempts"]]
    fresh = identifier not in evidence(state, run)
    event = _record(state, run, actor, "model", data, identifier=identifier)
    if fresh and isinstance(receipt.get("check"), dict) and not receipt.get("rejected"):
        improvement_events.note_model_precheck(state, run, event, receipt)


def request_id(value):
    return value[:180] if isinstance(value, str) and value.strip() and value.isprintable() else None


def check(state, run, actor, stage, passed, *, integration=None, repositories=()):
    proof = integration or {}
    commits = {row["repo"]: row["commit"] for row in proof.get("commits", ())}
    commits.update({row["repo"]: row["commit"] for row in repositories})
    suites = {"repo:" + row["repo"]: row["suite"] for row in repositories if row.get("suite")}
    if proof.get("suite"):
        suites["integration"] = proof["suite"]
    details = {"stage": stage, "passed": passed, "group": proof.get("group"), "commits": commits, "suites": suites}
    executor = next((row.get("executor") for row in (run.get("workflow") or {}).get("stages", ()) if row["id"] == stage), None)
    if executor:
        details["executor"] = dict(executor)
    git_checks = {"repo:" + row["repo"]: row["passed"] for row in repositories
                  if row.get("input") == "git_archive" and row.get("suite") and type(row.get("passed")) is bool}
    if proof.get("script_sha256"):
        details["integration_script_sha256"] = proof["script_sha256"]
        if proof.get("suite") and (proof.get("passed") is True or proof.get("failure_kind") == "contract"):
            git_checks["integration"] = proof["passed"]
    if git_checks:
        details["git_checks"] = git_checks
    event = _record(state, run, actor, "check", details)
    improvement_events.note_local_check(state, run, event, integration, repositories)
    return event


def public(state, run):
    events = evidence(state, run)
    counts = Counter(row["kind"] for row in events.values())
    return {"version": run["version"], "counts": {key: counts[key] for key in KINDS},
            "events": [events[key] for key in list(reversed(events))[:VISIBLE_EVENTS]],
            "truncated": len(events) > VISIBLE_EVENTS}
