"""Local-only acceptance for AC-03 across four fresh platform processes.

Run python3 -B -m tests.assistance_delivery_live with managed Qwen enabled for lab.
The owners, their interpretation of the existing rule, and approvals are simulated.
Git, model calls, platform database, Spring Boot, MySQL and HTTP sandbox are real.
There is no production payment, inventory adjustment, coupon issue or release.
"""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
from time import monotonic
from unittest.mock import patch

from rdplatform import business_gates, maintenance, models, model_transport, spring_sandbox, spring_service
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from rdplatform.tracked import TrackedDelivery
from tests import assistance_project as service
from tests.spring_scenario import SOURCE as SPRING
from tests.transaction_delivery_live import ACTIONS, AUTHOR, OWNER, register
from tests.workspace_cleanup import cleanup_workspace

QUESTION = "取消时券有效，补发时券已过期，是否仍应返券？"
SOURCE = SPRING.replace("## 验收标准", f"## 执行前澄清\n- {QUESTION}\n\n## 验收标准")
PEER = Actor("模拟负责人乙", "lab", "owner", "reviewer-b")
OWNERS = (OWNER, PEER)


def _open(directory, bindings):
    app = Platform(directory, **bindings, dispatch_workers=2)
    maintenance.register_bootstrap(app.store, (*OWNERS, AUTHOR))
    return app


def _stored(app, key):
    with app.store.transaction(write=False) as db:
        return app.store.load(db, OWNER.workspace)["runs"][key]


def _idle(app, key):
    assert not app.dispatch._running and not app.dispatch._client_assignments
    assert not any(step.get("lease") for step in _stored(app, key)["workflow"]["stages"])
    with app.tracked.validation_slot(OWNER.workspace, key) as slot:
        assert slot is not None
    return dict(leases=0, running=0, client_assignments=0, validation_slot_free=True)


def _answer(app, report, actor):
    return app.apply(actor, "answer_assistance", dict(
        run=report["key"], assistance=report["waiting"]["id"], message="msg-confirm-" + actor.identity,
        decision="confirm", answer=f"{actor.name}依据已复核的 AC-03，按取消时有效判断，补发仍返同一张券，仅确认测试口径。"))


def _denied(app, report, actor, statuses):
    try:
        _answer(app, report, actor)
    except PlatformError as error:
        assert error.status in statuses, (error.status, str(error))
        return error.status
    raise AssertionError("An unauthorized or conflicting reply was accepted")


def _prepare(app, report):
    calls = []

    def observe(model, request, reply):
        assert models.is_local(model) and model["id"] == models.QWEN_ID and model["runtime"] == "managed-qwen"
        name = request["response_format"]["json_schema"]["name"]
        if reply is None:
            repo = json.loads(request["messages"][-1]["content"])["repository"] if name == "source_edits" else None
            calls.append(dict(operation=name, repo=repo, model=model["id"]))
        else:
            assert reply["usage"]["total_tokens"] > 0
            calls[-1].update(request=reply["id"], tokens=reply["usage"]["total_tokens"])

    def op(action, actor=OWNER, **payload):
        if action == "review_requirement_item":
            payload["note"] = "保留 AC-03 原业务动作，在执行测试前由负责人确认适用时点。"
        if action == "review_document_suggestions":
            for question in payload["answers"]:
                question["note"] = "按已确认的取消单核对结果，执行前澄清项必须先由负责人答复。"
        result = app.apply(actor, action, payload)
        if action == "create_project":
            report["project"] = result["id"]
            os.environ["AI_RD_SPRING_TRUST_JSON"] = service.attested(result["id"])
        return result

    with model_transport.observe_chat(observe, require_authorization=True):
        base, origin = register(app, op, mode="existing", source=SOURCE)
        draft = op("generate_acceptance_cases", AUTHOR, **base)
        assert draft["status"] == "pending" and len(draft["cases"]) == 15
        assert {(c["repo"], c["expected"], c["fault"]) for c in draft["cases"]} == {
            (repo, value, fault) for repo, value in ACTIONS.items() for fault in spring_sandbox.FAULTS}
        approved = op("review_acceptance_cases", **base, token=draft["token"], decision="approve",
                      note="模拟复核，核对三仓金额、数量和五类边界。AC-03 有效时点需在测试执行前请负责人确认。")
        assert approved["status"] == "approved" and approved["cases"] == draft["cases"]
        key = op("start_delivery", **base)["key"]
        op("start_workflow", run=key, development_model=models.QWEN_ID,
           source_paths="\n".join(repo + ":" + spring_service.PATH for repo in ACTIONS))
        for _ in range(12):
            if not app.dispatch.tick():
                break
        view = app.view(OWNER)["runs"][key]
        wait = view.get("assistance")
        assert wait and wait["status"] == "waiting" and wait["can_answer"], view["workflow"]["stages"][-1]["detail"]
        assert wait["question"] == QUESTION and wait["criterion"] == "AC-03" and wait["role"] == "测试"
        assert view["completion"]["confirmation"] is None and not view["business_gate"]["history"]
        stored = _stored(app, key)
        stages = stored["workflow"]["stages"]
        assert [row["status"] for row in stages] == ["completed"] * 3 + ["waiting_assistance"]
        assert stored["integration_review"]["passed"] and stored["integration_review"]["group"] == stored["commit_group"]["id"]
        assert not any(app.dispatch.tick() for _ in range(3))
        assert stored == _stored(app, key)
        assert len(calls) == 6 and {c["repo"] for c in calls if c["operation"] == "source_edits"} == ACTIONS.keys()
        assert sorted(c["operation"] for c in calls) == sorted(
            ["document_review", "transaction_cases", "assistance_cases"] + ["source_edits"] * 3)
        report.update(**base, key=key, origin=origin, calls=calls, cases=approved["cases"], review_sha256=approved["token"],
                      waiting=wait, group=stored["commit_group"], idle=_idle(app, key), idle_ticks=3,
                      workflow=stored["workflow"]["id"], review=stored["integration_review"])


