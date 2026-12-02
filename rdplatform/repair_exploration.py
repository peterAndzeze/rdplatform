"""Project-scoped discovery and execution of automatic repair experiments."""

import logging
from copy import deepcopy
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import time

from . import access, improvement_events, maintenance, repair_evaluation, repair_skills, scoped_expression_repair
from .domain import Actor, PlatformError, activity, entity, now
from .models import QWEN_MODEL


LOGGER = logging.getLogger(__name__)
OPEN = {"queued", "running"}
MAX_QUEUE = 4
DAY_SECONDS = 86_400


def _public_job(row):
    return {field: value for field, value in row.items() if field not in {"frozen_run", "started_epoch", "requested_by"}}


def _used_in_window(ledger):
    start = time() - DAY_SECONDS
    return sum(job.get("started_epoch", 0) > start for job in ledger["jobs"].values())


def _available_slots(ledger):
    return MAX_QUEUE - sum(job["status"] in OPEN for job in ledger["jobs"].values())


def public(ledger):
    return {"enabled": ledger["enabled"], "daily_limit": ledger["daily_limit"],
            "used_in_window": _used_in_window(ledger),
            "jobs": {key: _public_job(row) for key, row in ledger["jobs"].items()}}


def _finish(job, status, detail):
    job.update(status=status, detail=detail, finished_at=now())
    job.pop("frozen_run", None)


def set_policy(db, state, actor, payload):
    project = entity(state["projects"], payload.get("project"), "项目")
    enabled, limit = payload.get("enabled"), payload.get("daily_limit")
    if type(enabled) is not bool or type(limit) is not int or not 1 <= limit <= 5:
        raise PlatformError("请选择是否启用自主评测及每天 1 到 5 次的评测上限", 400)
    repos = access.project_repositories(project)
    access.require(state, actor, project["id"], repos=repos, write_repos=repos, environment="test", permission="test")
    authority = access.subject(db, state, maintenance.refresh_actor(db, actor, registered=True), project["id"])
    ledger = state.setdefault("repair_explorations", {}).setdefault(project["id"], {"jobs": {}, "generation": 0})
    if (enabled, limit, authority) != (ledger.get("enabled"), ledger.get("daily_limit"), ledger.get("authorization")):
        ledger.update(enabled=enabled, daily_limit=limit, authorization=authority, generation=ledger["generation"] + 1)
        for job in ledger["jobs"].values():
            if job["status"] in OPEN:
                _finish(job, "cancelled", "项目评测授权已变更")
        activity(state, "自主评测策略已更新", project["name"], project["id"], actor=actor)
    return public(ledger)


def _authorized(db, state, project, ledger):
    repos = access.project_repositories(state["projects"][project])
    return ledger["enabled"] and access.execution_allowed(
        db, state, ledger["authorization"], project, repos=repos, write_repos=repos, environment="test", permission="test")


def _queue_known(state, ledger, plan, sample, actor, requester, *, trigger):
    run = entity(state["runs"], sample["run"], "归档交付")
    key = "RX-" + repair_skills._digest([plan, len(ledger["jobs"])])[:28]
    job = {"id": key, "run": run["key"], "requirement": run["requirement"], "version": run["version"],
           "status": "queued", "created_at": now(), "group": sample["group"], "receipt_sha256": sample["receipt_sha256"],
           "order": list(repair_evaluation.KNOWN_REGRESSION_PAIR), "known_regression": plan,
           "regression_for": None, "requested_by": requester, "trigger": trigger}
    ledger["jobs"][key] = job
    event = "已知退化案例已自动排队" if trigger == "automatic" else "已知退化案例复测已入队"
    activity(state, event, plan["candidate"], run["key"], actor=actor)
    return _public_job(job)


def request_known_regression(db, state, actor, payload):
    project = entity(state["projects"], payload.get("project"), "项目")["id"]
    repos = access.project_repositories(state["projects"][project])
    access.require(state, actor, project, repos=repos, write_repos=repos, environment="test", permission="test")
    ledger = state.get("repair_explorations", {}).get(project)
    if not ledger or not _authorized(db, state, project, ledger):
        raise PlatformError("启用项目自主评测并授权后才可复跑已知退化案例", 403)
    plan = repair_skills.known_regression_plan(state, project, payload.get("version"), payload.get("case"))
    requester = access.subject(db, state, maintenance.refresh_actor(db, actor, registered=True), project)
    for job in ledger["jobs"].values():
        if job["status"] in OPEN and job.get("known_regression") == plan:
            return _public_job(job)
    if _available_slots(ledger) <= 0:
        raise PlatformError("项目评测队列已满，请等待当前评测完成", 409)
    sample = repair_skills.known_cases(state, project)[plan["case"]]
    return _queue_known(state, ledger, plan, sample, actor, requester, trigger="manual")


