"""Accept selected, source-authorized feedback attached to delivery evidence."""

import hmac
import json
import os
import re
from hashlib import sha256
from uuid import UUID

from . import delivery_trace, improvement_events
from .domain import PlatformError, activity, now, text


SET_POLICY = "set_conversation_source"
SET_SEMANTIC_POLICY = "set_conversation_semantic_policy"
INTAKE = "conversation_feedback"
REVIEWED = "reviewed_conversation_feedback"
ALIAS = re.compile(r"[a-z0-9][a-z0-9-]{0,59}\Z")
COORDINATE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
PEER_NONCE = re.compile(r"[a-f0-9]{64}\Z")
ANCHORS = {"local_validation", "local_model_precheck", "workflow_run", "pull_request_review_comment", "reviewed_pr_comment"}
PR_ANCHORS = {"pull_request_review_comment", "reviewed_pr_comment"}
REFERENCE_FIELDS = {"reference", "reference_source", "reference_revision", "repo", "diagnosis_anchor", "multiple_diagnoses"}
ENVELOPE_FIELDS = {"action", "source", "channel", "message", "run", "version", "grant_revision"}


def peer_proof(secret, source, port, nonce):
    data = f"rdplatform/conversation-peer/v1\0{source}\0{port}\0{nonce}"
    return hmac.digest(secret.encode(), data.encode(), "sha256").hex()


def configured_sources():
    config = json.loads(os.environ.get("AI_RD_CONVERSATION_SOURCES_JSON", "{}"))
    if not isinstance(config, dict) or len(config) > 50:
        raise ValueError("会话来源需要最多 50 个具名配置")
    configured = set()
    environments = set()
    keys = set()
    for name, source in config.items():
        required = {"workspace", "project", "kind", "channel", "secret_env"}
        if (not ALIAS.fullmatch(name) or not isinstance(source, dict) or set(source) != required
                or not all(isinstance(value, str) for value in source.values())
                or not ALIAS.fullmatch(source["workspace"]) or not COORDINATE.fullmatch(source["project"])
                or not COORDINATE.fullmatch(source["channel"]) or not ENV.fullmatch(source["secret_env"])
                or source["kind"] not in {"session", "group"}):
            raise ValueError("会话来源配置无效")
        point = source["workspace"], source["kind"], source["channel"]
        if point in configured:
            raise ValueError("同一空间内的会话通道只能登记一次")
        environment = source["secret_env"]
        key = os.environ.get(environment)
        if environment in environments or key and key in keys:
            raise ValueError("不同会话来源须使用独立的签名密钥")
        environments.add(environment)
        if key:
            keys.add(key)
        configured.add(point)
    return config


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _scope(state, project, config, name):
    source = config.get(name)
    return source if source and (source["workspace"], source["project"]) == (state["workspace"], project) else None


def _grants(state, project):
    return state.get("conversation_grants", {}).get(project, {})


def _enabled(grant, source):
    return bool(grant.get("enabled") and source and grant.get("binding") == _digest(source))


def policies(state, project, config):
    grants = _grants(state, project)
    names = sorted(set(grants) | {name for name in config if _scope(state, project, config, name)})
    result = []
    for name in names:
        source = _scope(state, project, config, name)
        grant = grants.get(name, {})
        result.append({"source": name, "kind": grant.get("kind") or source["kind"], "revision": grant.get("revision", 0),
                       "configured": source is not None, "enabled": _enabled(grant, source),
                       "semantic_enabled": _enabled(grant, source) and bool(grant.get("semantic_enabled")),
                       "semantic_revision": grant.get("semantic_revision", 0),
                       "previously_enabled": bool(grant.get("enabled"))})
    return result


def _withdraw(board, event, reason, *, stamp=True):
    if event["active"]:
        event.update(state="withdrawn", active=False, withdrawal=reason)
        if stamp:
            event["withdrawn_at"] = now()
        board["children"][event["child"]]["revision"] += 1


def _withdraw_source(state, project, name, *, semantic_only=False):
    for run in state["runs"].values():
        if state["requirements"][run["requirement"]]["project"] != project:
            continue
        board = improvement_events._board(state, run)
        for event in (board or {}).get("events", {}).values():
            proof = event["evidence"]
            if (event["source"] in (INTAKE, REVIEWED) and proof["conversation_source"] == name
                    and (not semantic_only or "semantic_revision" in proof)):
                _withdraw(board, event, "semantic_consent_revoked" if semantic_only else "grant_revoked")


def revoke_drifted_sources(state, config):
    changed = False
    for project, sources in state.get("conversation_grants", {}).items():
        for name, grant in sources.items():
            if grant["enabled"] and not _enabled(grant, _scope(state, project, config, name)):
                grant.update(enabled=False, revision=grant["revision"] + 1, semantic_enabled=False)
                _withdraw_source(state, project, name)
                changed = True
    return changed


