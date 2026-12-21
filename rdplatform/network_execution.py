"""Schedule ready dependencies and attest one fresh multi-service capture per lease."""

from copy import deepcopy
from secrets import token_hex
from time import time

from . import (
    business_gates,
    decision_graph,
    dispatch_maintenance,
    java_impact,
    maintenance,
    manual_completion,
    network_patch,
    network_skills,
    project_network as graph,
    project_patch,
    project_probe,
    project_repair,
    quality_gates,
    release_evidence,
    rule_code,
)
from .domain import PlatformError, activity, now
from .models import QWEN_ID
from .project_network import check, digest


def _verified(state, run):
    proof = rule_code._proof(state, run)
    if (
        proof
        and (run.get("workflow") or {}).get("status") == "completed"
        and run.get("status") == "tracked_verified"
        and not run.get("validation_error")
        and release_evidence.eligible(run)
        and business_gates.valid_policy(state, run)
        and quality_gates.deployment_passed(run)
        and not manual_completion._failed_check(
            state, run, {"id": proof["group"], "commits": proof["commits"]}
        )
    ):
        return proof


def _start(worker, db, state, plan, node, proofs):
    from .platform import authorize_action

    actor = project_repair._member(state, plan["owners"][node["project"]])
    signer = maintenance.check_actor(db, actor, owner=True, registered=True)
    platform = worker.platform
    run = platform.tracked.find(state, node["run"])
    check(project_repair._unstarted(run))
    files = [
        ((repo + ":") if len(node["paths"]) > 1 else "") + path
        for repo, paths in node["paths"].items()
        for path in paths
    ]
    payload = dict(
        run=node["run"], development_model=QWEN_ID, source_paths="\n".join(files), deploy_to_test=False
    )
    authorize_action(state, signer, "start_workflow", payload)
    rule_code.guard_delivery(db, state, run)
    with platform.tracked.validation_slot(state["workspace"], node["run"]) as slot:
        check(slot is not None, "项目正由其他任务核验")
        platform._start_workflow(db, state, signer, run, payload)
    plan["started"][node["project"]] = dict(
        at=now(), upstream={k: proofs[k]["group"] for k in node["requires"]}
    )


def _intact(row):
    return row.get("digest") == digest({k: v for k, v in row.items() if k != "digest"})


def _material(db, state, plan, formal):
    nodes, stamps = [], []
    for n in plan["nodes"]:
        run = state["runs"][n["run"]]
        proof = _verified(state, run)
        if not proof:
            return
        nodes.append(
            dict(
                project=n["project"],
                run=n["run"],
                criterion=n["criterion"],
                group=proof["group"],
                commits={c["repo"]: c["commit"] for c in proof["commits"]},
            )
        )
        if formal:
            if not decision_graph.java_closed(db, state, run):
                return
            stamps.append(
                [
                    java_impact.stamp(state, run),
                    state[decision_graph.REVIEWS][f"{n['requirement']}/{n['version']}"],
                ]
            )
        stamps.append(proof)
    groups = {n["project"]: n["group"] for n in nodes}
    trials = plan["trials"]
    if not all(_intact(t) for t in trials):
        return
    if trials and not trials[0]["passed"]:
        if not _group_matches(state, plan, completed=True):
            return
    if formal:
        if not trials or not trials[-1]["passed"] or groups != trials[-1]["groups"]:
            return
    elif trials:
        changes = [p for p, g in groups.items() if g != trials[0]["groups"].get(p)]
        if len(trials) != 1 or trials[0]["passed"] or changes != _targets(plan):
            return
    return dict(
        nodes=nodes,
        scope=digest([plan["contract"], plan["owners"], plan["started"], trials, stamps]),
        phase="formal" if formal else "trial",
        attempt=len(trials) + 1,
        cases=[dict(id=r["id"], inputs=r["inputs"]) for r in plan["cases"]],
    )


