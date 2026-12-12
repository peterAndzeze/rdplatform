"""Promote project-scoped quality repair guidance using matched delivery evidence."""

import json
from copy import deepcopy
from hashlib import sha256
from subprocess import SubprocessError
from uuid import uuid4

from . import access, deployments, maintenance, promotions, quality_gate_evaluation, quality_gates
from .development import model_descriptor
from .domain import PlatformError, activity, entity, now


PROPOSE = "propose_quality_gate_skill"
EVALUATE = "evaluate_quality_gate_skill"
APPROVE = "approve_quality_gate_skill"
ROLLBACK = "rollback_quality_gate_skill"
ACTIONS = {PROPOSE, EVALUATE, APPROVE, ROLLBACK}
LEDGER = "quality_gate_skills"
BASELINE = "baseline"
STRATEGY = "scoped-quality-findings-v1"
STRATEGY_V2 = quality_gate_evaluation.STRATEGY_V2
STRATEGIES = (STRATEGY, STRATEGY_V2)
REPAIR_RULES = {"unreviewed-delivery-placeholder", "private-key-pem"}
V2_RULE = "unreviewed-delivery-placeholder"
V2_BASELINE_REQUIRED = "v2 独立对照使用普通修复基线，请先回退当前正在启用的 Skill"


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _view_ledger(state, project):
    return state.get(LEDGER, {}).get(project) or {"active": BASELINE, "generation": 0, "versions": {}, "history": []}


def _owner(db, state, actor, project):
    actor = maintenance.check_actor(db, actor, owner=True, registered=True)
    if actor.workspace != state["workspace"]:
        raise PlatformError("Skill 操作需要当前空间的已登记负责人", 403)
    repos = access.project_repositories(entity(state["projects"], project, "项目"))
    access.require(state, actor, project, repos=repos, write_repos=repos, environment="test")
    return actor


def _pin(row):
    return {key: row[key] for key in ("id", "version", "strategy")}


def _actor(actor):
    return {"id": actor.identity, "name": actor.name}


def _gate(run, identifier):
    return next((receipt for receipt in run.get(quality_gates.RECEIPTS, ()) if receipt["id"] == identifier), None)


def _issue(state, run):
    return next((link for link in state.get("github_issue_links", {}).values()
                 if (link["requirement"], link["version"]) == (run["requirement"], run["version"])), None)


def _rule_scope(run, gate):
    return {"policy": gate["policy"], "repositories": sorted(access.repositories(run)),
            "rules": sorted({item["rule"] for item in gate["findings"]})}


def _source_versions(ledger, run_key, gate_id):
    return {row["strategy"]: row for row in ledger["versions"].values()
            if (row["source"]["run"], row["source"]["gate"]) == (run_key, gate_id)}


def _scope_covers(scope, current):
    return (scope["policy"] == current["policy"] and scope["repositories"] == current["repositories"]
            and set(current["rules"]) <= set(scope["rules"]))


def _v2_source(scope):
    return len(scope["repositories"]) == quality_gate_evaluation.V2_REPOSITORIES and V2_RULE in scope["rules"]


def _shared_rules(run, gate):
    repositories = set(access.repositories(run))
    if len(repositories) != quality_gate_evaluation.V2_REPOSITORIES:
        return []
    failed = {check["repo"] for check in gate.get("checks", ()) if check.get("passed") is False}
    if not repositories <= failed:
        return []
    by_repo = {repo: {finding["rule"] for finding in gate["findings"]
                     if finding["repo"] == repo and finding["line"] > 0} for repo in repositories}
    return sorted(set.intersection(*by_repo.values()))


def _v2_holdout(run, gate):
    design = run.get("requirement_design") or {}
    return (design.get("status") == "approved" and V2_RULE in _shared_rules(run, gate)
            and all(finding["rule"] == V2_RULE for finding in gate["findings"]))


def _comparison_supported(ledger, row):
    return row["strategy"] != STRATEGY_V2 or ledger["active"] == BASELINE