def set_policy(state, actor, payload, config):
    project = payload["project"]
    name = text(payload, "source", 60)
    source = _scope(state, project, config, name)
    current = _grants(state, project).get(name, {})
    enabled = payload.get("enabled")
    if type(enabled) is not bool or type(payload.get("revision")) is not int:
        raise PlatformError("会话来源授权参数无效", 400)
    if not source and (enabled or not current):
        raise PlatformError("会话来源不存在或超出当前项目", 404)
    if payload["revision"] != current.get("revision", 0):
        raise PlatformError("会话来源授权已变化，请刷新后再操作", 409)
    binding = _digest(source) if source else current["binding"]
    if (enabled, binding) != (current.get("enabled", False), current.get("binding", binding)):
        grant = {"enabled": enabled, "binding": binding, "kind": source["kind"] if source else current["kind"],
                 "revision": payload["revision"] + 1, "semantic_revision": current.get("semantic_revision", 0)}
        _withdraw_source(state, project, name)
        state.setdefault("conversation_grants", {}).setdefault(project, {})[name] = grant
        activity(state, "启用会话反馈来源" if enabled else "撤销会话反馈来源", name, project, actor=actor)
    return next(row for row in policies(state, project, config) if row["source"] == name)


def set_semantic_policy(state, actor, payload, config):
    project = payload["project"]
    name = text(payload, "source", 60)
    grant = _grants(state, project).get(name, {})
    enabled, revision = payload.get("enabled"), payload.get("revision")
    if type(enabled) is not bool or type(revision) is not int or type(payload.get("grant_revision")) is not int:
        raise PlatformError("会话语义授权参数无效", 400)
    if not _enabled(grant, _scope(state, project, config, name)):
        raise PlatformError("请先授权该项目的会话来源", 404)
    if payload["grant_revision"] != grant["revision"] or revision != grant.get("semantic_revision", 0):
        raise PlatformError("会话语义授权已变化，请刷新后再操作", 409)
    if enabled != grant.get("semantic_enabled", False):
        grant.update(semantic_enabled=enabled, semantic_revision=revision + 1)
        if not enabled:
            _withdraw_source(state, project, name, semantic_only=True)
        activity(state, "启用本机会话语义研判" if enabled else "撤销本机会话语义授权", name, project, actor=actor)
    return next(row for row in policies(state, project, config) if row["source"] == name)


def _envelope(payload):
    action = payload.get("action")
    fields = set()
    if action == "created":
        fields |= {"category", "reference"}
        if "reference_revision" in payload:
            fields.add("reference_revision")
    validate_envelope(payload, fields)
    if (action not in ("created", "withdrawn") or action == "created"
            and (payload["category"] not in ("correction", "context", "progress")
                 or not isinstance(payload["reference"], str) or not COORDINATE.fullmatch(payload["reference"]))):
        raise PlatformError("会话反馈仅接收已选中的不含原文的交付证据", 400)
    return action


def validate_envelope(payload, fields):
    revisions = {"version", "grant_revision"} | ({"reference_revision"} & fields)
    if (set(payload) != ENVELOPE_FIELDS | fields
            or not all(type(payload[key]) is int and payload[key] > 0 for key in revisions)
            or not isinstance(payload["source"], str) or not ALIAS.fullmatch(payload["source"])
            or not all(isinstance(payload[key], str) and COORDINATE.fullmatch(payload[key]) for key in ("channel", "run"))):
        raise PlatformError("会话反馈仅接收已选中的不含原文的交付证据", 400)
    try:
        if not isinstance(payload["message"], str) or str(UUID(payload["message"])) != payload["message"]:
            raise ValueError("not a canonical UUID")
    except ValueError as error:
        raise PlatformError("会话反馈回执须为 UUID", 400) from error


