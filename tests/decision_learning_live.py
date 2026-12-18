"""Compare independent requirements with and without confirmed project decisions.

Run python3 -B -m tests.decision_learning_live with managed local Qwen enabled for lab.
This uses disposable managed Git repos. Owners, approvals and a later date are simulated.
Model calls, generated code, workflow receipts and independent boundary checks are real.
"""
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
import tempfile
from time import monotonic
from unittest.mock import patch

from rdplatform import access, assistance_memory, maintenance, models, model_transport
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform
from tests.reviewed_delivery_live import OWNER, EDITOR, verify_snapshot
from tests.workspace_cleanup import cleanup_workspace


NOTIFICATIONS = ((3, 6), (1, 2))
SCENARIOS = (
    dict(topic="shipping", repo="freight", service="运费", function="shipping_fee",
         titles=("订单改价运费重算", "收银台运费预览"),
         clauses=("普通快递订单在重新结算时按原门槛包邮。", "普通快递订单在支付前按原门槛包邮。"),
         rule="按实付金额判断，达到门槛时免费，未达门槛收取8元。",
         measure="订单金额", unit="元", examples=((120, 0), (50, 8)), seed_examples=((110, 0), (40, 8)),
         threshold="99元", checks=((98, 8), (99, 0), (100, 0)),
         answer="普通快递实付满99元包邮。", alternate="普通快递实付满88元包邮。"),
    dict(topic="overtime", repo="attendance", service="考勤", function="allow_apply",
         titles=("员工加班自助登记", "移动端补报入口"),
         clauses=("工作日加班结束后，员工按原时限申报。", "工作日加班结束后，移动端按原时限受理申报。"),
         rule="结束后时限内含截止点，允许提交返回1，超时返回0。",
         measure="间隔", unit="小时", examples=((6, 1), (50, 0)), seed_examples=((8, 1), (60, 0)),
         threshold="24小时", checks=((23, 1), (24, 1), (25, 0)),
         answer="工作日加班结束后24小时内申报。", alternate="工作日加班结束后48小时内申报。"),
    dict(topic="support", repo="support", service="客服", function="late_reply",
         titles=("工单分发时效", "坐席超时提醒"),
         clauses=("普通工单转入队列后，客服按原时限首次响应。", "普通工单进入队列后，坐席按原时限首次响应。"),
         rule="入队后时限内含截止点，超时返回1，未超时返回0。",
         measure="耗时", unit="分钟", examples=((30, 1), (5, 0)), seed_examples=((40, 1), (6, 0)),
         threshold="15分钟", checks=((14, 0), (15, 0), (16, 1)),
         answer="普通工单在进入队列后15分钟内首次响应。", alternate="普通工单在进入队列后20分钟内首次响应。"),
)


def _setup(app, scenario):
    maintenance.register_bootstrap(app.store, (OWNER, EDITOR))
    repos = [scenario["repo"], "notice"]
    project = app.apply(OWNER, "create_project", dict(name=scenario["service"], mode="new", repos=",".join(repos)))["id"]
    app.apply(OWNER, "set_access_grant", dict(project=project, kind="member", subject=EDITOR.identity,
                                             repos=repos, environments={"test": ["read"]}))
    for person in app.apply(OWNER, "configure_employees", {}):
        role = person["role"]
        app.apply(OWNER, "set_access_grant", dict(project=project, kind="employee", subject=access.employee_id(person),
                  repos=repos, write_repos=repos if role == "业务系统开发" else [],
                  environments={"test": ["test"]} if role == "测试" else {}))
    return project