def current_pin(state, run, pin):
    ledger = _view_ledger(state, access.project_for_run(state, run))
    row = ledger["versions"].get(ledger["active"])
    return bool(row and row["status"] == "active" and _pin(row) == pin)


def active_skill(state, run):
    """Return the approved guidance pin only for a matching repair in its own project."""
    ledger = _view_ledger(state, access.project_for_run(state, run))
    row = ledger["versions"].get(ledger["active"])
    failed = quality_gates.failure(state, run)
    if (row and row["status"] == "active" and failed and _scope_covers(row["scope"], _rule_scope(run, failed))
            and (row["strategy"] != STRATEGY_V2 or _v2_holdout(run, failed))):
        return _pin(row)


def activation_generation(state, run):
    return _view_ledger(state, access.project_for_run(state, run))["generation"]


def _recovered(state, run, failed, release):
    replacement = (failed or {}).get("replacement")
    fixed = _gate(run, replacement["gate"]) if replacement else None
    issue = _issue(state, run)
    if (not issue or not failed or failed.get("passed") is not False or not failed.get("review")
            or not fixed or fixed.get("passed") is not True or fixed["group"] == failed["group"]
            or fixed["policy"] != failed["policy"] or replacement["group"] != fixed["group"] or not release):
        return None
    group = {"id": fixed["group"], "commits": fixed["commits"]}
    expected_gate = {key: fixed[key] for key in ("id", "group", "policy")}
    acceptance = release.get("acceptance") or {}
    if (release["run"] != run["key"] or release.get("status") != "passed" or release.get("group") != group
            or release.get("quality_gate") != expected_gate or acceptance.get("passed") is not True
            or acceptance.get("group") != group["id"]):
        return None
    flow = run["workflow"]
    model = (flow.get("development") or {}).get("model", {})
    development = next((step.get("receipt") for step in flow["stages"] if step["id"] == "development"), None) or {}
    calls = development.get("repositories", ())
    commits = {row["repo"]: row["commit"] for row in group["commits"]}
    if (model.get("transport") != "managed-qwen" or len(calls) != len(commits)
            or {row["repo"]: row.get("commit") for row in calls} != commits
            or any(not row.get("request") or row.get("destination") != "local" or row.get("provider") != "local"
                   or row.get("model") != model["model"] for row in calls)):
        return None
    scope = _rule_scope(run, failed)
    if not scope["rules"] or not set(scope["rules"]) <= REPAIR_RULES or not quality_gates._findings_in_scope(run, failed):
        return None
    source = {"run": run["key"], "requirement": run["requirement"], "version": run["version"],
              "gate": failed["id"], "group": failed["group"], "fixed_gate": fixed["id"], "fixed_group": fixed["group"],
              "deployment": release["id"], "review": deepcopy(failed["review"]),
              "issue": {key: issue["snapshot"][key] for key in ("number", "repository", "url", "revision")}}
    proof = _digest([failed, fixed, release.get("integration"), release.get("smoke_sha256"),
                     release.get("installed"), acceptance, model,
                     [(row["repo"], row["commit"], row["request"]) for row in calls]])
    return source, scope, proof


def source_option(state, run):
    """Read-side enrolment preview; mutations additionally recheck installed artifacts."""
    project = access.project_for_run(state, run)
    ledger = _view_ledger(state, project)
    current = promotions.current_test_release(state, run) if deployments.release_eligible(run) else None
    archived = state.get("test_environments", {}).get(project, {}).get("releases", {})
    for gate in reversed(run.get(quality_gates.RECEIPTS, ())):
        previous = _source_versions(ledger, run["key"], gate["id"])
        donor = previous.get(STRATEGY)
        release = archived.get(donor["source"]["deployment"]) if donor else current
        if captured := _recovered(state, run, gate, release):
            source, scope, _ = captured
            existing = {strategy: row["id"] for strategy, row in previous.items()}
            variants = [{"strategy": strategy, "skill": existing.get(strategy),
                         "available": strategy not in existing and (strategy == STRATEGY or _v2_source(scope))}
                        for strategy in STRATEGIES]
            return {**source, "skill": existing.get(STRATEGY), "can_propose": STRATEGY not in existing, "variants": variants}


