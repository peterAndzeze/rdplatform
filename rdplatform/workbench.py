"""Summarize current work using the same scoped data as the destination pages."""

from datetime import datetime, timezone
from urllib.parse import quote

from . import access, release_access, requirement_design
from .deployments import IN_FLIGHT
from .domain import PlatformError


EDITORS = {"owner", "editor"}
ORDER = {"attention": 0, "approval": 1, "confirmation": 2, "execution": 3}
STAGE_STATES = {
    "queued": "待派发",
    "waiting_retry": "等待重试",
    "waiting_executor": "等待执行客户端释放运行锁",
    "developing": "开发中",
    "publishing": "登记固定提交中",
    "integrating": "联调中",
    "testing": "验收中",
    "waiting_ci": "等待 CI 回执",
    "waiting_employee": "等待有授权的 AI 员工",
    "waiting_evidence": "等待登记 Git 提交",
}
RELEASE_STATES = {
    "queued": "部署排队中",
    "installing": "安装制品中",
    "accepting": "部署验收中",
    "rolling_back": "回滚中",
    "failed": "部署失败",
    "rolled_back": "部署未通过，已回滚",
    "rollback_failed": "回滚失败",
}


def _item(identifier, req, kind, detail, path, *timestamps):
    result = {"id": identifier, "project": req["project"], "kind": kind,
              "title": req.get("title") or req["id"], "detail": detail, "path": path}
    for value in timestamps:
        if not isinstance(value, str):
            continue
        try:
            at = datetime.fromisoformat(value)
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            result["at"] = at.astimezone(timezone.utc).isoformat()
        except (ValueError, OverflowError):
            continue
        break
    return result


def _pending_deployments(state):
    return {release["run"] for field in ("test_environments", "preproduction_environments")
            for environment in state.get(field, {}).values() for release in environment["releases"].values()
            if release["status"] in IN_FLIGHT}


def _design_ready(state, actor, req, version, project):
    sheet = requirement_design._sheet(state, req["id"], version["number"])
    plan = (sheet or {}).get("plan")
    if not plan or plan["status"] != "draft" or plan["based_on"] != sheet["revision"]:
        return False
    try:
        view = requirement_design.preview(state, actor, {"requirement": req["id"], "version": version["number"]})
        if not view["can_approve"]:
            return False
        refreshed = requirement_design._draft(
            req, version, project, sheet, dependencies=requirement_design.dependency_text(plan),
            compatibility=plan["compatibility"], release=plan["release"], based_on=sheet["revision"],
        )
    except PlatformError:
        return False
    return refreshed["sha256"] == plan["sha256"]


def _requirement_items(state, actor, workspace, requirements):
    if actor.role not in EDITORS:
        return
    pending = _pending_deployments(state)
    blocked = {run["requirement"] for run in state["runs"].values()
               if run["key"] in pending or run["status"] in {"partial", "deploying"}}
    can_approve = actor.role == "owner" and workspace["maintenance"]["can_manage"]
    for req in requirements.values():
        revisions = req.get("revisions")
        if not revisions:
            continue
        project = state["projects"][req["project"]]
        if not access.allowed(state, actor, project["id"], repos=access.project_repositories(project)):
            continue
        version = revisions[-1]
        number = version["number"]
        path = f"requirements/{quote(req['id'], safe='')}/{number}"
        if req.get("active") != number and version["status"] == "draft" and req["id"] not in blocked:
            yield _item(f"confirmation:{req['id']}:{number}", req, "confirmation", f"需求 v{number} 待确认",
                        path, version.get("created"))
        if can_approve and _design_ready(state, actor, req, version, project):
            yield _item(f"design-approval:{req['id']}:{number}", req, "approval", f"需求 v{number} 设计待审批", path)


def _pending_other(record, actor):
    request = record.get("requested") or {}
    return (record["status"] == release_access.WAITING and request.get("kind", "member") == "member"
            and request.get("id") and request["id"] != actor.identity)


