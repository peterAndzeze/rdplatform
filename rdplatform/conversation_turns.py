"""Reconstruct authorized conversation turns from receipt-only fragments."""

import re
from time import time
from uuid import NAMESPACE_URL, uuid5

from . import conversation_events, delivery_friction, delivery_trace, improvement_events
from .domain import PlatformError, now


FRAGMENT = "turn_fragment"
WITHDRAW = "turn_withdrawn"
ACTIONS = (FRAGMENT, WITHDRAW)
SIGNALS = ("correction", "context", "progress", "neutral", "unclassified")
MAX_PARTS = 32
SPEAKER = re.compile(r"[a-f0-9]{64}\Z")


def _fragment(payload):
    role = payload.get("role")
    fields = {"index", "count", "role"}
    if role == "user":
        fields.add("signal")
        if payload.get("signal") == "progress" or payload.get("signal") == "unclassified" and "speaker" in payload:
            fields.add("speaker")
    else:
        fields.add("reference")
        if "reference_revision" in payload:
            fields.add("reference_revision")
    conversation_events.validate_envelope(payload, fields)
    index, count = payload["index"], payload["count"]
    if (type(index) is not int or type(count) is not int or not 0 <= index < count <= MAX_PARTS
            or role not in ("user", "assistant", "tool") or (role == "user") != (index == 0)
            or role == "user" and payload["signal"] not in SIGNALS
            or "speaker" in fields and (not isinstance(payload["speaker"], str) or not SPEAKER.fullmatch(payload["speaker"]))
            or role != "user" and (not isinstance(payload["reference"], str)
                                   or not conversation_events.COORDINATE.fullmatch(payload["reference"]))):
        raise PlatformError("轮次须由一条用户片段和按序登记的工具或模型回执构成", 400)
    return role


def _inbox(state, project):
    return state.get("conversation_turns", {}).get(project, {})


def _relay(envelope, action, message, **content):
    return {**{key: envelope[key] for key in conversation_events.ENVELOPE_FIELDS},
            "action": action, "message": message, **content}


def _blocked(state, run, receipt):
    if receipt.get("multiple_diagnoses"):
        return False
    anchor = receipt.get("diagnosis_anchor", receipt["reference"])
    board = improvement_events._board(state, run)
    event = (board or {}).get("events", {}).get(anchor)
    if event and event["source"] in {"workflow_run", "local_validation", "local_model_precheck"}:
        return event["active"] and event["state"] == "open"
    traces = delivery_trace.evidence(state, run)
    trace = traces.get(receipt["reference"], {})
    if trace.get("kind") == "model" and any(
            row.get("kind") == "model" and row.get("retry_of") == trace["request"]
            and row.get("repo") == trace["repo"] and row.get("outcome") == "recorded" and row.get("commit")
            for row in traces.values()):
        return False
    return delivery_friction._reported_block(trace)


def _complete(state, config, source, payload, run, inbox, record, *, semantic=None):
    parts = [record["parts"][str(index)] for index in range(record["count"])]
    signal = semantic["category"] if semantic else parts[0]["signal"]
    semantic_revision = payload["semantic_revision"] if semantic else None
    ordered = [part["receipt"] for part in parts[1:]]
    record.update(status="evidence_only", signal=signal)
    if any(conversation_events._reference(state, run, item["reference"]) != item for item in ordered):
        record["status"] = "stale"
        return "observed"
    if not ordered or signal == "neutral":
        return "observed"
    if signal == "unclassified":
        record["status"] = "awaiting_semantics"
        return "observed"
    receipts = list({item["reference"]: item for item in ordered}.values())
    if signal == "correction":
        target = ordered[-1]
    else:
        target = next((item for item in reversed(ordered) if _blocked(state, run, item)), None)
        if not target:
            return "observed"
    turn_ids = [payload["message"]]
    suggestions = [semantic] if semantic else []
    if signal == "progress":
        blocker = target.get("diagnosis_anchor", target["reference"])
        if not (speaker := parts[0].get("speaker")):
            return "observed"
        record.update(status="awaiting_repeat", blocker=blocker, speaker=speaker, receipts=receipts)
        matches = {key: row for key, row in inbox.items() if key != payload["message"] and row["run"] == run["key"]
                   and row["grant_revision"] == record["grant_revision"] and row.get("blocker") == blocker
                   and row.get("semantic_analysis", {}).get("revision") == semantic_revision
                   and row.get("speaker") == speaker}
        conversation_events.reconcile(state, run, config)
        board = improvement_events._board(state, run)
        events = (board or {}).get("events", {})
        if any(row["status"] == "candidate" and events.get(row["event"], {}).get("active") for row in matches.values()):
            record["status"] = "evidence_only"
            return "observed"
        first = next(((key, row) for key, row in reversed(tuple(matches.items())) if row["status"] in {"awaiting_repeat", "candidate"}
                      and all(conversation_events._reference(state, run, item["reference"]) == item
                              for item in row["receipts"])), None)
        if not first:
            return "observed"
        key, prior = first
        if prior["status"] == "candidate":
            prior["status"] = "awaiting_repeat"
            for field in ("event", "candidate_message", "related_turns"):
                prior.pop(field)
        turn_ids.insert(0, key)
        receipts = list({item["reference"]: item for item in (*prior["receipts"], *receipts)}.values())
        if semantic:
            suggestions.insert(0, prior["semantic_analysis"]["suggestion"])
    message = str(uuid5(NAMESPACE_URL, f"rdplatform/conversation-turns/{state['workspace']}/{run['key']}/{source}/{payload['message']}"))
    binding = {key: target[key] for key in ("reference", "reference_revision") if key in target}
    proof = {"turn_ids": turn_ids, "turn_receipts": receipts}
    if semantic:
        proof.update(semantic_revision=semantic_revision, turn_semantics=suggestions)
    result = conversation_events.receive(state, config, source, _relay(payload, "created", message, category=signal, **binding),
                                         turn=proof)
    if result == "accepted":
        record.update(status="candidate", event=improvement_events._id(conversation_events.INTAKE, (source, message)),
                      candidate_message=message, related_turns=turn_ids)
        return result
    record["status"] = "evidence_only"
    return "observed"