def _check_installed(platform, state, project, release):
    try:
        platform.test_deployments._check_installed(state["workspace"], project, release)
    except (PlatformError, OSError, ValueError, SubprocessError) as error:
        raise PlatformError("质量门禁修复来源的测试制品无法核验", 409) from error


def _recheck_source(platform, state, project, row):
    source = row["source"]
    run = entity(state["runs"], source["run"], "来源交付")
    releases = state.get("test_environments", {}).get(project, {}).get("releases", {})
    release = releases.get(source["deployment"])
    data = _recovered(state, run, _gate(run, source["gate"]), release)
    if access.project_for_run(state, run) != project or data != (source, row["scope"], row["source_sha256"]):
        raise PlatformError("质量门禁修复来源或发布证据已变化", 409)
    _check_installed(platform, state, project, release)


def _propose(db, state, actor, payload, platform):
    strategy = payload.get("strategy", STRATEGY)
    if payload.keys() not in ({"run", "gate"}, {"run", "gate", "strategy"}) or strategy not in STRATEGIES:
        raise PlatformError("请选择已复核并部署通过的质量门禁修复来源", 400)
    run = entity(state["runs"], payload.get("run"), "交付")
    project = access.project_for_run(state, run)
    actor = _owner(db, state, actor, project)
    ledger = _view_ledger(state, project)
    previous = _source_versions(ledger, run["key"], payload.get("gate"))
    if existing := previous.get(strategy):
        _recheck_source(platform, state, project, existing)
        return _public_version(ledger, existing, manage=True)
    if strategy == STRATEGY_V2 and (donor := previous.get(STRATEGY)):
        _recheck_source(platform, state, project, donor)
        source, scope, fingerprint = deepcopy(donor["source"]), deepcopy(donor["scope"]), donor["source_sha256"]
    else:
        release = promotions.current_test_release(state, run) if deployments.release_eligible(run) else None
        data = _recovered(state, run, _gate(run, payload.get("gate")), release)
        if not data:
            raise PlatformError("该复核失败尚无由本机 Qwen 修复并通过固定组测试部署的证据", 409)
        source, scope, fingerprint = data
        _check_installed(platform, state, project, release)
    if strategy == STRATEGY_V2 and not _v2_source(scope):
        raise PlatformError("v2 候选需要双仓交付及未审查占位符的已复核修复证据", 409)
    row = {"id": "QSK-" + uuid4().hex, "version": len(ledger["versions"]) + 1, "strategy": strategy,
           "status": "pending_evaluation", "created_at": now(), "created_by": _actor(actor),
           "source": source, "scope": scope, "source_sha256": fingerprint, "evaluations": []}
    ledger["versions"][row["id"]] = row
    state.setdefault(LEDGER, {})[project] = ledger
    activity(state, "质量门禁修复 Skill 候选已登记", row["id"], run["key"], actor=actor)
    return _public_version(ledger, row, manage=True)


def _holdout_view(state, run):
    gate, issue = quality_gates.failure(state, run), _issue(state, run)
    if not gate or not gate.get("review") or not issue or not quality_gates._findings_in_scope(run, gate):
        return None
    writeback = issue.get("writeback") or {}
    if writeback.get("status") != "posted" or writeback.get("stage") != "confirmed":
        return None
    return {"run": run["key"], "requirement": run["requirement"], "version": run["version"], "gate": gate["id"],
            "group": gate["group"], "scope": _rule_scope(run, gate), "shared_rules": _shared_rules(run, gate),
            "v2_eligible": _v2_holdout(run, gate),
            "issue": {key: issue["snapshot"][key] for key in ("number", "repository", "url", "revision")}}