def _approval_items(state, actor, workspace, req, run, path):
    if actor.role not in EDITORS:
        return
    project = req["project"]
    repos = access.repositories(run)
    if (actor.role == "owner" and workspace["actor"].get("model_approval_eligible")
            and access.allowed(state, actor, project, repos=repos, write_repos=repos)):
        for record in run.get("model_approvals", ()):
            if _pending_other(record, actor) and record.get("usable") is True:
                yield _item(f"model-approval:{record['id']}", req, "approval", "外部模型源码授权待审批",
                            path, record["requested"].get("at"))

    if run.get("test_approvals") and access.allowed(state, actor, project, repos=repos, environment="test", permission="approve"):
        target = release_access._target(state, state["runs"][run["key"]])
        for record in run["test_approvals"]:
            if (_pending_other(record, actor) and record.get("usable") is not False
                    and release_access._matches(record, target)):
                yield _item(f"test-approval:{record['id']}", req, "approval", "测试环境发布待审批",
                            path, record["requested"].get("at"))


def _workflow_item(req, run, path):
    help_request = run.get("assistance") or {}
    if help_request.get("status") in {"waiting", "revision_required", "stale"}:
        detail = {"waiting": f"{help_request.get('role', '测试')}岗发来求助 · 待负责人答复", "revision_required": "负责人要求修订需求",
                  "stale": "求助已失效 · 请重新核对授权和版本"}[help_request["status"]]
        return _item(f"assistance:{run['key']}", req, "attention", detail, path,
                     help_request.get("answered_at"), help_request.get("opened_at"))
    flow = run.get("workflow") or {}
    if flow.get("status") not in {"active", "blocked"}:
        return None
    step = next((row for row in flow["stages"] if row["status"] != "completed"), None)
    if not step:
        return None
    status = step["status"]
    recovery = step.get("recovery") or {}
    attention = flow["status"] == "blocked" or status in {"waiting_employee", "waiting_evidence"}
    if recovery.get("state") == "attention":
        detail = "等待负责人接管"
        attention = True
    elif flow["status"] == "blocked":
        detail = "接力阻塞，待处理"
    else:
        detail = STAGE_STATES.get(status)
    if detail is None:
        return None
    if step.get("role"):
        detail = f"{step['role']} · {detail}"
    return _item(f"workflow:{run['key']}", req, "attention" if attention else "execution", detail, path,
                 step.get("completed_at"), recovery.get("at"), step.get("queued_at"), step.get("accepted_at"),
                 flow.get("started_at"))


def _canary_alerts(ordered, project, runs):
    """Keep the latest stop visible during retries, scoped to this run and commit group."""
    pending = {}
    for release in reversed(ordered):
        key = release["run"]
        if key not in runs:
            continue
        req, run, _ = runs[key]
        if req["project"] != project or not run.get("commit_group") or release.get("group") != run["commit_group"]:
            continue
        if release["status"] == "passed":
            pending.pop(key, None)
            continue
        rollout = release.get("rollout")
        canary = rollout.get("canary") if isinstance(rollout, dict) else None
        if not isinstance(canary, dict) or canary.get("state") != "stopped":
            continue
        alert = canary.get("alert")
        if isinstance(alert, dict) and isinstance(alert.get("reason"), str) and alert["reason"].strip():
            pending[key] = release["id"], alert
    return pending


