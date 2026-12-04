"""Validate paired evidence from a trusted local single-repository precheck runner."""

import json
import re
from hashlib import sha256

from . import model_transport, models
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID


CHECKPOINT_FIELDS = {
    "workspace", "project", "run", "requirement", "version", "repo", "base", "draft", "paths",
    "requirement_sha256", "command_sha256", "failure_sha256", "model", "max_calls", "max_output_tokens",
}
MODEL_FIELDS = {"id", "label", "model", "provider", "endpoint", "transport", "runtime_scope", "destination"}
HASH = re.compile(r"[0-9a-f]{64}\Z")
PATH = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*\Z")
REQUEST_FIELDS = ("request", "purpose", "finish_reason", "max_output_tokens", "output_tokens")
VERIFICATION_FIELDS = (
    "request", "repo", "base", "draft", "commit", "paths", "command_sha256", "check_sha256",
    "input", "gate", "returncode", "failure_kind",
)
REJECTION_KINDS = {
    "invalid_edit", "invalid_region", "invalid_replacement", "empty_edit", "invalid_json",
    "invalid_schema", "invalid_syntax", "NameError", "overlap", "token_limit",
}


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return sha256(encoded).hexdigest()


def _text(value, limit=180):
    return isinstance(value, str) and 1 <= len(value) <= limit and value == value.strip() and value.isprintable()


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _paths(values):
    if (not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 10
            or not all(isinstance(path, str) and len(path) <= 240 and PATH.fullmatch(path) for path in values)
            or len(set(values)) != len(values)):
        raise PlatformError("预检对照文件范围无效", 409)
    return sorted(values)


def freeze_checkpoint(source):
    """Canonicalize immutable source and equal experiment caps for both arms."""
    if not isinstance(source, dict) or source.keys() != CHECKPOINT_FIELDS:
        raise PlatformError("预检对照需要完整的固定输入", 409)
    if (not all(_text(source[key]) for key in ("workspace", "project", "run", "requirement", "repo"))
            or type(source["version"]) is not int or source["version"] < 1
            or not all(_matches(HASH, source[key]) for key in ("requirement_sha256", "command_sha256", "failure_sha256"))):
        raise PlatformError("预检对照的项目、需求或检查摘要无效", 409)
    base, draft = source["base"], source["draft"]
    if not all(_matches(GIT_OBJECT_ID, value) for value in (base, draft)) or len(base) != len(draft) or base == draft:
        raise PlatformError("预检对照需要固定的 Git 基线和失败草稿", 409)
    model = source["model"]
    if (not isinstance(model, dict) or model.keys() != MODEL_FIELDS
            or not all(_text(value, 300) for value in model.values()) or model["model"] not in models.QWEN_WEIGHTS
            or (model["provider"], model["destination"], model["transport"]) != ("local", "local", "managed-qwen")
            or not model_transport.is_local_endpoint(model["endpoint"]) or not _matches(HASH, model["runtime_scope"])):
        raise PlatformError("预检对照只允许使用固定的受管本机 Qwen", 403)
    if (type(source["max_calls"]) is not int or not 1 <= source["max_calls"] <= 2
            or type(source["max_output_tokens"]) is not int or not 1 <= source["max_output_tokens"] <= 2400):
        raise PlatformError("预检对照的调用或输出预算无效", 409)
    checkpoint = {**source, "paths": _paths(source["paths"]), "model": dict(model), "schema": 1}
    return {**checkpoint, "digest": _digest(checkpoint)}


def _check_requests(requests, checkpoint, seen):
    if not isinstance(requests, list) or len(requests) > checkpoint["max_calls"]:
        raise PlatformError("预检对照的模型请求超过预算或格式无效", 409)
    normalized = []
    for item in requests:
        if (not isinstance(item, dict) or not all(key in item for key in REQUEST_FIELDS)
                or not _text(item["request"]) or item["request"] in seen
                or item["purpose"] not in ("selection", "proposal", "review") or not _text(item["finish_reason"], 40)
                or type(item["max_output_tokens"]) is not int or item["max_output_tokens"] != checkpoint["max_output_tokens"]
                or type(item["output_tokens"]) is not int or not 0 <= item["output_tokens"] <= checkpoint["max_output_tokens"]
                or ("model" in item and item["model"] != checkpoint["model"]["model"])):
            raise PlatformError("预检对照的请求回执重复、无效或超出同一输出预算", 409)
        seen.add(item["request"])
        normalized.append({key: item[key] for key in REQUEST_FIELDS})
    return normalized