def _revoked(app, directory, bindings, report, responder=None):
    """Fork the waiting/answered SQLite checkpoint, never change grants on the successful branch."""
    key = report["key"]
    directory.mkdir()
    with closing(sqlite3.connect(app.store.path)) as src, closing(sqlite3.connect(directory / "platform.sqlite3")) as dst:
        src.backup(dst)
    copy = _open(directory, bindings)
    if responder:
        admin = next(owner for owner in OWNERS if owner != responder)
        for status in ("disabled", "active"):
            copy.apply(admin, "set_member_status", dict(member=responder.identity, status=status))
        denial = None
    else:
        employee = _stored(copy, key)["workflow"]["stages"][-1]["assignee"]["id"]
        scope = dict(kind="employee", subject=employee, project=report["project"])
        copy.apply(OWNER, "revoke_access_grant", scope)
        copy.apply(OWNER, "set_access_grant", dict(**scope, repos=list(ACTIONS), environments={"test": ["test"]}))
        denial = _denied(copy, report, OWNER, (403, 409))
    for _ in range(3):
        changed, job = copy.dispatch.advance()
        assert job is None
        if not changed:
            break
    assert not changed
    view = copy.view(OWNER)["runs"][key]
    assert view["assistance"]["status"] == "stale" and not view["business_gate"]["history"]
    return dict(status="stale", reply_denied=denial, jobs=0, **_idle(copy, key))


def _race(app, report):
    key = report["key"]
    assert all(app.view(owner)["runs"][key]["assistance"]["can_answer"] for owner in OWNERS)
    assert not app.dispatch.tick()
    report["editor_denied"] = _denied(app, report, AUTHOR, (403,))
    ready = Barrier(2)

    def reply(owner):
        ready.wait(timeout=10)
        try:
            result = _answer(app, report, owner)
        except PlatformError as error:
            assert error.status == 409
            return error.status
        assert result["id"] == report["waiting"]["id"] and result["duplicate"] is False
        return 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(reply, OWNERS))
    assert sorted(responses) == [200, 409]
    index = responses.index(200)
    duplicate = _answer(app, report, OWNERS[index])
    assert duplicate["duplicate"] is True
    answered = app.view(OWNER)["runs"][key]["assistance"]
    assert answered["status"] == "answered" and not answered["can_answer"]
    report.update(responses=responses, winner=index, answered=answered, duplicate_before=duplicate)


def _audit(app, stored, report):
    group = report["group"]
    commits = {item["repo"]: item["commit"] for item in group["commits"]}
    files = {}
    with app.tracked.group_snapshot(OWNER.workspace, commits, group=group["id"], tasks=stored["tasks"]) as root:
        for repo in ACTIONS:
            pins = spring_service.trusted_versions(OWNER.workspace, report["project"], repo)
            assert pins
            text = spring_service.checked_sources(root / repo, pins)[spring_service.PATH]
            assert text == service.source(repo, spring_service.healthy())
            files[repo] = dict(path=spring_service.PATH, sha256=sha256(text.encode()).hexdigest())
    return files


