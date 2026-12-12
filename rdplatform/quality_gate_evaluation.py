"""Compare paired evidence collected by the trusted local quality repair runner."""

import json
import re
from hashlib import sha256

from . import model_transport, models, quality_gates, quality_scan
from .coordination import commit_group
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, segment
from .precheck_evaluation import HASH, MODEL_FIELDS, PATH


CHECKPOINT_FIELDS = {"workspace", "project", "run", "requirement", "version", "gate", "failed_group", "failed_round",
                     "receipt_sha256", "policy", "acceptance_sha256", "smoke_sha256", "model", "paths", "budget",
                     "skill", "comment_sha256"}
REQUEST_FIELDS = {"request", "repo", "round", "base", "paths", "model", "prompt_sha256", "max_output_tokens",
                  "input_tokens", "output_tokens", "finish_reason", "elapsed_ms", "feedback_gate", "feedback_group", "mode"}
STRATEGY_V2 = "scoped-quality-findings-v2"
V2_REPOSITORIES = 2
V2_ROUNDS = 2
V2_BUDGET = {"max_calls": V2_REPOSITORIES * V2_ROUNDS, "max_output_tokens": 2400}


def _invalid(message):
    raise PlatformError(message, 409)


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _text(value, size=240):
    return isinstance(value, str) and 1 <= len(value) <= size and value == value.strip() and value.isprintable()


def _pattern(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _integer(value, lower=0, upper=2**31 - 1):
    return type(value) is int and lower <= value <= upper


def _paths(paths):
    if (not isinstance(paths, list) or not 1 <= len(paths) <= 10
            or any(not _text(path) or not _pattern(PATH, path) for path in paths) or len(set(paths)) != len(paths)):
        _invalid("质量修复对照缺少有效的原授权文件范围")
    return sorted(paths)


def _group(value, workspace, run):
    if not isinstance(value, dict) or set(value) != {"id", "commits"}:
        _invalid("质量修复对照缺少固定 Git 提交组")
    rows = value["commits"]
    if not isinstance(rows, list) or not 2 <= len(rows) <= 8:
        _invalid("质量修复对照只接受完整的多仓提交组")
    tasks = {}
    try:
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"repo", "base", "commit"}:
                raise ValueError("invalid commit row")
            repo = segment(row["repo"])
            if (repo in tasks or not all(_pattern(GIT_OBJECT_ID, row[field]) for field in ("base", "commit"))
                    or len(row["base"]) != len(row["commit"]) or row["base"] == row["commit"]):
                raise ValueError("invalid repository or object")
            tasks[repo] = {"repo": repo, "base": row["base"], "change": {"commit": row["commit"]}}
    except ValueError:
        _invalid("质量修复对照的仓库或 Git 对象无效")
    if commit_group(workspace, run, tasks.values()) != value:
        _invalid("质量修复对照的提交组与工作空间或交付不一致")
    return {row["repo"]: row for row in rows}


