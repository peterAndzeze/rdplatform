"""Bind approved acceptance lines, both template runs and trusted probes to one Git group."""

import json
from copy import deepcopy
from hashlib import sha256

from . import acceptance_examples, acceptance_reviews, assistance, access, business_checks, java_sandbox, spring_cases, spring_sandbox, transaction_cases
from .coordination import commit_group
from .domain import PlatformError, now

POLICY = "business_policy"
RECEIPTS = "business_receipts"
TRANSACTIONS = {java_sandbox.PROFILE: java_sandbox, spring_sandbox.PROFILE: spring_sandbox}
REVIEWED = {acceptance_examples.PROFILE: acceptance_examples, **TRANSACTIONS}
INVALID = "业务验收回执缺失或与当前版本、提交组不一致，请重新验收。"
FAILED = "业务验收未通过，请修复失败项并重新联调、验收。"


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def preview(state, requirement, revision):
    project = state["projects"][requirement["project"]]
    if spring_cases.declared(revision.get("source")):
        return acceptance_reviews.approved_plan(state, requirement, revision)
    if project.get("mode") == "new" and isinstance(revision.get("source"), str):
        approved = acceptance_reviews.approved_plan(state, requirement, revision)
        if approved or transaction_cases.declared(revision["source"]):
            return approved
        return business_checks.compile_plan(requirement, revision, access.project_repositories(project))


def revision_view(state, actor, req, rev, *, db=None):
    plan = preview(state, req, rev)
    if plan and plan["profile"] not in REVIEWED:
        return dict(rev, business_plan=plan)
    review = acceptance_reviews.view(state, actor, req, rev, db=db)
    if not review:
        return rev
    if review["status"] == "blocked":
        plan = None
    return {**rev, "acceptance_review": review, **({"business_plan": plan} if plan else {})}


def require_approval(state, req, repositories, design=None):
    rev = next(r for r in req["revisions"] if r["number"] == req["active"])
    plan = preview(state, req, rev)
    if plan and plan["profile"] not in REVIEWED:
        if acceptance_reviews.assistance_cases.declared(rev.get("source")):
            raise PlatformError("此版本使用固定业务验收，无法忽略待确认项，请改用可复核用例。")
        return  # Preserve the mandatory built-in checks, including their blocked states.
    acceptance_reviews.require_approval(state, req, rev, repositories)
    if design and plan and plan["profile"] in TRANSACTIONS:
        # A review of the example alone cannot authorize a different service to implement it.
        for case in plan["cases"]:
            if not any(clause["start_line"] <= case["line"] <= clause["end_line"]
                       and case["repo"] in clause["repos"] for clause in design["clauses"]):
                raise PlatformError("事务用例与已批准的仓库分工不一致，请核对原文和需求设计。", 409)


def _policy(state, run):
    req = state["requirements"][run["requirement"]]
    if not req.get("revisions"):
        return None
    rev = next(r for r in req["revisions"] if r["number"] == run["version"])
    plan = preview(state, req, rev)
    if not plan:
        return None
    bases = {t["repo"]: t["base"] for t in run["tasks"]}
    if any(case["repo"] not in bases for case in plan["cases"]):
        plan["blocked"] = "交付仓库范围未覆盖全部业务验收项，请复核设计。"
    policy = dict(plan=plan, workspace=state["workspace"], project=req["project"], requirement=run["requirement"],
                  version=run["version"], key=run["key"], bases=bases, source_sha256=_digest(rev["source"]))
    return dict(policy, plan_sha256=_digest(policy))


def freeze(state, run):
    if POLICY not in run and RECEIPTS not in run and run.get("requirement") in state.get("requirements", {}):
        if policy := _policy(state, run):
            run[POLICY] = policy
            run[RECEIPTS] = []


def valid_policy(state, run):
    if POLICY not in run:
        return RECEIPTS not in run
    try:
        # JSON distinguishes true/false from 1/0, while Python dict equality does not.
        return bool(run[POLICY] and _digest(run[POLICY]) == _digest(_policy(state, run)))
    except (KeyError, TypeError, StopIteration):
        return False


def _binding(run):
    policy = run[POLICY]
    group = commit_group(policy["workspace"], run["key"], run["tasks"])
    if (not policy["plan"]["cases"] or policy["plan"]["blocked"] or run["commit_group"] != group
            or policy["plan_sha256"] != _digest({k: v for k, v in policy.items() if k != "plan_sha256"})
            or policy["bases"] != {t["repo"]: t["base"] for t in run["tasks"]}):
        raise ValueError("acceptance scope mismatch")
    return dict(group=group["id"], commits=group["commits"], plan_sha256=policy["plan_sha256"],
                script_sha256=policy["plan"]["script_sha256"])


