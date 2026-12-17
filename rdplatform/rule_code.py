"""Commit-bound implementation reviews, with a constrained local model and a separate recheck."""
from contextlib import contextmanager
from copy import deepcopy
import json

from . import access, maintenance, managed_qwen, models, model_transport, rule_conflicts, rule_evidence
from . import manual_completion, team_evidence, team_memory
from .domain import PlatformError, activity, now

SCAN = "audit_rule_code"
RETEST = "retest_rule_code"
ACTIONS = {SCAN, RETEST}
LABELS = {"accepted_at": "券状态以首次受理时间为准。", "paid_at": "券状态以支付回执时间为准。"}
LEDGER = "team_code_reviews"


def _record(state, run):
    return state.get(LEDGER, {}).get(run["key"])


def _pins(state, run):
    project = access.project_for_run(state, run)
    selected = []
    for role in ("业务系统开发", "研发", "测试"):
        person = access.require_employee_role(state, role, project, repos=access.repositories(run),
                                              environment="test" if role == "测试" else None)
        selected.append([person["id"], access.grant_generation(state, project, "employee", person["id"])])
    return selected


def _valid(db, state, run, record):
    project = access.project_for_run(state, run)
    try:
        return (_pins(state, run) == record["employees"] and
                access.execution_allowed(db, state, record["actor"], project, environment="test",
                                         repos=access.project_repositories(state["projects"][project])))
    except PlatformError:
        return False


def _basis(state, run):
    req = state["requirements"][run["requirement"]]
    return team_memory.digest([state["workspace"], req["project"], req["id"], run["version"],
                               req["revisions"][run["version"]-1]["source"], run.get("requirement_design"),
                               [[t["repo"], t["base"], t.get("git_source"), t.get("managed_repo")] for t in run["tasks"]]])


def _proof(state, run):
    group = manual_completion._registered_group(state, run)
    if not group:
        return None
    if len(run["tasks"]) == 1:
        checks = run.get("validation") or []
        item = group["commits"][0]
        if len(checks) != 1 or any(checks[0].get(k) != item[k] for k in ("repo", "commit")):
            return None
        if checks[0].get("passed") is not True or checks[0].get("returncode") != 0:
            return None
    elif (run.get("commit_group") != group or team_evidence._joint(run, group, "review") != "研发联调通过"
          or team_evidence._joint(run, group, "test") != "测试联调通过"):
        return None
    return dict(group=group["id"], commits=group["commits"], digest=team_memory.digest(
        [group, run.get("code_revision"), run.get("evidence_revision"), run.get("validation"),
         run.get("integration_review"), run.get("integration_validation")]))


def _verified(db, state, run, record, receipt):
    return bool(receipt and receipt == record.get("proof") and access.execution_allowed(
        db, state, record["tester"], access.project_for_run(state, run), repos=access.repositories(run),
        environment="test", permission="test"))


def blocks_completion(db, state, run):
    record = _record(state, run)
    if not record or not record["findings"]:
        return False
    return (not _valid(db, state, run, record) or _basis(state, run) != record["basis"]
            or not _verified(db, state, run, record, _proof(state, run)))


def repairs(state, run):
    record = _record(state, run)
    return deepcopy(record["findings"]) if record and record["basis"] == _basis(state, run) else []


def for_repository(rows, task, paths):
    return [r for r in rows if r["repo"] == task["repo"] and r["commit"] == task["base"] and r["path"] in paths]


def require_current(db, state, run):
    record = _record(state, run)
    if record and record["findings"] and (not _valid(db, state, run, record) or record["basis"] != _basis(state, run)):
        raise PlatformError("规则修复的授权或依据已变化，请重新核对", 403)


def _clock(version, run):
    plan = run.get("requirement_design")
    source = "\n".join(c["text"] for c in plan["clauses"]) if plan else version["source"]
    return rule_conflicts.coupon_clock(source)


def view(db, state, actor, req, version, conflicts):
    project = req["project"]
    if not access.allowed(state, actor, project, environment="test"):
        return None
    run = team_evidence._delivery(state, req, version["number"], access.project_repositories(state["projects"][project]))
    if run.get("kind") != "tracked" or not (clock := _clock(version, run)):
        return None
    record = _record(state, run)
    receipt = _proof(state, run)
    applicable = (all(c["decision"] for c in conflicts) and
                  (run.get("requirement_design") or {}).get("rulings", []) == rule_conflicts.required(conflicts))
    current = (version["number"] == req.get("active") == len(req["revisions"])
               and version["status"] == "confirmed" and run["status"] != "superseded")
    staff = []
    try:
        staff = _pins(state, run)
    except PlatformError:
        pass
    blocked = ""
    if not current or not applicable:
        blocked = "规则或版本已变化，请重新确认设计与交付"
    elif actor.role not in {"editor", "owner"}:
        blocked = "当前身份仅可查阅"
    elif not staff:
        blocked = "请为开发、研发和测试岗位授权本轮仓库及测试环境"
    elif run.get(manual_completion.RECORDS):
        blocked = "已标记上线，请在新版本核对"
    elif (run.get("workflow") or {}).get("status") == "active":
        blocked = "交付执行中，完成后可核对"
    status, tasks = "ready", []
    if record:
        status = record["status"]
        if not applicable or not _valid(db, state, run, record) or _basis(state, run) != record["basis"]:
            status = "stale"
        elif record["findings"]:
            status = "verified" if _verified(db, state, run, record, receipt) else "repair"
            tasks = [dict(role="engineering", label="按裁决修复判定时点", status="已提交" if receipt else "待修复"),
                     dict(role="qa", label="同组复验修复与验收场景",
                          status="已通过" if status == "verified" else "待复验" if receipt else "等待提交")]
    can_scan = not blocked and status in {"ready", "stale"}
    can_retest = not blocked and status == "repair" and bool(receipt)
    if can_retest and not access.allowed(state, actor, project, environment="test", permission="test"):
        can_retest, blocked = False, "缺少本项目测试执行权限"
    if not blocked and status == "repair" and not receipt:
        blocked = "等待本轮提交与检查通过，多仓须研发和测试对同组联调"
    token = team_memory.digest([_basis(state, run), access.subject(db, state, actor, project), staff, receipt,
                                run.get("code_revision"), record, status, blocked])
    shown = record if record and status != "stale" else {}
    verified = receipt if status == "verified" else {}
    return dict(token=token, run=run["key"], status=status, rule=LABELS[clock], can_scan=can_scan,
                can_retest=can_retest, blocked=blocked, tasks=tasks, model=shown.get("model", ""),
                usage=shown.get("usage", {}), checked=shown.get("checked", 0), limited=shown.get("limited", False),
                findings=shown.get("findings", []), group=verified.get("group", ""), commits=verified.get("commits", []),
                corrections=shown.get("corrections", []) if verified else [])


