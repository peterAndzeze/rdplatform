"""Versioned repair guidance backed by scoped Git and integration receipts."""

import json
import re
from copy import deepcopy
from hashlib import sha256

from . import access, diagnostic_repair, expected_field_repair, field_examples, repair_evaluation, scoped_expression_repair
from .coordination import commit_group
from .domain import PlatformError, activity, entity, now
from .models import QWEN_MODEL


ENGINE = "integration-repair/v1"
ATTEMPT_LIMIT = 2
GUIDANCE = {
    "receipt_feedback": (
        "Use the fixed integration failure to repair the previous candidate. Keep behavior outside the failed contract.",
    ),
    "assertion_first": (
        "Start with the first actionable failed assertion from the integration receipt.",
        "Make the smallest change within the allowed files. Preserve verified behavior and existing compatibility cases.",
    ),
    "diagnostic_patch": (
        "Use the frozen failure and the last local rejection to repair the smallest affected statement.",
        "Compare the candidate with the original baseline, preserve existing behavior, and keep the replacement within the given region.",
    ),
}
BASELINE = "receipt_feedback"
FIELD = "integer_examples"
GUIDANCE[FIELD] = ("Check authorized integer expressions against the frozen repository examples before submitting.",)
LEARNED = "assertion_first"
DIAGNOSTIC = "diagnostic_patch"
DIAGNOSTIC_PROMPT = "diagnostic-v1"
EXPECTED_FIELD = "expected_field"
EXPECTED_PROMPT = "expected-field-v1"
SCOPED_EXPRESSION = "scoped_expression"
INDEPENDENT_STRATEGIES = {EXPECTED_FIELD, SCOPED_EXPRESSION}
PROTOCOLS = {DIAGNOSTIC: (DIAGNOSTIC_PROMPT, diagnostic_repair),
             EXPECTED_FIELD: (EXPECTED_PROMPT, expected_field_repair),
             SCOPED_EXPRESSION: ("scoped-expression-v1", scoped_expression_repair)}
GUIDANCE[EXPECTED_FIELD] = GUIDANCE[DIAGNOSTIC]
GUIDANCE[SCOPED_EXPRESSION] = ("Preserve the statement and replace only the value or rejection condition identified by the receipt.",)
COMPARISON_STRATEGIES = {"diagnostic": DIAGNOSTIC, "expected": EXPECTED_FIELD, "scoped": SCOPED_EXPRESSION}


def protocol_digest(strategy):
    return PROTOCOLS[strategy][1].PROTOCOL_SHA256


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _artifact(strategy):
    fields = [ENGINE, strategy, GUIDANCE[strategy], ATTEMPT_LIMIT]
    if strategy == FIELD:
        fields.append(field_examples.digest())
    if strategy in PROTOCOLS:
        fields.extend((PROTOCOLS[strategy][0], protocol_digest(strategy)))
    return _digest(fields)


def _version_valid(version):
    strategy = version.get("strategy")
    return (isinstance(strategy, str) and strategy in GUIDANCE and version.get("engine") == ENGINE
            and version.get("guidance") == list(GUIDANCE[strategy])
            and version.get("artifact_sha256") == _artifact(strategy))


def activation_blocks(ledger):
    blocks = {}
    for evidence in ledger.get("revalidations", {}).values():
        if evidence["verdict"] == "regressed":
            blocks.setdefault(evidence["plan"]["active_sha256"], evidence)
    return blocks


def strategy_block(ledger, strategy):
    return activation_blocks(ledger).get(_artifact(strategy))


def known_cases(state, project):
    cases = {}
    ledger = state.get("repair_skills", {}).get(project, {})
    for identifier, finding in ledger.get("revalidations", {}).items():
        if finding["verdict"] != "regressed":
            continue
        report = state.get("repair_revalidation_evidence", {}).get(identifier)
        checkpoint = report["checkpoint"] if report and _digest(report) == identifier and report["project"] == project else None
        key = checkpoint["digest"] if checkpoint else identifier
        cases.setdefault(key, {"id": key, "revalidation": identifier, "run": finding["run"],
            "available": checkpoint is not None, "group": checkpoint["group"]["id"] if checkpoint else None,
            "receipt_sha256": checkpoint["receipt_sha256"] if checkpoint else None})
    return cases


def public(state, project):
    ledger = state["repair_skills"][project]
    blocks = {}
    for artifact, evidence in activation_blocks(ledger).items():
        identifier = evidence["id"]
        summary = {"revalidation": identifier, "run": evidence["run"], "reason": evidence["reason"],
                   "version": evidence["plan"]["active_version"]}
        report = state.get("repair_revalidation_evidence", {}).get(identifier)
        if report and _digest(report) == identifier:
            checkpoint = report["checkpoint"]
            summary.update(failure_group=checkpoint["group"]["id"], receipt_sha256=checkpoint["receipt_sha256"])
        blocks[artifact] = summary
    return {**ledger, "activation_blocks": blocks, "known_cases": known_cases(state, project)}


