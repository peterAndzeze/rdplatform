"""Project membership, repository scopes and current environment authority."""

from hashlib import sha256

from . import maintenance
from .domain import Actor, DEFAULT_EMPLOYEES, PlatformError, activity, entity, text


ACTIONS = {"set_access_grant", "revoke_access_grant", "restore_directory_grant"}
KINDS = {"member", "employee"}
PERMISSIONS = {
    "test": frozenset({"read", "test", "request", "approve", "deploy", "recover"}),
    "preproduction": frozenset({"read", "request", "approve"}),
}


def employee_id(employee):
    return "employee-" + sha256(f"{employee['role']}\n{employee['name']}".encode()).hexdigest()[:20]


def _employees(state):
    return {employee_id(row): row for row in state["agents"]}


def matrix(state):
    if "access" not in state:
        grants = {}
        if state["requirements"].get("REQ-042", {}).get("sample") and "P-01" in state["projects"]:
            # Keep the built-in exercise runnable, with explicit scopes on its own project.
            names = [repo["name"] for repo in state["projects"]["P-01"]["repos"]]
            grants["P-01"] = {"employee": {
                employee_id(employee): {"repos": list(names),
                                        "write_repos": list(names) if employee["role"] == "业务系统开发" else [],
                                        "environments": {"test": ["read", "test"]} if employee["role"] == "测试" else {}}
                for employee in DEFAULT_EMPLOYEES
            }}
        state["access"] = {"grants": grants, "approval": {}, "generations": {}}
    return state["access"]


def project_for_run(state, run):
    return state["requirements"][run["requirement"]]["project"]


def repositories(run):
    return tuple(task["repo"] for task in run["tasks"])


def project_repositories(project):
    return tuple(repo["name"] for repo in project["repos"])


def permissions(actor, state, project):
    if project not in state["projects"]:
        return None
    if actor.role == "owner":
        repos = list(project_repositories(state["projects"][project]))
        return {"repos": repos, "write_repos": repos, "environments": {env: sorted(perms) for env, perms in PERMISSIONS.items()}}
    grant = matrix(state)["grants"].get(project, {}).get("member", {}).get(actor.identity)
    return grant


def _covers(grant, repos, write_repos, environment, permission):
    return (grant is not None and set(repos).issubset(grant["repos"])
            and set(write_repos).issubset(grant.get("write_repos", []))
            and (environment is None or permission in grant["environments"].get(environment, [])))


def allowed(state, actor, project, *, repos=(), write_repos=(), environment=None, permission="read"):
    return _covers(permissions(actor, state, project), repos, write_repos, environment, permission)


def require(state, actor, project, *, repos=(), write_repos=(), environment=None, permission="read"):
    if not isinstance(project, str) or permissions(actor, state, project) is None:
        raise PlatformError("项目不存在或超出当前授权范围", 404)
    if not allowed(state, actor, project, repos=repos, write_repos=write_repos, environment=environment, permission=permission):
        raise PlatformError("当前身份缺少所需仓库或环境权限", 403)


def employee_allowed(state, employee, project, *, repos=(), write_repos=(), environment=None, permission="read"):
    if project not in state["projects"] or not employee:
        return False
    identifier = employee.get("id") or employee_id(employee)
    configured = _employees(state).get(identifier)
    if configured is None or not configured.get("available", True):
        return False
    grant = matrix(state)["grants"].get(project, {}).get("employee", {}).get(identifier)
    return _covers(grant, repos, write_repos, environment, permission)


def require_employee_role(state, role, project, *, repos=(), write_repos=(), environment=None, permission="read"):
    for employee in state["agents"]:
        if employee["role"] == role and employee_allowed(
            state, employee, project, repos=repos, write_repos=write_repos, environment=environment, permission=permission,
        ):
            return {"id": employee_id(employee), "name": employee["name"], "role": role}
    raise PlatformError(f"缺少具备本项目、仓库与环境授权的{role}员工", 403)


