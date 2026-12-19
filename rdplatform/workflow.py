"""Project-scoped dispatch for the local Git delivery workflow."""

import logging
from sqlite3 import OperationalError
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from subprocess import SubprocessError
from threading import Condition, Event, Lock, Thread
from time import time
from uuid import uuid4

from . import (
    access, assistance, assistance_ledger, business_gates, delivery_trace, dispatch_maintenance, handoff, improvement_events, managed_development, model_approvals, native_recovery,
    precheck_diagnostics, precheck_skills, project_patch, quality_gate_skills, quality_gates, quality_scan,
    iteration, manual_completion, record_fields, recovery_improvements, release_access, release_evidence, remote_pr,
    repair_exploration, repair_skills, requirement_design, template_improvements, templates,
)
from .deployments import managed_bindings
from .development import model_descriptor
from .dispatch_clients import ClientCancelled, ClientInterrupted, ClientStalled, report_progress
from .domain import Actor, DEFAULT_EMPLOYEES, PlatformError, activity, now
from .models import QWEN_ID, is_local

LOGGER = logging.getLogger(__name__)
LEASE_SECONDS = 15
LOCK_RECHECK_SECONDS = 1
PRECHECK_AUTHORIZATION_CHANGED = "预检重试的发起人授权已变化，已停止开发任务"
RECOVERY_AUTHORIZATION_CHANGED = "固定候选的原授权已变化，岗位恢复已停止，请重新授权新交付"
MAX_DISPATCH_WORKERS = 4
QUEUED_WARNING_SECONDS = 30
QUEUE_WATCH_SECONDS = 5
CI_RECHECK_SECONDS = 5
CI_FAILURE_RECHECK_SECONDS = 30
CI_UNAVAILABLE_RECHECK_DELAYS = (5, 15, 30, 60)
_DRAIN_REQUIRED = object()
STAGES = (
    ("product", "产品", "冻结本轮需求版本和验收范围"),
    ("development", "业务系统开发", "接手研发任务，等待绑定仓库的实际提交"),
    ("review", "研发", "核对已登记提交的仓库和变更范围"),
    ("test", "测试", "从固定提交的独立快照运行仓库预设测试"),
)


def queue_metrics(runs):
    clock = time()
    waiting = delayed = 0
    for run in runs:
        flow = run["workflow"]
        if flow["status"] != "active":
            continue
        pending = next(((i, step) for i, step in enumerate(flow["stages"]) if step["status"] != "completed"), None)
        if pending is None:
            continue
        index, step = pending
        lease = step.get("lease") or {}
        if lease.get("until", 0) > clock:
            continue
        recovery = step.get("recovery") or {}
        if step["status"] not in {"queued", "waiting_retry", "waiting_executor"} and recovery.get("state") != "recovering":
            continue
        previous = flow["stages"][index - 1].get("completed_at") if index else None
        since = step.get("queued_at") or recovery.get("at") or previous or flow.get("started_at")
        waiting += 1
        if isinstance(since, str):
            try:
                delayed += clock - datetime.fromisoformat(since).timestamp() >= QUEUED_WARNING_SECONDS
            except (ValueError, OverflowError, OSError):
                pass
    return {"waiting": waiting, "delayed": delayed, "delay_seconds": QUEUED_WARNING_SECONDS}


def configure_employees(state, actor):
    roles = {employee["role"] for employee in state["agents"]}
    added = [dict(employee) for employee in DEFAULT_EMPLOYEES if employee["role"] not in roles]
    state["agents"].extend(added)
    if added:
        activity(state, "岗位小队已配置", "、".join(employee["role"] for employee in added), actor=actor)
    return state["agents"]


def _stages(definition):
    return [{**step, "status": "queued"} for step in definition]


def start(run, state, actor, development=None, *, test_deploy=False, template=None, repair_authority=None):
    if run.get("workflow"):
        return public(run["workflow"])
    definition = [{"id": key, "role": role, "title": title} for key, role, title in STAGES]
    workflow = {"id": "WF-" + uuid4().hex, "version": 1, "round": 1, "status": "active",
                "definition": definition, "stages": _stages(definition), "history": [], "code_revision": None,
                "started_by": actor.identity, "started_at": now()}
    if repair_authority:
        workflow["initiator"] = repair_authority
    business_gates.freeze(state, run)
    quality_gates.freeze(state, run)
    if "quality_policy" in run:
        workflow["quality_authority"] = repair_authority
    if template:
        workflow["template"] = template_improvements.scoped_snapshot(template, access.repositories(run))
    if development:
        workflow["development"] = development
        if development.get("remote_pr") or (run.get("iteration_plan") or {}).get("reuse"):
            workflow["remote_authority"] = repair_authority
        if repair_authority and development.get("repositories") and development["model"].get("transport") == "managed-qwen":
            workflow.update(repair_authority=repair_authority, repairs=[],
                            repair_skill=repair_skills.snapshot(state, access.project_for_run(state, run)))
    if test_deploy:
        workflow["deploy_to_test"] = True
    # Recovered projects have no inherited assignments. Never queue work that
    # could spring to life on a future grant without a new operator request.
    if state.get("recovery") and state["recovery"]["project"] == access.project_for_run(state, run):
        pending = {**run, "workflow": workflow}
        missing = [step["role"] for step in definition if not _eligible(state, pending, step)]
        if missing:
            raise PlatformError("恢复项目需先重新授权以下岗位：" + "、".join(missing), 403)
    run["workflow"] = workflow
    _reset_validation(run)
    activity(state, "原生岗位接力已启用", f"{run['id']} · 需求 v{run['version']}", run["key"], actor=actor)
    delivery_trace.operation(state, run, actor, "start_workflow")
    return public(workflow)


def _precheck_retry_available(flow, step):
    development = flow.get("development") or {}
    return (flow["status"] == "blocked" and step["id"] == "development" and step["status"] == "failed"
            and step.get("recovery", {}).get("state") != "attention"
            and not (step.get("publication") or flow.get("repairs") or development.get("repositories")
                     or development.get("remote_pr"))
            and development.get("model", {}).get("transport") == "managed-qwen" and bool(step.get("precheck_failure")))


def retry(run, state, actor, development=None, *, checkpoint=None, use_precheck_feedback=False,
          precheck_request=None, precheck_authority=None, precheck_skill=None, guidance_sha256=None):
    workflow = run.get("workflow")
    if not workflow or workflow["status"] != "blocked":
        raise PlatformError("请在自动接力阻塞时重试")
    if any(project_patch.is_rpc(repair) for repair in workflow.get("repairs", ())):
        raise PlatformError("跨服务返修已用完一次授权，请重新核对协同计划", 409)
    if quality_gates.failure(state, run):
        raise PlatformError("质量门禁失败须在人工复核后按原授权重新开发", 409)
    if workflow.get("quality_retry") and (development or checkpoint or use_precheck_feedback):
        raise PlatformError("质量门禁重试须沿用原模型和仓库文件授权", 409)
    step = next(stage for stage in workflow["stages"] if stage["status"] == "failed")
    if type(use_precheck_feedback) is not bool:
        raise PlatformError("预检回执重试选项无效", 400)
    if native_recovery.invalidated(workflow):
        raise PlatformError(RECOVERY_AUTHORIZATION_CHANGED, 403)
    if native_recovery.attention(workflow):
        if actor.role != "owner":
            raise PlatformError("仅负责人可接管中断的岗位", 403)
        if development or checkpoint or use_precheck_feedback or precheck_request:
            raise PlatformError("接管须沿用本轮原授权和固定交付证据", 409)
        _retry_repair(workflow, step, development)
        native_recovery.manual(state, run, step, actor, guidance_sha256=guidance_sha256)
        return public(workflow)
    if guidance_sha256 is not None:
        raise PlatformError("当前岗位没有待确认的接管指引", 409)
    if use_precheck_feedback:
        if development or checkpoint or not precheck_authority or not _precheck_retry_available(workflow, step):
            raise PlatformError("预检回执重试须沿用当前单仓的本机 Qwen、固定基线和文件授权", 409)
        feedback = step["precheck_failure"]
        if precheck_request != feedback["request"]:
            raise PlatformError("预检回执已更新，请核对当前失败后重新发起", 409)
        frozen = deepcopy(feedback)
        if details := precheck_diagnostics.from_receipt(step.get("receipt"), feedback, workflow["development"]["paths"]):
            frozen["case_details"] = details
        step["resume_precheck"] = {"feedback": frozen, "authority": precheck_authority}
        if precheck_skill:
            step["resume_precheck"]["skill"] = deepcopy(precheck_skill)
    else:
        step.pop("resume_precheck", None)
    _retry_repair(workflow, step, development)
    if step["id"] == "test":
        _reset_validation(run)
    else:
        attempt = {"detail": step["detail"], "ended_at": step.get("completed_at"),
                   "receipt": step.pop("receipt", None)}
        if step["id"] == "development":
            attempt["configuration"] = workflow["development"]
            if development:
                if step.get("publication"):
                    raise PlatformError("已有通过检查的固定候选，须按同一组提交恢复登记")
                workflow["development"] = development
        else:
            _reset_validation(run)
            run.pop("integration_review", None)
        step.setdefault("attempts", []).append(attempt)
    step.pop("completed_at", None)
    step.pop("ci_read_failures", None)
    step.pop("model_checkpoint", None)
    step.pop("resume_model_checkpoint", None)
    step.update(status="waiting_retry", detail="已请求岗位重试", queued_at=now())
    workflow["status"] = "active"
    activity(state, "岗位重试已排队", f"{run['id']} · {step['role']}", run["key"], actor=actor)
    operation = "switch_model" if checkpoint else "retry_workflow"
    if use_precheck_feedback:
        operation = "retry_precheck_feedback"
    delivery_trace.operation(state, run, actor, operation,
                             stage=step["id"], checkpoint=checkpoint)
    return public(workflow)