def _require_activatable(ledger, version):
    if evidence := activation_blocks(ledger).get(version["artifact_sha256"]):
        raise PlatformError(f"该 Skill 制品已登记退化（{evidence['run']}），不能重新启用", 409)


def snapshot(state, project):
    ledger = state.get("repair_skills", {}).get(project, {})
    active = ledger.get("active", "baseline")
    version = ledger.get("versions", {}).get(active, {})
    if version.get("status") == "active" and _version_valid(version):
        return _snapshot_for(active, version["strategy"])
    return _snapshot_for("baseline", BASELINE)


def _snapshot_for(active, strategy):
    if strategy == FIELD:
        return {"version": active, "strategy": strategy, "guidance": list(GUIDANCE[strategy]),
                "max_attempts": ATTEMPT_LIMIT, "protocol_sha256": field_examples.digest()}
    if strategy in PROTOCOLS:
        return {**diagnostic_snapshot(strategy), "version": active}
    return {"version": active, "strategy": strategy, "guidance": list(GUIDANCE[strategy]), "max_attempts": ATTEMPT_LIMIT}


def prompt_version(skill):
    # Re-certifying the already compared strategy must preserve its exact model input.
    strategy = skill["strategy"]
    if strategy in PROTOCOLS:
        return PROTOCOLS[strategy][0]
    return "v1" if strategy == LEARNED else skill["version"]


def diagnostic_snapshot(strategy=DIAGNOSTIC):
    version = next(name for name, value in COMPARISON_STRATEGIES.items() if value == strategy)
    return {"version": version, "strategy": strategy, "guidance": list(GUIDANCE[strategy]),
            "max_attempts": ATTEMPT_LIMIT, "protocol_sha256": protocol_digest(strategy)}


def comparison_skills(state, project, approved):
    options = {"baseline": snapshot({}, project), "v1": approved, "diagnostic": diagnostic_snapshot(),
               "scoped": diagnostic_snapshot(SCOPED_EXPRESSION)}
    ledger = state.get("repair_skills", {}).get(project, {})
    v2 = ledger.get("versions", {}).get("v2", {})
    if v2.get("strategy") == DIAGNOSTIC and _version_valid(v2) and v2.get("source", {}).get("comparison"):
        options["expected"] = diagnostic_snapshot(EXPECTED_FIELD)
    return options


def revalidation_plan(state, project, run):
    ledger = state.get("repair_skills", {}).get(project, {})
    active = snapshot(state, project)["version"]
    if active in {"baseline", "v1"}:
        return None
    row = ledger["versions"][active]
    previous = row.get("base_version")
    fallback = ledger["versions"].get(previous, {})
    if (fallback.get("status") != "inactive" or not _version_valid(fallback)
            or run["requirement"] == row.get("source", {}).get("requirement")
            or run["requirement"] in row.get("regressions", {})):
        return None
    history = ledger["history"]
    if not any(record.get("version") == previous and record.get("event") == "批准并启用" for record in history):
        return None
    activation = next((index for index in range(len(history), 0, -1)
                       if history[index - 1].get("version") == active
                       and history[index - 1].get("event") in {"批准并启用", "回退"}), None)
    if activation is None:
        return None
    return {"activation": activation, "active_version": active, "active_sha256": row["artifact_sha256"],
            "previous_version": previous, "previous_sha256": fallback["artifact_sha256"]}


def revalidation_skills(state, project, run, plan):
    if not plan or revalidation_plan(state, project, run) != plan:
        raise PlatformError("复验的启用轮次、版本或独立需求范围已变化", 409)
    previous = state["repair_skills"][project]["versions"][plan["previous_version"]]
    return {"active": snapshot(state, project), "previous": _snapshot_for(previous["id"], previous["strategy"])}


def known_regression_plan(state, project, version, case):
    ledger = entity(state.get("repair_skills", {}), project, "联调修复 Skill")
    row = entity(ledger["versions"], version, "Skill 版本")
    sample = entity(known_cases(state, project), case, "已知退化案例")
    active = snapshot(state, project)
    if (not sample["available"] or row["status"] not in {"review", "rolled_back"}
            or not _version_valid(row) or not row.get("evaluation", {}).get("eligible")
            or row["base_version"] != active["version"] or active["version"] != ledger["active"]):
        raise PlatformError("已知退化案例、候选制品或生效基线已变化", 409)
    _require_activatable(ledger, row)
    return {"case": case, "revalidation": sample["revalidation"], "candidate": version,
            "candidate_sha256": row["artifact_sha256"], "current": active["version"],
            "current_sha256": _artifact(active["strategy"])}


def known_regression_skills(state, project, plan):
    if known_regression_plan(state, project, plan["candidate"], plan["case"]) != plan:
        raise PlatformError("已知退化复测的候选、证据或生效基线已变化", 409)
    candidate = state["repair_skills"][project]["versions"][plan["candidate"]]
    return {"current": snapshot(state, project), "candidate": _snapshot_for(candidate["id"], candidate["strategy"])}