def completed(db, state, plan):
    if plan["phase"] != "passed" or len(plan["receipts"]) != 1:
        return False
    (last,) = plan["receipts"]
    material = _material(db, state, plan, True)
    return bool(
        material
        and last["scope"] == material["scope"]
        and _intact(last)
        and last["passed"]
        and last["groups"] == plan["trials"][-1]["groups"]
    )


def evaluate(db, plan, ticket, values):
    check(type(values) is list and len(values) == len(plan["cases"]))
    seen, results = set(), []
    nodes = {n["project"]: n for n in plan.get("nodes", []) if n.get("repair_mode") == "proxy"}
    fields = {"id", "nonce", "inputs", "actual", "trace"}
    routes = None
    if nodes:
        fields.add("routes")
        check(len(nodes) == len(plan["nodes"]) and set(nodes) == {n["project"] for n in ticket["nodes"]})
    for case, v in zip(plan["cases"], values, strict=True):
        check(
            type(v) is dict
            and set(v) == fields
            and v["nonce"] == ticket["nonce"]
            and v["id"] == case["id"]
            and project_probe._vector(v["inputs"])
            and v["inputs"] == case["inputs"]
            and project_probe._name(v["trace"], r"[0-9a-f]{32}")
            and int(v["trace"], 16)
            and v["trace"] not in seen
            and type(v["actual"]) is list
            and len(v["actual"]) == len(case["expected"])
            and all(
                project_probe._vector(actual) and len(actual) == len(expected)
                for actual, expected in zip(v["actual"], case["expected"])
            )
        )
        if nodes:
            # These observations come from the same trusted invocation as the
            # business values. Neither a client nor the model supplies dispatch.
            measured = v["routes"]
            check(type(measured) is dict and measured.keys() == nodes.keys())
            if routes is None:
                for project, n in nodes.items():
                    network_patch.check_routes(measured[project], next(iter(n["paths"].values())), n["bean_paths"])
                routes = deepcopy(measured)
                check(all(_intact(t) and t.get("routes") == routes for t in plan["trials"]),
                      "调用目标或代理已变更，请重新核对授权与验收范围")
            check(routes == measured, "用例间调用目标不一致")
        seen.add(v["trace"])
        results.append(
            dict(case, trace=v["trace"], actual=v["actual"], passed=v["actual"] == case["expected"])
        )
    db.execute("CREATE TABLE IF NOT EXISTS network_traces (trace TEXT PRIMARY KEY)")
    keys = [digest(k) for k in [*seen, ticket["nonce"]]]
    check(not any(db.execute("SELECT 1 FROM network_traces WHERE trace=?", (k,)).fetchone() for k in keys))
    db.executemany("INSERT INTO network_traces VALUES (?)", [(k,) for k in keys])
    result = dict(
        groups={n["project"]: n["group"] for n in ticket["nodes"]},
        scope=ticket.get("scope"),
        passed=all(r["passed"] for r in results),
        results=results,
        collected=now(),
        **({"routes": routes} if nodes else {}),
    )
    return dict(result, digest=digest(result))


def _targets(plan):
    """Retain compatibility with cached single-project repairs."""
    return plan.get("repair_projects", [plan["repair_project"]] if plan.get("repair_project") else [])


def _affected(plan):
    return [
        n
        for i, n in enumerate(plan["nodes"])
        if any(r["actual"][i] != r["expected"][i] for r in plan["trials"][0]["results"])
    ]