def _reference(state, run, identifier):
    board = improvement_events._board(state, run)
    event = (board or {}).get("events", {}).get(identifier)
    if event and event["active"] and event["source"] in ANCHORS:
        proof = {"reference": identifier, "reference_source": event["source"],
                 "repo": board["children"][event["child"]]["repo"]}
        if event["source"] in PR_ANCHORS:
            derived = event["source"] == "reviewed_pr_comment"
            intake = board["events"].get(event["evidence"]["intake"]) if derived else event
            group = improvement_events.registered_group(state, run)
            if (not intake or not intake["active"] or not intake["evidence"].get("body_sha256")
                    or not group or intake["evidence"]["group"] != group["id"]):
                return None
            version = intake.get("comment_revision", 1)
            if derived and event["evidence"]["comment_revision"] != version:
                return None
            proof["reference_revision"] = version
        return proof
    trace = delivery_trace.evidence(state, run).get(identifier, {})
    if (trace.get("kind") == "check" and type(trace.get("passed")) is bool
            or trace.get("kind") == "model" and trace.get("request")):
        proof = {"reference": identifier, "reference_source": trace["kind"], "repo": trace.get("repo")}
        diagnoses = [event for event in (board or {}).get("events", {}).values()
                     if event["active"] and event["source"] in {"local_validation", "local_model_precheck"}
                     and event["evidence"].get("trace") == identifier]
        if len(diagnoses) == 1:
            diagnosis = diagnoses[0]
            proof.update(diagnosis_anchor=diagnosis["id"], repo=board["children"][diagnosis["child"]]["repo"])
        elif diagnoses:
            proof["multiple_diagnoses"] = True
        return proof
    return None


def authorized_run(state, config, name, payload, *, require_current):
    scope = config[name]
    project = scope["project"]
    grant = _grants(state, project).get(name, {})
    if (not _enabled(grant, _scope(state, project, config, name))
            or name != payload["source"] or grant["revision"] != payload["grant_revision"] or scope["channel"] != payload["channel"]):
        return None
    run = state["runs"].get(payload["run"])
    if not run or run["kind"] != "tracked" or run["version"] != payload["version"]:
        return None
    req = state["requirements"][run["requirement"]]
    if req["project"] != project or require_current and (req["active"] != run["version"] or run["status"] == "superseded"):
        return None
    return run


def receive(state, config, name, payload, *, turn=None):
    action = _envelope(payload)
    run = authorized_run(state, config, name, payload, require_current=action == "created")
    if run is None:
        return "ignored"
    scope = config[name]
    project = scope["project"]
    inbox = state.setdefault("conversation_receipts", {}).setdefault(project, {}).setdefault(name, {})
    message = payload["message"]
    prior = inbox.get(message)
    if prior and prior["run"] != run["key"]:
        return "ignored"
    if action == "withdrawn":
        if prior and prior.get("withdrawn"):
            return "duplicate"
        identifier = prior.get("event") if prior else None
        board = improvement_events._board(state, run)
        if identifier and board:
            for event in board["events"].values():
                if event["id"] == identifier or event["source"] == REVIEWED and event["evidence"].get("intake") == identifier:
                    _withdraw(board, event, "message_withdrawn")
        inbox[message] = {"run": run["key"], "withdrawn": True}
        return "observed"
    proof = _reference(state, run, payload["reference"])
    if not proof or proof.get("reference_revision") != payload.get("reference_revision"):
        return "ignored"
    digest = _digest(payload)
    if prior:
        return "duplicate" if prior.get("withdrawn") or prior["digest"] == digest else "ignored"
    key = (name, message)
    improvement_events._insert(state, run, INTAKE, key, "conversation_review", proof["repo"], {
        **proof, "conversation_source": name, "message": message, "conversation_kind": scope["kind"],
        "grant_revision": payload["grant_revision"], "category": payload["category"], **(turn or {}),
    })
    inbox[message] = {"run": run["key"], "event": improvement_events._id(INTAKE, key), "digest": digest}
    return "accepted"


def reconcile(state, run, config, *, stamp=True):
    board = improvement_events._board(state, run)
    if not board:
        return
    project = state["requirements"][run["requirement"]]["project"]
    for event in board["events"].values():
        if not event["active"] or event["source"] not in (INTAKE, REVIEWED):
            continue
        proof = event["evidence"]
        name = proof["conversation_source"]
        grant = _grants(state, project).get(name, {})
        if not _enabled(grant, _scope(state, project, config, name)) or grant["revision"] != proof["grant_revision"]:
            _withdraw(board, event, "grant_revoked", stamp=stamp)
            continue
        if ("semantic_revision" in proof and (not grant.get("semantic_enabled")
                or grant.get("semantic_revision") != proof["semantic_revision"])):
            _withdraw(board, event, "semantic_consent_revoked", stamp=stamp)
            continue
        reference = _reference(state, run, proof["reference"])
        if (reference != {key: proof[key] for key in REFERENCE_FIELDS if key in proof}
                or any(_reference(state, run, item["reference"]) != item for item in proof.get("turn_receipts", ()))
                or run["status"] == "superseded" and event["state"] == "open"):
            _withdraw(board, event, "reference_changed", stamp=stamp)


def reconcile_project(state, project, config, *, stamp=True):
    if not state.get("conversation_receipts", {}).get(project):
        return
    for run in state["runs"].values():
        if state["requirements"][run["requirement"]]["project"] == project:
            reconcile(state, run, config, stamp=stamp)