def _diagnostic(line):
    if line.startswith("{"):
        try:
            row = json.loads(line)
        except ValueError:
            return ""
        if isinstance(row, dict) and isinstance(row.get("error"), str):
            return row["error"].strip()
    if "AssertionError:" in line:
        return line.split("AssertionError:", 1)[1].strip()
    if line.startswith("assert "):
        return line
    return ""


def feedback(skill, failure, repository=None):
    """Focus local repair on a compact diagnosis while retaining receipt provenance separately."""
    raw = failure.get("output")
    raw = raw[-12_000:] if isinstance(raw, str) else ""
    lines = raw.splitlines()
    if repository and lines:
        try:
            result = json.loads(lines[-1])
        except ValueError:
            result = None
        findings = result.get("findings") if isinstance(result, dict) else None
        if (isinstance(findings, list) and findings and all(isinstance(row, dict)
                and isinstance(row.get("repository"), str) and isinstance(row.get("diagnostic"), str)
                and row["diagnostic"].strip() for row in findings)):
            matching = [row["diagnostic"] for row in findings if row["repository"] == repository]
            if matching:
                focus = matching[-1] if skill.get("strategy") in (BASELINE, FIELD) else matching[0]
                return {"focus": focus[:600], "output": "\n".join(matching)[:3_000]}
            return {"focus": "The checked failure report has no finding for this repository.", "output": ""}
    ordered = reversed(lines) if skill.get("strategy") in (BASELINE, FIELD) else lines
    focus = next((result for line in ordered if (result := _diagnostic(line.strip()))), "")
    return {"focus": focus[:600], "output": raw[-3_000:]}


def repository_unaffected(failure, repository, repositories):
    """Trust scoped no-finding evidence only from an intact structured contract receipt."""
    if failure.get("failure_kind") != "contract" or failure.get("passed") is not False or repository not in repositories:
        return False
    raw = failure.get("output")
    lines = raw[-12_000:].splitlines() if isinstance(raw, str) else []
    if not lines:
        return False
    try:
        result = json.loads(lines[-1])
    except ValueError:
        return False
    if (not isinstance(result, dict) or not failure.get("group") or result.get("group") != failure["group"]
            or result.get("passed") is not False or result.get("failure_kind") != "contract"):
        return False
    findings = result.get("findings")
    if not isinstance(findings, list) or not findings:
        return False
    if any(not isinstance(row, dict) or not isinstance(row.get("repository"), str) or row["repository"] not in repositories
           or not isinstance(row.get("diagnostic"), str) or not row["diagnostic"].strip() for row in findings):
        return False
    return all(row["repository"] != repository for row in findings)


def _group_matches(group, workspace, run_key):
    if not isinstance(group, dict) or not isinstance(group.get("commits"), list):
        return False
    rows = group["commits"]
    if len(rows) < 2 or any(not isinstance(row, dict) or set(row) != {"repo", "base", "commit"}
                           or any(not isinstance(value, str) or not value for value in row.values()) for row in rows):
        return False
    return group == commit_group(workspace, run_key, [
        {"repo": row["repo"], "base": row["base"], "change": {"commit": row["commit"]}} for row in rows
    ])


def _receipt_matches(receipt, group, integration, *, passed):
    return (isinstance(receipt, dict) and receipt.get("group") == group["id"]
            and receipt.get("commits") == group["commits"] and receipt.get("passed") is passed
            and type(receipt.get("returncode")) is int and (receipt["returncode"] == 0) is passed
            and bool(integration.get("sha256")) and receipt.get("script_sha256") == integration["sha256"]
            and bool(integration.get("suite")) and receipt.get("suite") == integration["suite"])


def _proof(state, run, *, current):
    requirement = state.get("requirements", {}).get(run.get("requirement"), {})
    workflow = run.get("workflow", {})
    model = workflow.get("development", {}).get("model", {})
    attempts = workflow.get("repairs") or []
    if (run.get("kind") != "tracked" or not attempts or requirement.get("project") not in state["projects"]
            or model.get("model") != QWEN_MODEL or model.get("destination") != "local"
            or model.get("transport", model.get("runtime")) != "managed-qwen"):
        return None
    if current:
        if (run.get("version") != requirement.get("active") or workflow.get("status") != "completed"
                or run.get("status") != "tracked_verified"):
            return None
    elif workflow.get("status") not in {"completed", "superseded"}:
        return None
    entry = attempts[-1]
    skill = entry.get("skill") or workflow.get("repair_skill", {})
    if (entry.get("status") != "passed" or entry.get("stage") not in {"review", "test"}
            or type(entry.get("number")) is not int or not 1 <= entry["number"] <= ATTEMPT_LIMIT
            or skill != workflow.get("repair_skill")):
        return None
    before, after = entry.get("prior_group"), entry.get("fixed_group")
    run_key = run["key"]
    if (not _group_matches(before, state["workspace"], run_key)
            or not _group_matches(after, state["workspace"], run_key) or before == after
            or after != run.get("commit_group") or after != commit_group(state["workspace"], run_key, run["tasks"])):
        return None
    scope = [(row["repo"], row["base"]) for row in after["commits"]]
    if len({repo for repo, _ in scope}) != len(scope) or scope != [(row["repo"], row["base"]) for row in before["commits"]]:
        return None
    checks = run.get("validation") or []
    expected = {(row["repo"], row["commit"]) for row in after["commits"]}
    if (len(checks) != len(expected) or {(row.get("repo"), row.get("commit")) for row in checks} != expected
            or any(row.get("passed") is not True or type(row.get("returncode")) is not int or row["returncode"] for row in checks)):
        return None
    integration = workflow["development"].get("integration", {})
    failure, review, tested = entry.get("failure"), run.get("integration_review"), run.get("integration_validation")
    if (not _receipt_matches(failure, before, integration, passed=False)
            or not _receipt_matches(review, after, integration, passed=True)
            or not _receipt_matches(tested, after, integration, passed=True)):
        return None
    source = {"run": run_key, "requirement": run["requirement"], "version": run["version"], "attempt": entry["number"],
              "stage": entry["stage"], "prior_group": before["id"], "fixed_group": after["id"],
              "receipt_sha256": _digest(failure), "verified_sha256": _digest([review, tested, checks])}
    return requirement["project"], skill, source, failure


