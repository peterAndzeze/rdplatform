"""Queue and persist scoped single-repository evaluations run by trusted code."""

import logging
from copy import deepcopy
from subprocess import SubprocessError

from . import access, precheck_evaluation, precheck_profiles, precheck_skills
from .domain import Actor, PlatformError, activity, entity, now


LOGGER = logging.getLogger(__name__)
REQUEST = "request_precheck_evaluation"
OUTPUT_TOKENS = 1100
OPEN = {"queued", "running"}
DISPLAY = ("id", "project", "strategy", "status", "cases", "created_at", "started_at", "finished_at", "detail",
           "results", "pending_version", "retry_of")
FORWARD = ("control", "candidate")


def _public_job(job):
    return {key: deepcopy(job[key]) for key in DISPLAY if key in job}


def public(state, actor, project):
    return {"jobs": {key: _public_job(job) for key, job in state.get("precheck_evaluations", {}).get(project, {}).items()
                     if access.allowed(state, actor, project, repos={row["repo"] for row in job["cases"]}, environment="test")}}


def available(platform, state, project):
    from . import precheck_experiment

    development = platform.development
    if not development.precheck_strategies:
        return []
    try:
        active = precheck_skills.snapshot(state, project, development.precheck_manifest)
    except PlatformError:
        return []
    if not precheck_experiment.supports_evaluation(development.precheck_evaluation_adapter(active)):
        return []
    return sorted(key for key in development.precheck_strategies if key != active["strategy"]
                  and key != precheck_skills.BASELINE and development.precheck_manifest[key] != active["protocol_sha256"]
                  and precheck_experiment.supports_evaluation(development.precheck_strategies[key][1]))


def request(platform, db, state, actor, payload):
    required = {"project", "primary", "independent", "strategy"}
    if (not required <= payload.keys() <= required | {"retry_of"}
            or not all(isinstance(value, str) and 1 <= len(value) <= 120 for value in payload.values())):
        raise PlatformError("请选择项目、两条失败交付及已安装的预检修复方案", 400)
    project, strategy = payload["project"], payload["strategy"]
    manifest = platform.development.precheck_manifest
    if strategy not in available(platform, state, project):
        raise PlatformError("当前服务没有同预算的生效方案与候选制品", 409)
    sources = []
    for field in ("primary", "independent"):
        run = entity(state["runs"], payload[field], "真实交付")
        if access.project_for_run(state, run) != project:
            raise PlatformError("需要同一项目的两条失败交付", 404)
        sources.append(freeze(platform, db, state, actor, run["key"], candidate=strategy))
    precheck_skills.require_independent_sources(*sources)
    cases = [{key: item["checkpoint"][key] for key in ("run", "requirement", "version", "repo", "draft", "failure_sha256")}
             for item in sources]
    inputs = sorted((item["checkpoint"]["digest"], item["binding_sha256"]) for item in sources)
    original = "PX-" + precheck_skills._digest([sources[0]["active"], inputs, strategy, manifest[strategy]])[:28]
    jobs = state.setdefault("precheck_evaluations", {}).setdefault(project, {})
    retry_of = payload.get("retry_of")
    if retry_of:
        previous = jobs.get(retry_of)
        if not previous or previous["status"] not in {"failed", "cancelled"} or previous.get("original", retry_of) != original:
            raise PlatformError("仅可重试同一固定输入的失败或中断评测", 409)
    key = "PX-" + precheck_skills._digest([original, retry_of])[:28] if retry_of else original
    if key in jobs:
        return _public_job(jobs[key])
    if any(job["status"] in OPEN for job in jobs.values()):
        raise PlatformError("项目已有一组单仓预检评测，请等待当前评测结束", 409)
    jobs[key] = {"id": key, "project": project, "strategy": strategy, "protocol": manifest[strategy],
                 "sources": sources, "cases": cases, "status": "queued", "created_at": now()}
    if retry_of:
        jobs[key].update(retry_of=retry_of, original=original)
    activity(state, "单仓预检评测已排队", key, cases[0]["run"], actor=actor)
    return _public_job(jobs[key])


def freeze(platform, db, state, actor, run_key, *, candidate=None):
    from . import precheck_experiment

    source = precheck_skills.freeze_source(db, state, actor, run_key, platform.development.precheck_manifest,
                                           max_output_tokens=OUTPUT_TOKENS)
    _, _, binding, _ = precheck_experiment.check_source(platform, db, actor, source)
    precheck_profiles.require_frozen_scope(platform, binding, source["checkpoint"], source["active"]["strategy"], candidate)
    return {**source, "binding_sha256": precheck_experiment.binding_fingerprint(binding)}