def _automatic_known_requests(db, state, project, ledger):
    available = _available_slots(ledger)
    skills = state.get("repair_skills", {}).get(project, {})
    if available <= 0 or not ledger["enabled"] or not skills.get("revalidations"):
        return
    candidates = [row for row in skills["versions"].values() if row["status"] == "review"
                  and row.get("base_version") == skills["active"] and row.get("evaluation", {}).get("eligible")]
    if not candidates or not _authorized(db, state, project, ledger):
        return
    cases = [item for item in repair_skills.known_cases(state, project).values() if item["available"]
             and state["runs"].get(item["run"], {}).get("kind") == "tracked"]
    attempted = {repair_skills._digest(job["known_regression"]) for job in ledger["jobs"].values()
                 if job.get("known_regression")}
    for row in candidates:
        for sample in cases:
            try:
                plan = repair_skills.known_regression_plan(state, project, row["id"], sample["id"])
            except PlatformError:
                continue
            prior = row.get("known_regressions", {}).get(sample["id"], {})
            if prior.get("plan") == plan or repair_skills._digest(plan) in attempted:
                continue
            yield plan, sample
            available -= 1
            if available <= 0:
                return


def _proposal(state, project, run, active):
    skills = repair_skills.comparison_skills(state, project, active)
    ledger = state.get("repair_skills", {}).get(project, {})
    first = next(iter(run.get("workflow", {}).get("repairs", ())), {})
    failure = first.get("failure", {})
    if not repair_skills.strategy_block(ledger, repair_skills.SCOPED_EXPRESSION) and any(
            scoped_expression_repair.supports_focus(repair_skills.feedback(active, failure, task["repo"])["focus"])
            for task in run.get("tasks", ())):
        waiting = next((row for row in ledger["versions"].values() if row["status"] == "review"
                        and row["strategy"] == repair_skills.SCOPED_EXPRESSION
                        and row["base_version"] == active["version"]), None)
        if waiting and (waiting["source"]["requirement"] == run["requirement"]
                        or run["requirement"] in waiting.get("regressions", {})):
            return None, None
        return repair_evaluation.SCOPED_PAIR, waiting["id"] if waiting else None
    if "expected" not in skills or repair_skills.strategy_block(ledger, repair_skills.EXPECTED_FIELD):
        if repair_skills.strategy_block(ledger, repair_skills.DIAGNOSTIC):
            return None, None
        return repair_evaluation.DIAGNOSTIC_PAIR, None
    versions = ledger["versions"].values()
    waiting = next((row for row in versions if row["status"] == "review"
                    and row["strategy"] == repair_skills.EXPECTED_FIELD
                    and row["base_version"] == active["version"]), None)
    if waiting:
        if (waiting["source"]["requirement"] == run["requirement"]
                or run["requirement"] in waiting.get("regressions", {})):
            return None, None
        return repair_evaluation.EXPECTED_PAIR, waiting["id"]
    return repair_evaluation.EXPECTED_PAIR, None


def _blocked_candidate(state, project, job):
    if job.get("revalidation"):
        return None
    pair = repair_evaluation.comparison_pair(job["order"])
    strategy = repair_skills.COMPARISON_STRATEGIES.get(pair[1]) if pair in (
        repair_evaluation.DIAGNOSTIC_PAIR, repair_evaluation.EXPECTED_PAIR, repair_evaluation.SCOPED_PAIR) else None
    if strategy:
        return repair_skills.strategy_block(state.get("repair_skills", {}).get(project, {}), strategy)
    return None


