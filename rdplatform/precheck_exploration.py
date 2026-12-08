"""Queue and persist scoped single-repository evaluations run by trusted code."""

import logging
from copy import deepcopy
from subprocess import SubprocessError

from . import access, precheck_compatibility, precheck_evaluation, precheck_skills
from .domain import Actor, PlatformError, activity, entity, now


LOGGER = logging.getLogger(__name__)
REQUEST = "request_precheck_evaluation"
PREVIEW = "preview_precheck_evaluation"
OUTPUT_TOKENS = 1100
OPEN = {"queued", "running"}
DISPLAY = ("id", "project", "strategy", "status", "cases", "created_at", "started_at", "finished_at", "detail",
           "results", "pending_version", "retry_of", "event")
FORWARD = ("control", "candidate")
PAIR_ORDER = (FORWARD, FORWARD[::-1])
SELECTION = {"project", "primary", "independent", "strategy"}
COMPARISON_INPUTS = ("run", "base", "draft", "failure_sha256", "command_sha256", "max_calls", "max_output_tokens")


def _public_job(job):
    result = {key: deepcopy(job[key]) for key in DISPLAY if key in job}
    if job.get("sources"):
        result["comparison_inputs"] = _comparison_inputs(job["sources"])
    return result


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


def _validate_payload(payload, required, optional=()):
    if (not required <= payload.keys() <= required.union(optional)
            or not all(isinstance(value, str) and 1 <= len(value) <= 120 for value in payload.values())):
        raise PlatformError("请选择项目、两条失败交付及已安装的预检修复方案", 400)


def _selection(platform, db, state, actor, payload):
    project, strategy = payload["project"], payload["strategy"]
    actor = precheck_skills._owner(db, state, actor, project)
    if strategy not in available(platform, state, project):
        raise PlatformError("当前服务没有同预算的生效方案与候选制品", 409)
    primary, independent = (entity(state["runs"], payload[field], "真实交付") for field in ("primary", "independent"))
    if any(access.project_for_run(state, run) != project for run in (primary, independent)):
        raise PlatformError("需要同一项目的两条失败交付", 404)
    first = freeze(platform, db, state, actor, primary["key"], candidate=strategy)
    if "event" in payload and first["event"] != payload["event"]:
        raise PlatformError("所选事件不再对应当前的固定预检失败，请重新选择", 409)
    second = freeze(platform, db, state, actor, independent["key"], candidate=strategy)
    precheck_skills.require_independent_sources(first, second)
    return [first, second], platform.development.precheck_manifest[strategy]


def _cases(sources):
    return [{key: source["checkpoint"][key] for key in ("run", "requirement", "version", "repo", "draft", "failure_sha256")}
            for source in sources]


def _comparison_inputs(sources):
    return [{**{key: source["checkpoint"][key] for key in COMPARISON_INPUTS},
             **({"compatibility_sha256": source["compatibility_sha256"]} if "compatibility_sha256" in source else {})}
            for source in sources]


def _preview_proof(strategy, protocol, sources):
    return precheck_skills._digest([PREVIEW, strategy, protocol, sources])


def _frozen_evidence(sources):
    return [{key: value for key, value in source.items() if key != "authority"} for source in sources]


def _pair_result(source, protocol, order, report):
    result = precheck_evaluation.compare(report)
    if (report["checkpoint"] != source["checkpoint"]
            or report.get("order", list(order)) != list(order)
            or result["arms"]["control"]["protocol_sha256"] != source["active"]["protocol_sha256"]
            or result["arms"]["candidate"]["protocol_sha256"] != protocol):
        raise PlatformError("评测回执不属于冻结输入、执行顺序和制品", 409)
    if result["eligible"]:
        compatibility = precheck_compatibility.validated(source, report.get("compatibility"),
                                                        result["arms"]["candidate"]["verification"])
        if compatibility is not None:
            result["compatibility"] = compatibility
            result["eligible"] = precheck_compatibility.passed(compatibility)
    return {"run": source["checkpoint"]["run"], **result}


def _resumable_pairs(job):
    receipts, results = job.get("pair_receipts", []), job.get("results", [])
    prefix, checked = [], []
    if not isinstance(receipts, list) or not isinstance(results, list):
        return prefix, checked
    for source, order, receipt, result in zip(job["sources"], PAIR_ORDER, receipts, results):
        if not isinstance(receipt, dict) or set(receipt) != {"report", "sha256"}:
            break
        report = receipt["report"]
        try:
            if (precheck_skills._digest(report) != receipt["sha256"]
                    or _pair_result(source, job["protocol"], order, report) != result
                    or result["verdict"] == "inconclusive"):
                break
        except (PlatformError, TypeError, ValueError):
            break
        prefix.append(deepcopy(receipt))
        checked.append(deepcopy(result))
    return prefix, checked


def preview(platform, db, state, actor, payload):
    _validate_payload(payload, SELECTION | {"event"})
    sources, protocol = _selection(platform, db, state, actor, payload)
    return {"status": "ready", "proof": _preview_proof(payload["strategy"], protocol, sources),
            "cases": _cases(sources), "event": sources[0]["event"], "comparison_inputs": _comparison_inputs(sources)}