def _evaluate(failure):
    # The receipts prove repair success. The replay checks whether the learned guidance can reconstruct a bounded diagnostic.
    replay = feedback({"strategy": LEARNED}, failure)
    checks = [
        {"id": "scope", "title": "同一需求及固定基线的失败组与修复组均可核对", "passed": True},
        {"id": "verification", "title": "修复组通过各仓检查、研发联调和测试联调", "passed": True},
        {"id": "replay", "title": "可从原失败回执提取明确的故障线索", "passed": bool(replay["focus"])},
    ]
    return {"eligible": all(row["passed"] for row in checks), "checks": checks}


def observe(state, run):
    proof = _proof(state, run, current=True)
    if not proof:
        return None
    project, skill, source, failure = proof
    active = snapshot(state, project)
    if skill != active or active["strategy"] != BASELINE:
        return None
    evaluate = _evaluate(failure)
    if not evaluate["eligible"]:
        return None
    ledger = state.setdefault("repair_skills", {}).setdefault(project, {"active": "baseline", "versions": {}, "history": []})
    existing = next((row for row in ledger["versions"].values() if row["source"] == source or
                     (row["status"] == "review" and row["base_version"] == active["version"]
                      and row["strategy"] == LEARNED)), None)
    if existing is not None:
        return existing
    identifier = f"v{len(ledger['versions']) + 1}"
    row = {"id": identifier, "base_version": active["version"], "status": "review", "engine": ENGINE,
           "strategy": LEARNED, "guidance": list(GUIDANCE[LEARNED]), "artifact_sha256": _artifact(LEARNED),
           "source": source, "evaluation": evaluate, "created_at": now()}
    ledger["versions"][identifier] = row
    ledger["history"].append({"event": "生成待审批版本", "version": identifier, "at": now(), "actor": "联调闭环"})
    activity(state, "联调修复 Skill 已进入审批", f"{project} · {identifier}", run["key"])
    return row


