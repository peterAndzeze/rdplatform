"""Run the six reviewed handoffs with managed local Qwen, Git and disposable Spring services.

Use python3 -B -m tests.role_delivery_live with the managed Qwen workspace lab.
Only identities, business clock and approvals are simulated. No production actions.
"""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Barrier
from time import monotonic
from unittest.mock import patch

from rdplatform import models, model_transport, spring_sandbox, spring_service
from rdplatform.domain import PlatformError
from rdplatform.tracked import TrackedDelivery
from tests import assistance_delivery_live as prior, assistance_project as service
from tests.assistance_delivery_live import OWNERS
from tests.spring_scenario import SOURCE as SPRING
from tests.transaction_delivery_live import ACTIONS, AUTHOR, OWNER, register
from tests.workspace_cleanup import cleanup_workspace

ROLES = ("需求", "产品", "开发", "研发", "测试", "测试")
CRITERIA = ("AC-01", "AC-02", "AC-01", "AC-02", "AC-01", "AC-03")
QUESTIONS = (
    "部分取消时退款只计算未履约商品吗？",
    "释放库存是否退回原门店？",
    "退款重试是否沿用同一退款单号？",
    "并发重试时释放库存是否只能生效一次？",
    "退款接口超时是否需要核对退款流水？",
    "取消时券有效，补发时券已过期，是否仍应返券？",
)
ANSWERS = (
    "本次退款只含已确认取消的两件未履约商品，共 1200 分。",
    "本次释放原门店预留库存两件。",
    "同一笔退款重试沿用原业务号。",
    "同一笔取消只释放一次库存，按原业务号核对。",
    "退款超时先核对收款侧流水，以业务号和金额对账。",
    "按取消时有效判断，补发时仍返同一张券。",
)
LINES = "\n".join(f"- {role}：{question}" for role, question in zip((*ROLES[:-1], "测试中"), QUESTIONS, strict=True))
SOURCE = SPRING.replace("## 验收标准", f"## 执行前澄清\n{LINES}\n\n## 验收标准")


@contextmanager
def _observe(report):
    def observe(model, request, response):
        assert models.is_local(model) and model["id"] == models.QWEN_ID and model["runtime"] == "managed-qwen"
        name = request["response_format"]["json_schema"]["name"]
        if response is None:
            repo = json.loads(request["messages"][-1]["content"])["repository"] if name == "source_edits" else None
            report["calls"].append(dict(operation=name, repo=repo, model=model["id"]))
        else:
            assert response["usage"]["total_tokens"] > 0
            report["calls"][-1].update(request=response["id"], tokens=response["usage"]["total_tokens"])

    with model_transport.observe_chat(observe, require_authorization=True):
        yield


def _start(app, report):
    def op(action, actor=OWNER, **payload):
        if action == "review_requirement_item":
            payload["note"] = "保留职能分工和已审核范围，逐岗确认后方可继续。"
        result = app.apply(actor, action, payload)
        if action == "create_project":
            report["project"] = result["id"]
            os.environ["AI_RD_SPRING_TRUST_JSON"] = service.attested(result["id"])
        return result

    base, origin = register(app, op, mode="existing", source=SOURCE)
    draft = op("generate_acceptance_cases", AUTHOR, **base)
    assert draft["status"] == "pending" and len(draft["cases"]) == 15
    assert {(c["repo"], c["expected"], c["fault"]) for c in draft["cases"]} == {
        (repo, value, fault) for repo, value in ACTIONS.items() for fault in spring_sandbox.FAULTS}
    questions = draft["clarifications"]
    assert [(q["role"], q["criterion"], q["question"]) for q in questions] == list(zip(ROLES, CRITERIA, QUESTIONS))
    assert [q["timing"] for q in questions] == ["before"] * 5 + ["during"]
    approved = op("review_acceptance_cases", **base, token=draft["token"], decision="approve",
                  note="模拟复核，逐岗核对处理范围。退款及库存完成对账后，确认返券适用时点。")
    assert approved["status"] == "approved" and approved["cases"] == draft["cases"]
    assert approved["clarifications"] == questions
    key = op("start_delivery", **base)["key"]
    op("start_workflow", run=key, development_model=models.QWEN_ID,
       source_paths="\n".join(repo + ":" + spring_service.PATH for repo in ACTIONS))
    report.update(**base, key=key, origin=origin, cases=approved["cases"], review_sha256=approved["token"],
                  workflow=prior._stored(app, key)["workflow"]["id"])