def _retry_repair(workflow, step, development):
    if repairs := workflow.get("repairs"):
        repair = repairs[-1]
        if development or not repair.get("retryable"):
            raise PlatformError("联调修复必须沿用仍有效的模型和文件授权", 403)
        repair.update(status="queued" if step["id"] == "development" else "rechecking", retryable=False)
        repair.pop("error", None)
        repair.pop("completed_at", None)


def switch_model(db, state, run, actor, payload, development):
    flow = run.get("workflow") or {}
    step = next((row for row in flow.get("stages", ()) if row["id"] == "development"), {})
    checkpoint = step.get("model_checkpoint")
    if (flow.get("status") != "blocked" or native_recovery.attention(flow) or native_recovery.invalidated(flow)
            or step.get("status") != "failed" or step.get("publication")
            or not checkpoint or checkpoint["id"] != payload.get("checkpoint") or flow.get("repairs")):
        raise PlatformError("该模型检查点不可继续，请刷新交付记录", 409)
    if payload.keys() - {"run", "checkpoint", "development_model"}:
        raise PlatformError("接棒必须沿用已冻结的仓库、文件及发布范围", 400)
    if not checkpoint_authorized(db, state, run, step) or not remote_authorized(db, state, run):
        raise PlatformError("原开发授权已变化，不能从旧检查点继续", 403)
    identifier = payload.get("development_model")
    model = development.models.get(identifier) if isinstance(identifier, str) else None
    if (not is_local(model) or model.get("runtime") != "managed-qwen"
            or state["workspace"] not in model["workspaces"]):
        raise PlatformError("请选择当前空间授权的受管本机模型", 403)
    previous = flow["development"]
    configuration = {**previous, "model": model_descriptor(model)}
    development.check_current_scope(state["workspace"], run["tasks"], configuration)
    if previous.get("remote_pr") and previous["remote_pr"] != remote_pr.plan(development.tracked, state["workspace"], run["tasks"]):
        raise PlatformError("远程 PR 或 CI 冻结配置已变化", 409)
    model_approvals.require(db, state, run, configuration, development.models)
    retry(run, state, actor, configuration, checkpoint=checkpoint["id"])
    step["model_checkpoint"] = {**checkpoint, "continuation_authority": access.subject(
        db, state, actor, access.project_for_run(state, run))}
    step["resume_model_checkpoint"] = True
    step.setdefault("model_handoffs", []).append({"checkpoint": checkpoint["id"], "at": now(),
        "from_model": previous["model"], "to_model": configuration["model"], "actor": actor.identity,
        "retained": checkpoint["retained"], "next_repository": checkpoint["next_repository"]})
    activity(state, "开发模型接棒已排队", f"{previous['model']['label']} → {model['label']}", run["key"], actor=actor)
    return public(flow)


def _reset_validation(run):
    run.pop("integration_validation", None)
    if run["validation"] is not None or "validation_error" in run:
        run["validation"] = None
        run.pop("validation_error", None)
        run["evidence_revision"] = run.get("evidence_revision", 0) + 1
        run["status"] = "tracked_ready"
        for task in run["tasks"]:
            task["status"] = "ready_for_tests"


def public(workflow):
    def without_leases(stages):
        public_stages = []
        for step in stages:
            row = {key: value for key, value in step.items()
                   if key not in {"lease", "lock_retry_at", "publication", "model_checkpoint", "resume_model_checkpoint",
                                  "precheck_failure", "resume_precheck", "precheck_recovery"}}
            if _precheck_retry_available(workflow, step):
                row["precheck_retry_available"] = True
                row["precheck_retry_request"] = step["precheck_failure"]["request"]
            if step.get("publication"):
                row["publication_pending"] = True
            if checkpoint := step.get("model_checkpoint"):
                row["model_checkpoint"] = {key: checkpoint[key] for key in ("id", "retained", "next_repository", "created_at")}
            public_stages.append(row)
        return public_stages

    result = {key: value for key, value in workflow.items()
              if key not in {assistance.RECORDS, assistance_ledger.KEY, "initiator", "committer", "repair_authority", "remote_authority", "remote_employee", "repairs",
                             "quality_authority", "quality_source", "quality_retry"}}
    if "repairs" in workflow:
        result["repairs"] = [{key: value for key, value in row.items() if key != "authorization"}
                             for row in workflow["repairs"]]
    return {**result, "stages": without_leases(workflow["stages"]),
            "history": [{**old, "stages": without_leases(old["stages"])} for old in workflow["history"]]}


def archive(run):
    if run.get("workflow"):
        workflow = run["workflow"]
        workflow["status"] = "superseded"
        if repair := _active_repair(workflow):
            repair.update(status="failed", retryable=False, error="原需求版本已归档", completed_at=now())
        for step in workflow["stages"]:
            if step["status"] != "completed":
                step.pop("lease", None)
                step["status"] = "superseded"
                native_recovery.mark(step, "stopped")


def _new_round(workflow):
    stages = workflow["stages"]
    for step in stages:
        if (step.pop("lease", None) or (workflow["status"] == "active"
                and step.get("recovery", {}).get("state") in {"recovering", "manual"})):
            step["status"] = "superseded"
            native_recovery.mark(step, "stopped")
    outcome = "superseded" if workflow["status"] == "active" else workflow["status"]
    workflow["history"].append({"round": workflow["round"], "status": outcome, "stages": stages})
    workflow.update(round=workflow["round"] + 1, status="active", stages=_stages(workflow["definition"]), code_revision=None)
    workflow.pop(assistance_ledger.KEY, None)
    if not any(r["stage"] == "product" for r in workflow.get(assistance.RECORDS, ())):
        workflow["stages"][0] = deepcopy(stages[0])


def _active_repair(flow):
    repairs = flow.get("repairs", [])
    if repairs and repairs[-1]["status"] in {"queued", "developing", "rechecking"}:
        return repairs[-1]


def _repair_authorized(db, state, run, repair):
    project = access.project_for_run(state, run)
    repos = access.repositories(run)
    expected = repair.get("fixed_group", repair["prior_group"])
    current = run.get("commit_group")
    if project_patch.is_rpc(repair):
        if not project_patch.bound(db, state, run, repair["failure"]):
            return False
        current = manual_completion._registered_group(state, run)
    return (current == expected
            and access.execution_allowed(db, state, run["workflow"]["repair_authority"], project,
                                         repos=repos, write_repos=repos)
            and access.execution_allowed(db, state, repair["authorization"], project, repos=repos, write_repos=repos))


def require_initiator(db, state, run):
    if not release_access.delivery_authorized(db, state, run):
        raise PlatformError("发起人或开发岗授权已变化，旧任务已停止", 403)


def remote_authorized(db, state, run):
    if not release_access.delivery_authorized(db, state, run):
        return False
    flow = run["workflow"]
    if not ((flow.get("development") or {}).get("remote_pr") or (run.get("iteration_plan") or {}).get("reuse")):
        return True
    project, repos = access.project_for_run(state, run), access.repositories(run)
    author = flow.get("remote_authority")
    employee = flow.get("remote_employee")
    return bool(author and access.execution_allowed(db, state, author, project, repos=repos, write_repos=repos)
                and (not employee or access.execution_allowed(db, state, employee, project, repos=repos, write_repos=repos)))


def _actor(employee, workspace):
    return Actor(employee["name"], workspace, "editor", employee["id"])


def _stage_allowed(state, run, step, employee):
    if not employee or employee["role"] != step["role"]:
        return False
    repos = access.repositories(run)
    scope = {"environment": "test", "permission": "test"} if step["id"] == "test" else {}
    if step["id"] == "development" and run["workflow"].get("development"):
        scope["write_repos"] = repos
    return access.employee_allowed(state, employee, access.project_for_run(state, run), repos=repos, **scope)


def _eligible(state, run, step):
    for employee in state["agents"]:
        if _stage_allowed(state, run, step, employee):
            return {"id": access.employee_id(employee), "name": employee["name"], "role": employee["role"]}
    return None


def _assignment_authorized(state, run, step, authorization):
    assignee = step.get("assignee")
    return bool(authorization and _stage_allowed(state, run, step, assignee)
                and authorization.get("employee") == assignee["id"]
                and authorization.get("access_generation") == access.grant_generation(
                    state, access.project_for_run(state, run), "employee", assignee["id"]))


def checkpoint_authorized(db, state, run, step):
    checkpoint = step.get("model_checkpoint")
    if not checkpoint:
        return True
    flow = run["workflow"]
    project, repos = access.project_for_run(state, run), access.repositories(run)
    people = [flow["repair_authority"]]
    if authority := checkpoint.get("continuation_authority"):
        people.append(authority)
    return (checkpoint["round"] == flow["round"] and checkpoint["evidence_revision"] == run.get("evidence_revision", 0)
            and _assignment_authorized(state, run, step, checkpoint["authorization"])
            and all(access.execution_allowed(db, state, person, project, repos=repos, write_repos=repos)
                    for person in people))


def _precheck_authorized(db, state, run, step):
    if not (retry := step.get("resume_precheck")):
        return True
    project, repos = access.project_for_run(state, run), access.repositories(run)
    return access.execution_allowed(db, state, retry["authority"], project, repos=repos, write_repos=repos,
                                    environment="test")


@dataclass(frozen=True)
class StageJob:
    workspace: str
    run: str
    round: int
    lease: str
    evidence_revision: int
    snapshot: dict
    stage: str