def _comparison_source(state, report, active, *, revalidation=False, known_regression=False):
    project = report.get("project")
    run = state["runs"].get(report.get("run"))
    if not run or project != access.project_for_run(state, run) or report.get("workspace") != state["workspace"]:
        raise PlatformError("修复对照不属于当前项目交付", 404)
    requirement = state["requirements"][run["requirement"]]
    revision = next((item for item in requirement["revisions"] if item["number"] == run["version"]), None)
    if revision is None:
        raise PlatformError("修复对照的原需求版本已不存在", 409)
    original = {"id": requirement["id"], "title": requirement["title"], "version": run["version"], "source": revision["source"]}
    flow = run.get("workflow", {})
    first = next(iter(flow.get("repairs", ())), {})
    checkpoint = report["checkpoint"]
    arms = report["arms"]
    development = flow.get("development", {})
    model = development.get("model", {})
    integration = development.get("integration", {})
    paths = {row["repo"]: row["paths"] for row in development.get("repositories", [])}
    order = report.get("order")
    checks_digest = checkpoint.get("checks_sha256")
    control_name, variant_name = repair_evaluation.comparison_pair(arms)
    source_skill = active
    if revalidation:
        plan = report.get("revalidation")
        skills = revalidation_skills(state, project, run, plan)
        eligible = ((control_name, variant_name) == repair_evaluation.REVALIDATION_PAIR
                    and report.get("known_regression") is None
                    and model.get("model") == QWEN_MODEL and model.get("destination") == "local")
    elif known_regression:
        plan = report["known_regression"]
        skills = known_regression_skills(state, project, plan)
        archived = state["repair_revalidation_evidence"][plan["revalidation"]]
        source_skill = flow.get("repair_skill")
        eligible = ((control_name, variant_name) == repair_evaluation.KNOWN_REGRESSION_PAIR
                    and report.get("revalidation") is None and archived["run"] == run["key"]
                    and checkpoint == archived["checkpoint"]
                    and model.get("model") == QWEN_MODEL and model.get("destination") == "local")
    else:
        skills = comparison_skills(state, project, active)
        eligible = (report.get("revalidation") is None and report.get("known_regression") is None
                    and active["version"] == "v1" and active["strategy"] == LEARNED)
    if (type(report.get("schema")) is not int or report["schema"] != 1
            or order not in ([control_name, variant_name], [variant_name, control_name])
            or not isinstance(checks_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", checks_digest)
            or not eligible or flow.get("repair_skill") != source_skill
            or any(name not in skills or arms[name].get("skill") != skills[name] for name in (control_name, variant_name))
            or first.get("number") != 1 or first.get("failure", {}).get("failure_kind") != "contract"
            or model.get("transport") != "managed-qwen" or checkpoint.get("source_paths") != paths
            or checkpoint.get("group") != first.get("prior_group") or checkpoint.get("receipt_sha256") != _digest(first["failure"])
            or checkpoint.get("requirement_sha256") != _digest(original) or checkpoint.get("model") != model
            or checkpoint.get("contract_sha256") != integration.get("sha256")
            or checkpoint["digest"] != _digest({key: value for key, value in checkpoint.items() if key != "digest"})):
        raise PlatformError("修复对照与原需求、授权的失败检查点或已审批 Skill 不一致", 409)
    prior = first["prior_group"]
    scope = [(row["repo"], row["base"]) for row in prior["commits"]]
    if not _group_matches(prior, state["workspace"], run["key"]) or not _receipt_matches(first["failure"], prior, integration, passed=False):
        raise PlatformError("修复对照的失败回执与基线不一致", 409)
    for arm in arms.values():
        _verify_arm(arm, first, integration, paths)
        if not arm["passed"]:
            continue
        group = arm["group"]
        if (not _group_matches(group, state["workspace"], run["key"]) or group == prior
                or [(row["repo"], row["base"]) for row in group["commits"]] != scope
                or not all(_receipt_matches(arm[stage], group, integration, passed=True) for stage in ("review", "test"))):
            raise PlatformError("修复对照的通过提交组超出原基线或验收范围", 409)
    tested = arms[variant_name]
    return {"run": run["key"], "requirement": requirement["id"], "version": run["version"],
            "attempt": tested["attempts"], "stage": first["stage"], "prior_group": first["prior_group"]["id"],
            "fixed_group": (tested.get("group") or {}).get("id"), "receipt_sha256": checkpoint["receipt_sha256"],
            "verified_sha256": _digest([tested.get("review"), tested.get("test")]), "comparison": _digest(report)}


def _verify_arm(arm, first, integration, paths):
    repairs, calls = arm.get("repairs"), arm.get("model_receipts")
    if (not isinstance(repairs, list) or not repairs or not isinstance(calls, list)
            or any(not isinstance(row, dict) for row in [*repairs, *calls])
            or arm["attempts"] != sum(row.get("status") != "queued" for row in repairs)):
        raise PlatformError("修复轮数必须来自调度历史", 409)
    prior, bases = first["prior_group"], {row["repo"]: row["base"] for row in first["prior_group"]["commits"]}
    for number, repair in enumerate(repairs, 1):
        if (repair.get("number") != number or repair.get("skill") != arm["skill"] or repair.get("prior_group") != prior
                or not _receipt_matches(repair.get("failure"), prior, integration, passed=False)
                or (number == 1 and repair["failure"] != first["failure"])):
            raise PlatformError("修复轮次缺少同一失败回执或版本证据", 409)
        prior = repair.get("fixed_group") or prior
    for call in calls:
        repo, attempt = call.get("repository"), call.get("repair_attempt")
        if (repo not in paths or call.get("base") != bases[repo] or call.get("files") != sorted(paths[repo])
                or call.get("skill") != arm["skill"]["version"] or type(attempt) is not int or not 1 <= attempt <= arm["attempts"]
                or not (call.get("request") or call.get("error"))):
            raise PlatformError("模型回执与授权范围或修复轮次不一致", 409)
    if arm["outcome"] != "inconclusive" and {call["repair_attempt"] for call in calls} != set(range(1, arm["attempts"] + 1)):
        raise PlatformError("可判定的每轮修复都需要本机模型回执", 409)
    last, group = repairs[-1], arm.get("group")
    if arm["passed"]:
        expected = {(row["repo"], row["commit"]) for row in group["commits"]}
        checks = arm.get("verification") or []
        if (arm.get("status") != "completed" or last.get("status") != "passed" or last.get("fixed_group") != group
                or len(checks) != len(expected) or {(row.get("repo"), row.get("commit")) for row in checks} != expected
                or not all(row.get("passed") is True and type(row.get("returncode")) is int and row["returncode"] == 0 for row in checks)):
            raise PlatformError("修复通过必须有同组的逐仓检查和调度回执", 409)
    if arm["outcome"] == "failed":
        failure = arm.get("failure") or {}
        receipt = failure.get("receipt") or {}
        valid = (isinstance(group, dict) and failure.get("kind") == "contract" and receipt.get("failure_kind") == "contract"
                 and receipt in (arm.get("review"), arm.get("test")) and _receipt_matches(receipt, group, integration, passed=False))
        if failure.get("kind") == "patch":
            valid = repair_evaluation.attributable_patch_failure(failure.get("check"))
        if (not valid or arm.get("status") != "blocked" or last.get("status") != "failed" or group != prior
                or arm["attempts"] != arm["skill"]["max_attempts"]):
            raise PlatformError("修复失败必须有轮次耗尽及可归因的失败回执", 409)


def _comparison_evaluation(decision):
    _, variant = repair_evaluation.comparison_pair(decision["arms"])
    label = {"v1": "Skill v1", "diagnostic": "诊断修复方案", "expected": "期望值修复方案", "scoped": "表达式修复方案"}[variant]
    return {"eligible": decision["eligible"], "checks": [
        {"id": "paired_scope", "title": "沿用同一失败提交组、回执及执行范围", "passed": True},
        {"id": "paired_verification", "title": f"{label} 的修复组通过研发和测试的独立联调", "passed": decision["arms"][variant]["passed"]},
        {"id": "paired_lift", "title": "通过情况或取得通过所需的修复次数实测有提升", "passed": decision["eligible"]},
    ]}


def record_comparison(state, actor, report):
    """Record a trusted local replay. This is deliberately separate from public action payloads."""
    if actor.workspace != state["workspace"] or actor.role != "owner":
        raise PlatformError("只有当前空间管理员可以登记联调修复对照", 403)
    project = report.get("project")
    project_row = entity(state["projects"], project, "项目")
    access.require(state, actor, project, repos=access.project_repositories(project_row), environment="test")
    active = snapshot(state, project)
    decision = repair_evaluation.compare(report)
    source = _comparison_source(state, report, active)
    identity = source["comparison"]
    ledger = state["repair_skills"][project]
    comparisons = ledger.setdefault("comparisons", {})
    if identity in comparisons:
        return comparisons[identity]
    row = {"id": identity, "run": source["run"], "created_at": now(), "checkpoint": deepcopy(report["checkpoint"]), **decision}
    comparisons[identity] = row
    activity(state, "联调修复 Skill 对照已登记", f"{project} · {decision['verdict']}", source["run"], actor=actor)
    if not decision["eligible"]:
        return row
    _, variant_name = repair_evaluation.comparison_pair(report["arms"])
    tested = report["arms"][variant_name]["skill"]
    strategy = tested["strategy"]
    if blocked := strategy_block(ledger, strategy):
        row["blocked_by"] = blocked["id"]
        return row
    existing = next((item for item in ledger["versions"].values() if item["status"] == "review"
                     and item["base_version"] == active["version"] and item["strategy"] == strategy), None)
    if existing:
        return row
    identifier = f"v{len(ledger['versions']) + 1}"
    ledger["versions"][identifier] = {"id": identifier, "base_version": active["version"], "status": "review", "engine": ENGINE,
        "strategy": strategy, "guidance": list(tested["guidance"]), "artifact_sha256": _artifact(strategy),
        "source": source, "evaluation": _comparison_evaluation(decision), "created_at": now()}
    state.setdefault("repair_comparison_evidence", {})[identity] = deepcopy(report)
    row["candidate"] = identifier
    ledger["history"].append({"event": "对照验证后生成待审批版本", "version": identifier, "at": now(), "actor": actor.identity})
    return row


def record_revalidation(state, actor, report):
    if actor.workspace != state["workspace"] or actor.role != "owner":
        raise PlatformError("只有当前空间管理员可以登记已启用 Skill 的复验", 403)
    project = report.get("project")
    project_row = entity(state["projects"], project, "项目")
    access.require(state, actor, project, repos=access.project_repositories(project_row), environment="test")
    decision = repair_evaluation.compare(report)
    source = _comparison_source(state, report, snapshot(state, project), revalidation=True)
    identifier = source["comparison"]
    ledger = state["repair_skills"][project].setdefault("revalidations", {})
    if identifier in ledger:
        return ledger[identifier]
    row = {"id": identifier, "run": source["run"], "created_at": now(), "plan": deepcopy(report["revalidation"]),
           "verdict": decision["verdict"], "reason": decision["reason"], "arms": decision["arms"]}
    ledger[identifier] = row
    state.setdefault("repair_revalidation_evidence", {})[identifier] = deepcopy(report)
    title = "已启用修复 Skill 出现退化" if decision["verdict"] == "regressed" else "已启用修复 Skill 复验完成"
    activity(state, title, report["revalidation"]["active_version"], source["run"], actor=actor)
    return row


def _managed_ledger(state, actor, payload):
    if actor.workspace != state["workspace"] or actor.role != "owner":
        raise PlatformError("只有当前空间管理员可以审批联调修复 Skill", 403)
    project = payload.get("project")
    entity(state["projects"], project, "项目")
    ledger = entity(state.get("repair_skills", {}), project, "联调修复 Skill")
    row = entity(ledger["versions"], payload.get("version"), "Skill 版本")
    return project, ledger, row


def _record(state, project, ledger, row, actor, event, version):
    ledger["history"].append({"event": event, "version": version, "at": now(), "actor": actor.identity})
    activity(state, f"联调修复 Skill 已{event}", f"{project} · {version}", row["source"]["run"], actor=actor)


def _candidate_comparison(state, project, row, active):
    source = row["source"]
    identity = source.get("comparison")
    report = state.get("repair_comparison_evidence", {}).get(identity)
    if (not report or report.get("project") != project or _digest(report) != identity
            or _comparison_source(state, report, active) != source
            or row["evaluation"] != _comparison_evaluation(repair_evaluation.compare(report))):
        return None
    _, variant = repair_evaluation.comparison_pair(report["arms"])
    tested = report["arms"][variant]["skill"]
    return report if row["strategy"] == tested["strategy"] and row["guidance"] == tested["guidance"] else None


def _regression_assessment(state, report, candidate, primary, active):
    decision = repair_evaluation.compare(report)
    source = _comparison_source(state, report, active)
    control, variant = repair_evaluation.comparison_pair(report["arms"])
    if (report.get("project") != primary["project"] or source["requirement"] == candidate["source"]["requirement"]
            or report["checkpoint"]["digest"] == primary["checkpoint"]["digest"]
            or {key: arm["skill"] for key, arm in report["arms"].items()}
            != {key: arm["skill"] for key, arm in primary["arms"].items()}):
        raise PlatformError("回归必须使用同项目另一项需求和相同的两组修复方案", 409)
    passed = (decision["arms"][control]["passed"] and decision["arms"][variant]["passed"]
              and decision["verdict"] in {"equivalent", "improved"})
    checkpoint = report["checkpoint"]
    summary = {**source, "title": state["requirements"][source["requirement"]]["title"],
            "checkpoint_sha256": checkpoint["digest"], "contract_sha256": checkpoint["contract_sha256"],
            "arms": decision["arms"]}
    return summary, {"passed": passed, "verdict": decision["verdict"], "reason": decision["reason"]}


def record_regression(state, actor, version, report, *, keep_attempt=False):
    """Attach a trusted independent result and optionally retain an unsuccessful attempt."""
    project, ledger, row = _managed_ledger(state, actor, {"project": report.get("project"), "version": version})
    access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]), environment="test")
    active = snapshot(state, project)
    if (row["strategy"] not in INDEPENDENT_STRATEGIES or row["status"] not in {"review", "rolled_back"}
            or row["base_version"] != active["version"] or ledger["active"] != active["version"] or not _version_valid(row)):
        raise PlatformError("仅当前基线上的修复候选可登记这类回归证据", 409)
    primary = _candidate_comparison(state, project, row, active)
    if not primary or not row["evaluation"]["eligible"]:
        raise PlatformError("联调修复 Skill 的主对照验证证据已变化，请重新评测", 409)
    result, outcome = _regression_assessment(state, report, row, primary, active)
    key, identity = result["requirement"], result["comparison"]
    if outcome["passed"]:
        regressions = row.setdefault("regressions", {})
        if result != regressions.get(key):
            regressions[key] = result
            _record(state, project, ledger, row, actor, "登记回归证据", version)
    elif not keep_attempt:
        raise PlatformError("回归需要两组通过，且候选的修复轮次不能增加", 409)
    else:
        attempts = row.setdefault("unsuccessful_regressions", {})
        if identity not in attempts:
            details = {name: arm["detail"].strip()[:400] for name, arm in report["arms"].items()
                       if not arm["passed"] and isinstance(arm.get("detail"), str) and arm["detail"].strip()}
            attempts[identity] = {**result, **outcome, "details": details, "recorded_at": now()}
            activity(state, "独立回归未达标", f"{project} · {version}", result["run"], actor=actor)
    state.setdefault("repair_comparison_evidence", {})[identity] = deepcopy(report)
    return {**result, **outcome} if keep_attempt else result


