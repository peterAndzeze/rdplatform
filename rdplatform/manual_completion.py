"""Commit-bound human confirmation of an external release, independent of CI and deployment."""

import json
from hashlib import sha256
from urllib.parse import urlsplit

from . import access, business_gates, delivery_trace, improvement_events, maintenance, quality_gates, release_evidence, remote_pr
from .coordination import commit_group
from .domain import PlatformError, activity, now
from .git_workspace import GIT_OBJECT_ID

COMPLETE = "complete_delivery"
RECORDS = "manual_completions"


def _registered_group(state, run):
    tasks = run["tasks"]
    if not tasks or len({task["repo"] for task in tasks}) != len(tasks):
        return None
    for task in tasks:
        change = task.get("change") or {}
        base, commit = task.get("base"), change.get("commit")
        if (not all(isinstance(key, str) and GIT_OBJECT_ID.fullmatch(key) for key in (base, commit))
                or len(base) != len(commit) or change.get("base", base) != base
                or change.get("repo", task["repo"]) != task["repo"]):
            return None
    group = commit_group(state["workspace"], run["key"], tasks)
    if run.get("commit_group") and run["commit_group"] != group:
        return None
    return group


def _failed_check(state, run, group):
    # An operator can reattach an older commit or retry the same check. Keep the last
    # conclusive result for each stage of that exact group across these UI resets.
    commits = {item["repo"]: item["commit"] for item in group["commits"]}
    latest = {}
    for event in reversed(delivery_trace.evidence(state, run).values()):
        if (event["kind"] == "check" and event.get("passed") is not None
                and (event.get("group") == group["id"] or event.get("commits") == commits)):
            latest.setdefault(event["stage"], event["passed"])
            if len(latest) == 2:
                break
    return False in latest.values()


def blocker(db, state, run, actor, group):
    from . import assistance_memory
    if not assistance_memory.authorized(db, state, run):
        return "歧义研判所引用的授权或依据已变化，请重新核对。"
    if not business_gates.passed(run) or not business_gates.valid_policy(state, run):
        return "当前提交组尚未通过业务验收，请核对失败项并完成复验。"
    # Do not infer a pass from a human review of a failed scan, or from a retry in progress.
    if run.get("quality_policy") and quality_gates.view(db, state, run, actor)["status"] != "passed":
        return "当前提交组还未通过安全与质量门禁，请先核对门禁回执。"
    if (run["status"] == "tracked_failed" or run.get("validation_error") or _failed_check(state, run, group)
            or any(record.get("passed") is False for record in run.get("validation") or ())
            or any((run.get(stage) or {}).get("passed") is False
                   for stage in ("integration_review", "integration_validation"))):
        return "当前提交组验证失败，请先修复并重新验证。"
    from . import decision_graph, project_repair, rule_code
    if rule_code.blocks_completion(db, state, run):
        return "规则实现有差异，请先由研发修复并通过本轮提交组的测试复验。"
    if not decision_graph.java_closed(db, state, run):
        return "请完成 Java 跨服务复验，并由研发和测试复核当前提交组的回执。"
    if not project_repair.completion_allowed(db, state, run):
        return "跨项目协同修复未完成，请核对双方授权与同组联调回执。"
    if not release_evidence.eligible(run):
        return "本轮要求研发和测试核对接口契约与验收场景，请先补齐同一提交组的通过回执。"
    flow = run.get("workflow") or {}
    if any(step.get("status") == "waiting_ci" for step in flow.get("stages", ())):
        return "正在等待远程 CI 的最新回执，请稍后核对。"
    if (flow.get("development") or {}).get("remote_pr"):
        try:
            remote_pr.deployment_evidence({**run, "commit_group": group})
        except PlatformError:
            return "本轮要求远程 PR 和 CI，请先核对同一提交组的研发、测试回执。"
    if run.get("remote_delivery") and improvement_events.registered_group(state, run) == group:
        for checks in improvement_events.known_ci(state, run).values():
            if any(receipt.get("state") in {"failure", "error"} or
                   receipt.get("status") == "completed" and receipt.get("conclusion") != "success"
                   for receipt in checks.values()):
                return "远程 CI 已报告失败，请核对同一组提交的重跑结果。"
    return ""