def _failure(state, plan, original=None, *, project=None):
    trial = plan["trials"][0]
    project = project or plan["repair_project"]
    i, n = next((i, n) for i, n in enumerate(plan["nodes"]) if n["project"] == project)
    advice = plan.get("reuse")
    if advice and "by_project" in advice:
        advice = dict(id=advice["id"], version=advice["version"], guidance=advice["by_project"][project])
    (repo,) = n["paths"]
    group = original or manual_completion._registered_group(state, state["runs"][n["run"]])
    examples = [
        dict(inputs=r["inputs"], actual=r["actual"][i], expected=r["expected"][i]) for r in trial["results"]
    ]
    return dict(
        failure_kind="network_rpc",
        suite=network_patch.SUITE,
        group=group["id"],
        commits=group["commits"],
        digest=trial["digest"],
        repo=repo,
        paths=sorted(n["paths"][repo]),
        criterion=n["criterion"],
        examples=examples,
        returncode=1,
        script_sha256=digest([plan["cases"], plan["adapter"]]),
        parameters=plan["parameters"],
        skill=advice,
        **({"routes": deepcopy(trial["routes"][project])} if n.get("repair_mode") == "proxy" else {}),
        **({"bean_paths": list(n["bean_paths"])} if "bean_paths" in n else {}),
        **({"repair_mode": n["repair_mode"]} if "repair_mode" in n else {}),
        **({"business_rule": n["business_rule"]} if "business_rule" in n else {}),
    )


def _group_matches(state, plan, *, queuing=False, completed=False):
    """Every peer must remain pinned to its original or its own recorded repair."""
    first = plan["trials"][0]
    targets = _targets(plan)
    if not targets or targets != [n["project"] for n in _affected(plan)]:
        return False
    for n in plan["nodes"]:
        project = n["project"]
        peer = state["runs"][n["run"]]
        current = manual_completion._registered_group(state, peer)
        if not current:
            return False
        original = current
        if queuing or project not in targets:
            if not _verified(state, peer):
                return False
        else:
            repairs = peer["workflow"].get("repairs", [])
            if len(repairs) != 1 or peer["workflow"]["status"] not in {"active", "completed"}:
                return False
            repair = repairs[0]
            original = repair["prior_group"]
            fixed = repair.get("fixed_group")
            if current != (fixed or original) or repair["status"] not in (
                "queued",
                "developing",
                "rechecking",
                "local_verified",
                "passed",
            ):
                return False
            if completed and (
                not fixed or fixed == original or repair["status"] not in ("local_verified", "passed")
            ):
                return False
            if len(targets) > 1 and digest(repair.get("failure")) != digest(
                _failure(state, plan, original, project=project)
            ):
                return False
        if original["id"] != first["groups"].get(project):
            return False
    return True


def matches(db, state, plan, run, failure, queuing):
    if plan["phase"] != ("probing" if queuing else "repairing") or len(plan["trials"]) != 1:
        return False
    first = plan["trials"][0]
    if first["passed"] or not _intact(first):
        return False
    node = next((n for n in plan["nodes"] if n["run"] == run["key"]), None)
    if not node or node["project"] not in _targets(plan) or not _group_matches(state, plan, queuing=queuing):
        return False
    if plan.get("reuse") and plan["reuse"] != network_skills.select(db, state, plan):
        return False
    original = None if queuing else run["workflow"]["repairs"][0]["prior_group"]
    return digest(failure) == digest(_failure(state, plan, original, project=node["project"]))


def _block(plan, reason):
    plan.update(phase="blocked", reason=reason)


def _advance(db, state, plan, result, formal):
    if formal:
        plan["receipts"].append(result)
        if result["passed"]:
            plan.update(phase="passed", finished=now())
            for node in plan["nodes"]:
                if node["project"] not in _targets(plan):
                    continue
                state["runs"][node["run"]]["workflow"]["repairs"][-1].update(
                    status="passed", completed_at=now()
                )
        else:
            _block(plan, "终审后结果不一致，请复核当前环境和提交")
        network_skills.capture(state, plan)
        return
    plan["trials"].append(result)
    if result["passed"]:
        plan["phase"] = "review"
        return
    network_skills.capture(state, plan)
    if len(plan["trials"]) > 1:
        _block(plan, "自动返修后仍有差异，请人工复核")
        return
    affected = _affected(plan)
    if (
        not affected
        or any(len(n["paths"]) != 1 for n in affected)
        or len({next(iter(n["paths"])) for n in affected}) != len(affected)
    ):
        _block(plan, "多个输出无法分别归属到独立仓库，请复核")
        return
    plan["repair_projects"] = [n["project"] for n in affected]
    if len(affected) == 1:
        plan["repair_project"] = affected[0]["project"]
    plan["reuse"] = network_skills.select(db, state, plan)
    try:
        project_patch.queue_batch(
            db,
            state,
            [
                (state["runs"][node["run"]], _failure(state, plan, project=node["project"]))
                for node in affected
            ],
        )
    except PlatformError:
        _block(plan, "原授权或实测不足以安全返修，请复核责任项目")
        return
    if plan["reuse"]:
        state[network_skills.LEDGER][plan["reuse"]["id"]]["uses"] += 1
    plan["phase"] = "repairing"