def _verify_regressions(state, row, primary, active):
    regressions = row.get("regressions")
    if not primary or not isinstance(regressions, dict) or not regressions:
        raise PlatformError("新修复候选需要登记独立回归证据", 409)
    for requirement, summary in regressions.items():
        if not isinstance(summary, dict):
            raise PlatformError("联调修复 Skill 的回归证据已变化，请重新评测", 409)
        identity = summary.get("comparison")
        report = state.get("repair_comparison_evidence", {}).get(identity) if isinstance(identity, str) else None
        if not report or _digest(report) != identity or requirement != summary.get("requirement"):
            raise PlatformError("联调修复 Skill 的回归证据已变化，请重新评测", 409)
        verified, outcome = _regression_assessment(state, report, row, primary, active)
        if not outcome["passed"] or summary != verified:
            raise PlatformError("联调修复 Skill 的回归证据已变化，请重新评测", 409)


def _known_result(state, report):
    decision = repair_evaluation.compare(report)
    source = _comparison_source(state, report, snapshot(state, report["project"]), known_regression=True)
    passed = (all(arm["passed"] for arm in decision["arms"].values())
              and decision["verdict"] in {"equivalent", "improved"})
    return {"id": source["comparison"], "run": source["run"], "plan": deepcopy(report["known_regression"]),
            "passed": passed, "verdict": decision["verdict"], "reason": decision["reason"], "arms": decision["arms"]}