def _document(scenario, variant):
    seed = variant == "seed"
    title = scenario["titles"][0 if seed else 1]
    clause = scenario["clauses"][0 if seed else 1]
    if variant == "explicit":
        clause = scenario["answer"]
    if variant == "conflict":
        clause = scenario["alternate"]
    rows = ["# " + title, "## " + scenario["repo"], scenario["rule"],
            "## notice", "每笔办理记录通过短信和站内信各通知一次。", "## 验收标准"]
    for i, (arg, value) in enumerate(scenario["seed_examples"] if seed else scenario["examples"]):
        rows.append(f"- AC-{(1 if seed else 21) + i:02d} {clause if not i else ''}"
                    f"{scenario['service']}仓 {scenario['repo']} 的 service.py 中 {scenario['function']}，"
                    f"{scenario['measure']}为{arg}{scenario['unit']}时应返回{value}。")
    for i, (arg, count) in enumerate(NOTIFICATIONS):
        rows.append(f"- AC-{(3 if seed else 23)+i:02d} 通知仓 notice 的 service.py 中 message_count，"
                    f"记录数为{arg}时应返回{count}。")
    source = "\n".join(rows)
    assert not any(t in source for t in ("澄清", "待确认", "？", "?"))
    if variant in ("seed", "target"):
        assert scenario["threshold"] not in source and scenario["alternate"] not in source
    return title, source


def _prepare(app, project, scenario, variant):
    title, source = _document(scenario, variant)
    req = app.apply(EDITOR, "create_requirement", dict(project=project, title=title, source=source))
    base = dict(requirement=req["id"], version=1)
    assert app.apply(OWNER, "confirm", base)["source"] == source
    draft = app.apply(EDITOR, "generate_acceptance_cases", base)
    assert draft["status"] == "pending", draft
    examples = scenario["seed_examples"] if variant == "seed" else scenario["examples"]
    wanted = [(scenario["repo"], scenario["function"], *pair) for pair in examples]
    wanted.extend(("notice", "message_count", *pair) for pair in NOTIFICATIONS)
    for row, (repo, name, arg, expected) in zip(draft["cases"], wanted, strict=True):
        assert (row["repo"], row["function"]) == (repo, name), row
        assert json.dumps([row["args"], row["expected"]]) == json.dumps([[arg], expected]), row
    return base, draft


def _start(app, base, draft, scenario):
    approved = app.apply(OWNER, "review_acceptance_cases", dict(**base, token=draft["token"], decision="approve",
                         note="模拟验收复核，核对原文和调用边界。"))
    assert approved["status"] == "approved" and approved["cases"] == draft["cases"]
    key = app.apply(OWNER, "start_delivery", base)["key"]
    app.apply(OWNER, "start_workflow", dict(run=key, development_model=models.QWEN_ID,
                                             source_paths=scenario["repo"] + ":service.py\nnotice:service.py"))
    return key


def _observe(calls):
    def observe(model, request, reply):
        assert models.is_local(model) and model["id"] == models.QWEN_ID and model["runtime"] == "managed-qwen"
        name = request["response_format"]["json_schema"]["name"]
        if reply is None:
            call = dict(operation=name, model=model["id"])
            if name in ("ambiguity_scan", "source_edits"):
                payload = json.loads(request["messages"][-1]["content"])
                if name == "ambiguity_scan":
                    call["evidence"] = sorted({r["kind"] for r in payload["evidence"]})
                else:
                    call.update(repo=payload["repository"], decisions=payload.get("verified_decisions", []))
            calls.append(call)
            return
        call = calls[-1]
        assert call["operation"] == name and reply["usage"]["total_tokens"] > 0
        call.update(request=reply["id"], tokens=reply["usage"]["total_tokens"])
        if name == "source_edits":
            code = json.loads(reply["choices"][0]["message"]["content"])["replacement"]
            call["method_sha256"] = sha256(code.encode()).hexdigest()
        print(json.dumps(call, ensure_ascii=False), file=sys.stderr, flush=True)

    return model_transport.observe_chat(observe, require_authorization=True)


def _check(app, project, scenario, variant, expected):
    base, draft = _prepare(app, project, scenario, variant)
    item, = draft["discovery"]
    assert item["key"] == scenario["topic"] and item["status"] == expected, item
    assert item["criterion"] == ("AC-01" if variant == "seed" else "AC-21")
    if expected == "resolved":
        assert not draft["clarifications"]
    else:
        q, = draft["clarifications"]
        assert q["role"] == "产品" and q["origin"] == "inferred" and q["criterion"] == item["criterion"]
    return base, draft, item


def _stored(app, key):
    with app.store.transaction(write=False) as db:
        return app.store.load(db, OWNER.workspace)["runs"][key]


