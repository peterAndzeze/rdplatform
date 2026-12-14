"""One authorized observation per confirmed version, from durable delivery evidence."""

from datetime import datetime, timedelta, timezone

from . import access, delivery_trace, quality_gates

WORK_TYPES = ("feature", "technical", "fix")
BEIJING = timezone(timedelta(hours=8))
RETRIES = {"retry_workflow", "switch_model", "retry_precheck_feedback"}


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo:
            return int(parsed.timestamp())
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _timing(start, end, flow, gates, run):
    """Clip and partition recorded intervals. Unknown gaps stay unassigned."""
    bounds = {start, end}
    intervals = {"human": [], "preparation": [], "execution": [], "queue": []}

    def add(kind, left, right):
        left, right = _stamp(left), _stamp(right)
        if left is None or right is None:
            return
        left, right = max(start, left), min(end, right)
        if left < right:
            bounds.update((left, right))
            intervals[kind].append((left, right))

    for gate in gates:
        add("human", gate.get("at"), (gate.get("review") or {}).get("at"))
    for approval in run.get("model_approvals", ()):
        add("human", approval.get("requested", {}).get("at"), (approval.get("decision") or {}).get("at"))
    previous = flow.get("started_at")
    started = _stamp(previous)
    if started is not None and start < started <= end:
        intervals["preparation"].append((start, started))
        bounds.add(started)
    for i, cycle in enumerate([*flow.get("history", ()), flow]):
        if i:
            previous = next((repair.get("created_at") for repair in flow.get("repairs", ())
                             if repair.get("number") == i), None)
        for step in cycle.get("stages", ()):
            # Subsequent cycles copy the original product stage.
            if i and step["id"] == "product":
                continue
            accepted = step.get("accepted_at")
            if accepted:
                if not step.get("attempts"):
                    add("queue", previous, accepted)
                    add("execution", accepted, step.get("completed_at"))
                previous = step.get("completed_at")
    points = sorted(bounds)
    totals = dict(preparation=0, queue=0, execution=0, human=0, other=0)
    for left, right in zip(points, points[1:]):
        bucket = next((k for k, spans in intervals.items()
                       if any(a <= left < b for a, b in spans)), "other")
        totals[bucket] += right - left
    return totals


def _checks(events, gates, policy):
    """A review pass alone is not acceptance. Required gate evidence must match the round and group."""
    for event in events:
        if event.get("kind") != "check" or type(event.get("passed")) is not bool:
            continue
        stage = event.get("stage")
        if stage == "review" and event["passed"] is False:
            yield event, "integration"
        elif stage == "test":
            if not event["passed"]:
                yield event, "integration" if event.get("git_checks", {}).get("integration") is False else "test"
            elif policy:
                gate = next((g for g in gates if g.get("group") and g["group"] == event.get("group")
                             and g.get("policy") == policy and g.get("round") == event.get("round")), None)
                if (gate and type(gate.get("passed")) is bool and event.get("commits")
                        and len(gate.get("commits", [])) == len(event["commits"])
                        and {c["repo"]: c["commit"] for c in gate["commits"]} == event["commits"]):
                    yield event, None if gate["passed"] else "gate"
                else:
                    yield event, "unverified"
            else:
                yield event, None


def _measure(state, run, confirmed, deployment):
    flow = run.get("workflow") or {}
    events = list(delivery_trace.evidence(state, run).values()) if run else []
    gates = run.get(quality_gates.RECEIPTS, [])
    checks = list(_checks(events, gates, run.get("quality_policy")))
    first = checks[0] if checks and checks[0][0].get("round") in (None, 1) and checks[0][1] != "unverified" else None
    success = next((e for e, failure in checks if not failure), None)
    end = _stamp(success.get("at")) if success else None
    measured = end is not None and confirmed is not None and end >= confirmed
    retries = sum(e.get("kind") == "operation" and e.get("action") in RETRIES for e in events)
    return {
        "run": run.get("key"), "automated": bool(flow.get("id")),
        "first": first[1] is None if first else None, "failure": first[1] if first else None,
        "rework": len(flow.get("history", ())) + retries,
        "reviews": sum(bool(g.get("review")) for g in gates),
        "lead": end - confirmed if measured else None,
        "timing": _timing(confirmed, end, flow, gates, run) if measured else None,
        "status": flow.get("status") or run.get("status"), "deployment": deployment,
        "accepted": bool(success), "feedback": sum(e.get("kind") == "feedback" for e in events),
    }


def build(state, actor, workspace):
    if actor.workspace != state["workspace"] or actor.workspace != workspace["workspace"]:
        return []
    visible = {key for key in workspace["projects"] if key in state["projects"] and access.allowed(
        state, actor, key, repos=access.project_repositories(state["projects"][key]), environment="test")}
    runs = {(run["requirement"], run["version"]): state["runs"][key]
            for key, run in workspace["runs"].items() if run.get("kind") == "tracked"}
    issues = {(row.get("requirement"), row.get("requirement_version")): row["issue"]
              for row in workspace.get("github_issues", {}).get("subscriptions", ())}
    deployments = {}
    for project, env in workspace["test_environments"].items():
        if project in visible:
            for release in env["releases"].values():
                deployments[release["run"]] = release["status"]
    rows = []
    for req in workspace["requirements"].values():
        if req.get("sample") or req["project"] not in visible:
            continue
        for revision in req.get("revisions", ()):
            if revision.get("status") != "confirmed":
                continue
            key = (req["id"], revision["number"])
            confirmed = _stamp(revision.get("confirmed_at"))
            run = runs.get(key, {})
            category = revision.get("work_type")
            rows.append({"project": req["project"], "requirement": key[0], "title": req.get("title", key[0]),
                         "version": key[1], "type": category if category in WORK_TYPES else "unknown",
                         "confirmed": confirmed, "issue": issues.get(key),
                         "day": datetime.fromtimestamp(confirmed, BEIJING).date().isoformat()
                         if confirmed is not None else None,
                         **_measure(state, run, confirmed, deployments.get(run.get("key")))})
    return sorted(rows, key=lambda row: (row["confirmed"] or 0, row["requirement"], row["version"]), reverse=True)