def _checkpoint(frozen):
    if not isinstance(frozen, dict) or set(frozen) != CHECKPOINT_FIELDS:
        _invalid("质量修复对照缺少完整的冻结需求、失败和执行条件")
    if (any(not _text(frozen[key]) for key in ("workspace", "project", "run", "requirement", "gate"))
            or not _integer(frozen["version"], 1) or not _integer(frozen["failed_round"], 1)
            or frozen["policy"] != quality_scan.POLICY
            or (frozen["smoke_sha256"] is not None and not _pattern(HASH, frozen["smoke_sha256"]))
            or any(not _pattern(HASH, frozen[key]) for key in ("receipt_sha256", "acceptance_sha256", "comment_sha256"))):
        _invalid("质量修复对照的需求、失败回执或验收摘要无效")
    rows = _group(frozen["failed_group"], frozen["workspace"], frozen["run"])
    path_scope = frozen["paths"]
    if not isinstance(path_scope, dict) or path_scope.keys() != rows.keys():
        _invalid("质量修复对照的冻结授权与失败仓库组不一致")
    model = frozen["model"]
    if (not isinstance(model, dict) or set(model) != MODEL_FIELDS or any(not _text(value, 300) for value in model.values())
            or model["model"] not in models.QWEN_WEIGHTS or model["provider"] != "local"
            or model["destination"] != "local" or model["transport"] != "managed-qwen"
            or not model_transport.is_local_endpoint(model["endpoint"]) or not _pattern(HASH, model["runtime_scope"])):
        raise PlatformError("质量修复对照只可使用同一受管本机 Qwen", 403)
    budget = frozen["budget"]
    if (not isinstance(budget, dict) or set(budget) != {"max_calls", "max_output_tokens"}
            or not _integer(budget["max_calls"], 1, 16) or not _integer(budget["max_output_tokens"], 1, 2400)):
        _invalid("质量修复对照的调用次数或输出预算无效")
    skill = frozen["skill"]
    if (not isinstance(skill, dict) or set(skill) != {"id", "version", "strategy"}
            or not _text(skill["id"]) or not _integer(skill["version"], 1) or not _text(skill["strategy"])):
        _invalid("质量修复对照缺少已固定的候选 Skill 和策略")
    if skill["strategy"] == STRATEGY_V2 and (len(rows) != V2_REPOSITORIES or budget != V2_BUDGET):
        _invalid("双仓质量修复对照必须冻结两个仓库、两轮调用和每次 2400 输出 token")
    return {**frozen, "paths": {repo: _paths(paths) for repo, paths in path_scope.items()}}, rows


def checkpoint_sha256(frozen):
    checkpoint, _ = _checkpoint(frozen)
    return _digest(checkpoint)


def _requests(items, frozen, baseline, seen, modes):
    budget = frozen["budget"]
    if not isinstance(items, list) or not 1 <= len(items) <= budget["max_calls"]:
        _invalid("质量修复对照缺少真实模型回执或调用次数超出预算")
    normalized = []
    v2 = frozen["skill"]["strategy"] == STRATEGY_V2
    slots = set()
    for item in items:
        if not isinstance(item, dict) or not REQUEST_FIELDS <= item.keys():
            _invalid("质量修复对照的模型回执不完整")
        repo, request = item["repo"], item["request"]
        if (not isinstance(repo, str) or repo not in baseline or not _text(request) or request in seen
                or item["model"] != frozen["model"] or item["base"] != baseline[repo]["base"]
                or not _integer(item["round"], frozen["failed_round"] + 1)
                or not _pattern(HASH, item["prompt_sha256"]) or item["mode"] not in modes
                or not _text(item["feedback_gate"]) or not _text(item["feedback_group"])
                or type(item["max_output_tokens"]) is not int or item["max_output_tokens"] != budget["max_output_tokens"]
                or not _integer(item["input_tokens"], 1) or not _integer(item["output_tokens"], 0, budget["max_output_tokens"])
                or not _integer(item["elapsed_ms"]) or not _text(item["finish_reason"], 40)
                or _paths(item["paths"]) != frozen["paths"][repo]):
            _invalid("质量修复对照的实际请求模型、预算、授权或原始 Git 基线不匹配")
        if v2:
            slot = (item["round"], repo)
            if item["round"] > frozen["failed_round"] + V2_ROUNDS or slot in slots:
                _invalid("双仓质量修复对照每轮每仓只能调用一次本机模型")
            slots.add(slot)
        seen.add(request)
        normalized.append({key: item[key] for key in REQUEST_FIELDS} | {"paths": frozen["paths"][repo]})
    return normalized


def _boundary(value, frozen):
    expected = {"group": frozen["failed_group"]["id"], "gate": frozen["gate"], "deployment_status": 409,
                "writeback_stage": "confirmed", "comment_sha256": frozen["comment_sha256"]}
    if (not isinstance(value, dict)
            or set(value) != set(expected) | {"remote_comment_before_sha256", "remote_comment_after_sha256"}
            or any(value.get(key) != expected[key] for key in expected) or type(value["deployment_status"]) is not int
            or not _pattern(HASH, value["remote_comment_before_sha256"])
            or value["remote_comment_after_sha256"] != value["remote_comment_before_sha256"]):
        _invalid("质量修复对照缺少失败组拒绝部署和未写回通过状态的核对证据")
    return dict(value)


