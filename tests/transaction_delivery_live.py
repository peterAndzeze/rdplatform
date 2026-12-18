"""Rehearse a reviewed Java delivery in disposable projects with real local Qwen.

Run python3 -m tests.transaction_delivery_live with the managed Qwen runtime
enabled for lab. No production credentials, services or release targets are used.
"""
import json
import tempfile
from copy import deepcopy
from hashlib import sha256
from time import monotonic

from rdplatform import access, business_gates, java_sandbox, maintenance, manual_completion, models, model_transport
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.transaction_scenario import SOURCE


OWNER = Actor("模拟负责人", "lab", "owner", "reviewer")
AUTHOR = Actor("模拟产品", "lab", "editor", "author")
ACTIONS = {"refund": 1200, "stock": 2, "coupon": 1}
DEFECTS = {"refund": {"stable": False}, "stock": {"deduplicate": False},
           "coupon": {"atomic": False, "retry": False}}


def initial_faults(model, requirement, base, files, **options):
    """A controlled first candidate. This injector is never called for a repair."""
    assert not requirement.get("repair") and set(files) == {"Effect.java"}
    repo = requirement["repository"]
    policy = dict(retry=True, stable=True, deduplicate=True, atomic=True) | DEFECTS[repo]
    return {"edits": [dict(path="Effect.java", old=files["Effect.java"], new=java_sandbox.render(**policy))]}, {
        "request": "injected-" + repo}


def require_denial(func):
    try:
        func()
    except PlatformError as error:
        assert error.status == 409, str(error)
        return error.status
    raise AssertionError("an unreviewed or obsolete group was accepted")


def register(app, op, *, source=SOURCE, mode="new"):
    project = op("create_project", name="门店售后", mode=mode, repos=",".join(ACTIONS))["id"]
    op("set_access_grant", project=project, kind="member", subject=AUTHOR.identity,
       repos=list(ACTIONS), environments={"test": ["read"]})
    for employee in op("configure_employees"):
        op("set_access_grant", project=project, kind="employee", subject=access.employee_id(employee),
           repos=list(ACTIONS), write_repos=list(ACTIONS) if employee["role"] == "业务系统开发" else [],
           environments={"test": ["test"]} if employee["role"] == "测试" else {})
    blocks = []
    for line in source.splitlines():
        kind, prefix = next(((k, p) for k, p in (("heading1", "# "), ("heading2", "## "), ("bullet", "- "))
                             if line.startswith(p)), ("paragraph", ""))
        blocks.append({"type": kind, "text": line.removeprefix(prefix)})
    doc = op("save_document", AUTHOR, title="门店订单部分取消", project=project, expected_version=0, blocks=blocks)
    ref = dict(document=doc["id"], version=doc["version"])
    review = op("analyze_document", AUTHOR, **ref)["review"]
    assert review["analysis"]["model"] == models.QWEN_ID
    proof = dict(**ref, digest=review["digest"], comment_revision=doc["comment_revision"])
    op("approve_document", **proof)
    target = op("transfer_document", **proof)["review"]["target"]
    base = dict(requirement=target["requirement"], version=target["version"])
    link = app.view(OWNER)["document_links"]["{requirement}/{version}".format(**base)]
    assert link["source_sha256"] == sha256(source.encode()).hexdigest()

    def assignment(row):
        return [repo for repo in ACTIONS if repo in row["text"]] or list(ACTIONS)

    decisions = [dict(decision="adopted", repos=assignment(row), note="") for row in link["facts"]]
    answers = [dict(decision="answered", note="按已确认取消单的业务键核对每笔实际结果。")
               for _ in link["questions"]]
    op("review_document_suggestions", **base, document_digest=link["confirmation"], expected_revision=0,
       decisions=decisions, answers=answers)
    op("confirm", **base, document_digest=link["confirmation"], check_revision=1)
    sheet = op("preview_requirement_design", **base)
    for item in sheet["items"]:
        sheet = op("review_requirement_item", **base, item=item["id"], decision="adopted",
                   repos=assignment(item), expected_revision=sheet["revision"])
    design = op("save_requirement_design", **base, expected_revision=sheet["revision"],
                dependencies="stock:refund\ncoupon:refund", compatibility="保留原订单和原券记录",
                release="外部流水线完成后人工确认")
    op("approve_requirement_design", **base, expected_revision=design["revision"],
       plan_sha256=design["plan"]["sha256"])
    return base, dict(**ref, source_sha256=link["source_sha256"], design=design["plan"]["sha256"])


def audit_snapshots(app, stored, history, injected):
    files = []
    for index, row in enumerate(history):
        commits = {c["repo"]: c["commit"] for c in row["commits"]}
        with app.tracked.group_snapshot(OWNER.workspace, commits, group=row["group"], tasks=stored["tasks"]) as root:
            report = {}
            for repo in ACTIONS:
                source = (root / repo / "Effect.java").read_bytes()
                policy = java_sandbox.parse(source.decode())
                if index == 0 and injected:
                    assert {k: v for k, v in policy.items() if not v} == DEFECTS[repo]
                if index == len(history)-1:
                    assert all(policy.values())
                report[repo] = dict(sha256=sha256(source).hexdigest(), methods=policy)
            files.append(report)
    return files