def _select(model, rule, authorize):
    # No repository text, credentials, filenames or user-entered instructions go to the model.
    schema = {"type": "object", "properties": {"field": {"type": "string", "enum": sorted(LABELS)}},
              "additionalProperties": False, "required": ["field"]}
    request = dict(model=model["model"], temperature=0, max_tokens=65, cache_prompt=False,
                   messages=[dict(role="system", content="按已裁决的规则选出判断券有效期的时间字段。"
                                  "accepted_at 表示首次受理时间，paid_at 表示支付回执时间。只返回 field。"),
                             dict(role="user", content=rule)],
                   response_format=dict(type="json_schema", json_schema=dict(name="rule_clock", strict=True, schema=schema)))
    try:
        answer = model_transport.chat(model, request, authorize=authorize, timeout=90)
        choice = answer["choices"][0]
        result = json.loads(choice["message"]["content"])
        if choice["finish_reason"] != "stop" or result != {"field": next(k for k, v in LABELS.items() if v == rule)}:
            raise ValueError
        usage = answer.get("usage") or {}
        return result["field"], {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                                 if type(usage.get(k)) is int and usage[k] >= 0}
    except (IndexError, AttributeError, KeyError, TypeError, ValueError, OSError):
        raise PlatformError("本机 Qwen 没有返回与裁决一致的字段，未写入结果或切换模型", 502) from None


def apply(platform, actor, action, payload):
    from . import product_teams
    if set(payload) != {"requirement", "version", "token"}:
        raise PlatformError("请从产品团队的当前版本核对实现", 400)
    address = {k: payload[k] for k in ("requirement", "version")}
    scan = action == SCAN

    def read(db):
        member = maintenance.check_actor(db, actor, registered=True)
        state = platform.store.load(db, actor.workspace)
        if not state:
            raise PlatformError("工作区已变化", 404)
        board = product_teams.preview(db, state, member, address)
        info = board.get("implementation")
        if not info or payload["token"] != info["token"] or not info["can_scan" if scan else "can_retest"]:
            raise PlatformError("授权、规则或提交证据已变化，或尚未满足核对条件", 409)
        return member, state, state["runs"][info["run"]], info

    with platform.store.transaction(write=False) as db:
        _, state, run, info = read(db)
    material = rule_evidence.inspect(platform.tracked, actor.workspace, run, candidate=not scan)
    if scan:
        from . import development
        model = development.default_model(platform.models, actor.workspace)
        if (not model or model.get("runtime") != managed_qwen.RUNTIME or model.get("id") != models.QWEN_ID
                or model.get("model") != models.QWEN_MODEL):
            raise PlatformError("受管本机 Qwen 不可用，未切换到外部模型", 503)

        @contextmanager
        def authorize():
            with platform.store.transaction() as db:
                read(db)
                yield

        expected, usage = _select(model, info["rule"], authorize)
        findings = []
        for row in material["rows"]:
            if row["actual"] != expected:
                item = {k: v for k, v in row.items() if k != "alias"}
                findings.append(dict(item, expected=expected, replacement=rule_evidence.replace_field(row, expected)))
    with platform.store.transaction() as db:
        member, state, run, info = read(db)
        project = access.project_for_run(state, run)
        if scan:
            previous = _record(state, run)
            if previous and previous["findings"] and previous["rows"] != material["rows"]:
                raise PlatformError("已登记的基线证据不一致，请重新核对")
            status = "repair" if findings else "matched" if material["rows"] and not material["limited"] else "unknown"
            state.setdefault(LEDGER, {})[run["key"]] = dict(
                **material, status=status, findings=findings, expected=expected, usage=usage, model=model["id"],
                basis=_basis(state, run), employees=_pins(state, run), actor=access.subject(db, state, member, project), at=now())
            label = "已交研发修复并安排测试复验" if findings else "完成规则实现核对"
        else:
            record = _record(state, run)
            if material["limited"] or not rule_evidence.corrected(record["rows"], material["rows"], record["expected"]):
                raise PlatformError("候选实现仍有差异或原判断位置缺失，不能通过复验")
            record.update(proof=_proof(state, run), corrections=material["rows"], tested_at=now(),
                          tester=access.subject(db, state, member, project))
            label = "规则修复已通过同组复验"
        activity(state, label, run["key"], run["key"], actor=member)
        platform.store.save(db, actor.workspace, state)
        return product_teams.preview(db, state, member, address)
