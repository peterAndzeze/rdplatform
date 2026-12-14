"""Validate paired, isolated native deliveries in the trusted local evaluation runner.

There is no web action for submitting trial results. Production activation still
goes through the project repair Skill approver and requires fresh evidence.
"""
from copy import deepcopy
import re

from . import field_examples, quality_gates, record_fields, repair_skills as skills
from .domain import PlatformError, now
from .models import QWEN_MODEL

BUDGET = {"max_attempts": 2, "max_output_tokens": 2400, "timeout": 125, "temperature": 0}


def _require(ok):
    if not ok:
        raise PlatformError("修复对照的预算、范围、门禁或原始回执不一致，无法晋升", 409)


def validate_calls(calls, order):
    _require(order and len(calls) == len(order) and len(set(order)) == len(order))
    seen = set()
    for repo, call in zip(order, calls):
        request = call.get("request")
        _require(isinstance(request, str) and request and request not in seen and call.get("repo") == repo
                 and call.get("runtime") == "managed-qwen" and call.get("model_name") == QWEN_MODEL
                 and all(type(call.get(k)) is int and call[k] == BUDGET[k]
                         for k in ("max_output_tokens", "timeout", "temperature"))
                 and type(call.get("input_tokens")) is int and call["input_tokens"] > 0
                 and type(call.get("output_tokens")) is int and 0 < call["output_tokens"] <= BUDGET["max_output_tokens"])
        seen.add(request)


def improves(control, candidate):
    return (control["frozen"] == candidate["frozen"] and control["first"] is False
            and candidate["first"] is True and candidate["attempts"] == 1 < control["attempts"]
            and not set(control["requests"]).intersection(candidate["requests"]))


def requested(records, order, failure):
    _require([r["repo"] for r in records] == order)
    required = []
    for row in records:
        if row.get("request") is not None:
            required.append(row["repo"])
        else:
            _require(row.get("reuse_reason") == "no_scoped_finding" and row.get("reused") is True
                     and row.get("commit") and row["commit"] == row.get("previous_commit")
                     and skills.repository_unaffected(failure, row["repo"], order))
    return required


def _arm(state, key, observed, strategy, *, pinned=False):
    run = state["runs"][key]
    project = state["requirements"][run["requirement"]]["project"]
    flow = run["workflow"]
    dev = flow["development"]
    version = "v1" if pinned else "trial"
    skill = skills._snapshot_for(version if strategy == skills.FIELD else "baseline", strategy)
    _require(flow["repair_skill"] == skill and run.get("quality_policy") and not flow.get("quality_retry")
             and not flow.get("remote_authority") and not run.get("knowledge_snapshot")
             and dev["model"]["transport"] == "managed-qwen" and dev["model"]["destination"] == "local"
             and dev["model"]["model"] == QWEN_MODEL)
    plan = run["requirement_design"]
    targets = record_fields.targets(plan)
    order = [entry["repo"] for entry in dev["repositories"]]
    _require(len(order) == 2 and set(targets) == set(order)
             and all(entry["paths"] == [targets[entry["repo"]][0]] for entry in dev["repositories"]))
    reps = flow["repairs"]
    _require(1 <= len(reps) <= BUDGET["max_attempts"])
    first = reps[0]
    group = first["prior_group"]
    failure = first["failure"]
    _require(skills._group_matches(group, state["workspace"], key)
             and skills._receipt_matches(failure, group, dev["integration"], passed=False)
             and failure.get("failure_kind") == "contract")
    for repo in order:
        focus = skills.feedback(skill, failure, repo)["focus"]
        _require(focus.startswith(field_examples.PREFIX))
    _require(re.fullmatch("[0-9a-f]{64}", observed["smoke"]) and observed["budget"] == BUDGET)
    calls = observed["calls"]
    cursor = 0
    rounds = [*flow["history"], flow][-len(reps):]
    _require(len(rounds) == len(reps))
    for i, (rep, step) in enumerate(zip(reps, rounds)):
        _require(rep["number"] == i + 1 and rep["skill"] == skill and rep["status"] in {"failed", "passed"})
        receipt = step["stages"][1].get("receipt") or {}
        records = receipt.get("repositories", [])
        required = requested(records, order, rep["failure"])
        batch = calls[cursor:cursor + len(required)]
        cursor += len(required)
        validate_calls(batch, required)
        _require(all(type(r["check"]["returncode"]) is int and r["check"]["returncode"] == 0 for r in records))
        for record, call in zip((r for r in records if r["request"]), batch):
            _require(all(record.get(k) == call.get(k) for k in ("repo", "request", "base", "input_tokens", "output_tokens"))
                     and call.get("paths") == record["files"] and record["destination"] == "local")
    _require(cursor == len(calls))
    requests = [c["request"] for c in calls]
    _require(len(set(requests)) == len(calls))
    success = reps[0]["status"] == "passed"
    if not success:
        _require(len(reps) == 2 and reps[0].get("fixed_group") == reps[1]["prior_group"]
                 and reps[1]["failure"].get("failure_kind") == "contract"
                 and skills._receipt_matches(reps[1]["failure"], reps[1]["prior_group"], dev["integration"], passed=False))
    frozen = {"workspace": state["workspace"], "project": project, "run": key, "version": run["version"],
              "requirement": run["requirement"], "design": skills._digest(plan), "group": group["id"],
              "receipt": skills._digest(failure), "development": skills._digest(dev), "policy": run["quality_policy"],
              "smoke": observed["smoke"], "budget": deepcopy(BUDGET)}
    return {"frozen": frozen, "first": success, "attempts": len(reps), "requests": requests}