def _form(db, state, run, actor, project, group):
    from . import project_repair
    subject = access.subject(db, state, actor, project)
    binding = [state["workspace"], project, run["key"], run["version"], group["id"],
               run.get("code_revision", 0), subject]
    if pin := project_repair.completion_pin(state, run):
        binding.append(pin)
    if business_gates.POLICY in run:
        latest = (run.get(business_gates.RECEIPTS) or [{}])[-1]
        binding.extend([run[business_gates.POLICY]["plan_sha256"], latest.get("digest")])
    return {"run": run["key"], "version": run["version"], "group": group["id"],
            "snapshot": sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()}


def view(db, state, run, actor):
    project = access.project_for_run(state, run)
    repos = access.repositories(run)
    access.require(state, actor, project, repos=repos)
    read = access.allowed(state, actor, project, environment="preproduction")
    can_confirm = actor.role in {"owner", "editor"} and access.allowed(
        state, actor, project, repos=repos, environment="preproduction", permission="approve")
    active = run["status"] != "superseded" and state["requirements"][run["requirement"]]["active"] == run["version"]
    group = _registered_group(state, run)
    records = list(reversed(run.get(RECORDS, ())))
    if not read:
        records = [{k: v for k, v in row.items() if k not in ("pipeline", "note")} for row in records]
    current = next((row for row in records if active and group and row["group"] == group
                    and row["revision"] == run.get("code_revision", 0)), None)
    confirmation = None
    reason = ""
    cross_failed = bool(active and group and can_confirm and state.get("cross_retest_failures", {}).get(group["id"]))
    if not active:
        reason = "历史交付仅供查阅。"
    elif not group:
        reason = ("请先提交各仓代码，通过联调和业务验收。" if business_gates.POLICY in run
                  else "登记全部仓库的 Git 提交后，即可确认上线。")
    elif not can_confirm:
        if not current:
            reason = "请由空间管理员或有预发布审批权限的项目负责人确认上线。"
    elif cross_failed:
        reason = "当前提交组有未通过的跨项目复验，请先处理失败场景。"
    elif not (reason := blocker(db, state, run, actor, group)) and not current:
        confirmation = _form(db, state, run, actor, project, group)
    return {**({"cross_retest_blocked": True} if cross_failed else {}),
            "current": current, "history": [row for row in records if row is not current],
            "confirmation": confirmation, "reason": reason}


def _optional(payload, field, limit):
    text = payload.get(field, "")
    if not isinstance(text, str) or len(text) > limit or "\x00" in text:
        raise PlatformError(f"请填写不超过 {limit} 字的文本", 400)
    try:
        text.encode()
    except UnicodeError as error:
        raise PlatformError("上线确认内容包含不支持的字符", 400) from error
    return text.strip()


def _pipeline(payload):
    value = _optional(payload, "pipeline", 1000)
    if value:
        try:
            url = urlsplit(value)
            if (url.scheme != "https" or not url.hostname or url.username is not None or url.port == 0
                    or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value)):
                raise ValueError
        except ValueError as error:
            raise PlatformError("请输入不含账号信息的 HTTPS 流水线链接", 400) from error
    return value


def complete(db, state, run, actor, payload):
    actor = maintenance.check_actor(db, actor)
    project = access.project_for_run(state, run)
    access.require(state, actor, project, repos=access.repositories(run), environment="preproduction", permission="approve")
    group = _registered_group(state, run)
    if run.get("kind") != "tracked" or not group:
        raise PlatformError("请先登记本轮全部仓库的 Git 提交")
    expected = _form(db, state, run, actor, project, group)
    if type(payload.get("version")) is not int or any(payload.get(k) != v for k, v in expected.items()):
        raise PlatformError("需求版本、提交组或授权已变化，请重新核对")
    if payload.keys() - expected.keys() - {"pipeline", "note"}:
        raise PlatformError("上线确认仅接受流水线链接与备注", 400)
    pipe, note = _pipeline(payload), _optional(payload, "note", 500)
    status = view(db, state, run, actor)
    if record := status["current"]:
        if record["actor"]["id"] == actor.identity and record["pipeline"] == pipe and record["note"] == note:
            return record
        raise PlatformError("当前提交组已有上线记录，请刷新查阅")
    if not status["confirmation"]:
        raise PlatformError(status["reason"])
    record = {"version": run["version"], "revision": run.get("code_revision", 0), "group": group,
              "actor": {"id": actor.identity, "name": actor.name}, "at": now(), "pipeline": pipe, "note": note}
    run.setdefault(RECORDS, []).append(record)
    activity(state, "人工确认已上线", f"{run['requirement']} · v{run['version']} · {group['id'][:15]}",
             run["key"], actor=actor)
    return record