def _freeze(db, state, actor, platform, project, row, run, gate_id):
    holdout = _holdout_view(state, run)
    source_issue = row["source"]["issue"]
    if (not holdout or holdout["gate"] != gate_id or access.project_for_run(state, run) != project
            or row["source"]["requirement"] == holdout["requirement"] or row["source"]["group"] == holdout["group"]
            or (source_issue["repository"], source_issue["number"]) == (holdout["issue"]["repository"], holdout["issue"]["number"])
            or not _scope_covers(row["scope"], holdout["scope"])):
        raise PlatformError("请选择同一项目、不同需求及提交组的已复核独立失败交付", 409)
    v2 = row["strategy"] == STRATEGY_V2
    gate = quality_gates.failure(state, run)
    if v2 and (not gate or not _v2_holdout(run, gate)):
        raise PlatformError("v2 对照需要已批准的设计及两仓实际命中同一未审查占位符规则的失败回执", 409)
    quality_gates.prepare_retry(db, state, run, actor, {"run": run["key"], "gate": gate_id})
    configuration = run["workflow"]["development"]
    model = configuration["model"]
    current = platform.development.models.get(model["id"])
    if not current or model_descriptor(current) != model or state["workspace"] not in current["workspaces"]:
        raise PlatformError("独立对照必须沿用原任务固定的受管本机 Qwen", 409)
    platform.development.check_current_scope(state["workspace"], run["tasks"], configuration)
    paths = {entry["repo"]: list(entry["paths"]) for entry in configuration.get("repositories", ())}
    integration = configuration.get("integration") or {}
    if len(paths) < 2 or (v2 and paths.keys() != set(access.repositories(run))) or not integration.get("sha256"):
        raise PlatformError("独立对照需要固定的多仓授权文件和验收脚本", 409)
    budget = dict(quality_gate_evaluation.V2_BUDGET) if v2 else {"max_calls": len(paths), "max_output_tokens": 2400}
    return {"workspace": state["workspace"], "project": project, "run": run["key"], "requirement": run["requirement"],
            "version": run["version"], "gate": gate_id, "failed_round": gate["round"],
            "failed_group": quality_gates.group(state["workspace"], run),
            "receipt_sha256": _digest(gate), "policy": gate["policy"],
            "acceptance_sha256": integration["sha256"], "smoke_sha256": _smoke_sha256(platform),
            "model": model, "paths": paths, "budget": budget,
            "skill": _pin(row), "comment_sha256": _digest(_issue(state, run)["writeback"])}


def _public_job(job):
    frozen = job["frozen"]
    data = {key: job[key] for key in ("id", "status", "requested_at", "requested_by")}
    data.update({key: frozen[key] for key in ("run", "requirement", "version", "gate", "policy", "acceptance_sha256",
                                            "smoke_sha256", "budget")})
    data["group"] = frozen["failed_group"]["id"]
    data["receipt_sha256"] = frozen["receipt_sha256"]
    if "report" in job:
        data.update(report=job["report"], completed_at=job["completed_at"])
    return data


def _last_job(row):
    return row["evaluations"][-1] if row["evaluations"] else None


def _smoke_sha256(platform):
    smoke = platform.test_deployments.smoke
    return sha256(smoke).hexdigest() if smoke else None


def _public_version(ledger, row, *, manage):
    last = _last_job(row)
    data = {key: row[key] for key in ("id", "version", "strategy", "status", "source", "scope", "created_at", "created_by")}
    for key in ("approval", "rollback"):
        if key in row:
            data[key] = row[key]
    valid_generation = bool(last and (last["generation"], last["active"]) == (ledger["generation"], ledger["active"]))
    supported = _comparison_supported(ledger, row)
    if not supported and row["status"] in {"pending_evaluation", "pending_approval"}:
        data["evaluation_blocked_reason"] = V2_BASELINE_REQUIRED
    return {**data, "evaluation": _public_job(last) if last else None,
            "evaluations": [_public_job(job) for job in row["evaluations"]],
            "can_evaluate": bool(manage and supported and row["status"] == "pending_evaluation"
                                 and (not last or last["status"] != "queued")),
            "can_approve": bool(manage and supported and row["status"] == "pending_approval" and valid_generation),
            "can_rollback": bool(manage and ledger["active"] == row["id"] and row["status"] == "active")}


def _lookup(db, state, actor, payload):
    project = payload.get("project")
    actor = _owner(db, state, actor, project)
    ledger = _view_ledger(state, project)
    return project, actor, ledger, entity(ledger["versions"], payload.get("skill"), "质量门禁修复 Skill")