def evaluate(tracked, workspace, snapshot, is_current, *, journal=None):
    policy = snapshot[POLICY]
    if policy["plan"]["blocked"] or policy["workspace"] != workspace or policy["key"] != snapshot["key"]:
        return None
    try:
        binding = _binding(snapshot)
        if policy["plan"].get("clarifications"):
            binding["assistance_sha256"] = snapshot["assistance_sha256"]
    except (KeyError, TypeError, ValueError):
        return None
    tracked._require_current(is_current)
    with tracked.group_snapshot(workspace, {c["repo"]: c["commit"] for c in binding["commits"]},
                                group=binding["group"], tasks=snapshot["tasks"]) as root:
        tracked._require_current(is_current)
        engine = REVIEWED.get(policy["plan"]["profile"], business_checks)
        if engine is spring_sandbox:
            outcome = engine.execute(root, policy["plan"], lambda: tracked._require_current(is_current),
                                     workspace=workspace, project=policy["project"], **({"journal":journal} if journal else {}))
        else:
            outcome = engine.execute(tracked, root, policy["plan"])
    tracked._require_current(is_current)
    return dict(binding, results=outcome["results"])


def _success(row):
    return row["passed"] is True and type(row["returncode"]) is int and row["returncode"] == 0


def same_transactions(cases, results, faults=java_sandbox.FAULTS):
    """Each fault must follow one cancellation through every service, independent of the other trials."""
    by_fault = {}
    seen = set()
    if len(cases) != len(results):
        return False
    for case, row in zip(cases, results):
        fault = case["fault"]
        request = row["evidence"]["operation_id"]
        if row["repo"] != case["repo"] or by_fault.setdefault(fault, request) != request:
            return False
        seen.add((fault, case["repo"]))
    expected = {(fault, case["repo"]) for case in cases for fault in faults}
    return (len(cases) == len(expected) and seen == expected
            and len(set(by_fault.values())) == len(faults))


def _receipt(run, outcome):
    binding = _binding(run)
    if digest := assistance.proof(run):
        binding["assistance_sha256"] = digest
    policy = run[POLICY]
    if (any(run[key] != policy[key] for key in ("key", "requirement", "version"))
            or any(outcome[key] != value for key, value in binding.items())):
        return None
    repos = run["validation"]
    if (not repos or len(repos) != len(binding["commits"]) or not all(_success(r) for r in repos)
            or {r["repo"]: r["commit"] for r in repos} != {c["repo"]: c["commit"] for c in binding["commits"]}):
        return None
    flow = run["workflow"]
    script = flow["development"]["integration"]["sha256"]
    template = {}
    for stage, field in (("review", "integration_review"), ("test", "integration_validation")):
        check = run[field]
        if (not _success(check) or not script or check["script_sha256"] != script
                or check["group"] != binding["group"] or check["commits"] != binding["commits"]):
            return None
        template[stage] = dict(passed=True, group=binding["group"], script_sha256=script)
    results = outcome["results"]
    cases = policy["plan"]["cases"]
    if not isinstance(results, list) or len(results) != len(cases):
        return None
    transactional = TRANSACTIONS.get(policy["plan"]["profile"])
    fields = {"id", "repo", "passed", "detail"}
    if transactional:
        fields.add("evidence")
    for row, case in zip(results, cases):
        if (not isinstance(row, dict) or set(row) != fields or any(row[k] != case[k] for k in ("id", "repo"))
                or type(row["passed"]) is not bool or not isinstance(row["detail"], str) or not row["detail"].strip()
                or (transactional and not transactional.validate_evidence(case, row))):
            return None
    if transactional is spring_sandbox and not transactional.independent_services(results):
        return None
    if transactional and not same_transactions(cases, results, transactional.FAULTS):
        return None
    return dict(binding, stage="test", template=template, results=results, passed=all(r["passed"] for r in results),
                round=flow["round"], evidence_revision=run["evidence_revision"], code_revision=run["code_revision"])