class Worker:
    def __init__(self, platform):
        self.platform = platform
        self.store = platform.store

    def _check(self, db, state, job):
        manifest = self.platform.development.precheck_manifest
        if (job["strategy"] not in available(self.platform, state, job["project"])
                or manifest.get(job["strategy"]) != job["protocol"]):
            raise PlatformError("预检评测制品或生效方案已变化", 409)
        for source in job["sources"]:
            precheck_skills._require_source(db, state, source, manifest)

    def _authorize(self, db, state, job):
        if not state:
            raise PlatformError("评测工作空间已失效", 403)
        current = state.get("precheck_evaluations", {}).get(job["project"], {}).get(job["id"])
        if not current or current["status"] != "running":
            raise PlatformError("评测任务已失效", 409)
        self._check(db, state, current)
        return current

    def _run_pair(self, actor, source, strategy, *, authorize, arm_order, lock_fds):
        from . import precheck_experiment

        return precheck_experiment.run_pair(self.platform, actor, source, strategy, authorize=authorize, arm_order=arm_order,
                                            lock_fds=lock_fds)

    def _evaluate(self, workspace, job, lock_fds):
        from . import precheck_experiment

        authority = job["sources"][0]["authority"]
        actor = Actor(authority["name"], workspace, "owner", authority["id"])

        def authorize(db, state):
            self._authorize(db, state, job)

        reports, results = [], []
        try:
            for source, order in zip(job["sources"], (FORWARD, FORWARD[::-1]), strict=True):
                with self.store.transaction(write=False) as db:
                    authorize(db, self.store.load(db, workspace))
                report = self._run_pair(actor, source, job["strategy"], authorize=authorize, arm_order=order, lock_fds=lock_fds)
                result = precheck_evaluation.compare(report)
                if (report["checkpoint"] != source["checkpoint"]
                        or result["arms"]["control"]["protocol_sha256"] != source["active"]["protocol_sha256"]
                        or result["arms"]["candidate"]["protocol_sha256"] != job["protocol"]):
                    raise PlatformError("评测回执不属于冻结输入和制品", 409)
                reports.append(report)
                results.append({"run": source["checkpoint"]["run"], **result})
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                current = self._authorize(db, state, job)
                for source in job["sources"]:
                    precheck_experiment.check_source(self.platform, db, actor, source)
                pending = None
                if all(row["eligible"] for row in results):
                    version = precheck_skills.record_candidate(db, state, actor, self.platform.development.precheck_manifest,
                        job["strategy"], job["sources"][0], reports[0], job["sources"][1], reports[1])
                    pending = version["id"]
                current.update(status="completed", finished_at=now(), results=results, pending_version=pending)
                self.store.save(db, workspace, state)
        except (PlatformError, OSError, SubprocessError, ValueError) as error:
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                current = (state or {}).get("precheck_evaluations", {}).get(job["project"], {}).get(job["id"])
                if current and current["status"] == "running":
                    try:
                        self._authorize(db, state, job)
                    except PlatformError as drift:
                        current.update(status="cancelled", detail=str(drift), finished_at=now(), results=results)
                    else:
                        detail = str(error) if isinstance(error, PlatformError) else "单仓隔离评测执行异常"
                        current.update(status="failed", detail=detail, finished_at=now(), results=results)
                    self.store.save(db, workspace, state)

    def tick(self):
        with self.store.transaction(write=False) as db:
            projects = [(workspace, project) for workspace in self.store.workspaces(db)
                        for project, jobs in self.store.load(db, workspace).get("precheck_evaluations", {}).items()
                        if any(job["status"] in OPEN for job in jobs.values())]
        for workspace, project in projects:
            with self.platform.tracked.validation_slot(workspace, f"precheck-eval-{project.lower()}") as slot:
                if slot is None:
                    continue
                with self.store.transaction() as db:
                    state = self.store.load(db, workspace)
                    jobs = state.get("precheck_evaluations", {}).get(project, {})
                    job = next((job for job in jobs.values() if job["status"] in OPEN), None)
                    if job is None:
                        continue
                    if job["status"] == "running":
                        job.update(status="failed", detail="上一次预检评测执行中断", finished_at=now())
                    else:
                        try:
                            self._check(db, state, job)
                        except PlatformError as error:
                            job.update(status="cancelled", detail=str(error), finished_at=now())
                        else:
                            job.update(status="running", started_at=now())
                    self.store.save(db, workspace, state)
                if job["status"] == "running":
                    self._evaluate(workspace, job, slot)
                return True
        return False

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick()
            except Exception:
                LOGGER.exception("单仓预检评测后台处理异常")
                worked = False
            stopped.wait(0.05 if worked else 0.5)