def record_known_regression(state, actor, report):
    plan = report["known_regression"]
    project, ledger, row = _managed_ledger(state, actor, {"project": report["project"], "version": plan["candidate"]})
    access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]), environment="test")
    result = _known_result(state, report)
    results = row.setdefault("known_regressions", {})
    if results.get(plan["case"]) != result:
        results[plan["case"]] = result
        state.setdefault("repair_known_regression_evidence", {})[result["id"]] = deepcopy(report)
        _record(state, project, ledger, row, actor, "登记已知退化复测", row["id"])
    return result


def _verify_known_regressions(state, project, row):
    jobs = state.get("repair_explorations", {}).get(project, {}).get("jobs", {})
    if any(job["status"] in {"queued", "running"} and job.get("known_regression", {}).get("candidate") == row["id"]
           for job in jobs.values()):
        raise PlatformError("待审批 Skill 的已知退化复测尚未完成", 409)
    for case in known_cases(state, project):
        summary = row.get("known_regressions", {}).get(case, {})
        report = state.get("repair_known_regression_evidence", {}).get(summary.get("id"))
        if (not summary.get("passed") or not report or _digest(report) != summary["id"]
                or report.get("project") != project or summary["plan"].get("candidate") != row["id"]
                or summary["plan"].get("case") != case or _known_result(state, report) != summary):
            raise PlatformError("待审批 Skill 需要通过项目的已知退化案例复测", 409)