def _evaluate(db, state, actor, payload, platform):
    if payload.keys() != {"project", "skill", "run", "gate"}:
        raise PlatformError("请选择 Skill 和独立失败交付", 400)
    project, actor, ledger, row = _lookup(db, state, actor, payload)
    if not _comparison_supported(ledger, row):
        raise PlatformError(V2_BASELINE_REQUIRED, 409)
    run = entity(state["runs"], payload.get("run"), "独立交付")
    if last := _last_job(row):
        if last["status"] == "queued" and (last["frozen"]["run"], last["frozen"]["gate"]) == (run["key"], payload["gate"]):
            return _public_version(ledger, row, manage=True)
    if (row["status"] != "pending_evaluation" or (last and last["status"] == "queued")
            or any(job["frozen"]["requirement"] == run["requirement"] for job in row["evaluations"])):
        raise PlatformError("该版本或独立需求已有对照，请选择其他独立证据", 409)
    _recheck_source(platform, state, project, row)
    frozen = _freeze(db, state, actor, platform, project, row, run, payload["gate"])
    job = {"id": "QSE-" + uuid4().hex, "project": project, "skill": row["id"], "frozen": deepcopy(frozen),
           "checkpoint_sha256": quality_gate_evaluation.checkpoint_sha256(frozen), "status": "queued",
           "generation": ledger["generation"], "active": ledger["active"], "requested_at": now(),
           "requested_by": _actor(actor), "authority": access.subject(db, state, actor, project)}
    row["evaluations"].append(job)
    activity(state, "已固定质量门禁修复 Skill 独立对照", job["id"], run["key"], actor=actor)
    return _public_version(ledger, row, manage=True)


def find_evaluation(state, evaluation_id):
    for ledger in state.get(LEDGER, {}).values():
        for row in ledger["versions"].values():
            for job in row["evaluations"]:
                if job["id"] == evaluation_id:
                    return job
    raise PlatformError("未找到质量门禁修复 Skill 对照", 404)


def complete_evaluation(db, state, platform, evaluation_id, ordinary, candidate):
    """Trusted local runner entry point. Call inside the workspace write transaction."""
    job = find_evaluation(state, evaluation_id)
    project = job["project"]
    ledger = _view_ledger(state, project)
    row = ledger["versions"][job["skill"]]
    frozen = job["frozen"]
    if not _comparison_supported(ledger, row):
        raise PlatformError(V2_BASELINE_REQUIRED, 409)
    if (job["status"] != "queued" or row["status"] != "pending_evaluation" or _last_job(row) != job
            or (job["generation"], job["active"]) != (ledger["generation"], ledger["active"])
            or job["checkpoint_sha256"] != quality_gate_evaluation.checkpoint_sha256(frozen)):
        raise PlatformError("质量修复对照已处理或启用状态已变化", 409)
    actor = maintenance._actor(state["workspace"], maintenance._member(db, state["workspace"], job["authority"]["id"]))
    repos = access.project_repositories(state["projects"][project])
    if not actor or actor.role != "owner" or not access.execution_allowed(
        db, state, job["authority"], project, repos=repos, write_repos=repos, environment="test",
    ):
        raise PlatformError("独立对照的原授权已变化", 403)
    _recheck_source(platform, state, project, row)
    run = entity(state["runs"], frozen["run"], "独立交付")
    if _freeze(db, state, actor, platform, project, row, run, frozen["gate"]) != frozen:
        raise PlatformError("独立交付的需求、Git、验收脚本或 Issue 回执已变化", 409)
    report = quality_gate_evaluation.validate(frozen, ordinary, candidate)
    eligible = report["eligible"] is True
    job.update(status="passed" if eligible else "failed", completed_at=now(), report=report,
               evidence={"ordinary": deepcopy(ordinary), "candidate": deepcopy(candidate)})
    if eligible:
        row["status"] = "pending_approval"
    activity(state, "质量门禁修复 Skill 独立对照已归档", job["id"], run["key"], actor=actor)
    return _public_version(ledger, row, manage=True)


