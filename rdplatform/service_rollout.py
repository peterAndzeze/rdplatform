"""Keep service candidates private until the entire reviewed test group passes."""

from copy import deepcopy
from subprocess import SubprocessError

from . import canary, service_slots
from .domain import PlatformError, now


def _order(run, config):
    approved = run["requirement_design"]["tasks"]
    tasks = {t["repo"]: t for t in run["tasks"]}
    configured = {t["repo"]: t["requires"] for t in config["repositories"]}
    if (len(tasks) < 2 or len(tasks) != len(approved) or tasks.keys() != configured.keys()
            or len(configured) != len(config["repositories"])):
        raise ValueError("incomplete topology")
    result, seen = [], set()
    for row in approved:
        name, parents = row["repo"], row["requires"]
        if (name in seen or row["baseline"] != tasks[name]["base"] or not set(parents) <= seen
                or sorted(parents) != sorted(configured[name]) or len(parents) != len(set(parents))):
            raise ValueError("invalid service order")
        seen.add(name)
        result.append({"repo": name, "requires": list(parents)})
    return result


def freeze(tracked, workspace, run, config, enabled, *, canary_enabled=False):
    if type(canary_enabled) is not bool or (canary_enabled and enabled is not True):
        raise PlatformError("灰度发布必须显式启用分服务发布", 400)
    if type(enabled) is not bool:
        raise PlatformError("请选择是否按依赖分步发布测试服务", 400)
    if not enabled:
        return
    if not (run.get("release_policy") and config and config.get("integration")
            and config["model"]["destination"] == "local"):
        raise PlatformError("分服务发布需要已批准的跨仓契约、场景和本地模型交付", 409)
    try:
        services = _order(run, config)
    except (KeyError, TypeError, ValueError) as error:
        raise PlatformError("仓库基线和依赖须与已批准的服务顺序一致", 409) from error
    tasks = {t["repo"]: t for t in run["tasks"]}
    for row in services:
        binding = tracked.binding_for_task(workspace, tasks[row["repo"]])
        row["check_sha256"] = service_slots.check_digest(binding)
    run["release_policy"]["services"] = services
    if canary_enabled:
        run["release_policy"]["canary"] = canary.policy()


def policy_matches(run):
    services = run["release_policy"].get("services")
    flow = run["workflow"]
    if "canary" in run["release_policy"] or "canary_enabled" in flow:
        if (not services or flow.get("canary_enabled") is not True
                or run["release_policy"].get("canary") != canary.policy()):
            return False
    if services is None:
        return "services" not in run["release_policy"] and not flow.get("staged_services")
    return (flow.get("staged_services") is True and flow["development"]["model"]["destination"] == "local"
            and _order(run, flow["development"]) == [
                {"repo": item["repo"], "requires": item["requires"]} for item in services])


def _fixed(release):
    rows = release["group"]["commits"]
    commits = {row["repo"]: row["commit"] for row in rows}
    plan = release["release_gate"]["services"]
    if (len(commits) < 2 or len(rows) != len(plan) or len(commits) != len(plan)
            or {item["repo"] for item in plan} != commits.keys()):
        raise ValueError("incomplete service plan")
    return [{**deepcopy(row), "commit": commits[row["repo"]]} for row in plan]


def initial(release, previous):
    return {"services": [{**row, "status": "pending"} for row in _fixed(release)],
            "traffic": "held" if previous else "closed", "reverted": []}


def intact(release, *, ready=False):
    try:
        rollout = release["rollout"]
        services, expected = rollout["services"], _fixed(release)
        if len(services) != len(expected):
            return False
        pending = False
        for row, target in zip(services, expected):
            if any(row.get(k) != v for k, v in target.items()):
                return False
            if row["status"] == "pending" and not ready:
                pending = True
            elif (pending or row["status"] != "ready" or type(row["elapsed_ms"]) is not int
                  or row["elapsed_ms"] < 0 or not row["ready_at"] or row.get("error")):
                return False
        return rollout["reverted"] == [] and not rollout.get("error")
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def matches_environment(env, release):
    previous = env.get("healthy")
    status = release["status"]
    if not intact(release, ready=status == "accepting"):
        return False
    pending = [s["status"] == "pending" for s in release["rollout"]["services"]]
    if status == "installing" and not any(pending):
        return False
    if not release["installed"] and not all(pending):
        return False
    if release["installed"] and release.get("remote_evidence") and not release.get("remote_preflight"):
        return False
    return (env.get("active") == previous and (release["status"] == "queued" or release["previous"] == previous)
            and release["rollout"]["traffic"] == ("held" if previous else "closed"))