def test_approval_required(state, project):
    return matrix(state)["approval"].get(project, {}).get("test", False)


def grant_generation(state, project, kind, identifier):
    return matrix(state).setdefault("generations", {}).get(project, {}).get(kind, {}).get(identifier, 0)


def subject(db, state, actor, project, *, kind="member"):
    revision = maintenance.authorization_revision(db, actor.workspace, actor.identity) if db is not None and kind == "member" else None
    return {"id": actor.identity, "name": actor.name, "role": actor.role, "kind": kind,
            "registered": revision is not None, "membership_revision": revision,
            "generation": grant_generation(state, project, kind, actor.identity)}


def execution_allowed(db, state, identity, project, *, repos=(), write_repos=(), environment=None, permission="read"):
    identifier = identity.get("id")
    kind = identity.get("kind", "member")
    captured = identity.get("generation")
    if captured is not None and captured != grant_generation(state, project, kind, identifier):
        return False
    if kind == "employee":
        return employee_allowed(state, identity, project, repos=repos, write_repos=write_repos, environment=environment, permission=permission)
    workspace = state["workspace"]
    revision = identity.get("membership_revision")
    if revision is not None and revision != maintenance.authorization_revision(db, workspace, identifier):
        return False
    member = maintenance._member(db, workspace, identifier)
    actor = maintenance._actor(workspace, member)
    if actor is None and member is None and identity.get("registered") is False and identity.get("role") == "owner":
        actor = Actor(identity.get("name", identifier), workspace, "owner", identifier)
    return actor is not None and actor.role in {"owner", "editor"} and allowed(
        state, actor, project, repos=repos, write_repos=write_repos, environment=environment, permission=permission)


def public(state, actor):
    effective = {project: grant for project in state["projects"] if (grant := permissions(actor, state, project)) is not None}
    visible = {"effective": effective, "approval": {
        project: {"test": test_approval_required(state, project)} for project in effective}}
    if actor.role == "owner":
        visible.update(grants=matrix(state)["grants"],
                       employees=[{"id": key, "name": employee["name"], "role": employee["role"]}
                                  for key, employee in _employees(state).items()])
    return visible


def _environment_grants(values, kind):
    if not isinstance(values, dict) or any(env not in PERMISSIONS for env in values):
        raise PlatformError("环境授权范围不合法", 400)
    answer = {}
    for env, perms in values.items():
        if (not isinstance(perms, list) or any(not isinstance(perm, str) or perm not in PERMISSIONS[env]
                                               for perm in perms)):
            raise PlatformError("环境动作权限不合法", 400)
        if kind == "employee" and {"request", "approve"}.intersection(perms):
            raise PlatformError("发布申请和审批只能授权给人员", 400)
        if perms:
            answer[env] = sorted(set(perms) | {"read"})
    return answer


def validated_grant(project, kind, payload):
    repos = payload.get("repos", [])
    available = project_repositories(project)
    if not isinstance(repos, list) or any(not isinstance(repo, str) or repo not in available for repo in repos):
        raise PlatformError("仓库不属于当前项目", 400)
    write_repos = payload.get("write_repos", [])
    if not isinstance(write_repos, list) or any(not isinstance(repo, str) or repo not in repos for repo in write_repos):
        raise PlatformError("仓库写权限须包含在已授权的读取范围内", 400)
    return {"repos": sorted(set(repos)), "write_repos": sorted(set(write_repos)),
               "environments": _environment_grants(payload.get("environments", {}), kind)}


