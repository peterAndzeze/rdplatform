"""Read-only matched comparisons of a pinned integer repair Skill.

The trusted local runner owns the original manifest, databases and clocks.
No network, approval or promotion side effects are performed here.
"""
from copy import deepcopy
from statistics import median

from . import field_trials, quality_gates, repair_skills
from .domain import PlatformError


ARMS = ("control", "v1")


def _require(ok):
    if not ok:
        raise PlatformError("跨工单对照的版本、范围、预算、顺序或执行证据不一致", 409)


def pin(skill, issues):
    """Register the ordered issue set before execution, alternating the first arm."""
    _require(skill == repair_skills._snapshot_for("v1", repair_skills.FIELD))
    _require(len(issues) >= 2 and all(type(n) is int and n > 0 for n in issues)
             and len(set(issues)) == len(issues))
    return {"skill": deepcopy(skill), "artifact": repair_skills._artifact(repair_skills.FIELD),
            "budget": deepcopy(field_trials.BUDGET), "issues": list(issues)}


def _verify_pin(plan):
    _require(plan == pin(plan["skill"], plan["issues"]))


def _verify_handoff(flow):
    rounds = [*flow["history"], flow]
    _require(len(rounds) == len(flow["repairs"]) + 1)
    stages = rounds[1]["stages"][1:3]
    _require([s["id"] for s in stages] == ["development", "review"])
    executors = [s.get("executor") or {} for s in stages]
    _require(all(e.get("transport") == "process" and e.get("id") for e in executors)
             and executors[0]["id"] != executors[1]["id"])


def _outcome(state, run, smoke):
    flow = run["workflow"]
    if flow["status"] == "blocked":
        _require(len(flow["repairs"]) == field_trials.BUDGET["max_attempts"]
                 and all(r["status"] == "failed" for r in flow["repairs"])
                 and not quality_gates.deployment_passed(run))
        # Last repair may have reproduced exactly the same failed group.
        review = run.get("integration_review") or flow["repairs"][-1]["failure"]
        _require(review.get("failure_kind") == "contract" and repair_skills._receipt_matches(
            review, run["commit_group"], flow["development"]["integration"], passed=False))
        return False
    proof = repair_skills._proof(state, run, current=True)
    gate = quality_gates.deployment_receipt(run)
    _require(proof and gate)
    env = state["test_environments"][proof[0]]
    release = env["releases"][env["healthy"]]
    acceptance = release["acceptance"]
    _require(release["status"] == "passed" and release["run"] == run["key"]
             and release["group"] == run["commit_group"] and release["quality_gate"] == gate
             and release["smoke_sha256"] == smoke and release["integration"] == flow["development"]["integration"]
             and acceptance["group"] == gate["group"] and acceptance["passed"] is True)
    return True


def measure(plan, issue, key, arms):
    """Validate two isolated native states plus model traces, in observed order.

    Each arm supplies state, calls, budget, smoke digest and elapsed_ms.
    Only reduced evidence leaves the trusted runner.
    """
    _verify_pin(plan)
    _require(type(issue) is int and issue in plan["issues"] and set(arms) == set(ARMS))
    result = {"issue": issue, "order": list(arms)}
    for label, observation in arms.items():
        state = observation["state"]
        run = state["runs"][key]
        _verify_handoff(run["workflow"])
        links = [link["snapshot"] for link in state.get("github_issue_links", {}).values()
                 if link["requirement"] == run["requirement"] and link["version"] == run["version"]]
        _require(len(links) == 1 and links[0]["number"] == issue)
        policy = repair_skills.BASELINE if label == "control" else repair_skills.FIELD
        trial = field_trials._arm(state, key, observation, policy, pinned=label == "v1")
        frozen = trial.pop("frozen")
        frozen["issue_snapshot"] = repair_skills._digest(links[0])
        frozen["protocol"] = plan["skill"]["protocol_sha256"]
        _require(result.setdefault("frozen", frozen) == frozen)
        times = [c["elapsed_ms"] for c in observation["calls"]]
        _require(all(type(t) is int and t >= 0 for t in times))
        result[label] = {**trial, "passed": _outcome(state, run, observation["smoke"]),
                         "elapsed_ms": observation["elapsed_ms"], "model_ms": sum(times)}
    _validate_pair(plan, result)
    return result


def _validate_pair(plan, row):
    n = row["issue"]
    _require(type(n) is int and n in plan["issues"])
    order = ARMS[::-1] if plan["issues"].index(n) % 2 else ARMS
    _require(row["order"] == list(order))
    _require(row["frozen"].get("protocol") == plan["skill"]["protocol_sha256"]
             and row["frozen"].get("budget") == plan["budget"])
    requests = []
    for name in ARMS:
        side = row[name]
        attempts = side["attempts"]
        _require(type(attempts) is int and 1 <= attempts <= plan["budget"]["max_attempts"]
                 and type(side["passed"]) is bool and side["first"] is (side["passed"] and attempts == 1)
                 and (side["passed"] or attempts == plan["budget"]["max_attempts"]))
        _require(type(side["elapsed_ms"]) is int and side["elapsed_ms"] > 0
                 and type(side["model_ms"]) is int and 0 <= side["model_ms"] <= side["elapsed_ms"])
        ids = side["requests"]
        _require(isinstance(ids, list) and attempts <= len(ids) <= 2 * attempts
                 and all(isinstance(r, str) and r for r in ids))
        requests.extend(ids)
    _require(len(set(requests)) == len(requests))
    return requests


def summarize(plan, rows):
    """Include ties and failures. A blocked run has no time to successful delivery."""
    _verify_pin(plan)
    rows = list(rows)
    seen = set()
    for row in rows:
        for request in _validate_pair(plan, row):
            _require(request not in seen)
            seen.add(request)
    for key in ("requirement", "group", "receipt", "design"):
        values = [row["frozen"][key] for row in rows]
        _require(all(isinstance(x, str) and x for x in values) and len(set(values)) == len(rows))
    cases = {row["issue"] for row in rows}
    _require(len(cases) == len(rows))
    missing = [n for n in plan["issues"] if n not in cases]
    deltas = [row["v1"]["elapsed_ms"] - row["control"]["elapsed_ms"] for row in rows
              if row["v1"]["passed"] and row["control"]["passed"]]
    changes = [int(row["v1"]["first"]) - int(row["control"]["first"]) for row in rows]
    result = {"compared": len(rows), "missing": missing, "joint_successes": len(deltas),
              "paired_delivery_delta_ms": median(deltas) if deltas else None,
              "first_comparison": {"better": changes.count(1), "same": changes.count(0), "worse": changes.count(-1)},
              "consistent_first_repair_gain": not missing and all(x == 1 for x in changes)}
    for name in ARMS:
        sides = [row[name] for row in rows]
        result[name] = {"first_passes": sum(s["first"] for s in sides), "passed": sum(s["passed"] for s in sides),
                        "repairs": sum(s["attempts"] for s in sides), "calls": sum(len(s["requests"]) for s in sides),
                        "repeat_repairs": sum(s["attempts"] - 1 for s in sides),
                        "terminal_total_ms": sum(s["elapsed_ms"] for s in sides),
                        "model_total_ms": sum(s["model_ms"] for s in sides),
                        "terminal_median_ms": median(s["elapsed_ms"] for s in sides) if sides else None}
    return result