def _execute(path, project, scenario, variant, *, reuse, expiry):
    app = Platform(path, tracked_repos={})
    start = monotonic()
    title, source = _document(scenario, variant)
    base, draft, item = _check(app, project, scenario, variant, "resolved" if reuse else "ask")
    decisions = [r for r in item["evidence"] if r["kind"] == "memory"]
    assert bool(decisions) == reuse
    if reuse:
        assert len(decisions) == 1 and decisions[0]["text"] == scenario["answer"]
    key = _start(app, base, draft, scenario)
    initial = _stored(app, key)
    workflow = initial["workflow"]["id"]
    assert app.dispatch.tick()
    if not reuse:
        waiting = app.view(OWNER)["runs"][key]["assistance"]
        assert waiting["status"] == "waiting" and waiting["can_answer"] and waiting["can_share"]
        assert waiting["discovery"] == item and not app.dispatch.tick()
        payload = dict(run=key, assistance=waiting["id"], decision="confirm", message="test-" + key,
                       answer=scenario["answer"], share_decision=True, valid_until=expiry.isoformat())
        assert not app.apply(OWNER, "answer_assistance", payload)["duplicate"]
        app = Platform(path, tracked_repos={})
        assert app.apply(OWNER, "answer_assistance", payload)["duplicate"]
    for _ in range(20):
        if not app.dispatch.tick():
            break
    final = app.view(OWNER)["runs"][key]
    stored = _stored(app, key)
    flow = stored["workflow"]
    gate = final["business_gate"]
    if flow["status"] != "completed" or gate["status"] != "passed":
        print([(r["id"], r["status"], r.get("detail")) for r in flow["stages"]], gate, file=sys.stderr)
        raise AssertionError("model delivery did not pass")
    assert flow["id"] == workflow and flow["round"] == 1
    records = flow.get("assistance_records", [])
    assert len(records) == int(not reuse)
    assert all(r["status"] == "resumed" and r["memory"] == "recorded" and r["confirmation"] for r in records)
    repairs = sum(bool(r.get("fixed_group")) for r in flow["repairs"])
    assert repairs == len(gate["history"]) - 1
    counters = dict(answers=len(records), repairs=repairs, reused=len(decisions),
                    revisions=sum(r["decision"] == "revise" for r in records))
    assert counters == final["learning"]
    group = stored["commit_group"]
    assert len(group["commits"]) == 2 and gate["history"][-1]["group"] == group["id"]
    assert all(r["passed"] for r in gate["history"][-1]["results"])
    checks = {scenario["repo"]: (scenario["function"], None, None, scenario["checks"]),
              "notice": ("message_count", None, None, ((0, 0), (4, 8)))}
    tested = verify_snapshot(app, stored, checks)
    return dict(**base, title=title, source=source, source_sha256=sha256(source.encode()).hexdigest(),
                workflow=workflow, key=key, group=group, bases={t["repo"]: t["base"] for t in initial["tasks"]},
                counters=counters, duplicate_ignored=not reuse, review=draft["token"], item=item,
                cases=draft["cases"], history=gate["history"], elapsed=round(monotonic()-start, 2), **tested)


