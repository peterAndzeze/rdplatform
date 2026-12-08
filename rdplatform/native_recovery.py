"""Durable interruption handling for a single native delivery stage."""

from . import delivery_trace, recovery_improvements, templates
from .domain import PlatformError, activity, now


AUTOMATIC_LIMIT = 3


def attention(workflow):
    return workflow.get("status") == "blocked" and any(
        step.get("recovery", {}).get("state") == "attention" for step in workflow["stages"])


def invalidated(workflow):
    return workflow.get("status") == "blocked" and any(
        step.get("recovery", {}).get("invalidated") for step in workflow["stages"])


def interrupted(state, run, step, actor, reason):
    restarts = step.get("recovery", {}).get("automatic_restarts", 0)
    retry = restarts < AUTOMATIC_LIMIT
    phase = "recovering" if retry else "attention"
    step["recovery"] = {"state": phase, "reason": reason, "automatic_restarts": restarts + int(retry),
                        "limit": AUTOMATIC_LIMIT, "at": now()}
    title, action = (("岗位中断后已安排恢复", "native_recovery_queued") if retry else
                     ("岗位中断待负责人接管", "native_recovery_attention"))
    activity(state, title, f"{run['id']} · {step['role']} · {step['recovery']['automatic_restarts']}/{AUTOMATIC_LIMIT}",
             run["key"], actor=actor)
    guidance = None if retry else templates.recovery_guidance(run["workflow"].get("template"), step["id"])
    if guidance:
        step["recovery"]["guidance"] = guidance
    trace = delivery_trace.operation(state, run, actor, action, stage=step["id"],
                                     checkpoint=guidance["template_sha256"] if guidance else None)
    if not retry:
        recovery_improvements.note_interruption(state, run, step, trace)
    return retry


def mark(step, phase):
    if step.get("recovery"):
        step["recovery"].update(state=phase, at=now())


def invalidate(step):
    if step.get("recovery", {}).get("state") in {"recovering", "attention", "manual"}:
        mark(step, "stopped")
        step["recovery"]["invalidated"] = True
        return True
    return False


def manual(state, run, step, actor, *, guidance_sha256=None):
    guidance = templates.recovery_guidance(run["workflow"].get("template"), step["id"])
    recorded = step["recovery"].get("guidance")
    if guidance or recorded or guidance_sha256 is not None:
        if (not guidance or not recorded or guidance_sha256 != guidance["template_sha256"]
                or any(recorded.get(key) != value for key, value in guidance.items())):
            raise PlatformError("请核对本轮冻结的岗位接管指引后重新提交", 409)
        trace = delivery_trace.operation(state, run, actor, "native_recovery_guidance_acknowledged",
                                         stage=step["id"], checkpoint=guidance_sha256)
        recorded.update(acknowledged_by=trace["actor"], acknowledged_at=trace["at"])
    mark(step, "manual")
    step.pop("completed_at", None)
    step.update(status="waiting_retry", detail="负责人已按原授权和固定证据重新排队")
    run["workflow"]["status"] = "active"
    activity(state, "负责人接管中断的岗位", f"{run['id']} · {step['role']}", run["key"], actor=actor)
    delivery_trace.operation(state, run, actor, "native_recovery_manual", stage=step["id"])