def _claim(worker, db, state, plan):
    if not graph.valid(db, state, plan):
        return
    if plan["phase"] == "running":
        proofs = {n["project"]: _verified(state, state["runs"][n["run"]]) for n in plan["nodes"]}
        ready = [
            n
            for n in plan["nodes"]
            if n["project"] not in plan["started"] and all(proofs[p] for p in n["requires"])
        ]
        if ready:
            for node in ready:
                _start(worker, db, state, plan, node, proofs)
            return True
    formal = plan["phase"] in ("review", "verifying")
    material = _material(db, state, plan, formal)
    if not material:
        return
    if plan.get("lease"):
        if plan.get("recovered"):
            _block(plan, "采集两次中断，请人工复核")
            return True
        plan["recovered"] = True
    plan.update(phase="verifying" if formal else "probing", lease=token_hex(16), until=time() + 180)
    return dict(material, nonce=token_hex(32))


def _pending(plan):
    return (
        plan["enabled"]
        and plan["phase"] in ("running", "probing", "repairing", "review", "verifying")
        and plan.get("until", 0) <= time()
    )


def tick(worker, client_id):
    store = worker.platform.store
    for key, (ws, runner) in list(worker.runners.items()):
        with store.transaction(write=False) as db:
            plan = (store.load(db, ws) or {}).get(graph.LEDGER, {}).get(key)
            if not plan or not _pending(plan):
                continue
        with store.transaction() as db:
            if client_id and dispatch_maintenance.paused(db, client_id):
                return False
            state = store.load(db, ws)
            plan = state[graph.LEDGER][key]
            if not _pending(plan) or not worker.available(plan):
                continue
            try:
                job = _claim(worker, db, state, plan)
            except PlatformError:
                # Discard every partially launched sibling. Persist only a stop marker.
                state = store.load(db, ws)
                plan = state[graph.LEDGER][key]
                _block(plan, "本机模型、仓库或交付授权不可用，请复核本项目配置")
                job = True
            if not job:
                continue
            plan["revision"] += 1
            store.save(db, ws, state)
            if job is True:
                return True
            lease = plan["lease"]
        try:
            values = deepcopy(runner(deepcopy(job)))
        except Exception:
            values = None
        with store.transaction() as db:
            state = store.load(db, ws)
            plan = state[graph.LEDGER][key]
            if plan.get("lease") != lease or plan.get("until", 0) <= time():
                return True
            formal = plan["phase"] == "verifying"
            plan.pop("lease")
            plan.pop("until")
            plan.pop("recovered", None)
            if (
                not worker.available(plan)
                or not graph.valid(db, state, plan)
                or _material(db, state, plan, formal) != {k: v for k, v in job.items() if k != "nonce"}
            ):
                _block(plan, "授权、版本或提交已变化，已丢弃本轮实测")
            else:
                try:
                    result = evaluate(db, plan, job, values)
                except PlatformError:
                    _block(plan, "采集记录缺失、重复或与计划不符")
                else:
                    _advance(db, state, plan, result, formal)
            plan["revision"] += 1
            for n in plan["nodes"]:
                actor = project_repair._member(state, plan["owners"][n["project"]])
                activity(state, "多项目联调状态已更新", n["requirement"], n["run"], actor=actor)
            store.save(db, ws, state)
        return True
    return False