def _checks(attempt, group, rows, frozen):
    for name in ("integration_review", "integration_validation"):
        proof = attempt.get(name)
        if (not isinstance(proof, dict) or proof.get("group") != group["id"] or proof.get("commits") != group["commits"]
                or proof.get("passed") is not True or type(proof.get("returncode")) is not int or proof["returncode"] != 0
                or proof.get("script_sha256") != frozen["acceptance_sha256"]):
            _invalid("质量修复对照没有同一固定验收脚本的研发和测试复核")
    verification = attempt.get("validation")
    if (not isinstance(verification, list) or len(verification) != len(rows)
            or any(not isinstance(item, dict) or not isinstance(item.get("repo"), str) or item.get("input") != "git_archive"
                   or item.get("passed") is not True or type(item.get("returncode")) is not int or item["returncode"] != 0
                   for item in verification)
            or {item["repo"]: item.get("commit") for item in verification} != {repo: row["commit"] for repo, row in rows.items()}):
        _invalid("质量修复对照缺少同一候选提交组中的逐仓验收证明")


def _developed(attempt, rows, requests, frozen, feedback_gate, feedback_group):
    development = attempt.get("development")
    if (not isinstance(development, list) or len(development) != len(rows)
            or any(not isinstance(item, dict) or not isinstance(item.get("repo"), str) for item in development)
            or {item["repo"] for item in development} != rows.keys()):
        _invalid("质量修复对照缺少逐仓候选提交登记回执")
    by_request = {item["request"]: item for item in requests if item["round"] == attempt["round"]}
    if any((item["feedback_gate"], item["feedback_group"]) != (feedback_gate, feedback_group)
           for item in by_request.values()):
        _invalid("质量修复对照的本机模型实际请求未引用对应轮次的失败回执")
    constrained = []
    for item in development:
        repo = item["repo"]
        check, request_id = item.get("check"), item.get("request")
        actual = by_request.get(request_id) if isinstance(request_id, str) else None
        if (item.get("base") != rows[repo]["base"] or item.get("commit") != rows[repo]["commit"]
                or not isinstance(check, dict) or type(check.get("returncode")) is not int or check["returncode"] != 0
                or actual is None or actual["repo"] != repo or actual["finish_reason"] != "stop"
                or item.get("provider") != "local" or item.get("destination") != "local"
                or item.get("model") != actual["model"]["model"] or item.get("finish_reason") != actual["finish_reason"]
                or any(type(item.get(field)) is not int or item[field] != actual[field]
                       for field in ("input_tokens", "output_tokens"))
                or not set(_paths(item.get("files"))).issubset(frozen["paths"][repo])):
            _invalid("质量修复对照的候选提交没有对应的本机 Qwen 请求、原范围和检查通过回执")
        if actual["mode"] == "approved_replacement":
            constrained.append(repo)
    return sorted(constrained)


def _codes(receipt, group):
    checks = receipt.get("checks") if isinstance(receipt, dict) else None
    if (not isinstance(checks, list) or not checks or receipt.get("group") != group
            or any(not isinstance(item, dict) or type(item.get("returncode")) is not int for item in checks)):
        return None
    return [item["returncode"] for item in checks]


def _business_failure(receipt, group, smoke):
    if not smoke or _codes(receipt, group) != [0, 1] or receipt.get("passed") is not False or receipt.get("error"):
        return False
    check = receipt["checks"][-1]
    output = check.get("output")
    return (check.get("suite") == "测试环境运行检查" and isinstance(output, str)
            and bool(re.search(r"^AssertionError(?::|$)", output, re.MULTILINE)))