def apply(db, state, actor, action, payload):
    if actor.role != "owner":
        raise PlatformError("只有空间管理员可以管理项目授权", 403)
    project = entity(state["projects"], payload.get("project"), "项目")
    project_id = project["id"]
    kind = "member" if action == "restore_directory_grant" else text(payload, "kind", 10)
    identifier = text(payload, "subject", 120)
    if kind not in KINDS:
        raise PlatformError("请选择有效授权对象", 400)
    if kind == "member":
        target = maintenance._member(db, actor.workspace, identifier)
        if target is None:
            raise PlatformError("人员不存在或超出当前空间", 404)
        org = maintenance.organization(db, actor.workspace, identifier)
        if org:
            from .enterprise_directory import override
            return override(db, state, actor, action, project_id, identifier, org)
        if maintenance.organization(db, actor.workspace, actor.identity):
            raise PlatformError("本地账号只能由本地管理员授权", 403)
        if action == "restore_directory_grant":
            raise PlatformError("只能恢复受管成员的组织授权", 400)
        if action == "set_access_grant" and target[2] == "owner":
            raise PlatformError("空间管理员已有管理权限，无需重复授权", 409)
    elif identifier not in _employees(state):
        raise PlatformError("员工不存在或超出当前空间", 404)

    selected = matrix(state)["grants"].setdefault(project_id, {}).setdefault(kind, {})
    previous = selected.get(identifier)
    if action == "revoke_access_grant":
        selected.pop(identifier, None)
        current = None
    else:
        current = validated_grant(project, kind, payload)
        selected[identifier] = current

    if current != previous:
        generations = matrix(state).setdefault("generations", {}).setdefault(project_id, {}).setdefault(kind, {})
        generations[identifier] = generations.get(identifier, 0) + 1
        activity(state, "更新项目授权" if current is not None else "撤销项目授权",
                 f"{project['name']} · {kind} · {identifier}", project_id, actor=actor)
        state["activity"][-1]["kind"] = "maintenance"
    return {"project": project_id, "kind": kind, "subject": identifier, "grant": current}


def visible_run(state, actor, run):
    project = project_for_run(state, run)
    if not allowed(state, actor, project, repos=repositories(run)):
        return None
    if actor.role == "owner":
        return run
    result = dict(run)
    if "requirement_design" in result and not allowed(state, actor, project,
            repos=project_repositories(state["projects"][project]), environment="test"):
        result.pop("requirement_design")
    if not allowed(state, actor, project, environment="test"):
        for field in ("release", "test_approvals", "test_deployment_eligible", "test_commits", "tests", "previous_status"):
            result.pop(field, None)
        if run.get("kind") == "tracked":
            for field in ("validation", "validation_history", "validation_error", "integration_review",
                          "integration_validation", "integration_history", "remote_delivery", "workflow", "handoffs",
                          "knowledge_snapshot"):
                result.pop(field, None)
            if run["status"] in {"tracked_verified", "tracked_failed"}:
                result["status"] = "scope_limited"
        else:
            result.update(release=None, tests=[])
            if run["status"] in {"validation_failed", "validated", "deploying", "partial", "released"}:
                result["status"] = "scope_limited"
        result["tasks"] = [{**task, "status": "scope_limited"} if task["status"] in {"verified", "failed"} else task
                           for task in run["tasks"]]
        if run.get("execution_events"):
            result["execution_events"] = [item for item in run["execution_events"]
                                          if item["action"] not in {"validate", "retry_release"}]
    if not allowed(state, actor, project, environment="preproduction") or not allowed(
        state, actor, project, environment="test",
    ):
        result.pop("preproduction_source", None)
    return result


def project_view(state, actor, project):
    grant = permissions(actor, state, project["id"])
    if grant is None:
        return None
    if actor.role == "owner":
        return dict(project)
    repos = set(grant["repos"])
    answer = {**project, "repos": [repo for repo in project["repos"] if repo["name"] in repos]}
    if project.get("onboarding"):
        answer["onboarding"] = {**project["onboarding"], "repos": [
            repo for repo in project["onboarding"]["repos"] if repo["name"] in repos]}
    return answer


def template_view(visible_projects, view):
    return {**view, "overrides": {key: value for key, value in view.get("overrides", {}).items()
                                 if key in visible_projects}}