def approve(state, actor, payload):
    project, ledger, row = _managed_ledger(state, actor, payload)
    active = snapshot(state, project)
    if active["version"] == row["id"]:
        return ledger
    if (row.get("status") not in {"review", "rolled_back"} or row.get("base_version") != active["version"]
            or ledger["active"] != active["version"] or not _version_valid(row)):
        raise PlatformError("联调修复 Skill 候选或生效版本已变化，请重新核对")
    _require_activatable(ledger, row)
    source = row["source"]
    primary = None
    if row["strategy"] == FIELD:
        from . import field_trials
        valid = field_trials.verified(state, project, row, active)
    elif source.get("comparison"):
        primary = _candidate_comparison(state, project, row, active)
        valid = primary is not None
    else:
        run = state.get("runs", {}).get(source.get("run"))
        proof = _proof(state, run, current=False) if run else None
        valid = (proof and proof[0] == project and proof[1] == active and proof[2] == source
                 and row.get("evaluation") == _evaluate(proof[3]))
    if not valid or not row["evaluation"]["eligible"]:
        raise PlatformError("联调修复 Skill 的验证证据已变化，请重新评测")
    if row["strategy"] in INDEPENDENT_STRATEGIES:
        _verify_regressions(state, row, primary, active)
    _verify_known_regressions(state, project, row)
    for previous in ledger["versions"].values():
        if previous["status"] == "active":
            previous["status"] = "inactive"
        elif previous["status"] == "review" and previous["id"] != row["id"]:
            previous["status"] = "obsolete"
    row["status"] = "active"
    ledger["active"] = row["id"]
    _record(state, project, ledger, row, actor, "批准并启用", row["id"])
    return ledger


def rollback(state, actor, payload):
    project, ledger, row = _managed_ledger(state, actor, payload)
    if ledger.get("active") != row["id"] or row.get("status") != "active":
        raise PlatformError("联调修复 Skill 生效版本已变化，请刷新后重新选择")
    previous = row["base_version"]
    evidence = None
    if "revalidation" in payload:
        identifier = payload["revalidation"]
        if not isinstance(identifier, str) or not identifier:
            raise PlatformError("复验编号格式不合法", 400)
        evidence = entity(ledger.get("revalidations", {}), identifier, "Skill 复验")
        report = state.get("repair_revalidation_evidence", {}).get(identifier)
        if (not report or _digest(report) != identifier or report.get("project") != project
                or evidence.get("resolved_at") or evidence.get("plan") != report.get("revalidation")
                or report["revalidation"]["active_version"] != row["id"]
                or report["revalidation"]["previous_version"] != previous
                or repair_evaluation.compare(report)["verdict"] != "regressed"):
            raise PlatformError("回退所用的复验证据已变化或已处理", 409)
        access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]), environment="test")
        _comparison_source(state, report, snapshot(state, project), revalidation=True)
    if previous != "baseline":
        fallback = ledger["versions"].get(previous, {})
        if not _version_valid(fallback):
            raise PlatformError("联调修复 Skill 上一版本需要重新评测")
        _require_activatable(ledger, fallback)
        fallback["status"] = "active"
    row["status"] = "rolled_back"
    ledger["active"] = previous
    if evidence is not None:
        evidence.update(resolved_at=now(), resolved_by=actor.identity)
    _record(state, project, ledger, row, actor, "回退", previous)
    return ledger