def _release_items(state, actor, environment, workspace, runs):
    label = "测试环境" if environment == "test" else "预发布环境"
    for project, scoped in workspace[f"{environment}_environments"].items():
        latest = set()
        ordered = sorted(reversed(list(scoped["releases"].values())), key=lambda row: row["created_at"], reverse=True)
        alerts = _canary_alerts(ordered, project, runs) if environment == "test" else {}
        for release in ordered:
            if release["run"] not in runs:
                continue
            req, run, path = runs[release["run"]]
            if req["project"] != project:
                continue
            status = release["status"]
            if status == release_access.WAITING:
                if (environment == "preproduction" and actor.role in EDITORS and _pending_other(release, actor)
                        and release.get("usable") is True and run.get("preproduction_source") == release["test_release"]
                        and release["group"] == run.get("commit_group") and access.allowed(
                            state, actor, project, repos=access.repositories(run), environment=environment, permission="approve",
                        )):
                    yield _item(f"preproduction-approval:{release['id']}", req, "approval", "预发布晋级待审批",
                                path, release["requested"].get("at"))
                continue
            if status in RELEASE_STATES and run["key"] in alerts and release.get("group") == run.get("commit_group"):
                if run["key"] in latest:
                    continue
                identifier, alert = alerts[run["key"]]
                phase = RELEASE_STATES[status]
                if status == "rolled_back" and (release.get("rollback") or {}).get("passed") is True:
                    phase = "已恢复上版，待排查"
                if release["id"] != identifier:
                    phase = "重试 · " + phase
                incident = scoped["releases"][identifier].get("incident") or {}
                assignee = (incident.get("ack") or {}).get("name")
                detail = f"{label}灰度告警 · {phase} · {alert['reason']}"
                if assignee:
                    detail += f" · {assignee} 已认领"
                yield _item(f"release:{identifier}", req, "attention", detail, path,
                            alert.get("at"), release.get("finished_at"), release["created_at"])
            elif status in RELEASE_STATES and (status in IN_FLIGHT or run["key"] not in latest):
                if status in IN_FLIGHT or release.get("group") == run.get("commit_group"):
                    kind = "execution" if status in IN_FLIGHT else "attention"
                    yield _item(f"release:{release['id']}", req, kind, f"{label} · {RELEASE_STATES[status]}", path,
                                release.get("finished_at"), release.get("started_at"), release["created_at"])
            if status in RELEASE_STATES or status == "passed":
                latest.add(run["key"])


def build(state, actor, workspace):
    """Build a project filter and scalar task summaries from a projected workspace."""
    if state["workspace"] != actor.workspace or workspace["workspace"] != actor.workspace:
        return {"projects": [], "items": [], "sample_available": False}

    visible = workspace["requirements"]
    requirements = {key: req for key, req in visible.items() if not req.get("sample")}
    sample_projects = {req["project"] for req in visible.values() if req.get("sample")}
    only_sample = sample_projects - {req["project"] for req in requirements.values()}
    projects = sorted(({"id": key, "name": project["name"]} for key, project in workspace["projects"].items()
                       if key not in only_sample), key=lambda project: (project["name"].casefold(), project["id"]))
    sample_available = any(access.allowed(state, actor, key, repos=access.project_repositories(state["projects"][key]))
                           for key in sample_projects)
    items = list(_requirement_items(state, actor, workspace, requirements))
    runs = {}
    completions = []
    for key, run in workspace["runs"].items():
        req = requirements.get(run["requirement"])
        if not req or run.get("kind") != "tracked" or run["status"] == "superseded" or req.get("active") != run["version"]:
            continue
        path = f"delivery/{quote(key, safe='')}"
        runs[key] = req, run, path
        # Only use the actor-specific projection. Never copy notes, links or form values to the queue.
        completion = run.get("completion") or {}
        if current := completion.get("current"):
            completions.append({"project": req["project"], "run": key, "at": current["at"]})
        elif completion.get("confirmation") and actor.role in EDITORS:
            items.append(_item(f"completion:{key}", req, "confirmation",
                               f"核对外部 CI/CD 结果 · {len(run['tasks'])} 仓待确认上线", path))
        if summary := _workflow_item(req, run, path):
            items.append(summary)
        items.extend(_approval_items(state, actor, workspace, req, run, path))
    for environment in ("test", "preproduction"):
        items.extend(_release_items(state, actor, environment, workspace, runs))
    items.sort(key=lambda item: (item.get("at", ""), item["id"]), reverse=True)
    items.sort(key=lambda item: ORDER[item["kind"]])
    completions.sort(key=lambda row: row["at"], reverse=True)
    return {"projects": projects, "items": items, "sample_available": sample_available,
            "recent_completions": completions}