def _proof(state, key, evidence):
    run = state["runs"][key]
    proof = skills._proof(state, run, current=True)
    _require(proof and proof[1] == skills._snapshot_for("trial", skills.FIELD))
    project, _, source, _ = proof
    gate = quality_gates.deployment_receipt(run)
    env = state["test_environments"][project]
    release = env["releases"][env["healthy"]]
    _require(gate and release["run"] == key and release["status"] == "passed" and release["quality_gate"] == gate
             and release["group"] == run["commit_group"] and release["smoke_sha256"] == evidence["candidate"]["smoke"]
             and release["acceptance"]["passed"] is True and release["acceptance"]["group"] == gate["group"])
    candidate = _arm(state, key, evidence["candidate"], skills.FIELD)
    _require(improves(evidence["control"], candidate))
    return project, {**source, "field_trial": skills._digest(evidence), "release": release["id"], "gate": gate["id"]}


def _evaluation():
    return {"eligible": True, "checks": [
        {"id": "paired", "title": "同一失败组、回执、脚本、仓库范围及本机调用预算", "passed": True},
        {"id": "first", "title": "首次修复通过并减少返工，原质量门禁及部署验收通过", "passed": True}]}


def record(state, control_state, key, control, candidate):
    """Called only by the trusted evaluator on an isolated candidate database."""
    baseline = _arm(control_state, key, control, skills.BASELINE)
    evidence = {"control": baseline, "control_trace": skills._digest(control), "candidate": deepcopy(candidate)}
    project, source = _proof(state, key, evidence)
    _require(skills.snapshot(state, project)["strategy"] == skills.BASELINE)
    ledger = state.setdefault("repair_skills", {}).setdefault(project, {"active": "baseline", "versions": {}, "history": []})
    _require(ledger["active"] == "baseline")
    for row in ledger["versions"].values():
        if row["source"] == source:
            return row
    version = f"v{len(ledger['versions']) + 1}"
    row = {"id": version, "base_version": "baseline", "status": "review", "engine": skills.ENGINE,
           "strategy": skills.FIELD, "guidance": list(skills.GUIDANCE[skills.FIELD]),
           "artifact_sha256": skills._artifact(skills.FIELD), "source": source, "evaluation": _evaluation(),
           "created_at": now()}
    state.setdefault("field_trial_evidence", {})[source["field_trial"]] = evidence
    ledger["versions"][version] = row
    ledger["history"].append({"event": "生成待审批版本", "version": version, "actor": "本机联调对照", "at": now()})
    return row


def verified(state, project, row, active):
    try:
        source = row["source"]
        data = state["field_trial_evidence"][source["field_trial"]]
        return (active["version"] == "baseline" and row["evaluation"] == _evaluation()
                and _proof(state, source["run"], data) == (project, source))
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, PlatformError):
        return False
