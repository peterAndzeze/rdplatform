"""Approval records for a specific external model and immutable Git inputs."""

import hashlib
import json
from copy import deepcopy
from uuid import uuid4

from . import access, maintenance, requirement_design
from .development import MODEL_INPUT_BYTES, model_descriptor
from .domain import PlatformError, activity, now
from .models import is_local, is_remote


REQUEST = "request_model_approval"
OWNER_ACTIONS = {"approve_model_approval", "reject_model_approval", "revoke_model_approval"}
ACTIONS = {REQUEST} | OWNER_ACTIONS
WAITING = "awaiting_approval"


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _requirement_hash(requirement):
    keys = ("id", "title", "version", "source")
    raw = json.dumps({key: requirement[key] for key in keys}, ensure_ascii=False, sort_keys=True)
    return _hash(raw.encode("utf-8"))


def _requirement(state, run):
    requirement = state["requirements"][run["requirement"]]
    if requirement["active"] != run["version"] or run["status"] == "superseded":
        raise PlatformError("审批只适用于当前确认的需求版本", 409)
    return requirement_design.delivery_requirement(state, run)


def _repositories(run, configuration):
    if "repositories" in configuration:
        return configuration["repositories"]
    return [{"repo": run["tasks"][0]["repo"], "paths": configuration["paths"], "requires": []}]


def _plan(run, configuration):
    tasks = {task["repo"]: task for task in run["tasks"]}
    plan = []
    for entry in _repositories(run, configuration):
        task = tasks[entry["repo"]]
        scope = {"repo": entry["repo"], "base": task["base"], "paths": sorted(entry["paths"]),
                 "requires": sorted(entry["requires"])}
        if managed := task.get("managed_repo"):
            scope["managed_repo"] = managed
        plan.append(scope)
    return plan


def _manifest(state, run, configuration, tracked):
    repositories = []
    total = 0
    tasks = {task["repo"]: task for task in run["tasks"]}
    for entry in _plan(run, configuration):
        binding = tracked.binding_for_task(state["workspace"], tasks[entry["repo"]])
        files = []
        size = 0
        for path in entry.pop("paths"):
            _, raw = tracked.original_file(binding, entry["base"], path, maximum=MODEL_INPUT_BYTES - size)
            if b"\0" in raw:
                raise PlatformError("外部模型审批只允许 UTF-8 文本文件", 400)
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as error:
                raise PlatformError("外部模型审批只允许 UTF-8 文本文件", 400) from error
            size += len(raw)
            files.append({"path": path, "sha256": _hash(raw)})
        total += size
        repositories.append({**entry, "files": files})
    return {"workspace": state["workspace"], "project": access.project_for_run(state, run),
            "run": run["key"], "version": run["version"], "model": deepcopy(configuration["model"]),
            "requirement": {"sha256": _requirement_hash(_requirement(state, run))},
            "repositories": repositories, "bytes": total}


def _member(db, state, run, actor, *, configured=True):
    project = access.project_for_run(state, run)
    repos = access.repositories(run)
    access.require(state, actor, project, repos=repos, write_repos=repos)
    identity = access.subject(db, state, actor, project)
    if not identity["registered"] or (configured and not maintenance.independently_configured(
            db, state["workspace"], actor.identity)):
        raise PlatformError("外部模型审批需要由平台部署者独立配置的人员账号", 403)
    return {**identity, "at": now()}


def _live(db, state, run, identity, *, owner=False):
    if not identity or identity.get("kind") != "member" or not identity.get("registered"):
        return False
    if not maintenance.independently_configured(db, state["workspace"], identity["id"]):
        return False
    project = access.project_for_run(state, run)
    repos = access.repositories(run)
    if owner:
        actor = maintenance._actor(state["workspace"], maintenance._member(
            db, state["workspace"], identity["id"],
        ))
        if not actor or actor.role != "owner":
            return False
    return access.execution_allowed(db, state, identity, project, repos=repos, write_repos=repos)


def _record(run, key):
    for row in run.get("model_approvals", []):
        if row["id"] == key:
            return row
    raise PlatformError("该交付不存在此外部模型审批", 404)


def _matches(state, run, record, model):
    scope = record["manifest"]
    return (scope["workspace"] == state["workspace"] and scope["project"] == access.project_for_run(state, run)
            and scope["run"] == run["key"] and scope["version"] == run["version"]
            and scope["model"] == model and scope["requirement"]["sha256"] == _requirement_hash(_requirement(state, run)))


def _verify(db, state, run, record, model, *, approved=True):
    status = "approved" if approved else WAITING
    if record["status"] != status:
        raise PlatformError("外部模型审批未通过或已撤销", 403)
    if not _matches(state, run, record, model):
        raise PlatformError("外部模型审批范围与当前需求或模型不一致", 403)
    if not _live(db, state, run, record["requested"]):
        raise PlatformError("外部模型申请人的权限已失效，请重新申请", 403)
    if approved:
        decision = record.get("decision")
        if (not _live(db, state, run, decision, owner=True)
                or decision["id"] == record["requested"]["id"]):
            raise PlatformError("外部模型审批人的权限已失效，请重新申请", 403)