def _wait(app, report, i):
    key = report["key"]
    assert len(report["questions"]) == i
    for _ in range(16):
        if not app.dispatch.tick():
            break
    view = app.view(OWNER)["runs"][key]
    waiting = view.get("assistance")
    assert waiting and waiting["status"] == "waiting" and waiting["can_answer"], [
        (s["id"], s["status"], s.get("detail")) for s in view["workflow"]["stages"]]
    assert waiting["role"] == ROLES[i] and waiting["criterion"] == CRITERIA[i] and waiting["question"] == QUESTIONS[i]
    assert waiting["timing"] == ("during" if i == 5 else "before") and waiting["index"] == i+1
    assert [r["id"] for r in waiting["history"]] == [q["waiting"]["id"] for q in report["questions"]]
    assert all(r["status"] == "resumed" for r in waiting["history"])
    assert view["completion"]["confirmation"] is None and not view["business_gate"]["history"]
    stored = prior._stored(app, key)
    assert stored["workflow"]["id"] == report["workflow"]
    if i >= 3:
        assert stored["commit_group"] == report.setdefault("group", stored["commit_group"])
    if i >= 4:
        review = stored["integration_review"]
        assert review["passed"] and review["group"] == report["group"]["id"]
        assert review == report.setdefault("review", review)
    if i == 5:
        progress = waiting["progress"]
        assert progress["checked"] == 10 and progress["total"] == 15 and progress["repos"] == ["refund", "stock"]
    assert not any(app.dispatch.tick() for _ in range(3))
    assert prior._stored(app, key) == stored
    report["questions"].append(dict(waiting={k:v for k,v in waiting.items() if k != "history"},
                                    idle=prior._idle(app, key), idle_ticks=3))


def _answer(app, report, i, actor):
    ask = report["questions"][i]["waiting"]["id"]
    return app.apply(actor, "answer_assistance", dict(run=report["key"], assistance=ask,
                     message=f"reply-{ask}-{actor.identity}", decision="confirm",
                     answer=f"{actor.name}按已审 {CRITERIA[i]} 确认。{ANSWERS[i]}"))


def _denial(app, report, i, actor):
    try:
        _answer(app, report, i, actor)
    except PlatformError as error:
        return error.status
    raise AssertionError("an out-of-scope reply was accepted")


def _race(app, report, i):
    key = report["key"]
    row = report["questions"][i]
    assert all(app.view(owner)["runs"][key]["assistance"]["can_answer"] for owner in OWNERS)
    row["editor_denied"] = _denial(app, report, i, AUTHOR)
    assert row["editor_denied"] == 403
    ready = Barrier(2)

    def respond(owner):
        ready.wait(timeout=10)
        try:
            result = _answer(app, report, i, owner)
        except PlatformError as error:
            return error.status
        assert result["id"] == row["waiting"]["id"] and result["duplicate"] is False
        return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(respond, OWNERS))
    assert sorted(statuses) == [200, 409]
    winner = statuses.index(200)
    duplicate = _answer(app, report, i, OWNERS[winner])
    assert duplicate["duplicate"] is True
    answered = app.view(OWNER)["runs"][key]["assistance"]
    assert answered["status"] == "answered" and not answered["can_answer"]
    row.update(responses=statuses, winner=winner, answered={k:v for k,v in answered.items() if k != "history"},
               duplicate_before=duplicate)


def _employee_regrant(app, directory, bindings, report, i):
    # Exercise a fork of the same waiting state. Never alter the successful branch's permissions.
    directory.mkdir()
    with closing(sqlite3.connect(app.store.path)) as src, closing(sqlite3.connect(directory / "platform.sqlite3")) as dst:
        src.backup(dst)
    branch = prior._open(directory, bindings)
    key = report["key"]
    step = next(s for s in prior._stored(branch, key)["workflow"]["stages"] if s["status"] == "waiting_assistance")
    scope = dict(kind="employee", subject=step["assignee"]["id"], project=report["project"])
    branch.apply(OWNER, "revoke_access_grant", scope)
    branch.apply(OWNER, "set_access_grant", dict(**scope, repos=list(ACTIONS),
                 write_repos=list(ACTIONS) if step["id"] == "development" else [],
                 environments={"test": ["test"]} if step["id"] == "test" else {}))
    denied = _denial(branch, report, i, OWNER)
    assert denied in (403, 409)
    for _ in range(3):
        changed, job = branch.dispatch.advance()
        assert job is None
        if not changed:
            break
    assert not changed
    view = branch.view(OWNER)["runs"][key]
    assert view["assistance"]["status"] == "stale" and not view["business_gate"]["history"]
    return dict(status="stale", reply_denied=denied, jobs=0, **prior._idle(branch, key))

