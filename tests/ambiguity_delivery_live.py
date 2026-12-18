"""Disposable local Qwen rehearsal for implicit ambiguity, answer reuse and Spring delivery.

Run python3 -B -m tests.ambiguity_delivery_live in a managed local lab workspace.
Add --without-history for the isolated control using the same requirement and seed trees.
Owners, approvals, historical policy and the business clock are simulated. All state
goes through platform actions. No model output, worker, code change or gate is faked.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sys
import tempfile
from threading import Barrier
from time import monotonic
from unittest.mock import patch

from rdplatform import models, model_transport, spring_sandbox, spring_service
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import TrackedDelivery
from tests import assistance_delivery_live as prior, assistance_project as service, role_delivery_live as roles
from tests.assistance_delivery_live import OWNERS
from tests.spring_scenario import SOURCE as SPRING
from tests.transaction_delivery_live import ACTIONS, AUTHOR, OWNER, register
from tests.workspace_cleanup import cleanup_workspace

TITLE = "门店订单部分取消"
SOURCE = SPRING.replace("这次取消已确认，优惠券仍有效。",
                        "取消确认时优惠券仍有效。服务恢复后才补发，此时该券已经过期。\n"
                        "门店按原退款时限受理，库存按原释放规则处理。")
FOLLOW = SOURCE.replace("## 验收标准", "门店向顾客展示这笔取消的处理进度。\n\n## 验收标准")
ANSWER = "返券资格以取消时为准，补发时过期仍返同一张券。"
REFUND = "退款时限为24小时。"
OLD = "库存按整单数量释放。"
STOCK = "库存按本次取消数量释放。"


def _history(app, project):
    """Store a superseded policy and an active ruling, then publish the current specification."""
    def op(action, **payload):
        return app.apply(OWNER, action, payload)

    def share(index, **fields):
        row = op("preview_team_outputs", **base)["stages"][index]
        return op("save_team_output", **base, role=row["role"], token=row["token"],
                  expected_revision=row["revision"], status="shared", fields=fields)

    old = op("create_requirement", project=project, title=TITLE, source="# 业务规则\n" + OLD)
    base = dict(requirement=old["id"], version=1)
    op("confirm", **base)
    share(0, scope="门店整单取消", changes="登记原库存规则", questions="已核对库存范围")
    share(1, rules=OLD, decisions="整单取消后不再占用库存。", acceptance="释放订单全部商品。")
    op("revise", requirement=base["requirement"], source="# 业务规则\n" + STOCK)
    base["version"] = 2
    op("confirm", **base)
    board = share(0, scope=TITLE, changes="支持部分取消", questions="已核对库存与退款范围")
    c, = board["governance"]["conflicts"]
    assert c["old"] == OLD and c["new"] == STOCK
    op("resolve_team_rule", **base, token=board["governance"]["token"], conflict=c["id"],
       choice="new", reason="未取消的商品继续履约。")
    published = share(1, rules=REFUND + "\n" + STOCK, decisions="未取消的商品继续占用库存。",
                      acceptance="门店在退款时限内受理，按取消件数释放。")
    current = [r for r in published["memory"]["items"] if r["current"]]
    assert any(r["kind"] == "ruling" and r["fields"]["业务规则"] == STOCK for r in current)
    assert any(r["kind"] == "output" and REFUND in r["fields"].get("业务规则", "") for r in current)
    assert all(r["version"] == 2 for r in current)
    return dict(**base, product=published["product"], pins=[r["digest"] for r in current])


def _review(app, base, *, reused):
    draft = app.apply(AUTHOR, "generate_acceptance_cases", base)
    assert draft["status"] == "pending" and len(draft["cases"]) == 15
    assert {(c["repo"], c["expected"], c["fault"]) for c in draft["cases"]} == {
        (repo, value, fault) for repo, value in ACTIONS.items() for fault in spring_sandbox.FAULTS}
    items = draft["discovery"]
    by_id = {r["criterion"]: r for r in items}
    assert len(items) == len(by_id) == 3, items
    assert {key: r["status"] for key, r in by_id.items()} == {
        "AC-01": "resolved", "AC-02": "resolved", "AC-03": "resolved" if reused else "ask"}, items
    for ac, kind, text in (("AC-01", "knowledge", REFUND), ("AC-02", "decision", STOCK)):
        assert any(e["kind"] == kind and text in e["text"] for e in by_id[ac]["evidence"]), by_id[ac]
    assert OLD not in str(items)
    coupon = by_id["AC-03"]
    code, = [e for e in coupon["evidence"] if e["kind"] == "code" and e["repo"] == "coupon" and "补发" in e["text"]]
    expected = service.source("coupon", spring_service.starter_files()[spring_service.PATH])
    assert code["path"] == spring_service.PATH and "publish" in code["label"]
    assert "cancelled_at < expires_at" in expected.splitlines()[code["line"] - 1]
    if reused:
        assert not draft["clarifications"]
        memory, = [e for e in coupon["evidence"] if e["kind"] == "memory"]
        assert ANSWER in memory["text"]
    else:
        assert not any(e["kind"] == "memory" for r in items for e in r["evidence"])
        q, = draft["clarifications"]
        assert (q["origin"], q["role"], q["timing"], q["criterion"]) == ("inferred", "产品", "before", "AC-03")
        assert q["question"] == coupon["question"] and all(k in q["question"] for k in ("取消", "补发"))
    approved = app.apply(OWNER, "review_acceptance_cases", dict(
        **base, token=draft["token"], decision="approve", note="模拟复核，核对三仓结果、五类边界及判定依据。"))
    assert approved["status"] == "approved" and approved["cases"] == draft["cases"]
    assert approved["clarifications"] == draft["clarifications"] and approved["discovery"] == items
    return approved


def _wait(app, report):
    def op(action, actor=OWNER, **payload):
        if action == "review_requirement_item":
            payload["note"] = "已核对取消单与各仓验收范围。"
        result = app.apply(actor, action, payload)
        if action == "create_project":
            report["project"] = result["id"]
            os.environ["AI_RD_SPRING_TRUST_JSON"] = service.attested(result["id"])
            report["predecessor"] = _history(app, result["id"])
        return result

    base, origin = register(app, op, mode="existing", source=SOURCE)
    approved = _review(app, base, reused=False)
    key = op("start_delivery", **base)["key"]
    op("start_workflow", run=key, development_model=models.QWEN_ID,
       source_paths="\n".join(repo + ":" + spring_service.PATH for repo in ACTIONS))
    for _ in range(3):
        if not app.dispatch.tick():
            break
    waiting = app.view(OWNER)["runs"][key]["assistance"]
    assert waiting["status"] == "waiting" and waiting["can_answer"] and waiting["index"] == waiting["total"] == 1
    assert waiting["criterion"] == "AC-03" and waiting["role"] == "产品" and not waiting["history"]
    assert waiting["discovery"] == next(r for r in approved["discovery"] if r["criterion"] == "AC-03")
    stored = prior._stored(app, key)
    bases = {t["repo"]: t["base"] for t in stored["tasks"]}
    assert not stored.get("commit_group") and not any(t.get("change") for t in stored["tasks"])
    assert all(bases[e["repo"]] == e["commit"] for r in approved["discovery"]
               for e in r["evidence"] if e["kind"] == "code")
    assert not any(app.dispatch.tick() for _ in range(3)) and prior._stored(app, key) == stored
    report.update(**base, key=key, origin=origin, cases=approved["cases"], review_sha256=approved["token"],
                  waiting=waiting, discovery=approved["discovery"], bases=bases, idle=prior._idle(app, key),
                  workflow=stored["workflow"]["id"])


def _answer(app, report, actor):
    return app.apply(actor, "answer_assistance", dict(
        run=report["key"], assistance=report["waiting"]["id"], message="confirm-" + actor.identity,
        decision="confirm", answer=ANSWER))


def _race(app, report):
    try:
        _answer(app, report, AUTHOR)
    except PlatformError as error:
        assert error.status == 403
        report["editor_denied"] = error.status
    else:
        raise AssertionError("Editor unexpectedly accepted")
    ready = Barrier(2)

    def respond(actor):
        ready.wait(timeout=10)
        try:
            result = _answer(app, report, actor)
        except PlatformError as error:
            return error.status
        assert result["id"] == report["waiting"]["id"] and result["duplicate"] is False
        return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(respond, OWNERS))
    assert sorted(responses) == [200, 409], responses
    winner = responses.index(200)
    duplicate = _answer(app, report, OWNERS[winner])
    assert duplicate["duplicate"] is True
    answered = app.view(OWNER)["runs"][report["key"]]["assistance"]
    assert answered["status"] == "answered" and answered["answer"] == ANSWER
    assert answered["memory"] == "recorded"
    report.update(duplicate_before=duplicate, winner=winner, responses=responses, answered=answered)


def _develop(app, report):
    key = report["key"]
    for _ in range(12):
        assert app.dispatch.tick(), app.view(OWNER)["runs"][key]["workflow"]["stages"]
        stored = prior._stored(app, key)
        if stored.get("integration_review"):
            break
    assert stored["workflow"]["id"] == report["workflow"]
    assert {t["repo"]: t["base"] for t in stored["tasks"]} == report["bases"]
    assert len(stored["commit_group"]["commits"]) == 3
    review = stored["integration_review"]
    assert review["passed"] and review["group"] == stored["commit_group"]["id"]
    assert review["commits"] == stored["commit_group"]["commits"]
    report.update(group=stored["commit_group"], review=review)


def _follow(app, report):
    before = prior._stored(app, report["key"])
    report["duplicate_after"] = _answer(app, report, OWNERS[report["winner"]])
    assert report["duplicate_before"] == report["duplicate_after"]
    assert not app.dispatch.tick() and prior._stored(app, report["key"]) == before
    req = app.apply(AUTHOR, "create_requirement", dict(project=report["project"], title=TITLE, source=FOLLOW))
    assert req["id"] not in (report["requirement"], report["predecessor"]["requirement"])
    base = dict(requirement=req["id"], version=1)
    app.apply(OWNER, "confirm", base)
    review = _review(app, base, reused=True)
    report["follow"] = dict(**base, source_sha256=sha256(FOLLOW.encode()).hexdigest(),
                            discovery=review["discovery"], clarifications=review["clarifications"],
                            review_sha256=review["token"], cases=len(review["cases"]))


def _memory(app, report):
    library = app.apply(OWNER, "read_product_library", dict(
        project=report["project"], product=report["predecessor"]["product"]))
    rows = [r for r in library["items"] if r["label"] == "求助决策"]
    assert len(rows) == 1, [(r["kind"], r["label"]) for r in library["items"]]
    row, = rows
    assert row["kind"] == "decision" and row["requirement"] == report["requirement"]
    assert row["current"] and ANSWER in str(row["fields"])
    assert row["digest"] == report.setdefault("memory", row)["digest"]


def _observe(report):
    def observe(model, request, response):
        assert models.is_local(model) and model["id"] == models.QWEN_ID and model["runtime"] == "managed-qwen"
        name = request["response_format"]["json_schema"]["name"]
        if response is None:
            repo = json.loads(request["messages"][-1]["content"])["repository"] if name == "source_edits" else None
            report["calls"].append(dict(operation=name, repo=repo, model=model["id"]))
            return
        row = report["calls"][-1]
        row.update(request=response["id"], tokens=response["usage"]["total_tokens"])
        assert row["tokens"] > 0
        if name == "ambiguity_scan":
            payload = json.loads(request["messages"][-1]["content"])
            row["evidence"] = sorted({r["kind"] for r in payload["evidence"]})
            row["mapping"] = json.loads(response["choices"][0]["message"]["content"])
        print(json.dumps(row), file=sys.stderr, flush=True)

    return model_transport.observe_chat(observe, require_authorization=True)


def _phase(directory, bindings, report, phase):
    assert spring_sandbox.SCRIPT == report["script_sha256"], phase
    if report.get("project"):
        os.environ["AI_RD_SPRING_TRUST_JSON"] = service.attested(report["project"])
    state = directory / "state"
    app = prior._open(state, bindings)
    started = monotonic()
    with (_observe(report),
          patch.object(TrackedDelivery, "integrate", autospec=True, side_effect=TrackedDelivery.integrate) as integrate,
          patch.object(spring_sandbox, "_trial", wraps=spring_sandbox._trial) as trial):
        try:
            if phase == "wait":
                _wait(app, report)
                branch = dict(report, questions=[dict(waiting=report["waiting"])])
                report["employee_regrant"] = roles._employee_regrant(app, directory / "employee", bindings, branch, 0)
            elif phase == "answer":
                _race(app, report)
                report["owner_regrant"] = prior._revoked(app, directory / "owner", bindings, report, OWNERS[report["winner"]])
            elif phase == "develop":
                _develop(app, report)
            elif phase == "test":
                prior._resume(app, state, bindings, report)
                assert report["resumed"]["memory"] == "recorded"
            elif phase == "follow":
                _follow(app, report)
            if phase != "wait":
                _memory(app, report)
        except Exception:
            if report.get("key"):
                job = app.view(OWNER)["runs"][report["key"]]
                print([(s["id"], s["status"], s.get("detail")) for s in job["workflow"]["stages"]],
                      file=sys.stderr, flush=True)
            raise
        trials = [(call.args[0] if call.args else call.kwargs["case"])["id"] for call in trial.call_args_list]
        report["processes"].append(dict(phase=phase, pid=os.getpid(), elapsed=round(monotonic()-started, 2),
                                        integrations=integrate.call_count, trials=trials))
    return report


def _trees(bindings, bases):
    return {repo: GitWorkspace.git(bindings["tracked_repos"][("lab", repo)].path, "rev-parse",
                                   base + "^{tree}", local_only=True).stdout.strip()
            for repo, base in bases.items()}


def _control(directory, bindings):
    """Without a published specification and ruling the same three questions must remain open."""
    app = prior._open(directory / "control", bindings)
    project = app.apply(OWNER, "create_project", dict(name="门店售后", mode="existing", repos=",".join(ACTIONS)))
    pid = project["id"]
    app.apply(OWNER, "set_access_grant", dict(project=pid, kind="member", subject=AUTHOR.identity,
                                             repos=list(ACTIONS), environments={"test": ["read"]}))
    req = app.apply(AUTHOR, "create_requirement", dict(title=TITLE, project=pid, source=SOURCE))
    base = dict(requirement=req["id"], version=1)
    revision = app.apply(OWNER, "confirm", base)
    assert revision["source"] == SOURCE
    bases = {r["name"]: r["baseline"] for r in project["repos"]}
    control = dict(**base, project=pid, bases=bases, trees=_trees(bindings, bases), calls=[],
                   source_sha256=sha256(SOURCE.encode()).hexdigest())
    with patch.dict(os.environ, AI_RD_SPRING_TRUST_JSON=service.attested(pid)), _observe(control):
        review = app.apply(AUTHOR, "generate_acceptance_cases", base)
    assert review["status"] == "pending" and len(review["cases"]) == 15
    assert [c["operation"] for c in control["calls"]] == ["transaction_cases", "ambiguity_scan"]
    assert control["calls"][-1]["evidence"] == ["code"]
    items, questions = review["discovery"], review["clarifications"]
    expected = ["AC-01", "AC-02", "AC-03"]
    assert sorted(r["criterion"] for r in items) == expected and all(r["status"] == "ask" for r in items), items
    assert sorted(q["criterion"] for q in questions) == expected and all(q["origin"] == "inferred" for q in questions)
    assert any(e["kind"] == "code" and e["commit"] == bases["coupon"]
               for row in items if row["criterion"] == "AC-03" for e in row["evidence"])
    return dict(control, discovery=items, clarifications=questions, cases=review["cases"])


def deliver(directory, *, without_history=False):
    for source in (SOURCE, FOLLOW):
        assert not any(s in source for s in ("执行前澄清", "待确认", "？", "?", ANSWER, REFUND, STOCK))
    directory = Path(directory)
    bindings = service.bindings(directory / "services")
    if without_history:
        return _control(directory, bindings)
    times = dict(cancelled=service.CANCELLED, expires=service.EXPIRES, replayed=service.REPLAYED)
    cancelled, expires, replayed = map(datetime.fromisoformat, times.values())
    assert cancelled < expires < replayed
    report = dict(identities="simulated", approval="simulated", production_release=False, processes=[],
                  coupon_window=times, script_sha256=spring_sandbox.SCRIPT, calls=[])
    for phase in ("wait", "answer", "develop", "test", "follow"):
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
            report = pool.submit(_phase, directory, bindings, report, phase).result()
        print(json.dumps(report["processes"][-1]), file=sys.stderr, flush=True)
    calls = report["calls"]
    assert sorted(c["operation"] for c in calls) == sorted(
        ["document_review"] + ["transaction_cases", "ambiguity_scan"] * 2 + ["source_edits"] * 3)
    assert {c["repo"] for c in calls if c["operation"] == "source_edits"} == ACTIONS.keys()
    first, reused = [c["evidence"] for c in calls if c["operation"] == "ambiguity_scan"]
    assert {"decision", "knowledge", "code"}.issubset(first) and "memory" not in first and "memory" in reused
    processes = report["processes"]
    assert len({p["pid"] for p in processes}) == 5
    assert [p["integrations"] for p in processes] == [0, 0, 1, 1, 0]
    assert [p["trials"] for p in processes] == [[], [], [], [c["id"] for c in report["cases"]], []]
    report["trees"] = _trees(bindings, report["bases"])
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-history", action="store_true")
    args = parser.parse_args()
    tmp = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(tmp.name, **vars(args)), ensure_ascii=False), flush=True)
    finally:
        cleanup_workspace(tmp)