def request(platform, db, state, actor, payload):
    _validate_payload(payload, SELECTION, {"retry_of", "event", "preview"})
    if ("event" in payload) != ("preview" in payload):
        raise PlatformError("请先预览当前事件和两条固定失败交付", 400)
    project, strategy, event = payload["project"], payload["strategy"], payload.get("event")
    sources, protocol = _selection(platform, db, state, actor, payload)
    if event and payload["preview"] != _preview_proof(strategy, protocol, sources):
        raise PlatformError("预览后固定失败、仓库或评测协议已变化，请重新预览", 409)
    cases = _cases(sources)
    inputs = sorted((item["checkpoint"]["digest"], item["binding_sha256"]) for item in sources)
    original = "PX-" + precheck_skills._digest([sources[0]["active"], inputs, strategy, protocol])[:28]
    jobs = state.setdefault("precheck_evaluations", {}).setdefault(project, {})
    retry_of = payload.get("retry_of")
    if retry_of:
        previous = jobs.get(retry_of)
        if not previous or previous["status"] not in {"failed", "cancelled"} or previous.get("original", retry_of) != original:
            raise PlatformError("仅可重试同一固定输入的失败或中断评测", 409)
        if prior_event := previous.get("event"):
            if (_frozen_evidence(sources) != _frozen_evidence(previous["sources"])
                    or sources[0]["event"] != prior_event or (event and event != prior_event)):
                raise PlatformError("重试与原事件的固定输入不同，请重新核对", 409)
            event = prior_event
    key = "PX-" + precheck_skills._digest([original, retry_of])[:28] if retry_of else original
    if key in jobs:
        existing = jobs[key]
        if event:
            if existing["sources"] != sources or existing.get("event", event) != event:
                raise PlatformError("已有评测的主失败或固定证据不同，请查看现有评测", 409)
            existing["event"] = event
        return _public_job(existing)
    if any(job["status"] in OPEN for job in jobs.values()):
        raise PlatformError("项目已有一组单仓预检评测，请等待当前评测结束", 409)
    jobs[key] = {"id": key, "project": project, "strategy": strategy, "protocol": protocol,
                 "sources": sources, "cases": cases, "status": "queued", "created_at": now()}
    if event:
        jobs[key]["event"] = event
    if retry_of:
        jobs[key].update(retry_of=retry_of, original=original)
        if (previous.get("sources") == sources and previous.get("strategy") == strategy
                and previous.get("protocol") == protocol and previous.get("event") == event):
            receipts, results = _resumable_pairs(previous)
            if receipts:
                jobs[key].update(pair_receipts=receipts, results=results)
    activity(state, "单仓预检评测已排队", key, cases[0]["run"], actor=actor)
    return _public_job(jobs[key])


def freeze(platform, db, state, actor, run_key, *, candidate=None):
    from . import precheck_contract_runtime, precheck_experiment

    source = precheck_skills.freeze_source(db, state, actor, run_key, platform.development.precheck_manifest,
                                           max_output_tokens=OUTPUT_TOKENS)
    _, _, binding, _ = precheck_experiment.check_source(platform, db, actor, source)
    precheck_contract_runtime.require_frozen_scope(platform, binding, source["checkpoint"], source["active"]["strategy"],
                                                 candidate, state=state)
    compatibility = precheck_compatibility.plan(platform.tracked, binding, source["checkpoint"])
    return {**source, "binding_sha256": precheck_experiment.binding_fingerprint(binding),
            **({"compatibility_sha256": compatibility["sha256"]} if compatibility else {})}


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
        if (not current or current["status"] != "running"
                or any(current[key] != job[key] for key in ("strategy", "protocol", "sources"))):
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

        def check_sources(db, state):
            current = self._authorize(db, state, job)
            for source in job["sources"]:
                precheck_experiment.check_source(self.platform, db, actor, source)
            return current

        try:
            receipts, results = _resumable_pairs(job)
            start = len(receipts)
            for source, order in zip(job["sources"][start:], PAIR_ORDER[start:], strict=True):
                with self.store.transaction(write=False) as db:
                    check_sources(db, self.store.load(db, workspace))
                report = self._run_pair(actor, source, job["strategy"], authorize=authorize, arm_order=order, lock_fds=lock_fds)
                result = _pair_result(source, job["protocol"], order, report)
                receipt = None if result["verdict"] == "inconclusive" else {
                    "report": report, "sha256": precheck_skills._digest(report),
                }
                results.append(result)
                receipts.append(receipt)
                with self.store.transaction() as db:
                    state = self.store.load(db, workspace)
                    current = check_sources(db, state)
                    current.update(pair_receipts=receipts, results=results)
                    self.store.save(db, workspace, state)
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                current = check_sources(db, state)
                pending = None
                if all(row["eligible"] for row in results):
                    saved, checked = _resumable_pairs(current)
                    if checked != results:
                        raise PlatformError("评测完成回执已变化，无法登记待审批版本", 409)
                    version = precheck_skills.record_candidate(db, state, actor, self.platform.development.precheck_manifest,
                        job["strategy"], job["sources"][0], saved[0]["report"], job["sources"][1], saved[1]["report"])
                    pending = version["id"]
                current.update(status="completed", finished_at=now(), results=results, pending_version=pending)
                self.store.save(db, workspace, state)
        except (PlatformError, OSError, SubprocessError, ValueError) as error:
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                current = (state or {}).get("precheck_evaluations", {}).get(job["project"], {}).get(job["id"])
                if current and current["status"] == "running":
                    current.setdefault("results", [])
                    try:
                        self._authorize(db, state, job)
                    except PlatformError as drift:
                        current.update(status="cancelled", detail=str(drift), finished_at=now())
                    else:
                        detail = str(error) if isinstance(error, PlatformError) else "单仓隔离评测执行异常"
                        current.update(status="failed", detail=detail, finished_at=now())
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
