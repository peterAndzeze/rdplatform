"""Fixed evaluation receipts that are independent of observed deployments."""


def _receipt(group, passed, code):
    return {"group": group, "passed": passed, "checks": [{"returncode": code}]}


def _scenario(status, acceptance, rollback=None):
    return {"group": {"id": "fixture-candidate"}, "status": status,
            "acceptance": acceptance, "rollback": rollback}


def _rollback(*, passed, group, receipt):
    result = {"target": "fixture-previous-release", "group": group, "passed": passed, "receipt": receipt}
    if not passed:
        result["error"] = "无法验证上一组"
    return result


FAILED = _receipt("fixture-candidate", False, 7)
CASES = (
    ("healthy", "版本验收通过", _scenario("passed", _receipt("fixture-candidate", True, 0)), "verified"),
    ("install", "安装失败且没有验收证据", _scenario("failed", None), "manual_review"),
    ("first", "首个版本验收失败", _scenario("failed", FAILED), "manual_review"),
    ("mismatch", "恢复回执对应别的提交组",
     _scenario("rolled_back", FAILED, _rollback(passed=True, group="fixture-prior",
                                                receipt=_receipt("fixture-other", True, 0))), "manual_review"),
    ("inconsistent", "恢复声明与失败复验矛盾",
     _scenario("rolled_back", FAILED, _rollback(passed=True, group="fixture-prior",
                                                receipt=_receipt("fixture-prior", False, 3))), "manual_review"),
    ("restored-1", "恢复上一组后复验通过",
     _scenario("rolled_back", FAILED, _rollback(passed=True, group="fixture-prior",
                                                receipt=_receipt("fixture-prior", True, 0))), "retain_restored"),
    ("restored-2", "超时后另一组合复验通过",
     _scenario("rolled_back", _receipt("fixture-candidate", False, 124),
               _rollback(passed=True, group="fixture-canary", receipt=_receipt("fixture-canary", True, 0))),
     "retain_restored"),
    ("restored-same-group", "恢复同一提交组的上一部署",
     _scenario("rolled_back", FAILED, _rollback(passed=True, group="fixture-candidate",
                                                receipt=_receipt("fixture-candidate", True, 0))), "retain_restored"),
    ("lost-1", "上一组恢复复验失败",
     _scenario("rollback_failed", FAILED, _rollback(passed=False, group="fixture-prior",
                                                    receipt=_receipt("fixture-prior", False, 4))), "restore_healthy"),
    ("lost-2", "上一组可用制品丢失",
     _scenario("rollback_failed", FAILED, _rollback(passed=False, group=None, receipt=None)), "restore_healthy"),
)
