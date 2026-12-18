"""Run two disposable deliveries against existing Spring Boot Git repositories and managed local Qwen."""
from copy import deepcopy
import os
from unittest.mock import patch
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from time import monotonic

from rdplatform import business_gates, maintenance, manual_completion, models, model_transport
from rdplatform import spring_sandbox as probe, spring_service as service
from rdplatform.platform import Platform
from tests.spring_project import project_bindings, domain_source
from tests.spring_scenario import SOURCE
from tests.transaction_delivery_live import OWNER, AUTHOR, ACTIONS, register, require_denial

DEFECTS = {"refund": ("stable",), "stock": ("deduplicate",), "coupon": ("atomic", "recover")}


def attested(project):
    # Derived from the independently reviewed fixture, never from proposed Git files.
    catalog = {}
    for repo in ACTIONS:
        variants = []
        for source in (service.starter_files()[service.PATH], service.damaged(*DEFECTS[repo]), service.healthy()):
            expected = service.starter_files() | {service.PATH:domain_source(repo, source)}
            variants.append({p:sha256(s.encode()).hexdigest() for p,s in expected.items()})
        catalog[f"lab/{project}/{repo}"] = variants
    return json.dumps(catalog)


def inject(model, requirement, base, files, **options):
    """Deliberately leave defects in the initial commits only. The repair must use the actual model."""
    repo = requirement["repository"]
    assert set(files) == {service.PATH} and not requirement.get("repair")
    edit = dict(path=service.PATH, old=files[service.PATH], new=domain_source(repo, service.damaged(*DEFECTS[repo])))
    return {"edits": [edit]}, {"request": "injected-" + repo}


def audit(app, stored, history, injected):
    files = []
    for index, row in enumerate(history):
        commits = {c["repo"]: c["commit"] for c in row["commits"]}
        with app.tracked.group_snapshot(OWNER.workspace, commits, group=row["group"], tasks=stored["tasks"]) as root:
            report = {}
            for repo in ACTIONS:
                project = stored["business_policy"]["project"]
                pins = service.trusted_versions(OWNER.workspace, project, repo)
                source = service.checked_sources(root / repo, pins)[service.PATH]
                if index == 0 and injected:
                    assert source == domain_source(repo, service.damaged(*DEFECTS[repo]))
                if index == len(history)-1:
                    assert source == domain_source(repo, service.healthy())
                report[repo] = dict(sha256=sha256(source.encode()).hexdigest(), path=service.PATH)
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

    app = Platform(Path(directory)/"state", **project_bindings(Path(directory)/"services", business=True),
                   **({"development_proposal": inject} if injected else {}))
    maintenance.register_bootstrap(app.store, (OWNER, AUTHOR))

    def op(action, actor=OWNER, **payload):
        result = app.apply(actor, action, payload)
        if action == "create_project":
            os.environ["AI_RD_SPRING_TRUST_JSON"] = attested(result["id"])
        return result

    with patch.dict(os.environ, {}), model_transport.observe_chat(observe, require_authorization=True):
        base, origin = register(app, op, mode="existing", source=SOURCE)
        report = dict(**base, origin=origin, initial="injected" if injected else "local-qwen", calls=calls,
                      review="simulated", production_release=False)
        draft = op("generate_acceptance_cases", AUTHOR, **base)
        assert draft["status"] == "pending" and len(draft["cases"]) == 15
        assert {(c["repo"], c["expected"], c["fault"]) for c in draft["cases"]} == {
            (repo, value, fault) for repo, value in ACTIONS.items() for fault in probe.FAULTS}
        report["pending_denied"] = require_denial(lambda: op("start_delivery", **base))
        approved = op("review_acceptance_cases", **base, token=draft["token"], decision="approve",
                      note="模拟复核，逐仓核对金额、数量、幂等与回滚边界。")
        assert approved["status"] == "approved" and draft["cases"] == approved["cases"]
        report.update(review_sha256=approved["token"], cases=approved["cases"])
        key = op("start_delivery", **base)["key"]
        op("start_workflow", run=key, development_model=models.QWEN_ID,
           source_paths="\n".join(repo+":"+service.PATH for repo in ACTIONS))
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
            assert set(bad) == {"AC-01-TA", "AC-02-DU", "AC-03-RB", "AC-03-RS"}
            assert bad["AC-01-TA"]["external_count"] == 2 and bad["AC-02-DU"]["local_count"] == 4
            assert bad["AC-03-RS"]["pending"] == 1 and bad["AC-03-RB"]["intermediate_external"] == 1
        for row in history:
            for stage in ("review", "test"):
                assert row["template"][stage]["passed"] and row["template"][stage]["group"] == row["group"]
            assert business_gates.same_transactions(approved["cases"], row["results"], probe.FAULTS)
        for case, row in zip(approved["cases"], history[-1]["results"], strict=True):
            assert row["passed"] and probe.validate_evidence(case, row)
            e = row["evidence"]
            assert not e["pending"] and (e["process_before"] != e["process_after"]) == (case["fault"] == "restart")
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
        files = audit(app, stored, history, injected)
        assert len(calls) == 5 and {c["repo"] for c in calls[2:]} == ACTIONS.keys()
        completed = op("complete_delivery", **final["completion"]["confirmation"])
        assert completed["group"] == final["commit_group"]
        report.update(files=files, history=history, service_pins_sha256=gate["plan"]["service_pins_sha256"], group=completed["group"], simulated_completion=True,
                      rounds=len(final["workflow"]["repairs"]), elapsed=round(monotonic()-started, 2))
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    for controlled in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(deliver(tmp, controlled), ensure_ascii=False), flush=True)