def _phase(directory, bindings, report, phase, i):
    assert spring_sandbox.SCRIPT == report["script_sha256"], (phase, i, "Spring script fingerprint changed")
    if report.get("project"):
        os.environ["AI_RD_SPRING_TRUST_JSON"] = service.attested(report["project"])
    state = directory / "state"
    app = prior._open(state, bindings)
    started = monotonic()
    with (_observe(report),
          patch.object(TrackedDelivery, "integrate", autospec=True, side_effect=TrackedDelivery.integrate) as integrate,
          patch.object(spring_sandbox, "execute", wraps=spring_sandbox.execute) as execute,
          patch.object(spring_sandbox, "_trial", wraps=spring_sandbox._trial) as trial):
        if phase == "wait":
            if i == 0:
                _start(app, report)
            _wait(app, report, i)
            report["questions"][i]["employee_regrant"] = _employee_regrant(
                app, directory / f"employee-{i}", bindings, report, i)
        elif phase == "answer":
            _race(app, report, i)
            row = report["questions"][i]
            row["owner_regrant"] = prior._revoked(app, directory / f"owner-{i}", bindings, report, OWNERS[row["winner"]])
        elif phase == "resume":
            prior._resume(app, state, bindings, report)
        else:
            before = prior._stored(app, report["key"])
            for index, row in enumerate(report["questions"]):
                replay = _answer(app, report, index, OWNERS[row["winner"]])
                assert replay == row["duplicate_before"]
                row["duplicate_after"] = replay
            assert not app.dispatch.tick() and prior._stored(app, report["key"]) == before
        trials = [(call.args[0] if call.args else call.kwargs["case"])["id"] for call in trial.call_args_list]
        report["processes"].append(dict(phase=phase, index=i, pid=os.getpid(), elapsed=round(monotonic()-started, 2),
                                        script_sha256=spring_sandbox.SCRIPT, integrations=integrate.call_count,
                                        sandbox=execute.call_count, trials=trials))
    return report


def deliver(directory):
    directory = Path(directory)
    bindings = service.bindings(directory / "services")
    times = dict(cancelled=service.CANCELLED, expires=service.EXPIRES, replayed=service.REPLAYED)
    cancelled, expires, replayed = map(datetime.fromisoformat, times.values())
    assert cancelled < expires < replayed
    report = dict(identities="simulated", approval="simulated", production_release=False, processes=[],
                  coupon_window=times, script_sha256=spring_sandbox.SCRIPT, calls=[], questions=[])
    phases = [(phase, i) for i in range(len(QUESTIONS)) for phase in ("wait", "answer")]
    for phase, i in [*phases, ("resume", None), ("replay", None)]:
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
            report = pool.submit(_phase, directory, bindings, report, phase, i).result()
        print(json.dumps(report["processes"][-1]), file=sys.stderr, flush=True)
    calls = report["calls"]
    assert sorted(c["operation"] for c in calls) == sorted(
        ["document_review", "transaction_cases", "assistance_cases"] + ["source_edits"] * 3)
    assert {c["repo"] for c in calls if c["operation"] == "source_edits"} == ACTIONS.keys()
    processes = report["processes"]
    assert len({p["pid"] for p in processes}) == len(processes) == 14
    assert {p["script_sha256"] for p in processes} == {report["history"][0]["script_sha256"]} == {report["script_sha256"]}
    assert sum(p["integrations"] for p in processes) == 2
    assert [(p["phase"], p["index"], p["sandbox"]) for p in processes if p["sandbox"]] == [
        ("wait", 5, 1), ("resume", None, 1)]
    expected = [c["id"] for c in report["cases"]]
    assert processes[10]["trials"] == expected[:10] and processes[12]["trials"] == expected[10:]
    assert [t for p in processes for t in p["trials"]] == expected
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    tmp = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(tmp.name), ensure_ascii=False), flush=True)
    finally:
        cleanup_workspace(tmp)