def request(db, state, run, actor, configuration, tracked):
    member = _member(db, state, run, actor)
    if configuration["model"].get("destination") != "external":
        raise PlatformError("请选择可核验的外部 HTTPS 模型", 400)
    scope = _manifest(state, run, configuration, tracked)
    rows = run.setdefault("model_approvals", [])
    for row in rows:
        if (row["status"] == WAITING and row["manifest"] == scope
                and row["requested"]["id"] == actor.identity and _live(db, state, run, row["requested"])):
            return row
    row = {"id": "MA-" + uuid4().hex, "status": WAITING, "manifest": scope, "requested": member}
    rows.append(row)
    activity(state, "已申请外部模型源码审批", row["id"], run["key"], actor=actor)
    return row


def decide(db, state, run, actor, action, payload, models):
    person = _member(db, state, run, actor, configured=action != "revoke_model_approval")
    if actor.role != "owner":
        raise PlatformError("外部模型审批需要空间管理员", 403)
    row = _record(run, payload.get("approval"))
    note = payload.get("note", "")
    if not isinstance(note, str) or len(note) > 500:
        raise PlatformError("审批说明最多 500 字", 400)
    if action == "revoke_model_approval":
        if row["status"] == "revoked":
            return row
        if row["status"] not in {WAITING, "approved"}:
            raise PlatformError("当前审批已终结", 409)
        row.update(status="revoked", revoked={**person, "note": note.strip()})
        activity(state, "已撤销外部模型源码审批", row["id"], run["key"], actor=actor)
        return row
    if row["requested"]["id"] == person["id"]:
        raise PlatformError("申请人不能审批自己的外部模型申请", 403)
    if row["status"] != WAITING:
        raise PlatformError("该外部模型申请已经处理", 409)
    approval = action == "approve_model_approval"
    if approval:
        model = models.get(row["manifest"]["model"]["id"])
        if not model or not is_remote(model) or state["workspace"] not in model["workspaces"]:
            raise PlatformError("审批目标模型已不可用或已变更", 403)
        _verify(db, state, run, row, model_descriptor(model), approved=False)
    row.update(status="approved" if approval else "rejected", decision={**person, "note": note.strip()})
    activity(state, "已批准外部模型源码审批" if approval else "已驳回外部模型源码审批", row["id"], run["key"], actor=actor)
    return row


def require(db, state, run, configuration, models):
    pinned = configuration["model"]
    current = models.get(pinned["id"])
    if not current or state["workspace"] not in current["workspaces"]:
        raise PlatformError("任务固定的模型已移除，需重新配置", 403)
    if model_descriptor(current) != pinned:
        raise PlatformError("任务的固定模型或目标地址已变化，请重新配置或审批", 403)
    if is_local(current):
        return None
    if not is_remote(current) or not configuration.get("model_approval"):
        raise PlatformError("私有仓库的外部模型调用需要通过源码范围审批", 403)
    approval = _record(run, configuration["model_approval"])
    _verify(db, state, run, approval, pinned)
    expected = [{**{key: row[key] for key in ("repo", "base", "requires", "managed_repo") if key in row},
                 "paths": [item["path"] for item in row["files"]]} for row in approval["manifest"]["repositories"]]
    if expected != _plan(run, configuration):
        raise PlatformError("外部模型审批的文件范围、基线或依赖与当前任务不一致", 403)
    return approval


def check_inputs(approval, repo, base, requirement, files):
    scope = approval["manifest"]
    current = next((row for row in scope["repositories"] if row["repo"] == repo), None)
    if (current is None or current["base"] != base or requirement["repository"] != repo
            or set(requirement) != {"id", "title", "version", "source", "repository"}
            or _requirement_hash(requirement) != scope["requirement"]["sha256"]
            or current["files"] != [{"path": path, "sha256": _hash(value.encode("utf-8"))}
                                    for path, value in sorted(files.items())]):
        raise PlatformError("即将发送的源码或需求超出已批准范围", 403)


def public(db, state, run, row, models):
    view = {key: value for key, value in row.items() if key not in {"requested", "decision", "revoked"}}
    for key in ("requested", "decision", "revoked"):
        if key in row:
            view[key] = {field: row[key][field] for field in ("id", "name", "at", "note") if field in row[key]}
    if row["status"] in {WAITING, "approved"}:
        current = models.get(row["manifest"]["model"]["id"])
        try:
            if not current or not is_remote(current) or state["workspace"] not in current["workspaces"]:
                raise PlatformError("审批目标模型已不可用或已变更")
            _verify(db, state, run, row, model_descriptor(current), approved=row["status"] == "approved")
        except PlatformError as error:
            view.update(usable=False, unavailable_reason=str(error))
        else:
            view["usable"] = True
    return view