def _check_verification(verification, checkpoint, requests):
    if verification is None:
        return "no_precheck", None
    if (not isinstance(verification, dict) or not all(key in verification for key in VERIFICATION_FIELDS[:-1])
            or any(verification[key] != checkpoint[key] for key in ("repo", "base", "draft", "command_sha256"))
            or verification["input"] != "git_archive" or verification["gate"] not in ("preview", "registered")
            or not _matches(GIT_OBJECT_ID, verification["commit"]) or len(verification["commit"]) != len(checkpoint["base"])
            or verification["commit"] in (checkpoint["base"], checkpoint["draft"])
            or not _matches(HASH, verification["check_sha256"]) or type(verification["returncode"]) is not int
            or not any(item["request"] == verification["request"] and item["purpose"] == "proposal"
                       and item["finish_reason"] == "stop" for item in requests)):
        raise PlatformError("预检对照的 Git 检查与固定输入或模型补丁不一致", 409)
    paths = _paths(verification["paths"])
    if not set(paths).issubset(checkpoint["paths"]):
        raise PlatformError("预检对照的 Git 检查超出授权文件", 409)
    code, failure = verification["returncode"], verification.get("failure_kind")
    if code == 0 and failure is None:
        outcome = "delivered" if verification["gate"] == "registered" else "preview_passed"
    elif code == 1 and failure == "contract":
        outcome = "precheck_failed"
    elif code != 0 and failure == "execution":
        outcome = "execution_unconfirmed"
    else:
        raise PlatformError("预检对照的 Git 检查结果和失败归因不一致", 409)
    normalized = {key: verification.get(key) for key in VERIFICATION_FIELDS}
    return outcome, {**normalized, "paths": paths}


def rejection_proof(checkpoint_digest, protocol_sha256, request, kind, diagnostic_sha256):
    """Bind an observed native rejection digest to the exact experiment and request.

    The trusted runner hashes its native diagnostic. Execution errors and absent evidence are not rejections.
    """
    if (not all(_matches(HASH, value) for value in (checkpoint_digest, protocol_sha256, diagnostic_sha256))
            or not _text(request) or not isinstance(kind, str) or kind not in REJECTION_KINDS):
        raise PlatformError("预检对照缺少可归因的模型补丁拒绝回执", 409)
    source = {"request": request, "kind": kind, "diagnostic_sha256": diagnostic_sha256}
    evidence = {**source, "checkpoint_digest": checkpoint_digest, "protocol_sha256": protocol_sha256}
    return {**source, "evidence_sha256": _digest(evidence)}


def _check_rejection(rejection, checkpoint, protocol, requests, verification):
    if rejection is None:
        return None
    if not isinstance(rejection, dict) or not requests or verification is not None:
        raise PlatformError("模型补丁拒绝必须对应无 Git 检查的终态模型请求", 409)
    expected = rejection_proof(checkpoint["digest"], protocol, rejection.get("request"), rejection.get("kind"),
                               rejection.get("diagnostic_sha256"))
    last = requests[-1]
    kind = expected["kind"]
    purposes = ("proposal", "selection") if kind in ("invalid_region", "invalid_json", "invalid_schema", "token_limit") else ("proposal",)
    finish = "length" if kind == "token_limit" else "stop"
    if (rejection != expected or last["request"] != expected["request"]
            or last["purpose"] not in purposes or last["finish_reason"] != finish):
        raise PlatformError("模型补丁拒绝与实际终态请求或协议不一致", 409)
    return expected