def _deployment(environment, group, gate, frozen):
    if environment is None:
        return ("inconclusive" if gate["passed"] else "gate_failed"), None, None
    if not isinstance(environment, dict) or not isinstance(environment.get("releases"), dict):
        _invalid("质量修复对照缺少可核对的测试部署环境")
    releases = environment["releases"]
    matches = [row for row in releases.values() if isinstance(row, dict) and row.get("group") == group]
    if not gate["passed"]:
        if matches:
            _invalid("质量门禁失败提交出现测试部署记录")
        return "gate_failed", None, None
    if not matches:
        return "inconclusive", None, None
    if len(matches) != 1:
        _invalid("质量修复对照未固定唯一的测试部署回执")
    release = matches[0]
    identifier = release.get("id")
    integration = release.get("integration")
    if (not _text(identifier) or releases.get(identifier) != release or release.get("run") != frozen["run"]
            or not isinstance(integration, dict) or integration.get("sha256") != frozen["acceptance_sha256"]
            or release.get("smoke_sha256") != frozen["smoke_sha256"]
            or release.get("quality_gate") != {key: gate[key] for key in ("id", "policy", "group")}):
        _invalid("质量修复对照缺少绑定本轮门禁和固定脚本的测试部署")
    if release.get("status") not in {"passed", "rolled_back", "failed"}:
        return "inconclusive", identifier, None
    acceptance, installed = release.get("acceptance"), release.get("installed")
    if not acceptance or not installed:
        return "inconclusive", identifier, None
    if (not isinstance(installed, list) or len(installed) != len(group["commits"])
            or any(not isinstance(item, dict) or not all(field in item for field in ("repo", "base", "commit"))
                   or not all(_pattern(HASH, item.get(field)) for field in ("artifact_sha256", "tree_sha256")) for item in installed)
            or [{key: item[key] for key in ("repo", "base", "commit")} for item in installed] != group["commits"]):
        _invalid("质量修复对照的测试部署制品与固定提交组不匹配")
    active, healthy = environment.get("active"), environment.get("healthy")
    if release["status"] == "passed":
        expected = [0, 0] if frozen["smoke_sha256"] else [0]
        if (identifier != active or identifier != healthy or _codes(acceptance, group["id"]) != expected
                or acceptance.get("passed") is not True or acceptance.get("error")):
            _invalid("质量修复对照缺少固定制品的健康测试验收")
        return "passed", identifier, None
    if not _business_failure(acceptance, group["id"], frozen["smoke_sha256"]):
        return "inconclusive", identifier, None
    prior = release.get("previous")
    if release["status"] == "failed" and prior is None and active is None and healthy is None:
        return "acceptance_failed", identifier, None
    rollback = release.get("rollback")
    previous = releases.get(prior) if _text(prior) else None
    if (release["status"] != "rolled_back" or prior != active or prior != healthy or not isinstance(previous, dict)
            or previous.get("id") != prior or previous.get("status") != "passed" or not isinstance(rollback, dict)
            or rollback.get("target") != prior or rollback.get("passed") is not True):
        return "inconclusive", identifier, None
    previous_group = (previous.get("group") or {}).get("id")
    restored = rollback.get("receipt")
    codes = _codes(restored, previous_group)
    if (not _text(previous_group) or rollback.get("group") != previous_group
            or not codes or any(codes) or restored.get("passed") is not True or restored.get("error")):
        return "inconclusive", identifier, None
    return "acceptance_failed", identifier, prior


def _attempt(value, frozen, baseline, requests, previous):
    if not isinstance(value, dict) or not _integer(value.get("round"), 1):
        _invalid("质量修复对照缺少实际岗位轮次")
    round = value["round"]
    group = value.get("group")
    rows = _group(group, frozen["workspace"], frozen["run"])
    previous_round, feedback_gate, feedback_group = ((previous["round"], previous["gate"], previous["group"]) if previous else
        (frozen["failed_round"], frozen["gate"], frozen["failed_group"]["id"]))
    if (rows.keys() != baseline.keys() or any(row["base"] != baseline[repo]["base"] for repo, row in rows.items())
            or group == frozen["failed_group"] or round != previous_round + 1
            or previous and (previous["outcome"] != "gate_failed" or feedback_group == group["id"])):
        _invalid("质量修复对照未沿用同一原基线或未产生新的候选提交组")
    gate = value.get("gate")
    v2 = frozen["skill"]["strategy"] == STRATEGY_V2
    if (not isinstance(gate, dict) or not _text(gate.get("id")) or gate["id"] == frozen["gate"] or not _text(gate.get("at"))
            or gate.get("policy") != frozen["policy"] or gate.get("input") != "git_archive"
            or not _integer(gate.get("round"), 1) or gate["round"] != round or gate.get("group") != group["id"]
            or gate.get("retry_of") != feedback_gate or (v2 and gate["id"] == feedback_gate)
            or gate.get("commits") != group["commits"] or not quality_gates._valid_checks(gate, set(rows))):
        _invalid("质量修复对照缺少同轮次固定提交组的真实安全门禁")
    _checks(value, group, rows, frozen)
    constrained = _developed(value, rows, requests, frozen, feedback_gate, feedback_group)
    outcome, release, rollback = _deployment(value.get("test_environment"), group, gate, frozen)
    attributable = not gate.get("findings_truncated") and all(
        item["line"] > 0 and item["path"] in frozen["paths"][item["repo"]] for item in gate["findings"]
    )
    receipt = {"round": round, "group": group["id"], "commits": group["commits"], "gate": gate["id"],
               "gate_sha256": _digest(gate), "retry_of": feedback_gate, "gate_passed": gate["passed"],
               "passed": outcome == "passed", "outcome": outcome, "attributable": attributable,
               "release": release, "rollback": rollback, "constrained": bool(constrained)}
    if v2:
        receipt["constrained_repositories"] = constrained
    return receipt


