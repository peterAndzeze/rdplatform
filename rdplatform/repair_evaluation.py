"""Decision rules for a paired experiment on the same frozen repair checkpoint."""

import re

from .domain import PlatformError


BASELINE_PAIR = ("baseline", "v1")
DIAGNOSTIC_PAIR = ("v1", "diagnostic")
EXPECTED_PAIR = ("diagnostic", "expected")
SCOPED_PAIR = ("v1", "scoped")
REVALIDATION_PAIR = ("previous", "active")
KNOWN_REGRESSION_PAIR = ("current", "candidate")


def comparison_pair(names):
    if len(names) == 2 and all(isinstance(name, str) for name in names):
        arms = set(names)
        for pair in (BASELINE_PAIR, DIAGNOSTIC_PAIR, EXPECTED_PAIR, SCOPED_PAIR, REVALIDATION_PAIR, KNOWN_REGRESSION_PAIR):
            if arms == set(pair):
                return pair
    raise PlatformError("需要完整的两组修复对照回执", 409)


def attributable_patch_failure(check):
    if not isinstance(check, dict) or not isinstance(check.get("error"), str) or not check["error"].strip():
        return False
    if "output" not in check:
        return True
    output = check["output"]
    diagnostic = check.get("diagnostic") or {}
    return (isinstance(output, str)
            and not re.search(r"\b(?:ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError):", output)
            and (bool(re.search(r"^(?:FAIL:|AssertionError(?::|$)|(?:SyntaxError|IndentationError|TabError|NameError|UnboundLocalError):)",
                                output, re.MULTILINE))
                 or (isinstance(diagnostic.get("path"), str) and diagnostic.get("kind") in {
                     "TypeError", "KeyError", "ValueError", "IndexError", "AttributeError", "ZeroDivisionError", "RuntimeError"})))


def _metrics(arm, checkpoint_digest):
    if not isinstance(arm, dict) or arm.get("checkpoint_digest") != checkpoint_digest:
        raise PlatformError("两组修复必须使用同一份冻结检查点", 409)
    outcome = arm.get("outcome")
    attempts, elapsed = arm.get("attempts"), arm.get("elapsed_ms")
    if (outcome not in ("passed", "failed", "inconclusive") or arm.get("passed") is not (outcome == "passed")
            or type(attempts) is not int or not 0 <= attempts <= 2 or type(elapsed) is not int or elapsed < 0
            or (outcome in {"passed", "failed"} and attempts == 0)):
        raise PlatformError("修复对照指标或状态不完整", 409)
    group = arm.get("group") or {}
    if not isinstance(group, dict):
        raise PlatformError("提交组回执格式错误", 409)
    if outcome == "passed":
        if (not group.get("id") or not group.get("commits") or any(
                not isinstance((receipt := arm.get(stage)), dict) or receipt.get("passed") is not True
                or receipt.get("group") != group["id"] or receipt.get("commits") != group["commits"]
                for stage in ("review", "test"))):
            raise PlatformError("通过结果缺少同一修复提交组的双岗联调证据", 409)
    return {"outcome": outcome, "passed": arm["passed"], "attempts": attempts, "elapsed_ms": elapsed,
            "group": group.get("id")}


def compare(report):
    frozen = report.get("checkpoint")
    checkpoint = frozen.get("digest") if isinstance(frozen, dict) else None
    arms = report.get("arms")
    if not isinstance(checkpoint, str) or not re.fullmatch(r"[0-9a-f]{64}", checkpoint) or not isinstance(arms, dict):
        raise PlatformError("需要带冻结检查点的完整修复对照", 409)
    control_name, variant_name = comparison_pair(arms)
    control, variant = (_metrics(arms[name], checkpoint) for name in (control_name, variant_name))
    if "inconclusive" in {control["outcome"], variant["outcome"]}:
        verdict, reason = "inconclusive", "execution_unconfirmed"
    elif variant["passed"] and not control["passed"]:
        verdict, reason = "improved", f"passed_only_with_{variant_name}"
    elif control["passed"] and not variant["passed"]:
        verdict, reason = "regressed", f"failed_with_{variant_name}"
    elif not variant["passed"]:
        verdict, reason = "no_improvement", "neither_passed"
    elif variant["attempts"] < control["attempts"]:
        verdict, reason = "improved", "fewer_attempts"
    elif variant["attempts"] > control["attempts"]:
        verdict, reason = "regressed", "more_attempts"
    else:
        verdict, reason = "equivalent", "same_result_and_attempts"
    return {"verdict": verdict, "reason": reason, "eligible": verdict == "improved",
            "arms": {control_name: control, variant_name: variant}, "duration_delta_ms": variant["elapsed_ms"] - control["elapsed_ms"]}