def record(state, run, outcome):
    if POLICY not in run or not isinstance(run.get(RECEIPTS), list) or not valid_policy(state, run) or not isinstance(outcome, dict):
        return None
    try:
        receipt = _receipt(run, outcome)
    except (KeyError, TypeError, ValueError):
        return None
    if receipt:
        receipt["at"] = now()
        receipt["digest"] = _digest(receipt)
        run[RECEIPTS].append(deepcopy(receipt))
    return receipt


def passed(run):
    if POLICY not in run:
        return RECEIPTS not in run
    try:
        row = run[RECEIPTS][-1]
        if (run["status"] != "tracked_verified" or run["workflow"]["status"] != "completed"
                or row["passed"] is not True):
            return False
        expected = _receipt(run, row)
        if not expected:
            return False
        expected["at"] = row["at"]
        return row == dict(expected, digest=_digest(expected))
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def design_rules(design, cases):
    """Read assigned rules from the approved design, never from its Markdown rendering."""
    by_id = {row["id"]: row for row in design["clauses"]}
    anchors = {row["line"] for row in cases if "line" in row}
    result = {}
    for task in design["tasks"]:
        repo = task["repo"]
        lines = []
        for key in task["items"]:
            clause = by_id[key]
            if repo not in clause["repos"]:
                continue
            # Each approved example is already supplied with its original criterion.
            # Do not duplicate it or include examples assigned to a different repository.
            if not any(clause["start_line"] <= line <= clause["end_line"] for line in anchors):
                lines.append(clause["text"])
            lines.extend(clause.get("document_notes", []))
            if clause.get("note"):
                lines.append(clause["note"])
        result[repo] = "\n".join(dict.fromkeys(lines))[:1800]
    return result


def failure(run):
    if not run.get(POLICY) or not run.get(RECEIPTS):
        return None
    row = run[RECEIPTS][-1]
    if (row["passed"] is not False or row["digest"] != _digest({k: v for k, v in row.items() if k != "digest"})
            or row["plan_sha256"] != run[POLICY]["plan_sha256"]
            or run.get("commit_group") != {"id": row["group"], "commits": row["commits"]}):
        return None
    findings = [{"repository": r["repo"], "diagnostic": f"{r['id']} {r['detail']}"}
                for r in row["results"] if not r["passed"]]
    extra = {}
    if run[POLICY]["plan"]["profile"] in REVIEWED:
        extra = dict(cases=deepcopy(run[POLICY]["plan"]["cases"]),
                     failed_ids=[r["id"] for r in row["results"] if not r["passed"]])
        if run[POLICY]["plan"]["profile"] in TRANSACTIONS:
            extra["results"] = deepcopy(row["results"])
        elif design := run.get("requirement_design"):
            extra["design_rules"] = design_rules(design, extra["cases"])
    return dict(group=row["group"], commits=row["commits"], script_sha256=row["script_sha256"],
                suite=run[POLICY]["plan"]["profile"], failure_kind="business", passed=False, returncode=1,
                receipt_sha256=row["digest"], output=json.dumps({"findings": findings}, ensure_ascii=False), **extra)


def matches_failure(run, candidate):
    return bool(candidate and candidate.get("failure_kind") == "business" and _digest(candidate) == _digest(failure(run)))


def view(state, run):
    if POLICY not in run:
        return None
    policy = run[POLICY]
    history = run.get(RECEIPTS, [])
    group = (run.get("commit_group") or {}).get("id")
    flow = run.get("workflow") or {}
    repairs = flow.get("repairs") or []
    status, reason = "pending", "等待研发联调及测试复验。"
    if policy["plan"]["blocked"] or not valid_policy(state, run):
        status, reason = "blocked", policy["plan"]["blocked"] or INVALID
    elif passed(run):
        status, reason = "passed", ""
    elif (flow.get("status") == "active" and repairs and repairs[-1]["failure"].get("failure_kind") == "business"
          and repairs[-1]["status"] in ("queued", "developing", "rechecking")):
        status, reason = "repairing", "已退回本机 Qwen 修复，重新提交后将复验全部业务标准。"
    elif history and history[-1]["group"] == group and not history[-1]["passed"]:
        status, reason = "failed", FAILED
    elif run.get("validation_error") == INVALID or flow.get("status") == "completed":
        status, reason = "blocked", INVALID
    return dict(status=status, reason=reason, group=group, plan=policy["plan"], plan_sha256=policy["plan_sha256"],
                profile=policy["plan"]["profile"],
                script_sha256=policy["plan"]["script_sha256"], history=history)
