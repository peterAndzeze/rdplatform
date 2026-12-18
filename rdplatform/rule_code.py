"""Commit-bound implementation reviews, with a constrained local model and a separate recheck."""
from contextlib import contextmanager
from copy import deepcopy
import json

from . import access, maintenance, managed_qwen, models, model_transport, rule_conflicts, rule_evidence
from . import manual_completion, rule_runtime, rule_semantics, team_evidence, team_memory
from .domain import PlatformError, activity, now, text

SCAN = "audit_rule_code"
RETEST = "retest_rule_code"
RESOLVE = "resolve_runtime_rule"
ACTIONS = {SCAN, RETEST, RESOLVE}
LABELS = {"accepted_at": "券状态以首次受理时间为准。", "paid_at": "券状态以支付回执时间为准。"}
LEDGER = "team_code_reviews"
CLOCKS = {"acceptedAt": "accepted_at", "paidAt": "paid_at"}
QUANTITIES = {"cancelledQty": "本次取消数量", "orderQty": "整单数量"}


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


def _source(db, state, run):
    if run.get("kind") != "tracked":
        return None
    return rule_runtime.source(db, state["workspace"], access.project_for_run(state, run))


def _required(db, state, run):
    if not _source(db, state, run):
        return False
    version = state["requirements"][run["requirement"]]["revisions"][run["version"]-1]
    return bool(_policies(version, run))


def _valid(db, state, run, record):
    project = access.project_for_run(state, run)
    try:
        collector = _source(db, state, run)
        if (collector or {}).get("id") != record.get("source"):
            return False
        ruling = record.get("resolver")
        if ruling and not access.execution_allowed(db, state, ruling, project, environment="test",
                                                   permission="test", repos=access.repositories(run)):
            return False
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
    if _required(db, state, run) and not (record and record.get("source")):
        return True
    if not record or not (record["findings"] or record.get("java")):
        return False
    return (not _valid(db, state, run, record) or _basis(state, run) != record["basis"]
            or not _verified(db, state, run, record, _proof(state, run)))


def repairs(state, run):
    record = _record(state, run)
    return deepcopy(record["findings"]) if record and record["basis"] == _basis(state, run) else []


def for_repository(rows, task, paths):
    # A developer receives only the editable line from its own approved files.
    allowed = {"repo", "path", "commit", "kind", "line", "method", "original", "actual", "expected", "replacement"}
    return [{k: v for k, v in r.items() if k in allowed} if "chain" in r else r for r in rows
            if r["repo"] == task["repo"] and r["commit"] == task["base"] and r["path"] in paths]


def guard_delivery(db, state, run):
    if _source(db, state, run) or (_record(state, run) or {}).get("source"):
        require_current(db, state, run)


def require_current(db, state, run):
    record = _record(state, run)
    if _required(db, state, run) and not (record and record.get("source")):
        raise PlatformError("请先核对本轮运行回执和静态实现", 409)
    if record and record["status"] == "disputed":
        raise PlatformError("运行结果存在差异，请在产品团队裁决后再继续交付", 409)
    if (record and (record["findings"] or record.get("source"))
            and (not _valid(db, state, run, record) or record["basis"] != _basis(state, run))):
        raise PlatformError("规则修复的授权或依据已变化，请重新核对", 403)


def _policies(version, run):
    # A ruling may replace the value and remove the aliases from the design.
    # Retain the original version's numbering, never the flattened plan's.
    original = rule_semantics.policies(version["source"])
    plan = run.get("requirement_design")
    adopted = rule_semantics.policies("\n".join(c["text"] for c in plan["clauses"])) if plan else original
    return {k: dict(original[k], proposed=original[k]["value"], value=adopted[k]["value"])
            for k in ("refund", "stock", "coupon") if k in adopted and k in original}


def _summary(facts):
    labels = []
    if "refund" in facts:
        labels.append("退款时限为" + facts["refund"]["value"] + "天。")
    if "stock" in facts:
        labels.append("库存释放数量为" + QUANTITIES[facts["stock"]["value"]] + "。")
    if "coupon" in facts:
        labels.append(LABELS[CLOCKS[facts["coupon"]["value"]]])
    return "".join(labels)


