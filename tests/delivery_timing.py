"""Wall-clock breakdown of a synchronous local delivery experiment.

Run one arm at a time per process. Actions include nested operations. Only
stage_ms (exclusive time) should be summed. No inference about queue time.
Git counts cover the calling thread. Parallel reads stay in their parent action.
wait_to_answer_ms includes harness work between a pause and simulated submission.
"""
from collections import Counter
from contextlib import contextmanager, ExitStack
from functools import wraps
from math import isfinite
from threading import get_ident
from time import monotonic_ns
from unittest.mock import patch

from rdplatform import assistance, assistance_memory, model_transport
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import TrackedDelivery
from rdplatform.workflow import Dispatcher


def _server_metrics(reply):
    result = {}
    for group, names in (
        ("timings", ("prompt_ms", "predicted_ms", "prompt_n", "predicted_n", "cache_n", "queue_ms", "wait_ms")),
        ("usage", ("prompt_tokens", "completion_tokens", "total_tokens")),
    ):
        source = reply.get(group)
        if isinstance(source, dict):
            for name in names:
                value = source.get(name)
                if type(value) in (int, float) and isfinite(value) and value >= 0:
                    result[name] = value
    return result


def _ms(ns):
    return round(ns / 1e6, 3)


@contextmanager
def measure():
    """Collect timings without changing approval, model transport or execution results."""
    owner = get_ident()
    calls, stack = [], []
    totals, counts = Counter(), Counter()
    report = dict(calls=calls)
    pauses = {}

    def watch(cls, name, label):
        original = getattr(cls, name)

        @wraps(original)
        def measured(*args, **kwargs):
            if get_ident() != owner:
                return original(*args, **kwargs)
            operation = label(*args, **kwargs) if callable(label) else label
            counts[operation] += 1
            start = monotonic_ns()
            event = dict(operation=operation, start_ms=_ms(start - origin))
            if operation != "git":
                calls.append(event)
            stack.append(0)
            try:
                value = original(*args, **kwargs)
                if cls is model_transport:
                    event.update(_server_metrics(value))
                elif cls is assistance and value:
                    run = args[2] if len(args) > 2 else kwargs["run"]
                    flow = run["workflow"]
                    if flow["status"] == assistance.WAIT:
                        pauses[flow[assistance.RECORDS][-1]["id"]] = monotonic_ns()
                        event["waiting"] = True
                elif operation == "answer_assistance":
                    event["duplicate"] = value["duplicate"]
                    paused = pauses.pop(value["id"], None)
                    if paused is not None:
                        event["wait_to_answer_ms"] = _ms(start - paused)
                return value
            finally:
                elapsed = monotonic_ns() - start
                own = elapsed - stack.pop()
                if stack:
                    stack[-1] += elapsed
                totals[operation] += own
                event.update(elapsed_ms=_ms(elapsed), self_ms=_ms(own))

        if isinstance(vars(cls)[name], staticmethod):
            measured = staticmethod(measured)
        patches.enter_context(patch.object(cls, name, measured))

    with ExitStack() as patches:
        watch(Platform, "__init__", lambda *a, **kw: "restart" if counts["open"] else "open")
        watch(Platform, "apply", lambda app, actor, action, payload: action)
        watch(Platform, "view", "view")
        watch(assistance, "pause", "pause")
        for method in ("discovery", "record", "current"):
            watch(assistance_memory, method, "memory." + method)
        watch(Dispatcher, "tick", "dispatch")
        watch(Dispatcher, "_run_job", lambda dispatcher, job: "job." + job.stage)
        watch(Dispatcher, "_evaluate_business", "business_gate")
        for method in ("verify", "check_candidate", "integrate", "check_snapshot", "commit_candidate"):
            watch(TrackedDelivery, method, method)
        watch(GitWorkspace, "git", "git")
        watch(model_transport, "_request",
              lambda model, payload, **kw: "model." + payload.get("response_format", {}).get(
                  "json_schema", {}).get("name", "chat"))
        origin = monotonic_ns()
        try:
            yield report
        finally:
            elapsed = monotonic_ns() - origin
            totals["other"] = elapsed - sum(totals.values())
            report.update(elapsed_ms=_ms(elapsed), stage_ms={k: _ms(v) for k, v in totals.items()},
                          counts=dict(counts))