def verify_ready(worker, workspace, project, release):
    if not intact(release, ready=True):
        raise PlatformError("分服务安装回执与固定提交组不一致", 409)
    return {row["repo"]: service_slots.verify(worker, workspace, project, release, row)
            for row in release["rollout"]["services"]}


def withdraw(release, reason, completed=None):
    """Include a freshly written slot if authorization changed during its health check."""
    fields = completed or {}
    rollout = deepcopy(fields.get("rollout", release["rollout"]))
    rollout.update(error=reason, traffic="held" if release.get("previous") else "closed")
    outcome = {k: fields[k] for k in ("installed", "acceptance", "remote_preflight") if k in fields}
    outcome.update(status="rolling_back", rollout=rollout, error=reason)
    if "canary" in rollout:
        if canary.valid(rollout["canary"]):
            rollout["canary"] = canary.stop(rollout["canary"], reason)
        else:
            rollout["canary"] = canary.stop(canary.begin(), "灰度监控回执无效，已停止扩量")
        from . import release_evidence
        outcome["canary_pending"] = False
        outcome["canary_sha256"] = release_evidence.canary_digest({**release, **outcome})
        return outcome, {}, "灰度告警 · " + reason
    return outcome, {}, "候选服务未切流，开始按依赖逆序撤回"


def advance(worker, workspace, project, release, slot):
    rollout = deepcopy(release["rollout"])
    row = next(item for item in rollout["services"] if item["status"] == "pending")
    try:
        elapsed = service_slots.install(worker, workspace, project, release, row, slot)
    except (PlatformError, OSError, SubprocessError, ValueError) as error:
        reason = str(error) if isinstance(error, PlatformError) else "服务制品安装或检查失败"
        row.update(status="failed", error=reason)
        return withdraw(release, row["repo"] + " · " + reason, {"rollout": rollout})
    row.update(status="ready", elapsed_ms=elapsed, ready_at=now())
    status = "accepting" if all(s["status"] == "ready" for s in rollout["services"]) else "installing"
    return {"rollout": rollout, "status": status}, {}, f"候选服务已就绪 · {row['repo']}"


def compensate(worker, workspace, project, env, release, slot):
    """Unpublish one candidate at a time, then revalidate the previously routed group."""
    rollout = deepcopy(release["rollout"])
    previous = env["releases"].get(release["previous"])
    target = {"target": release["previous"], "group": previous["group"]["id"] if previous else None, "at": now()}
    try:
        # A crash may have left a sealed directory before its receipt was persisted.
        for row in reversed(rollout["services"]):
            if row["status"] == "reverted" or row.get("cleaned"):
                continue
            service_slots.remove(worker, workspace, project, release, row)
            if row["status"] == "ready":
                rollout["reverted"].append(row["repo"])
                row.update(status="reverted", reverted_at=now())
                return {"rollout": rollout}, {}, f"已撤回候选服务 · {row['repo']}"
            row["cleaned"] = True
    except (PlatformError, OSError, ValueError, KeyError, TypeError):
        reason = "候选服务未能安全撤除，请核对部署目录"
        rollout["error"] = reason
        return {"status": "rollback_failed", "finished_at": now(), "error": reason, "rollout": rollout,
                "rollback": {**target, "passed": False, "error": reason}}, {}, "服务撤回失败"
    if release["previous"] is None:
        rollout["traffic"] = "closed"
        return {"status": "failed", "finished_at": now(), "rollout": rollout}, {}, "首轮服务未上线"
    from . import release_evidence
    valid = (previous and previous["id"] == env["active"] == env["healthy"]
             and previous["status"] == "passed" and release_evidence.accepted(previous))
    receipt = worker._accept(workspace, project, previous, slot) if valid else None
    if receipt and receipt["passed"]:
        rollout["traffic"] = "restored"
        return {"status": "rolled_back", "finished_at": now(), "rollout": rollout,
                "rollback": {**target, "passed": True, "receipt": receipt}}, {}, "已复验原健康版本"
    rollout["traffic"] = "closed"
    return {"status": "rollback_failed", "finished_at": now(), "rollout": rollout,
            "rollback": {**target, "passed": False, "receipt": receipt, "error": "原健康版本复验失败"}}, {
                "active": None, "healthy": None}, "恢复复验失败，测试入口已关闭"
