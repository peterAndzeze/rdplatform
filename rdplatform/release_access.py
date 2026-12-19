"""Commit-bound and project-scoped environment release approvals."""

from copy import deepcopy
from uuid import uuid4

from . import access, release_evidence, remote_pr
from .coordination import commit_group
from .domain import PlatformError, activity, entity, now


WAITING = "awaiting_approval"


def set_test_policy(state, actor, payload):
    if actor.role != "owner":
        raise PlatformError("只有空间管理员可配置测试环境审批", 403)
    project = entity(state["projects"], payload.get("project"), "项目")["id"]
    required = payload.get("required")
    if type(required) is not bool:
        raise PlatformError("请选择是否要求测试环境审批", 400)
    policies = access.matrix(state).setdefault("approval", {})
    policies.setdefault(project, {})["test"] = required
    activity(state, "已更新测试环境审批配置", "要求审批" if required else "可直接部署", project, actor=actor)
    return {"project": project, "environment": "test", "required": required}


def _target(state, run):
    from . import project_repair
    requirement = state["requirements"][run["requirement"]]
    if run["version"] != requirement["active"] or not run["tasks"]:
        return None
    if any(not (task.get("change") or {}).get("commit") for task in run["tasks"]):
        return None
    commits = {task["repo"]: task["change"]["commit"] for task in run["tasks"]}
    if len(commits) != len(run["tasks"]):
        return None
    target = {"project": requirement["project"], "environment": "test", "run": run["key"],
              "version": run["version"], "commits": commits}
    if run.get("kind") == "tracked":
        if run["status"] != "tracked_verified" or not run.get("commit_group"):
            return None
        group = commit_group(state["workspace"], run["key"], run["tasks"])
        if group != run["commit_group"] or not release_evidence.eligible(run):
            return None
        if pin := project_repair.completion_pin(state, run):
            target["project_repair_pin"] = pin
        if gate := release_evidence.gate(run):
            target["release_gate_sha256"] = gate["sha256"]
        try:
            if evidence := remote_pr.deployment_evidence(run):
                target["remote_evidence_sha256"] = evidence["sha256"]
        except PlatformError:
            return None
        return {**target, "group": group}
    installed = (run.get("release") or {}).get("commits", commits)
    if (run["status"] in {"validated", "deploying", "partial", "released"}
            and run.get("test_commits") == commits == installed):
        return target
    return None


def _matches(record, target):
    return (target is not None and record.get("remote_evidence_sha256") == target.get("remote_evidence_sha256")
            and record.get("release_gate_sha256") == target.get("release_gate_sha256")
            and record.get("project_repair_pin") == target.get("project_repair_pin")
            and all(record.get(key) == value for key, value in target.items()))


def tracked_release_is_current(state, run, project, group):
    target = _target(state, run)
    return target is not None and target["project"] == project and target.get("group") == group


def subject(db, state, actor, project, *, kind="member"):
    return {**access.subject(db, state, actor, project, kind=kind), "at": now()}


def delivery_authorized(db, state, run):
    """Bind downstream operations to the people and grant generations that produced the group."""
    from . import project_repair
    return project_repair.authorized(db, state, run) and local_authorized(db, state, run)


def local_authorized(db, state, run):
    """Validate one project's own frozen grants without following a collaboration edge."""
    from . import assistance_memory, decision_graph
    if not decision_graph.authorized(db, state, run) or not assistance_memory.authorized(db, state, run):
        return False
    flow = run.get("workflow") or {}
    if not flow.get("started_by"):
        # Manually verified groups predate automated workflows.
        return not flow.get("id")
    # Never reconstruct a missing historical grant using today's permissions.
    initiator = (flow.get("initiator") or flow.get("remote_authority")
                 or flow.get("repair_authority") or flow.get("quality_authority"))
    if not initiator or initiator.get("id") != flow["started_by"]:
        return False
    project, repos = access.project_for_run(state, run), access.repositories(run)
    if not access.execution_allowed(db, state, initiator, project, repos=repos,
                                    write_repos=repos if flow.get("development") else ()):
        return False
    employee = (flow.get("committer") or flow.get("remote_employee")
                or (flow.get("quality_source") or {}).get("employee"))
    if employee:
        return access.execution_allowed(db, state, employee, project, repos=repos, write_repos=repos)
    # Completed model commits require their original employee, including on upgrade.
    return not (flow.get("development") and flow.get("status") == "completed")


def test_executor_authorized(db, state, run, executor):
    permissions = ("test", "deploy") if executor.get("kind") == "employee" else ("deploy",)
    project = access.project_for_run(state, run)
    return bool(executor and all(access.execution_allowed(
        db, state, executor, project, repos=access.repositories(run), environment="test", permission=permission,
    ) for permission in permissions))


def test_source_authorized(db, state, run, release):
    from . import project_repair
    if not delivery_authorized(db, state, run) or not project_repair.completion_allowed(db, state, run):
        return False
    if ("executor" in release or (run.get("workflow") or {}).get("started_by")) and not test_executor_authorized(
        db, state, run, release.get("executor", {}),
    ):
        return False
    if release.get("approval"):
        try:
            require_test(db, state, run, release["approval"])
        except PlatformError:
            return False
    return True