def _approve(db, state, actor, payload, platform):
    if payload.keys() != {"project", "skill", "evaluation"}:
        raise PlatformError("请选择待审批 Skill 及独立对照", 400)
    project, actor, ledger, row = _lookup(db, state, actor, payload)
    if not _comparison_supported(ledger, row):
        raise PlatformError(V2_BASELINE_REQUIRED, 409)
    job = _last_job(row)
    if (not job or row["status"] != "pending_approval" or job["status"] != "passed" or job["id"] != payload["evaluation"]
            or (job["generation"], job["active"]) != (ledger["generation"], ledger["active"])):
        raise PlatformError("没有匹配当前启用状态且实测有提升的独立对照", 409)
    _recheck_source(platform, state, project, row)
    frozen, evidence = job["frozen"], job["evidence"]
    report = quality_gate_evaluation.validate(frozen, evidence["ordinary"], evidence["candidate"])
    if (report != job["report"] or report["eligible"] is not True or frozen["skill"] != _pin(row)
            or report["checkpoint_sha256"] != job["checkpoint_sha256"]):
        raise PlatformError("独立对照的已固定证据已变化", 409)
    previous = ledger["active"]
    if fallback := ledger["versions"].get(previous):
        fallback["status"] = "inactive"
    approval = {"actor": _actor(actor), "at": now(), "evaluation": job["id"], "previous": previous}
    row.update(status="active", approval=approval)
    ledger.update(active=row["id"], generation=ledger["generation"] + 1)
    ledger["history"].append({**approval, "action": "approved", "skill": row["id"], "generation": ledger["generation"]})
    activity(state, "质量门禁修复 Skill 已审批启用", row["id"], row["source"]["run"], actor=actor)
    return _public_version(ledger, row, manage=True)


def _rollback(db, state, actor, payload):
    if payload.keys() != {"project", "skill"}:
        raise PlatformError("请选择当前启用的质量门禁修复 Skill", 400)
    project, actor, ledger, row = _lookup(db, state, actor, payload)
    if ledger["active"] != row["id"] or row["status"] != "active":
        raise PlatformError("只可回退当前项目启用的质量门禁修复 Skill", 409)
    target = row["approval"]["previous"]
    if target != BASELINE:
        fallback = entity(ledger["versions"], target, "曾生效 Skill")
        if fallback["status"] != "inactive" or not fallback.get("approval"):
            raise PlatformError("无法核验之前已启用的质量门禁修复 Skill", 409)
        fallback["status"] = "active"
    rollback = {"actor": _actor(actor), "at": now(), "target": target}
    row.update(status="inactive", rollback=rollback)
    ledger.update(active=target, generation=ledger["generation"] + 1)
    ledger["history"].append({**rollback, "action": "rolled_back", "skill": row["id"], "generation": ledger["generation"]})
    activity(state, "质量门禁修复 Skill 已回退", row["id"], row["source"]["run"], actor=actor)
    return _public_version(ledger, row, manage=True)


def apply(db, state, actor, action, payload, platform):
    if action == ROLLBACK:
        return _rollback(db, state, actor, payload)
    handler = {PROPOSE: _propose, EVALUATE: _evaluate, APPROVE: _approve}[action]
    return handler(db, state, actor, payload, platform)


def public(db, state, actor, project):
    repos = access.project_repositories(state["projects"][project])
    if not access.allowed(state, actor, project, repos=repos, environment="test"):
        return None
    manage = (actor.role == "owner" and maintenance.authorization_revision(db, actor.workspace, actor.identity) is not None)
    ledger = _view_ledger(state, project)
    holdouts = [entry for run in state["runs"].values() if access.project_for_run(state, run) == project
                and run.get("quality_policy") and (entry := _holdout_view(state, run))]
    return {"active": ledger["active"], "generation": ledger["generation"], "can_manage": manage,
            "versions": [_public_version(ledger, row, manage=manage) for row in ledger["versions"].values()],
            "history": ledger["history"], "holdouts": holdouts}