def view(db, state, actor, req, version, conflicts):
    project = req["project"]
    if not access.allowed(state, actor, project, environment="test"):
        return None
    run = team_evidence._delivery(state, req, version["number"], access.project_repositories(state["projects"][project]))
    if run.get("kind") != "tracked" or not (facts := _policies(version, run)):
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
    collector = _source(db, state, run)
    if collector and not blocked and not access.allowed(state, actor, project, environment="test", permission="test"):
        blocked = "运行核对和裁决需本项目测试执行权限"
    status, tasks = "ready", []
    if record:
        status = record["status"]
        if not applicable or not _valid(db, state, run, record) or _basis(state, run) != record["basis"]:
            status = "stale"
        elif record["findings"] or (record.get("java") and status == "matched"):
            if _verified(db, state, run, record, receipt):
                status = "verified"
            label = "按裁决修复规则差异" if record["findings"] else "保持基线规则"
            tasks = [dict(role="engineering", label=label, status="已提交" if receipt else "待提交"),
                     dict(role="qa", label="同组复验修复与验收场景",
                          status="已通过" if status == "verified" else "待复验" if receipt else "等待提交")]
    can_scan = not blocked and status in {"ready", "stale", "unknown"}
    needs_check = status == "repair" or (status == "matched" and record.get("java"))
    can_retest = not blocked and bool(needs_check and receipt)
    if can_retest and not access.allowed(state, actor, project, environment="test", permission="test"):
        can_retest, blocked = False, "缺少本项目测试执行权限"
    if not blocked and needs_check and not receipt:
        blocked = "等待本轮提交与检查通过，多仓须研发和测试对同组联调"
    can_resolve = not blocked and status == "disputed" and bool(collector)
    token = team_memory.digest([_basis(state, run), access.subject(db, state, actor, project), staff, receipt,
                                collector["id"] if collector else None,
                                run.get("code_revision"), record, status, blocked])
    shown = record if record and status != "stale" else {}
    verified = receipt if status == "verified" else {}
    if shown and not shown.get("java") and "coupon" in facts:
        facts = {"coupon": facts["coupon"]}
    runtime = None
    if collector:
        ticket = rule_runtime.challenge(collector, state["workspace"], project, run, facts, token,
                                        receipt if can_retest else None) if can_scan or can_retest else None
        runtime = dict(challenge=ticket, static=shown.get("static", []), decision=shown.get("decision"),
                       differences=shown.get("differences", []),
                       candidate_static=shown.get("candidate_static", []) if verified else [])
        if collector.get("stream"):
            runtime["stream"] = collector["stream"]
    return dict(token=token, run=run["key"], status=status, rule=_summary(facts), can_scan=can_scan,
                runtime=runtime, can_resolve=can_resolve,
                policies=facts, reason=shown.get("reason", ""), locations=shown.get("rows", []) if shown.get("java") else [],
                can_retest=can_retest, blocked=blocked, tasks=tasks, model=shown.get("model", ""),
                usage=shown.get("usage", {}), checked=shown.get("checked", 0), limited=shown.get("limited", False),
                findings=shown.get("findings", []), group=verified.get("group", ""), commits=verified.get("commits", []),
                corrections=shown.get("corrections", []) if verified else [])