def _arm_metrics(arm, checkpoint, seen):
    if (not isinstance(arm, dict) or arm.get("checkpoint_digest") != checkpoint["digest"]
            or not _matches(HASH, arm.get("protocol_sha256")) or "verification" not in arm):
        raise PlatformError("两组预检修复必须使用同一份固定输入和已标识协议", 409)
    requests = _check_requests(arm.get("requests"), checkpoint, seen)
    outcome, verification = _check_verification(arm["verification"], checkpoint, requests)
    rejection = _check_rejection(arm.get("rejection"), checkpoint, arm["protocol_sha256"], requests, verification)
    elapsed = arm.get("elapsed_ms")
    reworks = max(0, sum(item["purpose"] == "proposal" for item in requests) - 1)
    if ((elapsed is not None and (type(elapsed) is not int or elapsed < 0))
            or ("reworks" in arm and (type(arm["reworks"]) is not int or arm["reworks"] != reworks))):
        raise PlatformError("预检对照的耗时或返工次数无效", 409)
    result = {"outcome": "model_rejected" if rejection else outcome, "protocol_sha256": arm["protocol_sha256"], "calls": len(requests),
              "requests": requests, "output_tokens": sum(item["output_tokens"] for item in requests),
              "reworks": reworks, "elapsed_ms": elapsed, "verification": verification, "rejection": rejection}
    if "first_proposal_verification" in arm:
        first = next((item for item in requests if item["purpose"] == "proposal"), None)
        if not first:
            raise PlatformError("首个提案预检缺少对应的模型请求", 409)
        first_outcome, first_proof = _check_verification(arm["first_proposal_verification"], checkpoint, [first])
        statuses = {"no_precheck": "not_run", "delivered": "passed", "preview_passed": "passed",
                    "precheck_failed": "failed", "execution_unconfirmed": "unconfirmed"}
        result.update(first_proposal_precheck=statuses[first_outcome], first_proposal_verification=first_proof)
    return result


def _decide(control, candidate):
    if control["calls"] != 2 or candidate["calls"] != 2:
        return "inconclusive", "incomplete_paired_requests"
    before, after = control["outcome"], candidate["outcome"]
    if not {before, after} <= {"delivered", "precheck_failed", "model_rejected"}:
        return "inconclusive", "protected_delivery_unconfirmed"
    if (before != after and control["verification"] and candidate["verification"]
            and control["verification"]["commit"] == candidate["verification"]["commit"]):
        return "inconclusive", "conflicting_fixed_commit_checks"
    if "delivered" not in (before, after):
        return "no_improvement", "neither_delivered"
    if before != after:
        return ("improved", "candidate_only_delivered") if after == "delivered" else ("regressed", "control_only_delivered")
    if candidate["reworks"] < control["reworks"]:
        return "improved", "fewer_verified_reworks"
    if candidate["reworks"] > control["reworks"]:
        return "regressed", "more_verified_reworks"
    return "equivalent", "same_delivery_and_reworks"


def compare(report):
    """Compare normalized receipts. The caller must authenticate their origin before recording them."""
    checkpoint = report.get("checkpoint") if isinstance(report, dict) else None
    arms = report.get("arms") if isinstance(report, dict) else None
    if not isinstance(checkpoint, dict) or not isinstance(arms, dict) or arms.keys() != {"control", "candidate"}:
        raise PlatformError("需要完整的两组预检对照回执", 409)
    frozen = freeze_checkpoint({key: value for key, value in checkpoint.items() if key not in {"schema", "digest"}})
    if type(checkpoint.get("schema")) is not int or frozen != checkpoint:
        raise PlatformError("预检对照的固定输入已变化", 409)
    seen = set()
    metrics = {name: _arm_metrics(arms[name], frozen, seen) for name in ("control", "candidate")}
    control, candidate = metrics["control"], metrics["candidate"]
    if control["protocol_sha256"] == candidate["protocol_sha256"]:
        raise PlatformError("对照组和候选组必须标识各自的修复协议", 409)
    verdict, reason = _decide(control, candidate)
    evidence = {"checkpoint_digest": frozen["digest"], "arms": metrics}
    return {**evidence, "report_sha256": _digest(evidence), "verdict": verdict, "reason": reason,
            "eligible": verdict == "improved"}