PATCH_ERRORS = ("本机模型响应格式不符合补丁要求", "本机模型响应缺少补丁内容", "模型返回了无效的变更格式",
                "模型变更超出授权文件范围或与固定基线不吻合", "模型未产生有效变更或结果超出允许范围", "Python 语法检查失败")


def _rejection(proof, frozen, attempts, requests):
    if not isinstance(proof, dict) or proof.get("status") != "failed":
        return None
    previous = attempts[-1] if attempts else None
    current_group = previous["group"] if previous else frozen["failed_group"]["id"]
    next_round = (previous["round"] if previous else frozen["failed_round"]) + 1
    gate = previous["gate"] if previous else frozen["gate"]
    receipt = proof.get("receipt")
    if (not _integer(proof.get("round"), 1) or proof["round"] != next_round or (previous and previous["outcome"] != "gate_failed")
            or not isinstance(receipt, dict) or not isinstance(proof.get("group"), dict) or proof["group"].get("id") != current_group):
        return None
    _group(proof["group"], frozen["workspace"], frozen["run"])
    failed_call, error = receipt.get("model_receipt"), receipt.get("error")
    if not isinstance(failed_call, dict) or not isinstance(error, str):
        return None
    repo = failed_call.get("repo")
    reason = next((known for known in PATCH_ERRORS if error.startswith(f"{repo} · {known}")), None)
    calls = [item for item in requests if item["round"] == next_round]
    actual = next((item for item in calls if item["request"] == failed_call.get("request")), None)
    if (not reason or actual is None or actual is not calls[-1] or actual["repo"] != repo or actual["finish_reason"] != "stop"
            or any((item["feedback_gate"], item["feedback_group"]) != (gate, current_group) for item in calls)
            or any(type(failed_call.get(key)) is not int or failed_call[key] != actual[key] for key in ("input_tokens", "output_tokens"))
            or failed_call.get("finish_reason") != actual["finish_reason"]):
        return None
    environment = proof.get("test_environment")
    releases = environment.get("releases") if isinstance(environment, dict) else {} if environment is None else None
    if not isinstance(releases, dict) or any(isinstance(row, dict) and row.get("group") == proof["group"] for row in releases.values()):
        return None
    return {"round": next_round, "group": current_group, "gate": gate, "request": actual["request"], "reason": reason}