def _select(model, rule, authorize, *, java=None):
    # No repository text, credentials, filenames or user-entered instructions go to the model.
    schema = {"type": "object", "properties": {"field": {"type": "string", "enum": sorted(LABELS)}},
              "additionalProperties": False, "required": ["field"]}
    request = dict(model=model["model"], temperature=0, max_tokens=65, cache_prompt=False,
                   messages=[dict(role="system", content="按已裁决的规则选出判断券有效期的时间字段。"
                                  "accepted_at 表示首次受理时间，paid_at 表示支付回执时间。只返回 field。"),
                             dict(role="user", content=rule)],
                   response_format=dict(type="json_schema", json_schema=dict(name="rule_clock", strict=True, schema=schema)))
    if java:
        fields = {"refund": {"type": "string", "pattern": "^[1-9][0-9]*$"},
                  "stock": {"type": "string", "enum": sorted(QUANTITIES)},
                  "coupon": {"type": "string", "enum": sorted(CLOCKS)}}
        schema.update(properties={k: fields[k] for k in java}, required=list(java))
        request["response_format"]["json_schema"]["name"] = "rule_java"
        request["messages"][0]["content"] = (
            "按已裁决的业务规则选择对应的 Java 取值，仅输出指定字段的 JSON。"
            "refund 为时限天数的数字字符串。stock 取 cancelledQty 表示本次取消数量，orderQty 表示整单数量。"
            "coupon 取 acceptedAt 表示首次受理时间，paidAt 表示支付回执时间。")
    try:
        answer = model_transport.chat(model, request, authorize=authorize, timeout=90)
        choice = answer["choices"][0]
        result = json.loads(choice["message"]["content"])
        expected = java or {"field": next(k for k, v in LABELS.items() if v == rule)}
        if choice["finish_reason"] != "stop" or result != expected:
            raise ValueError
        usage = answer.get("usage") or {}
        return (result if java else result["field"]), {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                                 if type(usage.get(k)) is int and usage[k] >= 0}
    except (IndexError, AttributeError, KeyError, TypeError, ValueError, OSError):
        raise PlatformError("本机 Qwen 没有返回与裁决一致的字段，未写入结果或切换模型", 502) from None


def _compare_runtime(material, captured, ticket, facts):
    if (not material.get("java") or material["limited"]
            or sorted(r["kind"] for r in material["rows"]) != sorted(facts)
            or not material.get("executed")):
        raise PlatformError(material.get("reason") or "请核对静态与运行路径的提交、方法和行号", 409)
    for row in material["executed"]:
        trace = captured["traces"][row["kind"]]
        row["probe"] = trace["probe"]
        if "message" in trace:
            row["message"] = trace["message"]
    static = material["rows"]
    material.update(rows=material.pop("executed"), static=static, source=ticket["source"],
                    capture=captured["digest"], collected=captured["collected"])
    material["differences"] = sorted({r["kind"] for r in [*material["rows"], *static]
                                      if r["actual"] != facts[r["kind"]]["value"]})


def _resolve(db, state, member, run, payload):
    reason = text(payload, "reason", 500)
    if team_evidence._SENSITIVE.search(reason):
        raise PlatformError("请移除理由中的敏感信息", 400)
    record = _record(state, run)
    expected = record["expected"]
    findings = {}
    for row in [*record["static"], *record["rows"]]:
        value = expected[row["kind"]]
        if row["actual"] != value:
            key = row["kind"], row["repo"], row["path"], row["line"], row["anchor"]
            findings[key] = dict(row, expected=value)
    if not findings:
        raise PlatformError("本轮没有待裁决的运行差异", 409)
    record.update(status="repair", findings=list(findings.values()),
                  resolver=access.subject(db, state, member, access.project_for_run(state, run)),
                  decision=dict(reason=reason, by=member.name, at=now()))
    activity(state, "已确认按业务裁决修复执行路径，并安排同组复验", run["key"], run["key"], actor=member)


