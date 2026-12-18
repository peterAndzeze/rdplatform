"""Probe the exact Spring services from a reviewed commit group against disposable infrastructure."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from . import java_sandbox, spring_database, spring_receiver, spring_service
from .domain import PlatformError

PROFILE = "spring-mysql/v1"
FAULTS = (*java_sandbox.FAULTS, "restart")
SCRIPT = sha256(Path(__file__).read_bytes() + bytes.fromhex(spring_service.SCRIPT + spring_database.SCRIPT
                                                           + spring_receiver.SCRIPT)).hexdigest()


def available():
    return spring_database.available() and spring_service.available() and spring_receiver.available()


_LABELS = dict(database="MySQL", runtime="Spring Boot", sandbox="MockWebServer")
_COUNTS = {"requests", "local_count", "external_count", "local_total", "external_total", "attempts",
           "acknowledged", "pending", "intermediate_local", "intermediate_external", "intermediate_pending",
           "restarts", "process_before", "process_after"}
_FLAGS = {"timed_out", "rolled_back", "control_passed"}


def result(case, evidence):
    """Reconcile both sides and the outbox. Never trust an asserted success flag."""
    e = evidence
    fault, amount = case["fault"], case["expected"]
    timeout, rollback = fault.startswith("timeout"), fault == "rollback"
    restart, duplicate = fault == "restart", fault == "duplicate"
    if (set(e) != _COUNTS | _FLAGS | set(_LABELS) | {"operation_id"}
            or any(e[k] != v for k,v in _LABELS.items())
            or any(type(e[k]) is not int or e[k] < 0 for k in _COUNTS)
            or any(type(e[k]) is not bool for k in _FLAGS)
            or not isinstance(e["operation_id"], str) or str(UUID(e["operation_id"], version=4)) != e["operation_id"]
            or fault not in FAULTS or e["timed_out"] != timeout or e["rolled_back"] != rollback
            or e["restarts"] != int(restart) or min(e["process_before"], e["process_after"]) <= 0
            or (e["process_before"] != e["process_after"]) != restart
            or e["requests"] != (4 if duplicate else 2 if rollback else 1)):
        raise ValueError("fault not demonstrated")
    local, remote = e["local_count"], e["external_count"]
    attempts = e["attempts"]
    if (local != (attempts if duplicate else 1) or not 1 <= local <= e["requests"]
            or not 0 <= remote <= attempts <= 4 or e["acknowledged"] + e["pending"] != local
            or e["local_total"] != local * amount or e["external_total"] != remote * amount
            or e["intermediate_local"] != int(timeout or restart)
            or e["intermediate_pending"] != int(timeout or restart)
            or e["intermediate_external"] not in ({0, 1} if rollback else {int(fault == "timeout_after")})
            or (timeout and attempts != 2) or (rollback and attempts != 1 + e["intermediate_external"])
            or (restart and (attempts != remote or remote != e["acknowledged"]))):
        raise ValueError("inconsistent MySQL, outbox or receiver evidence")
    problem = ""
    if rollback and e["intermediate_external"]:
        problem = "事务回滚后外部已生效"
    elif restart and (e["pending"] or not remote):
        problem = "重启后待发记录没有补发"
    elif local != 1:
        problem = "并发重试导致重复入账"
    elif remote > 1:
        problem = "接口重试未复用幂等键"
    elif not remote or e["pending"] or e["acknowledged"] != 1:
        problem = "接口漏执行或未完成对账"
    elif not e["control_passed"]:
        problem = "不同业务号的独立请求被吞掉"
    return dict(id=case["id"], repo=case["repo"], evidence=e, passed=not problem,
                detail=f"EffectService.java · {problem or '事务验收通过'} · 本地 {local} 笔，外部 {remote} 笔")


def validate_evidence(case, row):
    try:
        return type(row["passed"]) is bool and row == result(case, row["evidence"])
    except (AttributeError, ValueError, TypeError, KeyError):
        return False


def _control(service, sandbox, url, amount):
    key = str(uuid4())
    value = amount + 1 if amount < 10**12 else 1
    service.post(key, value)
    return (service.totals(key) == dict(local_count=1, local_total=value, acknowledged=1, pending=0, timed_out=0)
            and sandbox.read(url, key) == dict(external_count=1, external_total=value, attempts=1))


def _trial(case, service, sandbox, url, key, authorize):
    amount, fault = case["expected"], case["fault"]
    sandbox.arm(url, key, fault, account=service.account if fault.startswith("timeout") else None)
    authorize()  # Recheck after opening the witness connection and before the first write.
    e = dict(_LABELS, operation_id=key, requests=1, process_before=service.pid, restarts=0,
             intermediate_local=0, intermediate_pending=0, intermediate_external=0, rolled_back=False)

    def snapshot():
        local = service.totals(key)
        remote = sandbox.read(url, key)
        e.update(intermediate_local=local["local_count"], intermediate_pending=local["pending"],
                 intermediate_external=remote["external_count"])

    if fault.startswith("timeout"):
        # The 500 ms retry can finish before Python is scheduled. Read point-in-time facts
        # from the actual database and receiver, never infer them from the injected fault.
        service.post(key, amount)
        first = sandbox.first(url, key)
        if any(first[f"{side}_total"] != first[f"{side}_count"] * amount for side in ("local", "external")):
            raise PlatformError("首次请求金额与验收依据不一致。", 503)
        e.update(intermediate_local=first["local_count"], intermediate_pending=first["pending"],
                 intermediate_external=first["external_count"])
    elif fault == "duplicate":
        # The Spring controller holds all four HTTP calls at a server-side barrier.
        with ThreadPoolExecutor(4) as pool:
            statuses = list(pool.map(lambda _: service.post(key, amount, "duplicate"), range(4)))
        e["requests"] = len(statuses)
    elif fault == "rollback":
        e["rolled_back"] = service.post(key, amount, "rollback") == 409
        snapshot()
        authorize()
        service.post(key, amount)
        e["requests"] += 1
    elif fault == "restart":
        service.post(key, amount, "restart")
        snapshot()
        authorize()
        service.restart()
        e["restarts"] = 1
    authorize()
    e.update(service.totals(key), process_after=service.pid, **sandbox.read(url, key))
    if e["timed_out"] not in (0, 1):
        raise PlatformError("接口超时次数异常，无法确认验收结果。")
    e["timed_out"] = bool(e["timed_out"])
    authorize()  # Both ledger reads can block. The control is a separate business operation.
    e["control_passed"] = _control(service, sandbox, url, amount)
    return result(case, e)


FAULT_PHASES = dict(zip(FAULTS, ("入账前超时", "入账后超时", "并发重试", "事务回滚", "服务重启")))
PHASES = (*FAULT_PHASES.values(), "MySQL 初始化", "接口沙箱启动", "Spring Boot 编译与启动", "服务对账", "沙箱清理")


# Persist only reviewed labels. Driver errors can contain credentials, SQL or host paths.
ISSUES = {
    "接收方缺少首次请求快照。": "缺少首次快照",
    "接收方首次请求快照不可核验。": "首次快照无效",
    "Spring Boot 提交状态与故障场景不符。": "服务响应状态异常",
    "Spring Boot 接口断开或超时，未判定通过。": "服务请求中断",
    "隔离 MySQL 查询失败，请核对事务和数据库授权。": "账本查询失败",
    "inconsistent MySQL, outbox or receiver evidence": "账本数据不一致",
    "fault not demonstrated": "故障证据不完整",
    spring_receiver.ERROR: "接收方不可用",
}


class ProbeUnavailable(PlatformError):
    """Contains only a fixed checkpoint label, never SQL, process output, credentials or paths."""


def execute(root, plan, authorize, *, workspace=None, project=None, journal=None):
    from contextlib import ExitStack
    from .git_workspace import SLUG
    cases = plan.get("cases")
    if (plan.get("profile") != PROFILE or plan.get("script_sha256") != SCRIPT or plan.get("blocked") != ""
            or not isinstance(cases, list) or len(cases) not in (10, 15, 20)):
        raise PlatformError("请重新核对 Spring Boot 验收用例与执行脚本。", 409)
    repos = []
    versions = {}
    for i in range(0, len(cases), len(FAULTS)):
        group = cases[i:i+len(FAULTS)]
        repo = group[0]["repo"]
        if (not isinstance(repo, str) or not SLUG.fullmatch(repo) or repo in repos
                or any(row["repo"] != repo or type(row["expected"]) is not int
                       or row["expected"] != group[0]["expected"] or row["fault"] != fault
                       or row["args"] != [fault, row["expected"]]
                       for row, fault in zip(group, FAULTS, strict=True))):
            raise PlatformError("Spring Boot 仓库或故障用例不完整。", 409)
        authorize()
        versions[repo] = spring_service.trusted_versions(workspace, project, repo)
        spring_service.checked_sources(Path(root)/repo, versions[repo])
        repos.append(repo)
    if spring_service.trust_digest(versions) != plan.get("service_pins_sha256"):
        raise PlatformError("Spring Boot 服务登记已变化，需重新复核。", 409)
    results = list(journal.results) if journal else []
    limit = journal.limit if journal else len(cases)
    start = len(results)
    if not start <= limit <= len(cases) or start % len(FAULTS) or limit % len(FAULTS):
        raise PlatformError("服务检查点与已审用例不匹配。")
    if start == limit:
        return dict(results=results)
    operations = journal.operations if journal else {fault: str(uuid4()) for fault in FAULTS}
    phase = "MySQL 初始化"
    try:
        with ExitStack() as stack:
            db = stack.enter_context(spring_database.instance())
            phase = "接口沙箱启动"
            box = stack.enter_context(spring_receiver.Sandbox())
            services = {}
            for repo in repos[start//len(FAULTS):limit//len(FAULTS)]:
                authorize()
                phase = "Spring Boot 编译与启动"
                url = box.open()
                service = stack.enter_context(spring_service.Service(Path(root)/repo, db.create(), url, versions=versions[repo]))
                services[repo] = service, url
            for index in range(start, limit):
                case = cases[index]
                authorize()
                if journal and index % len(FAULTS) == 0:
                    phase = "服务对账"
                    journal.begin(case["repo"])
                service, url = services[case["repo"]]
                phase = FAULT_PHASES[case["fault"]]
                results.append(_trial(case, service, box, url, operations[case["fault"]], authorize))
                if journal and (index + 1) % len(FAULTS) == 0:
                    phase = "服务对账"
                    journal.commit(results[-len(FAULTS):])
            phase = "沙箱清理"
    except (OSError, ValueError, PlatformError) as error:
        if isinstance(error, PlatformError) and error.status in (401, 403):
            raise
        failure = ProbeUnavailable(f"事务沙箱未完成「{phase}」，请检查本机运行环境后复验原提交组。", 503)
        failure.phase = phase
        failure.issue = ISSUES.get(str(error))
        raise failure from error
    return dict(results=results)


def independent_services(results):
    """Every repository keeps one process through the pre-crash cases and gets a fresh one after restart."""
    initial = {}
    replacements = set()
    for row in results:
        repo, e = row["repo"], row["evidence"]
        before, after = e["process_before"], e["process_after"]
        if initial.setdefault(repo, before) != before:
            return False
        if after != before:
            replacements.add(after)
    return (len(set(initial.values())) == len(initial) == len(replacements)
            and replacements.isdisjoint(initial.values()))