def _arm(arm, expected_skill, frozen, baseline, checkpoint, seen):
    if (not isinstance(arm, dict) or arm.get("checkpoint_sha256") != checkpoint
            or "skill" not in arm or arm["skill"] != expected_skill or not _integer(arm.get("elapsed_ms"))):
        _invalid("质量修复两组必须使用同一失败输入和分别指定的修复策略")
    modes = ("ordinary_fallback", "approved_replacement") if expected_skill else ("ordinary",)
    requests = _requests(arm.get("requests"), frozen, baseline, seen, modes)
    elapsed = arm["elapsed_ms"]
    if sum(item["elapsed_ms"] for item in requests) > elapsed:
        _invalid("质量修复对照的总耗时小于实际模型调用耗时")
    raw_attempts = arm.get("attempts")
    if not isinstance(raw_attempts, list) or len(raw_attempts) > len(requests):
        _invalid("质量修复对照的岗位轮次回执缺失或过多")
    attempts = []
    for row in raw_attempts:
        attempts.append(_attempt(row, frozen, baseline, requests, attempts[-1] if attempts else None))
    terminal = attempts[-1] if attempts else None
    rejection = _rejection(arm.get("development_failure"), frozen, attempts, requests)
    rounds = {item["round"] for item in attempts}
    if rejection:
        rounds.add(rejection["round"])
    complete = {item["round"] for item in requests} == rounds and all(row["attributable"] for row in attempts)
    outcome = "inconclusive"
    if rejection and complete:
        outcome = "failed"
    elif terminal and complete:
        if terminal["outcome"] == "passed":
            outcome = "passed"
        elif terminal["outcome"] == "acceptance_failed" or (
                terminal["outcome"] == "gate_failed" and len(requests) == frozen["budget"]["max_calls"]):
            outcome = "failed"
    if expected_skill and not any(row["constrained"] for row in attempts):
        outcome = "inconclusive"
    v2 = frozen["skill"]["strategy"] == STRATEGY_V2
    constrained = terminal["constrained_repositories"] if v2 and terminal else []
    if v2 and expected_skill and outcome == "passed" and constrained != sorted(baseline):
        outcome = "inconclusive"
    evidence = {"outcome": outcome, "passed": outcome == "passed", "first_round_passed": bool(attempts and attempts[0]["passed"]),
                "attempts": attempts, "development_failure": rejection, "reworks": max(0, len(rounds) - 1), "calls": len(requests),
                "output_tokens": sum(item["output_tokens"] for item in requests), "requests": requests, "elapsed_ms": elapsed,
                "skill": expected_skill, "boundary": _boundary(arm.get("boundary"), frozen)}
    if v2:
        evidence["constrained_repositories"] = constrained
    return evidence


def _decision(ordinary, candidate):
    observed = {row["group"]: row["outcome"] for row in ordinary["attempts"] if row["outcome"] != "inconclusive"}
    if any(row["group"] in observed and row["outcome"] not in {"inconclusive", observed[row["group"]]}
           for row in candidate["attempts"]):
        return "inconclusive", "conflicting_fixed_group_checks"
    if "inconclusive" in {ordinary["outcome"], candidate["outcome"]}:
        return "inconclusive", "unconfirmed_native_delivery"
    if candidate["passed"] and not ordinary["passed"]:
        return "improved", "candidate_only_passed"
    if ordinary["passed"] and not candidate["passed"]:
        return "regressed", "ordinary_only_passed"
    if not candidate["passed"]:
        return "no_improvement", "neither_passed"
    if candidate["reworks"] < ordinary["reworks"]:
        return "improved", "fewer_verified_reworks"
    if candidate["reworks"] > ordinary["reworks"]:
        return "regressed", "more_reworks"
    return "equivalent", "same_verified_delivery_and_reworks"


def validate(frozen, ordinary, candidate):
    """Validate trusted worker receipts. Raw reports from a user are never an evidence source."""
    frozen, baseline = _checkpoint(frozen)
    checkpoint = _digest(frozen)
    seen = set()
    ordinary = _arm(ordinary, None, frozen, baseline, checkpoint, seen)
    candidate = _arm(candidate, frozen["skill"], frozen, baseline, checkpoint, seen)
    if min(item["round"] for item in ordinary["requests"]) != min(item["round"] for item in candidate["requests"]):
        _invalid("质量修复对照的两组没有从相同修复轮次开始")
    if ordinary["boundary"]["remote_comment_before_sha256"] != candidate["boundary"]["remote_comment_before_sha256"]:
        _invalid("质量修复对照核对的 GitHub 评论在两组之间发生变化")
    verdict, reason = _decision(ordinary, candidate)
    evidence = {"checkpoint_sha256": checkpoint, "arms": {"ordinary": ordinary, "candidate": candidate}}
    return {**evidence, "report_sha256": _digest(evidence), "verdict": verdict, "reason": reason,
            "eligible": verdict == "improved", "duration_delta_ms": candidate["elapsed_ms"] - ordinary["elapsed_ms"]}