def _withdraw(state, config, source, payload, inbox, record):
    key = payload["message"]
    if record and record["status"] == "withdrawn":
        return "duplicate"
    if record is None:
        inbox[key] = {"run": payload["run"], "grant_revision": payload["grant_revision"], "status": "withdrawn", "at": now()}
    else:
        record.update(status="withdrawn", parts={})
    for row in inbox.values():
        if key not in row.get("related_turns", ()):
            continue
        conversation_events.receive(state, config, source, _relay(payload, "withdrawn", row["candidate_message"]))
        row["status"] = "withdrawn" if row is record else "awaiting_repeat"
        for field in ("event", "candidate_message", "related_turns"):
            row.pop(field)
    return "observed"


def receive(state, config, name, payload):
    withdrawal = payload["action"] == WITHDRAW
    if withdrawal:
        conversation_events.validate_envelope(payload, set())
    else:
        role = _fragment(payload)
    run = conversation_events.authorized_run(state, config, name, payload, require_current=not withdrawal)
    if run is None:
        return "ignored"
    project = config[name]["project"]
    inbox = state.setdefault("conversation_turns", {}).setdefault(project, {}).setdefault(name, {})
    key = payload["message"]
    record = inbox.get(key)
    if record and record["run"] != run["key"]:
        return "ignored"
    if withdrawal:
        return _withdraw(state, config, name, payload, inbox, record)
    if record and record["grant_revision"] != payload["grant_revision"]:
        return "ignored"
    if record and record["status"] == "withdrawn":
        return "duplicate"

    piece = {"role": role}
    if role == "user":
        piece["signal"] = payload["signal"]
        if "speaker" in payload:
            piece["speaker"] = payload["speaker"]
    else:
        receipt = conversation_events._reference(state, run, payload["reference"])
        if (not receipt or receipt.get("reference_revision") != payload.get("reference_revision")
                or (role == "assistant") != (receipt["reference_source"] == "model")):
            return "ignored"
        piece["receipt"] = receipt
    if record is None:
        record = {"run": run["key"], "grant_revision": payload["grant_revision"], "at": now(), "count": payload["count"],
                  "parts": {}, "status": "collecting"}
        inbox[key] = record
    if payload["count"] != record["count"]:
        return "ignored"
    slot = str(payload["index"])
    if slot in record["parts"]:
        return "duplicate" if record["parts"][slot] == piece else "ignored"
    record["parts"][slot] = piece
    if len(record["parts"]) == record["count"]:
        return _complete(state, config, name, payload, run, inbox, record)
    return "observed"


def public(state, run, config):
    """Project bounded detail rows and counts across the delivery's conversation ledger."""
    project = state["requirements"][run["requirement"]]["project"]
    board = improvement_events._board(state, run)
    events = (board or {}).get("events", {})
    result = []
    classified = dict.fromkeys((signal for signal in SIGNALS if signal != "unclassified"), 0)
    summary = {"classified": classified, "collecting": 0, "awaiting_analysis": 0, "running": 0,
               "retry": 0, "structured": 0, "inactive": 0}
    checked_at = time()
    for source, inbox in _inbox(state, project).items():
        grant = conversation_events._grants(state, project).get(source, {})
        enabled = conversation_events._enabled(grant, conversation_events._scope(state, project, config, source))
        semantic_enabled = grant.get("semantic_enabled")
        for key, row in inbox.items():
            if row["run"] != run["key"]:
                continue
            event = events.get(row.get("event"))
            active = enabled and grant["revision"] == row["grant_revision"] and (not event or event["active"])
            analysis = row.get("semantic_analysis")
            if analysis and (not semantic_enabled or grant["semantic_revision"] != analysis["revision"]):
                active = False
            if run["status"] == "superseded" and row["status"] in {"collecting", "awaiting_repeat", "awaiting_semantics"}:
                active = False
            status = "withdrawn" if not active else "reviewed" if event and event["state"] == "done" else row["status"]
            analysis_status = (analysis or {}).get("status")
            if active and analysis_status == "discarded":
                status = "stale"
            category = ((analysis or {}).get("suggestion") or {}).get("category")
            if status in {"withdrawn", "stale"}:
                summary["inactive"] += 1
            elif analysis_status == "finished" and category in classified:
                classified[category] += 1
            elif analysis_status == "running":
                summary["running" if analysis.get("until", 0) > checked_at else "retry"] += 1
            elif analysis_status == "retry":
                summary["retry"] += 1
            elif status == "collecting":
                summary["collecting"] += 1
            elif status == "awaiting_semantics" and semantic_enabled:
                summary["awaiting_analysis"] += 1
            else:
                summary["structured"] += 1
            result.append({"id": key, "source": source, "at": row["at"], "status": status, "signal": row.get("signal"),
                           "semantic": analysis.get("suggestion") if active and analysis else None,
                           "received": len(row.get("parts", ())), "expected": row.get("count"), "event": row.get("event")})
    summary["total"] = len(result)
    return sorted(result, key=lambda item: item["at"], reverse=True)[:30], summary