def require_distinct(actor, requested):
    if requested.get("kind", "member") == "member" and requested["id"] == actor.identity:
        raise PlatformError("申请人不能审批或驳回自己的环境申请", 403)


def decision_details(payload):
    note = payload.get("note", "")
    if not isinstance(note, str) or len(note) > 500:
        raise PlatformError("审批说明最多 500 字", 400)
    return note.strip()


def _test_member(db, state, actor, project, repos, permission):
    scope = {"repos": repos, "environment": "test", "permission": permission}
    access.require(state, actor, project, **scope)
    member = subject(db, state, actor, project)
    if not access.execution_allowed(db, state, member, project, **scope):
        raise PlatformError("测试发布申请和审批需要具有当前授权的人员", 403)
    return member


def request_test(state, run, actor, *, db, kind="member"):
    if kind != "member":
        raise PlatformError("测试发布申请需要具有当前授权的人员", 403)
    project = access.project_for_run(state, run)
    requested = _test_member(db, state, actor, project, access.repositories(run), "request")
    _require_joint(db, state, run)
    target = _target(state, run)
    if target is None:
        raise PlatformError("测试审批要求当前需求版本的完整提交已通过验证")
    if not delivery_authorized(db, state, run):
        raise PlatformError("发起人或开发岗授权已变化，请重新发起交付", 403)
    records = run.setdefault("test_approvals", [])
    for previous in reversed(records):
        if (previous["status"] == WAITING and _matches(previous, target)
                and previous["requested"]["id"] == requested["id"]
                and previous["requested"]["kind"] == requested["kind"]):
            if all(previous["requested"].get(key) == requested.get(key)
                   for key in ("generation", "membership_revision")):
                return previous
            _expire(state, run, previous, actor=actor, error="原申请人授权已变化，已重新发起申请")
    record = {**deepcopy(target), "id": "TA-" + uuid4().hex, "status": WAITING, "requested": requested}
    records.append(record)
    activity(state, "已申请测试环境发布", record["id"], run["key"], actor=actor)
    return record


def decide_test(state, run, payload, actor, *, db, approve):
    project = access.project_for_run(state, run)
    reviewer = _test_member(db, state, actor, project, access.repositories(run), "approve")
    record = next((item for item in run.get("test_approvals", []) if item["id"] == payload.get("approval")), None)
    if record is None:
        raise PlatformError("找不到该交付的测试环境审批申请", 404)
    require_distinct(actor, record["requested"])
    if approve:
        _require_joint(db, state, run)
    decision = "approved" if approve else "rejected"
    if record["status"] == decision:
        return record
    if record["status"] != WAITING:
        raise PlatformError("该测试环境申请已经处理")
    note = decision_details(payload)
    if approve and not delivery_authorized(db, state, run):
        raise PlatformError("发起人或开发岗授权已变化，请重新发起交付", 403)
    if approve and not access.execution_allowed(
        db, state, record["requested"], project, repos=access.repositories(run), environment="test", permission="request",
    ):
        raise PlatformError("申请人的测试环境申请权限已失效，请重新申请", 403)
    if approve and not _matches(record, _target(state, run)):
        _expire(state, run, record, actor=actor)
        return record
    record.update(status=decision, decision={**reviewer, "decision": decision, "note": note})
    activity(state, "测试环境审批通过" if approve else "测试环境审批驳回", record["id"], run["key"], actor=actor)
    return record


def _expire(state, run, record, *, actor=None, error="需求版本或提交组已变化，请重新申请"):
    record.update(status="obsolete", finished_at=now(), error=error)
    activity(state, "测试环境审批申请已过期", record["id"], run["key"], actor=actor)


def expire_test(state, run):
    target = _target(state, run)
    for record in run.get("test_approvals", []):
        if record["status"] in {WAITING, "approved"} and not _matches(record, target):
            _expire(state, run, record)


def _require_joint(db, state, run):
    from . import project_repair
    if not project_repair.completion_allowed(db, state, run):
        raise PlatformError("跨项目协同修复须先核对双方提交并通过联调", 409)


def require_test(db, state, run, approval_id=None):
    _require_joint(db, state, run)
    project = access.project_for_run(state, run)
    if approval_id is None:
        if access.test_approval_required(state, project):
            raise PlatformError("该项目测试环境部署或恢复需要通过审批")
        return None
    record = next((item for item in run.get("test_approvals", []) if item["id"] == approval_id), None)
    if record is None or record["status"] != "approved" or not _matches(record, _target(state, run)):
        raise PlatformError("该测试环境审批未通过或与当前需求版本、提交组不一致")
    requested, decision = record["requested"], record.get("decision", {})
    repos = access.repositories(run)
    if (requested.get("kind") != "member" or decision.get("kind") != "member"
            or decision.get("decision") != "approved" or requested["id"] == decision.get("id")
            or not access.execution_allowed(db, state, requested, project, repos=repos,
                                            environment="test", permission="request")
            or not access.execution_allowed(db, state, decision, project, repos=repos,
                                            environment="test", permission="approve")):
        raise PlatformError("测试环境审批的申请或审批权限已失效", 403)
    return record