def apply(platform, actor, action, payload):
    from . import product_teams
    keys = {"requirement", "version", "token"}
    if action == RESOLVE:
        keys.add("reason")
    if set(payload) != keys:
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
        capability = {SCAN:"can_scan", RETEST:"can_retest", RESOLVE:"can_resolve"}[action]
        if not info or payload["token"] != info["token"] or not info[capability]:
            raise PlatformError("授权、规则或提交证据已变化，或尚未满足核对条件", 409)
        return member, state, state["runs"][info["run"]], info

    if action == RESOLVE:
        with platform.store.transaction() as db:
            member, state, run, _ = read(db)
            _resolve(db, state, member, run, payload)
            platform.store.save(db, actor.workspace, state)
            return product_teams.preview(db, state, member, address)

    with platform.store.transaction(write=False) as db:
        _, state, run, info = read(db)
        ticket = (info["runtime"] or {}).get("challenge")
        captured = rule_runtime.read(db, ticket) if ticket else None
    facts = info["policies"]
    material = rule_evidence.inspect(platform.tracked, actor.workspace, run, candidate=not scan, policies=facts,
                                     traces=captured["traces"] if captured else None)
    if captured:
        _compare_runtime(material, captured, ticket, facts)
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

        findings = []
        if material.get("java"):
            expected, usage = _select(model, info["rule"], authorize, java={k:f["value"] for k,f in facts.items()})
            rows = material["rows"]
            if material["limited"] or {r["kind"] for r in rows} != set(expected) or any(not r.get("chain") for r in rows):
                material.update(limited=True, rows=[], reason=material.get("reason") or "未找到完整的 Java 规则调用链")
            else:
                findings = [dict(r, expected=expected[r["kind"]]) for r in rows if r["actual"] != expected[r["kind"]]]
        elif "coupon" in facts:
            expected, usage = _select(model, _summary({"coupon": facts["coupon"]}), authorize)
            if len(facts) > 1:
                material["reason"] = "本次仅核对 Python 返券时点，其他规则未找到 Java 实现。"
            for row in material["rows"]:
                if row["actual"] != expected:
                    item = {k: v for k, v in row.items() if k != "alias"}
                    findings.append(dict(item, expected=expected, replacement=rule_evidence.replace_field(row, expected)))
        else:
            raise PlatformError("未找到可核对当前规则的 Java 源文件，请核对交付范围", 409)
    with platform.store.transaction() as db:
        member, state, run, info = read(db)
        project = access.project_for_run(state, run)
        if captured:
            rule_runtime.consume(db, ticket, captured)
        if scan:
            previous = _record(state, run)
            if captured and previous:
                prior = previous.get("static", previous["rows"])
                if previous.get("source") and not rule_evidence.corrected(
                        previous["rows"], material["rows"], {r["kind"]:r["actual"] for r in previous["rows"]}):
                    raise PlatformError("同一基线的运行路径或实测判定已变化，请重新核实交付范围", 409)
                if prior and prior != material["static"]:
                    raise PlatformError("已登记的静态证据不一致，请核对基线", 409)
            elif previous and (previous["findings"] or previous.get("java")) and (
                    previous.get("java") != material.get("java") or
                    (previous["rows"] and previous["rows"] != material["rows"])):
                raise PlatformError("已登记的基线证据不一致，请重新核对")
            status = "repair" if findings else "matched" if material["rows"] and not material["limited"] else "unknown"
            if captured and material["differences"]:
                status, findings = "disputed", []
            state.setdefault(LEDGER, {})[run["key"]] = dict(
                **material, status=status, findings=findings, expected=expected, usage=usage, model=model["id"],
                basis=_basis(state, run), employees=_pins(state, run), actor=access.subject(db, state, member, project), at=now())
            label = "已交研发修复并安排测试复验" if findings else "完成规则实现核对"
            if status == "disputed":
                label = "运行或静态实现与业务规则不符，等待裁决"
        else:
            record = _record(state, run)
            if (material["limited"] or material.get("java") != record.get("java")
                    or not rule_evidence.corrected(record["rows"], material["rows"], record["expected"])):
                raise PlatformError("候选实现仍有差异或原判断位置缺失，不能通过复验")
            if captured:
                if rule_runtime.inputs(record["rows"]) != rule_runtime.inputs(material["rows"]):
                    raise PlatformError("复验必须使用与基线一致的探针输入", 409)
                if (material["differences"] or not rule_evidence.corrected(record["static"], material["static"], record["expected"])
                        or {r["trace"] for r in record["rows"]} & {r["trace"] for r in material["rows"]}):
                    raise PlatformError("请核对同组静态实现，并重新采集实际执行路径", 409)
                record.update(candidate_static=material["static"], candidate_capture=material["capture"],
                              candidate_collected=material["collected"])
            record.update(proof=_proof(state, run), corrections=material["rows"], tested_at=now(),
                          tester=access.subject(db, state, member, project))
            label = "规则修复已通过同组复验"
        activity(state, label, run["key"], run["key"], actor=member)
        platform.store.save(db, actor.workspace, state)
        return product_teams.preview(db, state, member, address)