def deliver(directory, injected):
    calls = []
    started = monotonic()

    def observe(model, request, reply):
        assert models.is_local(model) and model["id"] == models.QWEN_ID and model["runtime"] == "managed-qwen"
        name = request["response_format"]["json_schema"]["name"]
        assert name in ("document_review", "transaction_cases", "source_edits")
        if reply is None:
            repo = None
            if name == "source_edits":
                packet = json.loads(request["messages"][-1]["content"])
                repo = packet["repository"]
                assert repo in ACTIONS
                if injected:
                    assert packet["failed_acceptance"]
                    assert all(row["repo"] == repo for row in packet["failed_acceptance"])
            calls.append(dict(operation=name, repo=repo, model=model["id"]))
        else:
            assert reply["usage"]["total_tokens"] > 0
            calls[-1].update(request=reply["id"], tokens=reply["usage"]["total_tokens"])

    app = Platform(directory, tracked_repos={}, **({"development_proposal": initial_faults} if injected else {}))
    maintenance.register_bootstrap(app.store, (OWNER, AUTHOR))

    def op(action, actor=OWNER, **payload):
        return app.apply(actor, action, payload)

    with model_transport.observe_chat(observe, require_authorization=True):
        base, origin = register(app, op)
        report = dict(**base, origin=origin, initial="injected" if injected else "local-qwen", calls=calls,
                      review="simulated", production_release=False)
        draft = op("generate_acceptance_cases", AUTHOR, **base)
        assert draft["status"] == "pending" and len(draft["cases"]) == 12
        assert {(c["repo"], c["expected"], c["fault"]) for c in draft["cases"]} == {
            (repo, value, fault) for repo, value in ACTIONS.items() for fault in java_sandbox.FAULTS}
        report["pending_denied"] = require_denial(lambda: op("start_delivery", **base))
        approved = op("review_acceptance_cases", **base, token=draft["token"], decision="approve",
                      note="模拟复核，逐仓核对金额、数量、幂等与回滚边界。")
        assert approved["status"] == "approved" and draft["cases"] == approved["cases"]
        report.update(review_sha256=approved["token"], cases=approved["cases"])
        key = op("start_delivery", **base)["key"]
        op("start_workflow", run=key, development_model=models.QWEN_ID,
           source_paths="\n".join(repo+":Effect.java" for repo in ACTIONS))
        stale = None
        for _ in range(22):
            if not app.dispatch.tick():
                break
            view = app.view(OWNER)["runs"][key]
            gate = view["business_gate"]
            if gate["history"] and not gate["history"][0]["passed"] and not stale:
                assert gate["status"] == "repairing" and view["completion"]["confirmation"] is None
                with app.store.transaction(write=False) as db:
                    state = app.store.load(db, OWNER.workspace)
                    run = state["runs"][key]
                    project = state["requirements"][base["requirement"]]["project"]
                    stale = manual_completion._form(db, state, run, OWNER, project, run["commit_group"])
                report["failure_denied"] = require_denial(lambda: op("complete_delivery", **stale))
        final = app.view(OWNER)["runs"][key]
        gate = final["business_gate"]
        if gate["status"] != "passed":
            raise AssertionError((gate["status"], gate["reason"], [
                (s["id"], s.get("detail")) for s in final["workflow"]["stages"]]))
        history = gate["history"]
        assert len(history) == (2 if injected else 1)
        if injected:
            report["stale_denied"] = require_denial(lambda: op("complete_delivery", **stale))
            first, last = history
            assert first["group"] != last["group"] and not first["passed"]
            assert first["plan_sha256"] == last["plan_sha256"] and first["script_sha256"] == last["script_sha256"]
            for old, new in zip(first["commits"], last["commits"], strict=True):
                assert old["repo"] == new["repo"] and old["base"] == new["base"] and old["commit"] != new["commit"]
            bad = {row["id"]: row["evidence"] for row in first["results"] if not row["passed"]}
            assert bad["AC-01-TA"]["external_count"] == 2 and bad["AC-02-DU"]["local_count"] == 2
            assert bad["AC-03-TB"]["external_count"] == 0 and bad["AC-03-RB"]["intermediate_external"] == 1
        for row in history:
            for stage in ("review", "test"):
                assert row["template"][stage]["passed"] and row["template"][stage]["group"] == row["group"]
            assert business_gates.same_transactions(approved["cases"], row["results"])
        for case, row in zip(approved["cases"], history[-1]["results"], strict=True):
            assert row["passed"] and java_sandbox.validate_evidence(case, row)
            e = row["evidence"]
            assert e["local_count"] == e["external_count"] == e["acknowledged"] == 1
            assert e["local_total"] == e["external_total"] == ACTIONS[case["repo"]] and e["control_passed"]
        with app.store.transaction(write=False) as db:
            state = app.store.load(db, OWNER.workspace)
            stored = state["runs"][key]
        assert business_gates.valid_policy(state, stored) and business_gates.passed(stored)
        edited = deepcopy(stored)
        edited[business_gates.RECEIPTS][-1]["results"][0]["evidence"]["external_count"] = True
        assert not business_gates.passed(edited)
        replay = deepcopy(history[-1])
        replay["results"][0]["evidence"]["operation_id"] = replay["results"][1]["evidence"]["operation_id"]
        assert not business_gates.record(state, stored, replay)
        assert not business_gates.record(state, stored, dict(history[-1], results=history[-1]["results"][:-1]))
        if injected:
            assert not business_gates.record(state, stored, history[0])
        files = audit_snapshots(app, stored, history, injected)
        assert len(calls) == 5 and {c["repo"] for c in calls[2:]} == ACTIONS.keys()
        completed = op("complete_delivery", **final["completion"]["confirmation"])
        assert completed["group"] == final["commit_group"]
        report.update(files=files, history=history, group=completed["group"], simulated_completion=True,
                      rounds=len(final["workflow"]["repairs"]), elapsed=round(monotonic()-started, 2))
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    for inject in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(deliver(tmp, inject), ensure_ascii=False), flush=True)