def _resume(app, directory, bindings, report):
    key = report["key"]
    peer = _open(directory, bindings)
    ready = Barrier(2)

    def dispatch(instance):
        ready.wait(timeout=10)
        return instance.dispatch.tick()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(dispatch, (app, peer)))
    assert sorted(results) == [False, True]
    assert not app.dispatch.tick() and not peer.dispatch.tick()
    report["claims"] = results
    final = app.view(OWNER)["runs"][key]
    assert final["workflow"]["status"] == "completed", final["workflow"]["stages"][-1]["detail"]
    assert final["assistance"]["status"] == "resumed"
    gate = final["business_gate"]
    assert gate["status"] == "passed" and len(gate["history"]) == 1
    row, = gate["history"]
    assert row["passed"] and row["commits"] == report["group"]["commits"] and len(row["results"]) == 15
    assert all(t["passed"] and t["group"] == report["group"]["id"] for t in row["template"].values())
    assert business_gates.same_transactions(report["cases"], row["results"], spring_sandbox.FAULTS)
    assert spring_sandbox.independent_services(row["results"])
    for case, item in zip(report["cases"], row["results"], strict=True):
        assert item["passed"] and spring_sandbox.validate_evidence(case, item)
        e = item["evidence"]
        assert e["local_count"] == e["external_count"] == e["acknowledged"] == 1
        assert e["local_total"] == e["external_total"] == ACTIONS[case["repo"]] and e["pending"] == 0
    stored = _stored(app, key)
    assert stored["workflow"]["id"] == report["workflow"] and stored["commit_group"] == report["group"]
    assert stored["integration_review"] == report["review"] and len(stored["integration_history"]) == 1
    assert len(stored["validation_history"]) == 1 and not stored["workflow"]["repairs"]
    assert business_gates.passed(stored)
    from copy import deepcopy
    row_digest = row["assistance_sha256"]
    assert len(row_digest) == 64
    edited = deepcopy(stored)
    edited[business_gates.RECEIPTS][-1]["assistance_sha256"] = "0"*64
    assert not business_gates.passed(edited)
    edited = deepcopy(stored)
    edited["workflow"]["assistance_records"][-1]["answer"] = "替换已生效的答复"
    assert not business_gates.passed(edited)
    report.update(history=gate["history"], resumed=final["assistance"], files=_audit(app, stored, report),
                  finished_idle=_idle(app, key), ready_for_manual_completion=bool(final["completion"]["confirmation"]))
    assert report["ready_for_manual_completion"]


def _phase(directory, bindings, report, phase):
    if report.get("project"):
        os.environ["AI_RD_SPRING_TRUST_JSON"] = service.attested(report["project"])
    state = directory / "state"
    app = _open(state, bindings)
    started = monotonic()
    with patch.object(TrackedDelivery, "integrate", autospec=True, side_effect=TrackedDelivery.integrate) as integrate, \
            patch.object(spring_sandbox, "execute", wraps=spring_sandbox.execute) as execute:
        if phase == "wait":
            _prepare(app, report)
            report["tester_regrant"] = _revoked(app, directory / "tester", bindings, report)
        elif phase == "answer":
            _race(app, report)
            report["owner_regrant"] = _revoked(app, directory / "owner", bindings, report, OWNERS[report["winner"]])
        elif phase == "resume":
            _resume(app, state, bindings, report)
        else:
            before = _stored(app, report["key"])
            replay = _answer(app, report, OWNERS[report["winner"]])
            assert replay["duplicate"] is True and not app.dispatch.tick()
            assert _stored(app, report["key"]) == before
            report["duplicate_after"] = replay
        report["processes"].append(dict(phase=phase, pid=os.getpid(), elapsed=round(monotonic()-started, 2),
                                        integrations=integrate.call_count, sandbox=execute.call_count))
    return report


def deliver(directory):
    directory = Path(directory)
    bindings = service.bindings(directory / "services")
    times = dict(cancelled=service.CANCELLED, expires=service.EXPIRES, replayed=service.REPLAYED)
    cancelled, expires, replayed = map(datetime.fromisoformat, times.values())
    assert cancelled < expires < replayed
    report = dict(identities="simulated", approval="simulated", production_release=False, processes=[],
                  coupon_window=times)
    for phase in ("wait", "answer", "resume", "replay"):
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
            report = pool.submit(_phase, directory, bindings, report, phase).result()
    assert len({row["pid"] for row in report["processes"]}) == 4
    assert [row["integrations"] for row in report["processes"]] == [1, 0, 1, 0]
    assert [row["sandbox"] for row in report["processes"]] == [0, 0, 1, 0]
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    tmp = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(tmp.name), ensure_ascii=False), flush=True)
    finally:
        cleanup_workspace(tmp)