def _probes(path, project, scenario, expiry):
    app = Platform(path, tracked_repos={})
    # A conflicting current clause should not be silently displaced by the older decision.
    base, draft, conflict = _check(app, project, scenario, "conflict", "conflict")
    assert {r["kind"] for r in conflict["evidence"]} >= {"memory", "document"}
    key = _start(app, base, draft, scenario)
    assert app.dispatch.tick() and not app.dispatch.tick()
    waiting = app.view(OWNER)["runs"][key]["assistance"]
    assert waiting["status"] == "waiting" and not waiting["can_share"]
    assert not _stored(app, key).get("commit_group")
    answer = app.apply(OWNER, "answer_assistance", dict(run=key, assistance=waiting["id"], decision="revise",
                       message="revise-" + key, answer="业务口径冲突，退回本版并重新核对适用范围。"))
    assert not answer["duplicate"] and not app.dispatch.tick()
    blocked = app.view(OWNER)["runs"][key]
    assert blocked["workflow"]["status"] == "revision_required"
    assert blocked["learning"] == dict(answers=1, revisions=1, reused=0, repairs=0)
    _, source = _document(scenario, "explicit")
    app.apply(OWNER, "revise", dict(requirement=base["requirement"], source=source))
    revised = dict(base, version=2)
    assert app.apply(OWNER, "confirm", revised)["source"] == source
    clear = app.apply(EDITOR, "generate_acceptance_cases", revised)
    assert clear["status"] == "pending" and not clear["clarifications"]
    item, = clear["discovery"]
    assert item["status"] == "resolved" and item["key"] == scenario["topic"]
    assert any(r["kind"] == "document" for r in item["evidence"])

    # The same title and input must be screened again on the first day past expiry.
    with patch.object(assistance_memory, "today", return_value=expiry + timedelta(days=1)):
        try:
            app.apply(OWNER, "review_acceptance_cases", dict(**revised, token=clear["token"], decision="approve"))
        except PlatformError as error:
            assert error.status == 409
        else:
            raise AssertionError("stale review unexpectedly accepted")
        fresh, draft, expired = _check(app, project, scenario, "target", "ask")
        assert expired["expired_count"] == 1 and scenario["answer"] not in str(draft)
    return dict(conflict=conflict, key=key, counters=blocked["learning"], revised=revised,
                explicit=item, blocked_approval=409, expired=expired, reopened=fresh)


def _run(path, project, scenario, variant, reuse, expiry):
    calls = []
    with _observe(calls):
        run = _execute(path, project, scenario, variant, reuse=reuse, expiry=expiry)
    assert [c["operation"] for c in calls[:2]] == ["acceptance_examples", "ambiguity_scan"]
    assert ("memory" in calls[1]["evidence"]) == reuse
    edits = calls[2:]
    assert {c["repo"] for c in edits} == {scenario["repo"], "notice"}
    for call in edits:
        assert call["operation"] == "source_edits"
        if call["repo"] == "notice":
            assert not call["decisions"]
        else:
            decision, = call["decisions"]
            assert decision == dict(criterion=run["item"]["criterion"], topic=run["item"]["topic"],
                                    value=scenario["threshold"])
    return dict(run, calls=calls)


def _compare(directory, scenario):
    cold, warm = directory / "control", directory / "learning"
    project = _setup(Platform(cold, tracked_repos={}), scenario)
    shutil.copytree(cold, warm)
    expiry = assistance_memory.today() + timedelta(days=7)
    baseline = _run(cold, project, scenario, "target", False, expiry)
    seed = _run(warm, project, scenario, "seed", False, expiry)
    follow = _run(warm, project, scenario, "target", True, expiry)
    assert baseline["bases"] == seed["bases"] == follow["bases"]
    assert baseline["source_sha256"] == follow["source_sha256"] != seed["source_sha256"]
    assert baseline["cases"] == follow["cases"] and seed["title"] != follow["title"]
    assert baseline["history"][0]["script_sha256"] == follow["history"][0]["script_sha256"]
    assert {r["args"][0] for r in seed["cases"] if r["repo"] == scenario["repo"]}.isdisjoint(
        r["args"][0] for r in follow["cases"] if r["repo"] == scenario["repo"])
    assert seed["requirement"] in next(r["label"] for r in follow["item"]["evidence"] if r["kind"] == "memory")
    probes = []
    with _observe(probes):
        result = _probes(warm, project, scenario, expiry)
    assert [c["operation"] for c in probes] == ["acceptance_examples", "ambiguity_scan"] * 3
    assert "memory" not in probes[-1]["evidence"]
    return dict(topic=scenario["topic"], project=project, valid_until=expiry.isoformat(),
                cold=baseline, seed=seed, learned=follow, probes=dict(result, calls=probes))


def deliver(directory):
    results = [_compare(Path(directory) / s["topic"], s) for s in SCENARIOS]
    counts = {key: {metric: sum(r[key]["counters"][metric] for r in results)
                    for metric in ("answers", "revisions", "repairs", "reused")}
              for key in ("cold", "seed", "learned", "probes")}
    return dict(identities="simulated", approval="simulated", clock="simulated-expiry",
                production_release=False, scenarios=results, counts=counts)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    tmp = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(tmp.name), ensure_ascii=False), flush=True)
    finally:
        cleanup_workspace(tmp)
