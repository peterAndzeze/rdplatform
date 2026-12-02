"""Human-verifiable friction candidates from fixed delivery interaction evidence."""

from collections import Counter

from . import delivery_trace
from .domain import PlatformError, now, text


REVIEW = "review_delivery_friction"
CLASSIFICATIONS = {
    "knowledge_missing": "上下文管理 · 领域知识缺失",
    "knowledge_outdated": "上下文管理 · 知识过时",
    "knowledge_not_retrieved": "上下文管理 · 已有知识未取用",
    "requirement_scope": "需求与设计 · 规则或范围不清",
    "model_behavior": "模型执行 · 结果偏离已确认规则",
    "workflow_tool": "流程与工具 · 工具或岗位执行受阻",
}
STATUSES = ("pending", "confirmed", "excluded")
VISIBLE_CANDIDATES = 60
VISIBLE_REVIEWS = 10


def _has_receipt(event):
    return (event.get("kind") == "model" and bool(event.get("request"))
            or event.get("kind") == "check" and type(event.get("passed")) is bool)


def _reported_block(event):
    return (event.get("kind") == "model" and event.get("outcome") in {"truncated", "rejected", "check_failed"}
            or event.get("kind") == "check" and event.get("passed") is False)


def _candidates(events):
    progress = {}
    for feedback in events.values():
        if feedback["kind"] != "feedback":
            continue
        reference = events.get(feedback.get("reference"), {})
        if not _has_receipt(reference):
            continue
        category = feedback["category"]
        rows = [feedback]
        if category != "correction":
            if not _reported_block(reference):
                continue
            if category == "progress":
                pair = feedback["actor"]["id"], reference["id"]
                seen = progress.setdefault(pair, [])
                if len(seen) == 2:
                    continue
                seen.append(feedback)
                if len(seen) == 1:
                    continue
                rows = seen
            elif category != "context":
                continue
        yield {"id": rows[0]["id"], "category": category, "reference": reference, "feedback": rows}


def review(state, run, actor, payload):
    identifier = text(payload, "candidate", 80)
    version = payload.get("revision")
    if type(version) is not int or version < 0:
        raise PlatformError("复核版本无效", 400)
    candidate = next((row for row in _candidates(delivery_trace.evidence(state, run)) if row["id"] == identifier), None)
    if not candidate:
        raise PlatformError("摩擦候选不存在或超出当前交付范围", 404)
    status = payload.get("status")
    classification = payload.get("classification", "")
    if status not in STATUSES[1:] or not isinstance(classification, str):
        raise PlatformError("请选择有效的摩擦复核结论", 400)
    if status == "confirmed" and classification not in CLASSIFICATIONS:
        raise PlatformError("确认摩擦时需要选择问题分类", 400)
    if status == "excluded":
        classification = ""
    knowledge = payload.get("knowledge", "") if status == "confirmed" else ""
    if not isinstance(knowledge, str) or (knowledge and (
            not classification.startswith("knowledge_")
            or not any(row["id"] == knowledge for row in run.get("knowledge_snapshot", ())))):
        raise PlatformError("复发须关联本次交付固定的知识版本与知识问题分类", 400)
    reason = text(payload, "reason", 400)
    try:
        reason.encode()
    except UnicodeError as error:
        raise PlatformError("复核依据须为可保存的文本", 400) from error
    decisions = state.setdefault("delivery_friction_reviews", {}).setdefault(run["key"], {})
    history = decisions.setdefault(identifier, [])
    last = history[-1] if history else None
    details = {"status": status, "classification": classification, "reason": reason, "knowledge": knowledge}
    if last and last["actor"]["id"] == actor.identity and all(last.get(key, "") == value for key, value in details.items()):
        return last
    if version != (last["revision"] if last else 0):
        raise PlatformError("摩擦候选已有新复核，请刷新后重试", 409)
    proof = [candidate["reference"]["id"], *(item["id"] for item in candidate["feedback"])]
    result = {**details, "candidate": identifier, "revision": version + 1, "evidence": proof,
              "actor": {"id": actor.identity, "name": actor.name}, "at": now()}
    history.append(result)
    return result


def public(state, run):
    reviews = state.get("delivery_friction_reviews", {}).get(run["key"], {})
    rows = []
    for candidate in _candidates(delivery_trace.evidence(state, run)):
        history = reviews.get(candidate["id"], ())
        latest = history[-1] if history else None
        rows.append({**candidate, "status": latest["status"] if latest else "pending",
                     "revision": latest["revision"] if latest else 0, "history": list(history[-VISIBLE_REVIEWS:])})
    counts = Counter(row["status"] for row in rows)
    visible = sorted(reversed(rows), key=lambda row: row["status"] != "pending")[:VISIBLE_CANDIDATES]
    return {"version": run["version"], "counts": {key: counts[key] for key in STATUSES},
            "candidates": visible, "truncated": len(rows) > VISIBLE_CANDIDATES,
            "classifications": CLASSIFICATIONS}