def discover(db, state, run):
    """Freeze the first repair event along with the ordinary dispatch transaction."""
    project = access.project_for_run(state, run)
    ledger = state.get("repair_explorations", {}).get(project)
    if not ledger or not _authorized(db, state, project, ledger):
        return None
    flow = run["workflow"]
    repairs = flow.get("repairs", [])
    config = flow.get("development", {})
    model = config.get("model", {})
    active = repair_skills.snapshot(state, project)
    plan = repair_skills.revalidation_plan(state, project, run)
    if (len(repairs) != 1 or repairs[0]["status"] != "queued" or config.get("remote_pr")
            or model.get("transport") != "managed-qwen" or model.get("model") != QWEN_MODEL
            or model.get("destination") != "local" or flow.get("repair_skill") != active
            or (not plan and (active["strategy"] != repair_skills.LEARNED or active["version"] != "v1"))
            or _available_slots(ledger) <= 0):
        return None
    first = repairs[0]
    failure, group = first["failure"], first["prior_group"]
    if (failure.get("failure_kind") != "contract" or group != run.get("commit_group")
            or not repair_skills._receipt_matches(failure, group, config.get("integration", {}), passed=False)):
        return None
    order, candidate = (repair_evaluation.REVALIDATION_PAIR, None) if plan else _proposal(state, project, run, active)
    if not order:
        return None
    receipt = repair_skills._digest(failure)
    identity = [run["key"], group["id"], receipt, list(order)]
    if plan:
        identity.append(plan)
    key = "RX-" + repair_skills._digest(identity)[:28]
    if key in ledger["jobs"]:
        return None
    row = {"id": key, "run": run["key"], "requirement": run["requirement"], "version": run["version"],
           "status": "queued", "created_at": now(), "group": group["id"], "receipt_sha256": receipt,
           "order": list(order), "regression_for": candidate, "frozen_run": deepcopy(run)}
    if diagnosis := first.get("diagnosis_event"):
        row["diagnosis_event"] = diagnosis
    if plan:
        row["revalidation"] = plan
    ledger["jobs"][key] = row
    activity(state, "已发现联调修复评测机会", key, run["key"])
    return key


def _pending(ledger):
    interrupted = next((job for job in ledger["jobs"].values() if job["status"] == "running"), None)
    if interrupted:
        return interrupted
    if ledger["enabled"] and _used_in_window(ledger) < ledger["daily_limit"]:
        return next((job for job in ledger["jobs"].values() if job["status"] == "queued"), None)
    return None


