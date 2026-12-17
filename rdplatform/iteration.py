"""Plan candidate reuse across adjacent approved versions of one tracked requirement."""

from . import release_evidence, remote_pr
from .coordination import commit_group
from .domain import PlatformError


def _scope(design, repo):
    # Keep order, repeated clauses, human notes and the complete set of recipients.
    # Generated row IDs and source line numbers alone are not business changes.
    return [(c["kind"], c["text"], c["note"], c.get("document_notes", []), sorted(c["repos"])) for c in design["clauses"]
            if not c["repos"] or repo in c["repos"]]


def _source(state, run, old):
    project = state["requirements"][run["requirement"]]["project"]
    env = state.get("test_environments", {}).get(project, {})
    source = env.get("releases", {}).get(env.get("healthy"))
    if (not source or env.get("active") != source["id"] or env["healthy"] != source["id"]
            or source["status"] != "passed" or source["run"] != old["key"]
            or old.get("previous_status") != "tracked_verified" or not old.get("commit_group")
            or source["group"] != old["commit_group"] or not old.get("release_policy")
            or source.get("release_gate") != release_evidence.gate(old) or not source.get("release_gate")
            or not release_evidence.accepted(source)
            or source["group"] != commit_group(state["workspace"], old["key"], old["tasks"])):
        return None
    try:
        remote_pr.archived_verification(old, source)
    except (PlatformError, KeyError, TypeError, AttributeError):
        return None
    return source


def plan(state, run):
    if run["version"] <= 1 or not run.get("release_policy"):
        return None
    version = run["version"] - 1
    key = f"{run['requirement'].lower()}-v{version}"
    old = state["runs"].get(key)
    if (not old or old["key"] != key or old["requirement"] != run["requirement"] or old["version"] != version
            or old.get("status") != "superseded" or not old.get("requirement_design")
            or old.get("workflow", {}).get("status") != "superseded"):
        return None
    previous = {task["repo"]: task for task in old["tasks"]}
    # No partial disclosure of an earlier, more broadly scoped delivery.
    if previous.keys() != {task["repo"] for task in run["tasks"]}:
        return None
    before, after = old["requirement_design"], run["requirement_design"]
    original = {t["repo"]: t for t in before["tasks"]}
    source = _source(state, run, old)
    rows, affected = [], set()
    for item in after["tasks"]:  # Approved tasks are stored in topological order.
        repo = item["repo"]
        task = previous[repo]
        change = task.get("change") or {}
        commit = change.get("commit")
        action = "change"
        if not source:
            reason = "上一版没有可核验的当前健康部署"
        elif any(before.get(field) != after.get(field) for field in ("compatibility", "release", "catalog_sha256")):
            reason = "兼容策略、发布说明或已核实的服务目录变化"
        elif any(original[repo].get(k) != item.get(k) for k in ("git_source", "baseline", "requires")):
            reason = "仓库来源、基线或依赖变化"
        elif _scope(before, repo) != _scope(after, repo):
            reason = "本仓已采纳条款、适用范围或复核说明变化"
        elif affected.intersection(item["requires"]):
            action, reason = "retest", "上游仓库变化，需重新开发核对并联调"
        elif (not commit or not change.get("files") or change.get("file_count") != len(change["files"])
              or change.get("candidate_ref") != f"refs/ai-rd/{state['workspace']}/{key}/{commit}"
              or task.get("managed_repo")):
            reason = "缺少可追溯的固定候选或已使用托管基线"
        else:
            action, reason = "reuse", "批准条款、服务证据、基线与上游依赖保持一致"
        if action != "reuse":
            affected.add(repo)
        rows.append({"repo": repo, "previous_commit": commit, "action": action, "reason": reason})
    return {"previous_run": key, "version": version, "previous_group": (old.get("commit_group") or {}).get("id"),
            "previous_release": source["id"] if source else None, "status": old["status"], "repositories": rows}


def freeze(state, run):
    if proposed := plan(state, run):
        run["iteration_plan"] = proposed


def authorize(state, run, configuration, enabled):
    if type(enabled) is not bool:
        raise PlatformError("请选择是否沿用上一版已验证提交", 400)
    if not enabled:
        return
    proposed = run.get("iteration_plan")
    if not proposed or proposed != plan(state, run) or not proposed.get("previous_release"):
        raise PlatformError("上一版测试部署或核对依据已变化，无法复用", 409)
    if not configuration or configuration["model"]["destination"] != "local":
        raise PlatformError("跨版本复用需要本机开发模型与本轮文件授权", 403)
    previous = state["runs"][proposed["previous_run"]]
    prior = previous["workflow"]["development"]
    if (configuration.get("remote_pr") != prior.get("remote_pr")
            or configuration["integration"] != prior["integration"]):
        raise PlatformError("联调脚本或远程 PR 与 CI 配置发生变化，请按当前配置重新开发", 409)
    allowed = {row["repo"]: set(row["paths"]) for row in configuration["repositories"]}
    changes = {task["repo"]: task["change"] for task in previous["tasks"]}
    reuse = {row["repo"]: row["previous_commit"] for row in proposed["repositories"] if row["action"] == "reuse"}
    if not reuse:
        raise PlatformError("本轮没有可复用的仓库", 409)
    for name in reuse:
        if not set(changes[name]["files"]).issubset(allowed[name]):
            raise PlatformError(f"上一版变更超出本轮文件授权 · {name}", 403)
    proposed["reuse"] = reuse
    run["release_policy"]["iteration_sha256"] = release_evidence._digest(proposed)


def require_current(state, run):
    frozen = run.get("iteration_plan") or {}
    if not frozen.get("reuse"):
        return
    if ({k: v for k, v in frozen.items() if k != "reuse"} != plan(state, run)
            or run["release_policy"].get("iteration_sha256") != release_evidence._digest(frozen)):
        raise PlatformError("复用来源或迁移计划变化，已停止开发和发布", 409)


def public(run, releases):
    frozen = run.get("iteration_plan")
    if not frozen:
        return None
    group = (run.get("commit_group") or {}).get("id")
    latest = next((r for r in releases if r["group"]["id"] == group), {})
    installed = {row["repo"]: row for row in latest.get("installed", ())}
    current = {t["repo"]: (t.get("change") or {}).get("commit") for t in run["tasks"]}
    rows = []
    for item in frozen["repositories"]:
        repo = item["repo"]
        row = {**item, "commit": current[repo], "reused_from": None, "sha256": None}
        if item["action"] == "reuse" and run.get("workflow") and repo not in frozen.get("reuse", {}):
            row.update(action="change", reason="本轮未选择复用，按当前授权重新开发")
        receipt = latest.get("artifact_reuse", {}).get(repo)
        artifact = installed.get(repo)
        if (receipt and artifact and row["action"] == "reuse" and receipt["release"] == frozen["previous_release"]
                and receipt["group"] == frozen["previous_group"] and receipt["sha256"] == artifact["artifact_sha256"]
                and receipt["commit"] == artifact["commit"] == row["previous_commit"] == row["commit"]):
            row.update(reused_from=receipt["release"], sha256=receipt["sha256"])
        rows.append(row)
    return {**{k: v for k, v in frozen.items() if k != "reuse"}, "repositories": rows}