class Dispatcher:
    def __init__(self, store, tracked, development, test_deployments=None, *, workers=1):
        self.store = store
        self.tracked = tracked
        self.development = development
        self.test_deployments = test_deployments
        self.workers = self._worker_count(workers)
        self.coordinator = None
        self._claim_lock = Lock()
        self._ready = Condition()
        self._generation = 0
        self._running = {}
        self._workspace_cursor = None
        self._draining = None
        self._client_assignments = {}
        self.clients = ()

    def generation(self):
        with self._ready:
            return self._generation

    def notify_work(self):
        # Signal only after commit. A wakeup is never authority to execute a job.
        with self._ready:
            self._generation += 1
            self._ready.notify_all()

    def wait_for_work(self, observed, timeout=0.4):
        # A signal between an empty claim and this wait must not be lost.
        # Keep polling for external maintenance, CI deadlines and expired leases.
        with self._ready:
            return self._ready.wait_for(lambda: self._generation != observed, timeout)

    def capacity(self, *, paused=()):
        result = {"workers": self.workers, "local_model_slots": 1}
        if self.clients:
            result.update(mode="process", clients={"configured": len(self.clients),
                                                    "online": sum(client.online for client in self.clients)})
            paused_count = sum(getattr(client, "identifier", None) in paused for client in self.clients)
            if paused_count:
                result["maintenance"] = {"paused": paused_count,
                                         "accepting": sum(client.online and getattr(client, "identifier", None) not in paused
                                                          for client in self.clients)}
            watchdogs = [values for client in self.clients if (values := getattr(client, "watchdog", None))]
            if watchdogs:
                result["watchdog"] = {"idle_seconds": min(row["idle_seconds"] for row in watchdogs),
                                      "job_seconds": min(row["job_seconds"] for row in watchdogs),
                                      "stalls": sum(row["stalls"] for row in watchdogs),
                                      "last_stall_at": max((row["last_stall_at"] for row in watchdogs if row["last_stall_at"]),
                                                           default=None)}
        return result

    def close_clients(self):
        for client in self.clients:
            client.close()

    def visible_dispatch(self, state, runs, *, paused=()):
        """Project process state without disclosing work in inaccessible scopes."""
        visible = {run["key"]: run for run in runs}
        assignments = self._client_assignments
        slots = []
        for client in self.clients:
            if not (identifier := getattr(client, "identifier", None)):
                continue
            maintenance = identifier in paused
            row = {"id": identifier, "status": "paused" if maintenance else "online" if client.online else "offline"}
            job = assignments.get(identifier)
            if (client.online and job and job.workspace == state["workspace"]
                    and job.run in visible and self._leased_run(state, job)):
                row.update(status="draining" if maintenance else "working", run=job.run, stage=job.stage)
            slots.append(row)
        result = {"client_slots": slots} if slots else {}
        if held := self._draining:
            workspace, key, stage = held
            flow = (visible.get(key) or {}).get("workflow", {})
            step = next((row for row in flow.get("stages", ()) if row["status"] != "completed"), {})
            if workspace == state["workspace"] and flow.get("status") == "active" and step.get("id") == stage:
                result["draining"] = {"run": key, "stage": stage}
        return result

    @staticmethod
    def _worker_count(workers):
        if type(workers) is not int or not 1 <= workers <= MAX_DISPATCH_WORKERS:
            raise ValueError(f"岗位执行槽须为 1 至 {MAX_DISPATCH_WORKERS} 的整数")
        return workers

    def _runtime_key(self, configuration):
        model = self.development.models.get(configuration["model"]["id"], {})
        if model.get("runtime") == "managed-qwen":
            # The catalog has already canonicalized this private runtime directory.
            return model.get("runtime_dir")

    @staticmethod
    def _exclusive_development(configuration):
        # External sends and Git publication hold the SQLite write transaction during authorization.
        return bool(configuration.get("remote_pr") or configuration["model"].get("provider") == "chat")

    def advance(self, *, running=(), busy_runtimes=(), executor=None):
        """Persist a state change before handing off execution to a worker."""
        with self.store.transaction() as db:
            if executor and dispatch_maintenance.paused(db, executor["id"]):
                return False, None
            reserved = self._draining
            for state, run in self._dispatch_order(db, reserved):
                workspace = state["workspace"]
                if (run["status"] == "superseded" or not run.get("workflow")
                        or (workspace, run["key"]) in running):
                    continue
                changed, job = self._advance_run(db, state, run, busy_runtimes, bool(running))
                if job is _DRAIN_REQUIRED:
                    self._draining = workspace, run["key"], "development"
                    return False, None
                if changed:
                    if job is not None:
                        step = self._job_step(run, job)
                        if executor:
                            step["executor"] = executor
                        else:
                            step.pop("executor", None)
                    self.store.save(db, workspace, state)
                    self._workspace_cursor = workspace
                    self._draining = None
                    return changed, job
            self._draining = None
        return False, None

    def _dispatch_order(self, db, reserved):
        workspaces = self.store.workspaces(db)
        if self._workspace_cursor in workspaces:
            offset = workspaces.index(self._workspace_cursor) + 1
            workspaces = workspaces[offset:] + workspaces[:offset]
        preferred_state = None
        preferred = reserved[:2] if reserved else None
        if preferred and preferred[0] in workspaces:
            preferred_state = self.store.load(db, preferred[0])
            if run := preferred_state["runs"].get(preferred[1]):
                yield preferred_state, run
        for workspace in workspaces:
            state = preferred_state if preferred_state and preferred[0] == workspace else self.store.load(db, workspace)
            for key, run in state["runs"].items():
                if (workspace, key) != preferred:
                    yield state, run

    def _advance_run(self, db, state, run, busy_runtimes, has_running):
        flow = run["workflow"]
        parked = assistance.guard(db, state, run)
        if parked is not None:
            return parked
        repair = _active_repair(flow)
        if flow["status"] == "active" and not remote_authorized(db, state, run):
            step = next(step for step in flow["stages"] if step["status"] != "completed")
            publication = step.pop("publication", None)
            if publication:
                self.tracked.discard_unpublished(state["workspace"], run, publication)
                native_recovery.invalidate(step)
            step.pop("lease", None)
            if flow.get("remote_authority"):
                flow["remote_authorization_expired"] = True
                detail = ("版本迁移授权已变化，旧任务已停止" if (run.get("iteration_plan") or {}).get("reuse")
                          else "远程交付授权已变化，旧任务已停止")
            elif not _precheck_authorized(db, state, run, step):
                step.pop("resume_precheck", None)
                detail = PRECHECK_AUTHORIZATION_CHANGED
            else:
                detail = "发起人或开发岗授权已变化，旧任务已停止"
            if repair:
                repair.update(status="failed", error=detail, retryable=False, completed_at=now())
            self._block(state, run, step, detail,
                        Actor("岗位调度器", state["workspace"], "editor", principal="native-dispatcher"))
            return True, None
        if repair and not _repair_authorized(db, state, run, repair):
            step = next(step for step in flow["stages"] if step["status"] != "completed")
            publication = step.pop("publication", None)
            if publication:
                self.tracked.discard_unpublished(state["workspace"], run, publication)
                native_recovery.invalidate(step)
            step.pop("lease", None)
            detail = "联调修复的项目权限或固定提交组已变化，已停止旧任务"
            repair.update(status="failed", error=detail, retryable=False, completed_at=now())
            actor = Actor("岗位调度器", state["workspace"], "editor", principal="native-dispatcher")
            self._block(state, run, step, detail, actor)
            return True, None
        for step in flow["stages"]:
            publication = step.get("publication")
            if not publication:
                continue
            try:
                self.require_recovery_scope(db, state, run, step)
            except PlatformError:
                self.tracked.discard_unpublished(state["workspace"], run, publication)
                step.pop("publication")
                step.pop("lease", None)
                if native_recovery.invalidate(step):
                    if repair:
                        repair.update(status="failed", retryable=False, error=RECOVERY_AUTHORIZATION_CHANGED, completed_at=now())
                    self._block(state, run, step, RECOVERY_AUTHORIZATION_CHANGED,
                                Actor("岗位调度器", state["workspace"], "editor", principal="native-dispatcher"))
                activity(state, "已撤销待登记的候选提交", run["id"], run["key"])
                return True, None
        current_code = run.get("code_revision", 0)
        if flow["code_revision"] is not None and flow["code_revision"] != current_code:
            _new_round(flow)
            activity(state, "提交变化后重新接力", f"{run['id']} · 第 {flow['round']} 轮", run["key"])
            return True, None
        if flow["status"] != "active":
            return False, None

        index, step = next((i, step) for i, step in enumerate(flow["stages"]) if step["status"] != "completed")
        try:
            quality_gates.require_retry(db, state, run)
            self._require_precheck(db, state, run, step)
        except PlatformError as failure:
            step.pop("lease", None)
            step.pop("resume_precheck", None)
            self._block(state, run, step, str(failure),
                        Actor("岗位调度器", state["workspace"], "editor", principal="native-dispatcher"))
            return True, None
        if step.get("resume_model_checkpoint") and not checkpoint_authorized(db, state, run, step):
            step.pop("lease", None)
            self._block(state, run, step, "模型接棒的原授权已变化，已停止开发任务",
                        Actor("岗位调度器", state["workspace"], "editor", principal="native-dispatcher"))
            return True, None
        status = step["status"]
        if status == "waiting_ci" and step.get("retry_at", 0) > time():
            return False, None
        lease = step.get("lease")
        assigned = _assignment_authorized(state, run, step, lease)
        if (assigned and lease["until"] > time()) or step.get("lock_retry_at", 0) > time():
            return False, None
        assignee = step.get("assignee")
        assigned_to_employee = _stage_allowed(state, run, step, assignee)
        employee = assignee if assigned_to_employee else (
            {key: repair["authorization"][key] for key in ("id", "name", "role")}
            if repair and step["id"] == "development" else _eligible(state, run, step))
        if flow.get("quality_retry") and step["id"] == "development":
            original = flow["quality_source"]["employee"]
            employee = {key: original[key] for key in ("id", "name", "role")}
            assigned_to_employee = assigned_to_employee and assignee["id"] == employee["id"]
        if step["id"] == "development" and (configuration := flow.get("development")):
            if has_running and employee and self._exclusive_development(configuration):
                try:
                    self.require_recovery_scope(db, state, run, step)
                except PlatformError as failure:
                    step.pop("lease", None)
                    if repair:
                        repair.update(status="failed", error=str(failure), retryable=False, completed_at=now())
                    self._block(state, run, step, str(failure), _actor(employee, state["workspace"]))
                    return True, None
                return False, _DRAIN_REQUIRED
            # Keep another developer from waiting in the same Qwen runtime's response timeout.
            if busy_runtimes and not step.get("publication") and self._runtime_key(configuration) in busy_runtimes:
                return False, None
        if assigned and not self._recover_interruption(db, state, run, step, "lease_expired"):
            return True, None
        step.pop("lease", None)
        reassigned = False
        if not assigned_to_employee:
            if employee is None:
                if status != "waiting_employee":
                    for field in ("assignee", "handoff", "accepted_at"):
                        step.pop(field, None)
                    step.update(status="waiting_employee", detail="等待具备当前项目、仓库及所需环境权限的同岗位 AI 员工")
                    native_recovery.mark(step, "stopped")
                    return True, None
                return False, None
            self._accept(state, run, index, step, employee)
            reassigned = True

        if assistance.pause(db, state, run, step, _actor(employee, state["workspace"])):
            return True, None
        if status == "waiting_evidence":
            completed, job = self._complete_development(state, run, step)
            return completed or reassigned, job

        if step["id"] == "product":
            req = state["requirements"][run["requirement"]]
            revision = next(item for item in req["revisions"] if item["number"] == run["version"])
            self._complete(state, run, step, f"已冻结 {req['id']} v{run['version']}，关联 {len(revision['sections'])} 个需求章节")
            return True, None
        if step["id"] == "development":
            if flow.get("development"):
                return True, self._lease(state, run, step)
            step.update(status="waiting_evidence", detail="等待开发执行端提交并登记 Git 证据")
            return True, None
        if step["id"] == "review":
            if run.get("commit_group") or (flow.get("development") or {}).get("remote_pr"):
                return True, self._lease(state, run, step)
            files = sum(task["change"]["file_count"] for task in run["tasks"])
            self._complete(state, run, step, f"已核对 {len(run['tasks'])} 个仓库的基线和提交，变更 {files} 个文件")
            return True, None
        return True, self._lease(state, run, step)

    @staticmethod
    def _accept(state, run, index, step, employee):
        workspace = state["workspace"]
        flow = run["workflow"]
        sender = Actor("岗位调度器", workspace, "editor", principal="native-dispatcher")
        repair = _active_repair(flow) if step["id"] == "development" else None
        if index:
            previous = flow["stages"][index - 1]
            if repair:
                previous = next(item for item in flow["history"][-1]["stages"] if item["id"] == repair["stage"])
            prior = previous.get("assignee")
            if _stage_allowed(state, run, previous, prior):
                sender = _actor(prior, workspace)
        next_step = ("依据固定联调失败回执修复原需求并重新提交" if repair else
                     templates.handoff_guidance(flow.get("template"), step["id"], step["title"]))
        packet = handoff.prepare_handoff(state, run, {"target_role": step["role"], "next_step": next_step}, sender)
        receiver = _actor(employee, workspace)
        handoff.accept_handoff(state, run, {"handoff": packet["id"]}, receiver)
        step.update(assignee=employee, handoff=packet["id"], accepted_at=now())
        activity(state, "AI 员工自动接单", f"{employee['name']} · {step['role']}", run["key"], actor=receiver)

    def _complete_development(self, state, run, step):
        if not all(task["change"] for task in run["tasks"]):
            return False, None
        run["workflow"]["code_revision"] = run.get("code_revision", 0)
        self._complete(state, run, step, f"已登记开发执行端的 {len(run['tasks'])} 个 Git 提交")
        return True, None

    @staticmethod
    def _complete(state, run, step, detail):
        step.update(status="completed", detail=detail, completed_at=now())
        native_recovery.mark(step, "completed")
        activity(state, "岗位阶段已完成", f"{step['role']} · {detail}",
                 run["key"], actor=_actor(step["assignee"], state["workspace"]))

    @staticmethod
    def _lease(state, run, step):
        token = uuid4().hex
        stage = step["id"]
        running, detail = {
            "review": ("integrating", "研发岗正在联调固定提交组"),
            "test": ("testing", "正在执行固定提交测试"),
            "development": ("developing", "正在调用真实模型并检查代码"),
        }[stage]
        if step.get("publication"):
            running, detail = "publishing", "正在登记已通过检查的固定候选"
        employee = step["assignee"]["id"]
        generation = access.grant_generation(state, access.project_for_run(state, run), "employee", employee)
        lease = {"token": token, "until": time() + LEASE_SECONDS, "employee": employee, "access_generation": generation}
        flow = run["workflow"]
        if stage == "development" and flow.get("remote_authority"):
            flow.setdefault("remote_employee", {"id": employee, "generation": generation, "kind": "employee"})
        step.pop("retry_at", None)
        step.pop("lock_retry_at", None)
        step.pop("queued_at", None)
        step.update(status=running, detail=detail, lease=lease)
        snapshot = {"key": run["key"], "tasks": deepcopy(run["tasks"])}
        if "release_policy" in run:
            snapshot.update(release_policy=deepcopy(run["release_policy"]), release_round=flow["round"],
                            release_stage=step["id"])
        if (run.get("iteration_plan") or {}).get("reuse"):
            snapshot["iteration_plan"] = deepcopy(run["iteration_plan"])
        if business_gates.POLICY in run:
            snapshot[business_gates.POLICY] = deepcopy(run[business_gates.POLICY])
            if stage == "test" and (digest := assistance.proof(run, partial=True)):
                snapshot["assistance_sha256"] = digest
                if assistance_ledger.current(run):
                    snapshot["resume_business"] = True
        if "quality_policy" in run:
            snapshot["quality_policy"] = run["quality_policy"]
        if (flow.get("development") or {}).get("remote_pr"):
            snapshot["remote_pr"] = deepcopy(flow["development"]["remote_pr"])
            snapshot["remote_delivery"] = deepcopy(run.get("remote_delivery"))
            snapshot["known_ci"] = deepcopy(improvement_events.known_ci(state, run))
        if run.get("commit_group"):
            development = run["workflow"]["development"]
            snapshot.update(commit_group=deepcopy(run["commit_group"]), integration=deepcopy(development["integration"]),
                            repositories=deepcopy(development["repositories"]))
        if stage == "development":
            snapshot.update(key=run["key"], requirement=requirement_design.delivery_requirement(state, run),
                            development=deepcopy(run["workflow"]["development"]))
            from . import assistance_memory, rule_code
            if rules := list(assistance_memory.development_rules(state, run)):
                snapshot["verified_decisions"] = rules
            if findings := rule_code.repairs(state, run):
                snapshot["rule_repairs"] = findings
            if feedback := quality_gates.feedback(run):
                snapshot["requirement"]["quality_gate_feedback"] = feedback
                if skill := flow["quality_retry"].get("skill"):
                    snapshot["quality_gate_skill"] = deepcopy(skill)
                    if skill["strategy"] == managed_development.QUALITY_STRATEGY_V2:
                        snapshot["quality_gate_skill_notes"] = managed_development.approved_quality_notes(
                            run.get("requirement_design"))
            if run.get("knowledge_snapshot"):
                snapshot["knowledge_snapshot"] = deepcopy(run["knowledge_snapshot"])
            if retry := step.get("resume_precheck"):
                snapshot["precheck_feedback"] = deepcopy(retry["feedback"])
                if skill := retry.get("skill"):
                    snapshot["precheck_skill"] = deepcopy(skill)
            if repair := _active_repair(run["workflow"]):
                if (repair["failure"].get("failure_kind") != "business" and run.get("quality_policy")
                        and not flow.get("quality_retry") and not flow.get("remote_authority")
                        and (flow.get("repair_skill") or {}).get("strategy") in {repair_skills.BASELINE, repair_skills.FIELD}
                        and run.get("requirement_design") and not run.get("knowledge_snapshot")):
                    snapshot["record_fields"] = record_fields.targets(run["requirement_design"])
                repair["status"] = "developing"
                if not step.get("publication"):
                    kind = "业务验收" if repair["failure"].get("failure_kind") == "business" else "联调"
                    step["detail"] = f"本机 Qwen 正在执行第 {repair['number']} 次{kind}修复"
                snapshot["repair"] = deepcopy({key: value for key, value in repair.items() if key != "authorization"})
            if step.get("publication"):
                snapshot["publication"] = deepcopy({key: value for key, value in step["publication"].items()
                                                     if key != "authorization"})
            elif step.get("resume_model_checkpoint"):
                snapshot["model_checkpoint"] = deepcopy(step["model_checkpoint"])
        return StageJob(state["workspace"], run["key"], run["workflow"]["round"], token,
                        run.get("evidence_revision", 0), snapshot, stage)

    @staticmethod
    def _job_step(run, job):
        return next(step for step in run["workflow"]["stages"] if step["id"] == job.stage)

    @staticmethod
    def _leased_run(state, job, *, allow_expired=False):
        if not state:
            return None
        run = state["runs"].get(job.run)
        if not run or run["status"] == "superseded":
            return None
        workflow = run["workflow"]
        stage = Dispatcher._job_step(run, job)
        lease = stage.get("lease")
        if (workflow["status"] != "active" or workflow["round"] != job.round
                or run.get("evidence_revision", 0) != job.evidence_revision
                or (job.stage == "development" and not project_patch.matches_lease(workflow, job.snapshot))
                or managed_bindings(run.get("tasks", ())) != managed_bindings(job.snapshot.get("tasks", ()))
                or run.get(business_gates.POLICY) != job.snapshot.get(business_gates.POLICY)
                or not business_gates.valid_policy(state, run)
                or run.get("quality_policy") != job.snapshot.get("quality_policy")
                or run.get("release_policy") != job.snapshot.get("release_policy")
                or (job.snapshot.get("iteration_plan") and job.snapshot["iteration_plan"] != run.get("iteration_plan"))
                or ((run.get("quality_policy") or business_gates.POLICY in run) and job.stage == "test"
                    and run.get("commit_group") != job.snapshot.get("commit_group"))
                or not lease or lease["token"] != job.lease or (not allow_expired and lease["until"] <= time())
                or not _assignment_authorized(state, run, stage, lease)):
            return None
        return run

    def _leased_execution(self, db, state, job, *, allow_expired=False):
        run = self._leased_run(state, job, allow_expired=allow_expired)
        if (run is None or not remote_authorized(db, state, run) or not quality_gates.retry_authorized(db, state, run)
                or not assistance.authorize_job(db, state, run, job)):
            return None
        if (repair := _active_repair(run["workflow"])) and not _repair_authorized(db, state, run, repair):
            return None
        step = self._job_step(run, job)
        try:
            self._require_precheck(db, state, run, step)
        except PlatformError:
            return None
        if step.get("resume_model_checkpoint") and not checkpoint_authorized(db, state, run, step):
            return None
        return run

    def _renew(self, job):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None:
                return False
            step = self._job_step(run, job)
            step["lease"]["until"] = time() + LEASE_SECONDS
            self.store.save(db, job.workspace, state)
            return True

    def _recover_interruption(self, db, state, run, step, reason):
        step.pop("lease", None)
        employee = _actor(step["assignee"], state["workspace"])
        try:
            self.require_recovery_scope(db, state, run, step)
        except PlatformError as failure:
            detail = str(failure)
            if publication := step.pop("publication", None):
                self.tracked.discard_unpublished(state["workspace"], run, publication)
                if native_recovery.invalidate(step):
                    detail = RECOVERY_AUTHORIZATION_CHANGED
            self._block(state, run, step, detail, employee)
            return False
        if native_recovery.interrupted(state, run, step, employee, reason):
            step["detail"] = "岗位执行中断，已按原授权和固定证据安排恢复"
            return True
        detail = "岗位执行多次中断，等待负责人按原授权和固定证据接管"
        if repair := _active_repair(run["workflow"]):
            repair.update(status="failed", error=detail, retryable=True, completed_at=now())
        self._block(state, run, step, detail, employee)
        return False

    def _record_interruption(self, job, *, reason="executor_interrupted"):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            # A retired process may have stopped renewing, but the original token and grants still gate recovery.
            if run := self._leased_execution(db, state, job, allow_expired=reason == "executor_stalled"):
                self._recover_interruption(db, state, run, self._job_step(run, job), reason)
                self.store.save(db, job.workspace, state)

    def _client_job_state(self, db, state, job):
        run = (state or {}).get("runs", {}).get(job.run)
        if not run or run["status"] == "superseded" or (run.get("workflow") or {}).get("round") != job.round:
            return "cancelled"
        lease = self._job_step(run, job).get("lease")
        if not lease:
            # A completed or deferred job can clear its lease before sending its pipe acknowledgement.
            return None
        if not self._leased_execution(db, state, job, allow_expired=True):
            return "cancelled"
        if job.stage == "development":
            try:
                self._model_authority(db, state, run)
            except PlatformError:
                return "cancelled"
        return "expired" if lease["until"] <= time() else None

    def _client_lease_state(self, job):
        try:
            with self.store.transaction(write=False) as db:
                db.execute("PRAGMA busy_timeout=0")
                state = self.store.load(db, job.workspace)
                return self._client_job_state(db, state, job)
        except OperationalError:
            LOGGER.debug("客户端租约巡检暂不可用", exc_info=True)
            return None

    def _client_lease_expired(self, job):
        return self._client_lease_state(job) == "expired"

    def _record_client_cancellation(self, job, executor):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = (state or {}).get("runs", {}).get(job.run)
            if not run:
                return
            # Do not clear a different worker's lease or advance the invalidated execution.
            if (run.get("workflow") or {}).get("round") == job.round:
                step = self._job_step(run, job)
                if (step.get("lease") or {}).get("token") == job.lease:
                    step.pop("lease")
            actor = Actor("岗位调度器", job.workspace, "editor", principal="native-dispatcher")
            delivery_trace.operation(state, run, actor, "native_client_cancelled", stage=job.stage,
                                     dispatch={"round": job.round, "executor": executor})
            self.store.save(db, job.workspace, state)

    def _defer_locked_job(self, job):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            if run := self._leased_run(state, job):
                step = self._job_step(run, job)
                step.pop("lease", None)
                step.update(status="waiting_executor", detail="等待旧执行进程释放当前交付的运行锁",
                            lock_retry_at=time() + LOCK_RECHECK_SECONDS)
                self.store.save(db, job.workspace, state)

    def _require_precheck(self, db, state, run, step):
        if not _precheck_authorized(db, state, run, step):
            raise PlatformError(PRECHECK_AUTHORIZATION_CHANGED, 403)
        if skill := (step.get("resume_precheck") or {}).get("skill"):
            precheck_skills.require_current(state, access.project_for_run(state, run), skill, self.development.precheck_manifest)

    def require_recovery_scope(self, db, state, run, step):
        self._require_precheck(db, state, run, step)
        if step["id"] == "development":
            self._model_authority(db, state, run)
            flow = run["workflow"]
            self.development.check_current_scope(state["workspace"], run["tasks"], flow["development"],
                                                 repair=bool(_active_repair(flow)))
        if publication := step.get("publication"):
            if not _assignment_authorized(state, run, step, publication.get("authorization")):
                raise PlatformError(RECOVERY_AUTHORIZATION_CHANGED, 403)

    def _model_authority(self, db, state, run):
        from . import rule_code
        rule_code.require_current(db, state, run)
        require_initiator(db, state, run)
        iteration.require_current(state, run)
        step = next(row for row in run["workflow"]["stages"] if row["id"] == "development")
        quality_gates.require_retry(db, state, run)
        self._require_precheck(db, state, run, step)
        if step.get("resume_model_checkpoint") and not checkpoint_authorized(db, state, run, step):
            raise PlatformError("模型接棒的原授权已变化，已停止开发任务", 403)
        repair = _active_repair(run["workflow"])
        if repair and not _repair_authorized(db, state, run, repair):
            raise PlatformError("联调修复的项目权限或固定提交组已变化，已停止旧任务", 403)
        return model_approvals.require(db, state, run, run["workflow"]["development"], self.development.models)

    @contextmanager
    def _model_send(self, job, repo, base, requirement, files):
        def check(db, state):
            run = self._leased_execution(db, state, job)
            if run is None:
                raise PlatformError("员工授权已变化，无法向外部模型发送源码")
            approval = self._model_authority(db, state, run)
            if approval is None:
                raise PlatformError("缺少外部模型源码范围审批")
            model_approvals.check_inputs(approval, repo, base, requirement, files)
            employee = _actor(self._job_step(run, job)["assignee"], job.workspace)
            return run["key"], f"{approval['id']} · {repo}", employee

        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            key, detail, employee = check(db, state)
            activity(state, "准备向批准的外部模型发送固定范围", detail, key, actor=employee)
            self.store.save(db, job.workspace, state)
        failure = None
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            key, detail, employee = check(db, state)
            try:
                yield
            except Exception as error:
                failure = error
            summary = "外部模型传输结果未确认" if failure else "已向批准的外部模型发送固定范围"
            activity(state, summary, detail, key, actor=employee)
            self.store.save(db, job.workspace, state)
        if failure is not None:
            raise failure

    @contextmanager
    def _candidate_write(self, job):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None:
                raise PlatformError("需求版本或员工授权已变化，无法写入候选提交")
            self._model_authority(db, state, run)
            yield

    def _save_publication(self, job, outcome):
        """Persist the ordered candidate receipts before any repository gets a ref."""
        if job.stage != "development" or not isinstance(outcome, dict) or outcome.get("error"):
            return True
        results = outcome.get("repositories", [outcome])
        remote = job.snapshot["development"].get("remote_pr")
        if (len(results) != len(job.snapshot["tasks"]) or (len(results) < 2 and not remote)
                or not all(row.get("commit") for row in results)):
            return True
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None:
                return False
            self._model_authority(db, state, run)
            self._check_repair_scope(state, run)
            if not release_evidence.matches_reuse(run.get("iteration_plan"), results):
                raise PlatformError("复用仓库与冻结提交不一致，已停止登记和推送", 409)
            step = self._job_step(run, job)
            authorization = {key: step["lease"][key] for key in ("employee", "access_generation")}
            publication = {"repositories": results, "authorization": authorization} if remote else {**outcome, "authorization": authorization}
            step.update(publication=publication, status="publishing", detail="正在登记已通过检查的固定候选")
            delivery_trace.models(state, run, _actor(step["assignee"], job.workspace), outcome)
            self.store.save(db, job.workspace, state)
        return True

    def finish(self, job, receipts=None, error=None, *, ci_observations=()):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_run(state, job)
            if (run is None or not remote_authorized(db, state, run) or not quality_gates.retry_authorized(db, state, run)
                    or not assistance.authorize_job(db, state, run, job)):
                return False
            workflow = run["workflow"]
            if (repair := _active_repair(workflow)) and not _repair_authorized(db, state, run, repair):
                return False
            step = self._job_step(run, job)
            lease = step.pop("lease")
            step.pop("ci_read_failures", None)
            employee = _actor(step["assignee"], job.workspace)
            if job.stage == "development":
                if step.get("resume_model_checkpoint") and not checkpoint_authorized(db, state, run, step):
                    return False
                try:
                    self._model_authority(db, state, run)
                    self._check_repair_scope(state, run)
                except PlatformError as failure:
                    publication = step.pop("publication", None)
                    if publication:
                        self.tracked.discard_unpublished(job.workspace, run, publication)
                        native_recovery.invalidate(step)
                    receipts, error = None, str(failure)
                self._finish_development(db, state, run, step, receipts, error, employee, lease)
                self.store.save(db, job.workspace, state)
                return True
            improvement_events.note_remote_ci(state, run, ci_observations)
            if job.stage == "review":
                self._finish_review(db, state, run, step, receipts, error, employee)
            elif assistance.finished(db, state, run, step, employee, receipts):
                self._finish_tests(db, state, run, step, receipts, error, employee)
            self.store.save(db, job.workspace, state)
            return True

    def _finish_development(self, db, state, run, step, receipt, error, employee, lease):
        retry = step.pop("resume_precheck", None)
        step.pop("precheck_failure", None)
        step.pop("precheck_recovery", None)
        if receipt:
            delivery_trace.models(state, run, employee, receipt)
            if feedback := receipt.pop("precheck_failure", None):
                step["precheck_failure"] = feedback
            step["receipt"] = receipt
        results = receipt.get("repositories", [receipt]) if receipt else []
        repair = _active_repair(run["workflow"])
        passed = (not (receipt or {}).get("error") and len(results) == len(run["tasks"])
                  and all(result.get("commit") for result in results))
        if passed:
            self.tracked.record_candidates(state, run, results)
            run["workflow"]["committer"] = {"id": employee.identity, "kind": "employee",
                                            "generation": lease["access_generation"]}
            quality_gates.capture_developer(run, employee, lease)
            if retry and len(results) == 1:
                recovery = improvement_events.bind_model_precheck_recovery(state, run, retry["feedback"], results[0])
                if recovery:
                    step["precheck_recovery"] = recovery
            step.pop("publication", None)
            step.pop("model_checkpoint", None)
            step.pop("resume_model_checkpoint", None)
            if receipt.get("remote_delivery"):
                run["remote_delivery"] = receipt["remote_delivery"]
                improvement_events.reconcile_publication(state, run)
            template_improvements.reconcile(state, access.project_for_run(state, run))
            run["workflow"]["code_revision"] = run["code_revision"]
            if run.get("commit_group"):
                step["receipt"]["group"] = run["commit_group"]["id"]
                detail = f"{len(results)} 个仓库分别通过预设检查，已登记同一提交组"
                if repair:
                    repair.update(status="rechecking", fixed_group=deepcopy(run["commit_group"]))
            else:
                detail = f"模型代码已通过预设检查，候选提交 {results[0]['commit'][:12]}"
                if project_patch.is_rpc(repair):
                    repair.update(status="rechecking", fixed_group=manual_completion._registered_group(state, run))
            self._complete(state, run, step, detail)
        else:
            reason = error or (receipt or {}).get("error") or "开发岗预设检查失败，候选提交未登记"
            if repair:
                repair.update(status="failed", error=reason, retryable=not project_patch.is_rpc(repair), completed_at=now())
            elif not step.get("publication"):
                try:
                    self._save_model_checkpoint(state, run, step, results, lease)
                except (PlatformError, OSError, SubprocessError) as checkpoint_error:
                    step.pop("model_checkpoint", None)
                    reason = f"{reason} · 无法固定模型检查点"
                    LOGGER.warning("Model checkpoint could not be saved: %s", checkpoint_error)
            self._block(state, run, step, reason, employee)
            if repair and (check := (receipt or {}).get("patch_retry")):
                self._queue_repair(db, state, run, step, repair["failure"], employee, source_stage=repair["stage"],
                                   check=check, diagnosis=repair.get("diagnosis_event"))

    def _save_model_checkpoint(self, state, run, step, results, lease):
        flow = run["workflow"]
        configuration = flow["development"]
        plan = configuration.get("repositories")
        if not (plan and flow.get("repair_authority") and configuration["model"].get("transport") == "managed-qwen"):
            return
        checked = [row for row in results if row.get("commit")]
        previous = step.get("model_checkpoint") or {}
        if step.get("resume_model_checkpoint") and len(checked) < len(previous.get("repositories", ())):
            return
        if len(checked) >= len(plan) or [row["repo"] for row in checked] != [entry["repo"] for entry in plan[:len(checked)]]:
            return
        tasks = {task["repo"]: task for task in run["tasks"]}
        for entry, receipt in zip(plan, checked):
            self.tracked.checked_checkpoint_candidate(state["workspace"], run["key"], tasks[entry["repo"]],
                                                       receipt, entry["paths"], pin=True)
        step["model_checkpoint"] = {"id": "MC-" + uuid4().hex, "created_at": now(), "round": flow["round"],
            "evidence_revision": run.get("evidence_revision", 0),
            "authorization": {key: lease[key] for key in ("employee", "access_generation")},
            "retained": [{key: row[key] for key in ("repo", "base", "commit")} for row in checked],
            "repositories": checked, "next_repository": plan[len(checked)]["repo"]}
        if authority := previous.get("continuation_authority"):
            step["model_checkpoint"]["continuation_authority"] = authority
        step.pop("resume_model_checkpoint", None)

    def _finish_review(self, db, state, run, step, receipt, error, employee):
        trace = delivery_trace.check(state, run, employee, "review", receipt["passed"] if receipt else None, integration=receipt)
        template_improvements.observe_check(state, run, trace, integration=receipt)
        if receipt:
            step["receipt"] = receipt
            if run.get("commit_group"):
                run["integration_review"] = receipt
                release_evidence.record(run, receipt)
            if "remote_ci" in receipt:
                step["remote_ci"] = receipt["remote_ci"]
        if receipt and receipt["passed"]:
            detail = "研发岗已核对远程 PR 和同组提交的 CI" if step.get("remote_ci") else "研发岗已核对整组 Git 提交，跨仓联调通过"
            self._complete(state, run, step, detail)
        else:
            reason = error or (receipt or {}).get("release_error") or "跨仓联调失败，详见研发岗回执"
            run.update(status="tracked_failed", validation_error=reason)
            self._block(state, run, step, reason, employee)
            self._queue_repair(db, state, run, step, receipt, employee, trace=trace["id"])

    def _finish_tests(self, db, state, run, step, outcome, error, employee):
        if isinstance(outcome, dict):
            receipts, integration = outcome["repositories"], outcome.get("integration")
            integration_passed = not run.get("commit_group") or (integration is not None and integration["passed"])
            if "remote_ci" in outcome:
                step["remote_ci"] = outcome["remote_ci"]
        else:
            receipts, integration, integration_passed = outcome, None, not run.get("commit_group")
        repo_passed = bool(receipts) and all(result["passed"] for result in receipts)
        passed = repo_passed and integration_passed
        if receipts:
            self.tracked.finish(state, run, receipts, actor=employee, integration=integration)
            release_evidence.record(run, integration)
        business = passed and business_gates.POLICY in run
        receipt = business_gates.record(state, run, outcome.get("business_gate")) if business and isinstance(outcome, dict) else None
        business_failed = business and not (receipt and receipt["passed"])
        observed = (passed and not business_failed) if receipts and (not repo_passed or integration is not None or not run.get("commit_group")) else None
        trace = delivery_trace.check(state, run, employee, "test", observed,
                                     integration=integration, repositories=receipts or ())
        template_improvements.observe_check(state, run, trace, integration=integration, repositories=receipts or ())
        if passed and run.get("quality_policy"):
            gate = quality_gates.record(state, run, outcome.get("quality_gate") if isinstance(outcome, dict) else None)
            if not gate or not gate["passed"]:
                reason = quality_gates.FAILED if gate else quality_gates.INVALID
                run.update(status="tracked_failed", validation_error=reason)
                if repair := _active_repair(run["workflow"]):
                    rpc = project_patch.is_rpc(repair)
                    repair.update(status="failed" if business_failed or rpc else "passed", completed_at=now())
                    if not rpc and repair["failure"].get("failure_kind") != "business":
                        improvement_events.finish_contract_repair(state, run, trace)
                self._block(state, run, step, reason, employee)
                template_improvements.reconcile(state, access.project_for_run(state, run))
                return
        if business_failed:
            reason = business_gates.FAILED if receipt else business_gates.INVALID
            run.update(status="tracked_failed", validation_error=reason)
            if not receipt and isinstance(outcome, dict) and outcome.get("sandbox_error"):
                reason = outcome["sandbox_error"]
            self._block(state, run, step, reason, employee)
            self._queue_repair(db, state, run, step, business_gates.failure(run) if receipt else None, employee)
            template_improvements.reconcile(state, access.project_for_run(state, run))
            return
        if passed:
            detail = "各仓预设测试及跨仓联调通过" if integration else "固定提交的仓库预设测试通过"
            if run.get("quality_policy"):
                detail += "，安全与质量门禁通过"
            if business:
                detail += "，业务验收通过"
            self._complete(state, run, step, detail)
            run["workflow"]["status"] = "completed"
            recovery_improvements.observe_verification(state, run)
            development = next(row for row in run["workflow"]["stages"] if row["id"] == "development")
            if recovery := development.get("precheck_recovery"):
                improvement_events.finish_model_precheck(state, run, trace, receipts, recovery)
            if repair := _active_repair(run["workflow"]):
                rpc = project_patch.is_rpc(repair)
                repair.update(status="local_verified" if rpc else "passed", completed_at=now())
                if not rpc and repair["failure"].get("failure_kind") != "business":
                    improvement_events.finish_contract_repair(state, run, trace)
                    repair_skills.observe(state, run)
            if run["workflow"].get("deploy_to_test"):
                try:
                    self.test_deployments.queue(state, run, employee, db=db, kind="employee")
                except PlatformError as error:
                    run["workflow"]["test_deployment_error"] = str(error)
                    activity(state, "测试环境自动部署未排队", str(error), run["key"], actor=employee)
        else:
            reason = (error or (integration or {}).get("release_error")
                      or (outcome.get("error") if isinstance(outcome, dict) else None) or "仓库预设测试或跨仓联调失败，详见回执")
            if not receipts:
                run.update(status="tracked_failed", validation_error=reason,
                           evidence_revision=run.get("evidence_revision", 0) + 1)
            elif not integration_passed and run.get("commit_group"):
                run.update(status="tracked_failed", validation_error=reason)
            self._block(state, run, step, reason, employee)
            failure = integration if repo_passed else None
            self._queue_repair(db, state, run, step, failure, employee, trace=trace["id"])
        template_improvements.reconcile(state, access.project_for_run(state, run))

    def _queue_repair(self, db, state, run, step, failure, employee, *, source_stage=None, check=None,
                      trace=None, diagnosis=None):
        flow = run["workflow"]
        if flow.get("quality_retry"):
            return
        skill = flow.get("repair_skill")
        configuration = flow.get("development", {})
        group = run.get("commit_group")
        contract_failure = (group and failure and failure.get("failure_kind") == "contract"
                            and failure.get("passed") is False and failure.get("group") == group["id"]
                            and failure.get("commits") == group["commits"]
                            and failure.get("script_sha256") == configuration.get("integration", {}).get("sha256"))
        business = business_gates.matches_failure(run, failure)
        repairable = contract_failure or business
        if active := _active_repair(flow):
            active.update(status="failed", error=step["detail"],
                          retryable=not repairable and not project_patch.is_rpc(active), completed_at=now())
        if (not skill or configuration.get("model", {}).get("transport") != "managed-qwen"
                or not repairable or len(flow["repairs"]) >= skill["max_attempts"]):
            return
        developer = _eligible(state, run, flow["stages"][1])
        if developer is None:
            return
        project = access.project_for_run(state, run)
        authority = access.subject(db, state, _actor(developer, state["workspace"]), project, kind="employee")
        authority["role"] = developer["role"]
        if business:
            if (configuration["model"]["id"] != QWEN_ID or not business_gates.valid_policy(state, run)
                    or any((flow.get("committer") or {}).get(k) != authority[k] for k in ("id", "generation"))):
                return
            skill = dict(version="business-acceptance/v1", strategy=repair_skills.BASELINE,
                         guidance=[], max_attempts=skill["max_attempts"])
        evidence = {"number": len(flow["repairs"]) + 1, "status": "queued", "stage": source_stage or step["id"],
                    "prior_group": deepcopy(group), "failure": deepcopy(failure), "skill": deepcopy(skill),
                    "authorization": authority, "created_at": now()}
        if not business and (diagnosis := diagnosis or (trace and improvement_events.contract_diagnosis(state, run, trace, failure))):
            evidence["diagnosis_event"] = diagnosis
        if check:
            evidence["previous_check"] = deepcopy(check)
        if not _repair_authorized(db, state, run, evidence):
            return
        flow["repairs"].append(evidence)
        _new_round(flow)
        flow["code_revision"] = run["code_revision"]
        _reset_validation(run)
        run.pop("integration_review", None)
        title = "业务验收失败已交回本机开发岗" if business else "联调失败已交回本机开发岗"
        activity(state, title, f"{group['id']} · 第 {evidence['number']} 次修复", run["key"], actor=employee)
        if not business:
            repair_exploration.discover(db, state, run)

    @staticmethod
    def _block(state, run, step, reason, employee):
        step.update(status="failed", detail=reason, completed_at=now())
        if step.get("recovery", {}).get("state") != "attention":
            native_recovery.mark(step, "stopped")
        run["workflow"]["status"] = "blocked"
        activity(state, "岗位接力阻塞", reason, run["key"], actor=employee)

    def _check_repair_scope(self, state, run):
        if _active_repair(run["workflow"]):
            self.development.check_current_scope(state["workspace"], run["tasks"], run["workflow"]["development"], repair=True)
            if project_patch.is_rpc(_active_repair(run["workflow"])):
                task, = run["tasks"]
                self.tracked._require_test_input(self.tracked.binding_for_task(state["workspace"], task), task)
        elif run["workflow"].get("quality_retry"):
            self.development.check_current_scope(state["workspace"], run["tasks"], run["workflow"]["development"])

    def retry_quality(self, db, state, run, actor, payload):
        retry = quality_gates.prepare_retry(db, state, run, actor, payload)
        if not remote_authorized(db, state, run):
            raise PlatformError(quality_gates.AUTHORIZATION_CHANGED, 403)
        flow = run["workflow"]
        self.development.check_current_scope(state["workspace"], run["tasks"], flow["development"])
        model_approvals.require(db, state, run, flow["development"], self.development.models)
        skill = quality_gate_skills.active_skill(state, run) if run.get("requirement_design") else None
        _new_round(flow)
        flow["code_revision"] = run["code_revision"]
        flow["quality_retry"] = retry
        if skill:
            retry["skill"] = skill
            development_step = next(step for step in flow["stages"] if step["id"] == "development")
            development_step["quality_gate_skill"] = skill
        _reset_validation(run)
        run.pop("integration_review", None)
        activity(state, "质量门禁复核后重新开发已排队", retry["gate"], run["key"], actor=actor)
        delivery_trace.operation(state, run, actor, "retry_quality_gate", stage="development")
        return public(flow)

    def _remote_current(self, job):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None:
                raise PlatformError("需求版本、员工或发起人授权已变化，已停止远程交付", 403)
            self._job_step(run, job)["lease"]["until"] = time() + LEASE_SECONDS
            self.store.save(db, job.workspace, state)
        report_progress()

    @contextmanager
    def _remote_write(self, job, action, target):
        failure = None
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None:
                raise PlatformError("需求版本、员工或发起人授权已变化，已停止远程写入", 403)
            flow = run["workflow"]
            if flow["development"]["remote_pr"] != remote_pr.plan(self.tracked, job.workspace, run["tasks"]):
                raise PlatformError("远程 PR 或 CI 冻结配置已变化", 409)
            self._model_authority(db, state, run)
            step = self._job_step(run, job)
            staged = (step.get("publication") or {}).get("repositories", ())
            if not any(row["repo"] == target["repo"] and row.get("commit") == target["commit"] for row in staged):
                raise PlatformError("远程写入的候选提交未登记在本轮", 409)
            step["lease"]["until"] = time() + LEASE_SECONDS
            try:
                yield
            except Exception as error:
                failure = error
            events = step.get("remote_events", [])[-49:]
            outcome = "unconfirmed" if failure else "confirmed"
            step["remote_events"] = [*events, {**target, "action": action, "status": outcome, "at": now()}]
            self.store.save(db, job.workspace, state)
        if failure is not None:
            raise failure

    def _remote_publication(self, job, outcome):
        if not isinstance(outcome, dict) or outcome.get("error") or not job.snapshot.get("remote_pr"):
            return outcome
        tasks = job.snapshot["tasks"]
        results = outcome.get("repositories", [outcome])
        if len(results) != len(tasks) or not all(result.get("commit") for result in results):
            return outcome
        self._remote_current(job)
        if job.snapshot["remote_pr"] != remote_pr.plan(self.tracked, job.workspace, tasks):
            raise PlatformError("远程 PR 或 CI 冻结配置已变化", 409)
        receipts = []
        by_repo = {item["repo"]: item for item in results}
        if set(by_repo) != {task["repo"] for task in tasks}:
            raise PlatformError("候选回执与本轮远程仓库不一致", 409)
        for task in tasks:
            binding = self.tracked.binding_for_task(job.workspace, task)
            receipts.append(remote_pr.publish_repository(binding, job.workspace, job.run, task, by_repo[task["repo"]],
                lambda: self._remote_current(job), lambda action, target: self._remote_write(job, action, target)))
        return {**outcome, "remote_delivery": remote_pr.bundled(job.workspace, job.run, tasks, receipts)}

    def _verify_remote_ci(self, job, observations):
        snapshot = job.snapshot
        return remote_pr.verify_bundle(self.tracked, job.workspace, job.run, snapshot["tasks"], snapshot["remote_pr"],
                                       snapshot.get("remote_delivery"), lambda: self._remote_current(job),
                                       observations=observations, known=snapshot["known_ci"])

    def _wait_for_ci(self, job, pending, observations):
        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None:
                return
            if (repair := _active_repair(run["workflow"])) and not _repair_authorized(db, state, run, repair):
                return
            improvement_events.note_remote_ci(state, run, observations)
            step = self._job_step(run, job)
            step.pop("lease")
            detail = str(pending)
            if isinstance(pending, remote_pr.CIUnavailable):
                failures = step.get("ci_read_failures", 0) + 1
                step["ci_read_failures"] = failures
                if failures > len(CI_UNAVAILABLE_RECHECK_DELAYS):
                    finish = self._finish_review if job.stage == "review" else self._finish_tests
                    finish(db, state, run, step, None, f"{detail}，自动复查次数已用尽", _actor(step["assignee"], job.workspace))
                    self.store.save(db, job.workspace, state)
                    return
                delay = CI_UNAVAILABLE_RECHECK_DELAYS[failures - 1]
                detail = f"{detail}，等待第 {failures} 次自动复查（共 {len(CI_UNAVAILABLE_RECHECK_DELAYS)} 次）"
            else:
                step.pop("ci_read_failures", None)
                delay = CI_FAILURE_RECHECK_SECONDS if isinstance(pending, remote_pr.CIFailed) else CI_RECHECK_SECONDS
            step.update(status="waiting_ci", detail=detail, retry_at=time() + delay)
            self.store.save(db, job.workspace, state)

    def _journal(self, job, template=None):
        """Open a verified prefix. Reservations and completions share the lease transaction."""
        def persist(digest, repo, rows, limit):
            with self.store.transaction() as db:
                state = self.store.load(db, job.workspace)
                run = self._leased_execution(db, state, job)
                if run is None or limit != assistance.limit(run):
                    raise PlatformError(assistance.STALE, 403)
                updated = assistance_ledger.write(run, digest, repo, rows, limit)
                self.store.save(db, job.workspace, state)
                return updated

        with self.store.transaction() as db:
            state = self.store.load(db, job.workspace)
            run = self._leased_execution(db, state, job)
            if run is None or job.stage != "test" or not job.snapshot.get("assistance_sha256"):
                raise PlatformError(assistance.STALE, 403)
            scope = assistance._scope(db, state, run, self._job_step(run, job))
            data = assistance_ledger.open_book(run, scope, template)
            self.store.save(db, job.workspace, state)
            return assistance_ledger.Book(data, assistance.limit(run), persist)

    def _evaluate_business(self, job, is_current, outcome=None):
        journal = None
        if job.snapshot.get("assistance_sha256"):
            plan = job.snapshot[business_gates.POLICY]["plan"]
            if plan["profile"] == business_gates.spring_sandbox.PROFILE:
                journal = self._journal(job, outcome)
                outcome = journal.template
            else:
                with self.store.transaction() as db:
                    state = self.store.load(db, job.workspace)
                    run = self._leased_execution(db, state, job)
                    if run is None:
                        raise PlatformError(assistance.STALE)
                    assistance.mark_started(run)
                    self.store.save(db, job.workspace, state)
        try:
            extra = {"journal": journal} if journal else {}
            outcome["business_gate"] = business_gates.evaluate(self.tracked, job.workspace, job.snapshot, is_current, **extra)
        except business_gates.spring_sandbox.ProbeUnavailable as error:
            outcome.update(business_gate=None, sandbox_error=str(error), sandbox_phase=getattr(error, "phase", None),
                           sandbox_issue=getattr(error, "issue", None))
        except PlatformError:
            # Never infer success from a transport failure or an incomplete ledger.
            outcome["business_gate"] = None
        return outcome

    def _execute_job(self, job, slot, *, ci_observations=None):
        def is_current():
            current = self._renew(job)
            if current:
                report_progress()
            return current

        if not is_current():
            raise PlatformError("需求版本或员工授权已变化，已停止执行岗位任务")
        if job.stage == "development":
            with self.store.transaction(write=False) as db:
                state = self.store.load(db, job.workspace)
                run = self._leased_run(state, job)
                if run is None:
                    raise PlatformError("需求版本或员工授权已变化，已停止开发任务")
                self._model_authority(db, state, run)
                self._check_repair_scope(state, run)
            if job.snapshot.get("publication"):
                return job.snapshot["publication"]
            if job.snapshot.get("model_checkpoint"):
                self.development.check_current_scope(job.workspace, job.snapshot["tasks"], job.snapshot["development"])
            if project_patch.is_rpc(job.snapshot.get("repair")):
                return project_patch.execute(self.development, job.workspace, job.snapshot, slot, is_current,
                                             lambda: self._candidate_write(job))
            return self.development.execute(job.workspace, job.snapshot, slot, is_current=is_current,
                                            candidate_write=lambda: self._candidate_write(job),
                                            authorize_model=lambda repo, base, requirement, files: self._model_send(
                                                job, repo, base, requirement, files))
        if job.stage == "review":
            remote_ci = self._verify_remote_ci(job, ci_observations) if job.snapshot.get("remote_pr") else None
            result = self.tracked.integrate(job.workspace, job.snapshot, slot, is_current=is_current) if job.snapshot.get("commit_group") else {"passed": True}
            return {**result, "remote_ci": remote_ci} if remote_ci else result
        if job.snapshot.get("resume_business"):
            if job.snapshot.get("remote_pr"):
                self._verify_remote_ci(job, ci_observations)
            return self._evaluate_business(job, is_current)
        results = self.tracked.verify(job.workspace, job.snapshot, lock_fds=slot, is_current=is_current)
        remote_ci = self._verify_remote_ci(job, ci_observations) if job.snapshot.get("remote_pr") and all(row["passed"] for row in results) else None
        group = job.snapshot.get("commit_group")
        policy = job.snapshot.get("quality_policy")
        business = business_gates.POLICY in job.snapshot
        if not group and not policy and not business:
            return {"repositories": results, "remote_ci": remote_ci} if remote_ci else results
        outcome = {"repositories": results}
        if remote_ci:
            outcome["remote_ci"] = remote_ci
        if group and all(result["passed"] for result in results):
            try:
                outcome["integration"] = self.tracked.integrate(job.workspace, job.snapshot, slot,
                                                                 is_current=is_current)
            except PlatformError as error:
                outcome["error"] = str(error)
        if (policy and results and all(row["passed"] for row in results)
                and (not group or (outcome.get("integration") or {}).get("passed"))):
            snapshot = {**job.snapshot, "commit_group": quality_gates.group(job.workspace, job.snapshot)}
            outcome["quality_gate"] = quality_scan.scan(self.tracked, job.workspace, snapshot, is_current=is_current)
        if business and group and (outcome.get("integration") or {}).get("passed"):
            return self._evaluate_business(job, is_current, outcome)
        return outcome

    def tick(self, *, client=None):
        executor = {"id": client.identifier, "transport": "process"} if client is not None else None
        if self.coordinator is not None:
            kwargs = {"client_id": client.identifier} if client is not None else {}
            if self.coordinator.tick(**kwargs):
                self.notify_work()
                return True
        with self._claim_lock:
            # Keep a run reserved until its file lock closes, including after its lease is completed.
            if any(exclusive for _, exclusive in self._running.values()):
                return False
            busy = {runtime for runtime, _ in self._running.values() if runtime is not None}
            changed, job = self.advance(running=self._running, busy_runtimes=busy, executor=executor)
            if job is None:
                if changed:
                    self.notify_work()
                return changed
            key = job.workspace, job.run
            configuration = job.snapshot.get("development")
            runtime = self._runtime_key(configuration) if configuration and not job.snapshot.get("publication") else None
            self._running[key] = runtime, bool(configuration and self._exclusive_development(configuration))
            if client is not None:
                self._client_assignments = {**self._client_assignments, client.identifier: job}
        try:
            if client is None:
                self._run_job(job)
            else:
                client.run(job, lease_state=lambda: self._client_lease_state(job))
        except ClientStalled as error:
            LOGGER.warning("本机执行客户端长时间无进展，已回收 · %s · %s", client.identifier, error.reason)
            self._record_interruption(job, reason="executor_stalled")
        except ClientCancelled:
            LOGGER.info("本机执行客户端回收已失效任务 · %s", client.identifier)
            self._record_client_cancellation(job, executor)
        except ClientInterrupted:
            if client is None:
                raise
            LOGGER.warning("本机执行客户端中断 · %s", client.identifier)
            self._record_interruption(job)
        finally:
            with self._claim_lock:
                del self._running[key]
                if client is not None:
                    self._client_assignments = {name: assigned for name, assigned in self._client_assignments.items()
                                                if name != client.identifier}
            self.notify_work()
        return changed

    def _run_job(self, job):
        stopped = Event()
        observations = []

        def heartbeat():
            while not stopped.wait(LEASE_SECONDS / 3):
                if not self._renew(job):
                    return

        keeper = Thread(target=heartbeat, daemon=True)
        keeper.start()
        try:
            with self.tracked.validation_slot(job.workspace, job.run) as slot:
                if slot is None:
                    self._defer_locked_job(job)
                else:
                    outcome = self._execute_job(job, slot, ci_observations=observations)
                    report_progress()
                    if self._save_publication(job, outcome):
                        if job.stage == "development":
                            outcome = self._remote_publication(job, outcome)
                        self.finish(job, outcome, ci_observations=observations)
        except remote_pr.CIPending as pending:
            self._wait_for_ci(job, pending, observations)
        except ClientInterrupted:
            raise
        except PlatformError as error:
            self.finish(job, error=str(error), ci_observations=observations)
        except (OSError, SubprocessError, ValueError):
            self.finish(job, error="岗位执行失败，请核对模型、Git 和本地检查环境", ci_observations=observations)
        except Exception:
            LOGGER.exception("原生岗位执行意外中断")
            self._record_interruption(job)
        finally:
            stopped.set()
            keeper.join()

    def serve(self, stopped, *, workers=None):
        count = self.workers if workers is None else self._worker_count(workers)
        clients = self.clients or (None,) * count
        additional = [Thread(target=self._serve_worker, args=(stopped, client), daemon=True,
                             name=f"native-dispatch-{index}") for index, client in enumerate(clients[1:], 2)]
        if self.clients:
            additional.append(Thread(target=self._watch_queue, args=(stopped,), daemon=True, name="native-queue-watch"))
        for worker in additional:
            worker.start()
        self._serve_worker(stopped, clients[0])
        for worker in additional:
            worker.join()

    def _serve_worker(self, stopped, client):
        startup_failed = False
        while not stopped.is_set():
            observed = self.generation()
            try:
                if client is not None and not client.online:
                    with self.store.transaction(write=False) as db:
                        maintenance = dispatch_maintenance.paused(db, client.identifier)
                    if maintenance:
                        stopped.wait(0.4)
                        continue
                    client.start()
                    if startup_failed:
                        LOGGER.info("本机执行客户端已恢复 · %s", client.identifier)
                    startup_failed = False
                worked = not stopped.is_set() and self.tick(client=client)
            except ClientInterrupted:
                if not startup_failed and not stopped.is_set():
                    LOGGER.warning("本机执行客户端未就绪 · %s", client.identifier)
                startup_failed = True
                stopped.wait(1)
                continue
            except Exception:
                LOGGER.exception("后台岗位派发失败")
                stopped.wait(0.4)
                continue
            if not worked and not stopped.is_set():
                self.wait_for_work(observed)

    def _watch_queue(self, stopped):
        delayed_before = False
        while not stopped.wait(QUEUE_WATCH_SECONDS):
            try:
                with self.store.transaction(write=False) as db:
                    runs = [run for workspace in self.store.workspaces(db)
                            for run in self.store.load(db, workspace)["runs"].values() if run.get("workflow")]
                delayed = queue_metrics(runs)["delayed"]
                if delayed and not delayed_before:
                    LOGGER.warning("本机原生岗位有 %s 项等待执行超过 %s 秒", delayed, QUEUED_WARNING_SECONDS)
                if delayed_before and not delayed:
                    LOGGER.info("本机原生岗位等待执行队列已恢复")
                delayed_before = bool(delayed)
            except Exception:
                LOGGER.exception("本机岗位队列巡检失败")