class Worker:
    def __init__(self, platform):
        self.platform = platform
        self.store = platform.store

    def _require(self, db, state, project, key, generation):
        ledger = state.get("repair_explorations", {}).get(project)
        job = ledger["jobs"].get(key) if ledger else None
        if (not job or job["status"] != "running" or ledger["generation"] != generation
                or not _authorized(db, state, project, ledger)):
            raise PlatformError("自主评测的项目授权已变化", 403)
        if plan := job.get("known_regression"):
            repos = access.project_repositories(state["projects"][project])
            if not access.execution_allowed(db, state, job["requested_by"], project, repos=repos, write_repos=repos,
                                            environment="test", permission="test"):
                raise PlatformError("复测发起人的项目授权已变化", 403)
            repair_skills.known_regression_skills(state, project, plan)
            return job
        frozen = job["frozen_run"]
        requirement = state["requirements"].get(frozen["requirement"], {})
        flow = frozen["workflow"]
        repos = access.repositories(frozen)
        if requirement.get("active") != frozen["version"] or not all(
                access.execution_allowed(db, state, authority, project, repos=repos, write_repos=repos)
                for authority in (flow["repair_authority"], flow["repairs"][0]["authorization"])):
            raise PlatformError("原交付版本或修复授权已变化", 403)
        if (source := job.get("diagnosis_event")) and not improvement_events.valid_repair_source(
                state, frozen, source, job["group"], job["receipt_sha256"]):
            raise PlatformError("执行诊断来源与冻结的评测回执已不一致", 409)
        if job.get("revalidation") and repair_skills.revalidation_plan(state, project, frozen) != job["revalidation"]:
            raise PlatformError("复验绑定的 Skill 启用轮次或版本已变化", 409)
        if _blocked_candidate(state, project, job):
            raise PlatformError("候选 Skill 制品已登记退化", 409)
        return job

    def _record(self, state, actor, job, report):
        if (report["run"] != job["run"] or report["order"] != job["order"]
                or report.get("revalidation") != job.get("revalidation")
                or report.get("known_regression") != job.get("known_regression")
                or report["checkpoint"]["group"]["id"] != job["group"]
                or report["checkpoint"]["receipt_sha256"] != job["receipt_sha256"]):
            raise PlatformError("自主评测回执与固定的实验输入不一致", 409)
        if job.get("known_regression"):
            result = repair_skills.record_known_regression(state, actor, report)
            job["known_passed"] = result["passed"]
        elif job.get("revalidation"):
            result = repair_skills.record_revalidation(state, actor, report)
        elif candidate := job["regression_for"]:
            assessment = repair_skills.record_regression(state, actor, candidate, report, keep_attempt=True)
            job["regression_registered"] = assessment["passed"]
            result = {**assessment, "id": assessment["comparison"]}
        else:
            result = repair_skills.record_comparison(state, actor, report)
        job.update(comparison=result["id"], verdict=result["verdict"], reason=result["reason"],
                   arms=result["arms"], pending_version=result.get("candidate"))
        if result.get("blocked_by"):
            job["blocked_by"] = result["blocked_by"]
        _finish(job, "completed", "隔离评测已登记")

    def _execute(self, workspace, project, job, generation, actor):
        from . import repair_comparison

        def current():
            with self.store.transaction(write=False) as db:
                self._require(db, self.store.load(db, workspace), project, job["id"], generation)

        try:
            with TemporaryDirectory(prefix="ai-rd-repair-evaluation-", ignore_cleanup_errors=True) as directory:
                report = repair_comparison.run_pair(self.platform, actor, job["run"], Path(directory) / "experiment",
                    arm_order=job["order"], frozen_run=job.get("frozen_run"), authorize_experiment=current,
                    revalidation=job.get("revalidation"), known_regression=job.get("known_regression"))
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                live = self._require(db, state, project, job["id"], generation)
                self._record(state, actor, live, report)
                self.store.save(db, workspace, state)
        except (PlatformError, OSError, SubprocessError, ValueError) as error:
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                try:
                    live = self._require(db, state, project, job["id"], generation)
                except PlatformError as invalid:
                    live = state["repair_explorations"][project]["jobs"].get(job["id"])
                    if live and live["status"] == "running":
                        _finish(live, "cancelled", str(invalid))
                else:
                    status = "cancelled" if isinstance(error, PlatformError) and error.status == 403 else "failed"
                    _finish(live, status, str(error) if isinstance(error, PlatformError) else "隔离评测执行异常")
                self.store.save(db, workspace, state)

    def tick(self):
        with self.store.transaction(write=False) as db:
            candidates = []
            for workspace in self.store.workspaces(db):
                state = self.store.load(db, workspace)
                for project, ledger in state.get("repair_explorations", {}).items():
                    if _pending(ledger) or next(_automatic_known_requests(db, state, project, ledger), None):
                        candidates.append((workspace, project))
        for workspace, project in candidates:
            with self.platform.tracked.validation_slot(workspace, f"repair-eval-{project.lower()}") as slot:
                if slot is None:
                    continue
                with self.store.transaction() as db:
                    state = self.store.load(db, workspace)
                    ledger = state["repair_explorations"][project]
                    owner = ledger["authorization"]
                    actor = Actor(owner["name"], workspace, "owner", owner["id"])
                    requests = list(_automatic_known_requests(db, state, project, ledger))
                    for plan, sample in requests:
                        _queue_known(state, ledger, plan, sample, actor, owner, trigger="automatic")
                    job = _pending(ledger)
                    if not job:
                        if requests:
                            self.store.save(db, workspace, state)
                        continue
                    if job["status"] == "running":
                        _finish(job, "failed", "上一次评测执行中断")
                    elif not _authorized(db, state, project, ledger):
                        _finish(job, "cancelled", "自主评测的项目授权已变化")
                    elif blocked := _blocked_candidate(state, project, job):
                        job["blocked_by"] = blocked["id"]
                        _finish(job, "cancelled", "候选 Skill 制品已登记退化")
                    else:
                        if not (job.get("revalidation") or job.get("known_regression") or job["regression_for"]):
                            order, candidate = _proposal(state, project, job["frozen_run"], repair_skills.snapshot(state, project))
                            if order and job["order"] == list(order):
                                job["regression_for"] = candidate
                        job.update(status="running", started_at=now(), started_epoch=time())
                    self.store.save(db, workspace, state)
                    if job["status"] != "running":
                        return True
                self._execute(workspace, project, job, ledger["generation"], actor)
                return True
        return False

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick()
            except Exception:
                LOGGER.exception("自主评测后台处理异常")
                worked = False
            stopped.wait(0.05 if worked else 0.5)
