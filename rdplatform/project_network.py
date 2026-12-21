"""Operator-pinned delivery graphs. Each node keeps its own principal and Git workflow."""

from copy import deepcopy
import json
import re
from secrets import token_hex

from . import (
    access,
    decision_graph,
    maintenance,
    project_probe,
    project_repair as link,
    release_access,
    team_memory,
    network_skills,
    network_patch,
)
from .development import source_paths
from .domain import PlatformError, activity

LEDGER = "project_networks"
SIGN = "authorize_project_network"
CANCEL = "cancel_project_network"
APPROVE = "approve_network_skill"
ROLLBACK = "rollback_network_skill"
ACTIONS = {SIGN, CANCEL, APPROVE, ROLLBACK}
digest = team_memory.digest


def check(ok, message="请核对项目依赖、验收范围和冻结版本"):
    if not ok:
        raise PlatformError(message, 409)


def _topology(nodes, *, beans=False):
    check(type(nodes) is list and 3 <= len(nodes) <= 16)
    remaining = {}
    fields = {"project", "requirement", "version", "criterion", "requires", "paths"}
    if beans:
        fields.add("bean_paths")
    for node in nodes:
        check(
            type(node) is dict
            and set(node) == fields
        )
        p, deps = node["project"], node["requires"]
        check(
            project_probe._name(p)
            and p not in remaining
            and project_probe._name(node["requirement"])
            and type(node["version"]) is int
            and node["version"] > 0
            and project_probe._name(node["criterion"], r"AC-L?[0-9]{1,8}")
            and type(deps) is list
            and all(project_probe._name(k) for k in deps)
            and len(set(deps)) == len(deps)
        )
        remaining[p] = set(deps)
        check(type(node["paths"]) is dict and node["paths"])
        for repo, paths in node["paths"].items():
            check(
                project_probe._name(repo)
                and type(paths) is list
                and 1 <= len(paths) <= 10
                and all(map(network_patch.editable_path, paths))
                and list(source_paths("\n".join(paths))) == paths
            )
        if beans:
            check(len(node["paths"]) == 1 and network_patch.valid_callers(node["bean_paths"], paths))
    levels = {}
    while remaining:
        ready = [k for k, v in remaining.items() if v <= levels.keys()]
        check(ready, "项目依赖存在循环或未登记的前置项目")
        for p in ready:
            levels[p] = 1 + max((levels[q] for q in remaining.pop(p)), default=0)
    return levels


def _contract(nodes, cases, parameters):
    check(
        type(parameters) is list
        and 1 <= len(parameters) <= 16
        and all(project_probe._name(v, r"[A-Za-z][A-Za-z0-9_]{0,49}") for v in parameters)
        and len(set(parameters)) == len(parameters)
    )
    check(type(cases) is list and 1 <= len(cases) <= 64)
    ids, vectors, sizes = set(), set(), None
    for case in cases:
        check(
            type(case) is dict
            and case.keys() == {"id", "inputs", "expected"}
            and project_probe._name(case["id"], r"[a-zA-Z][a-zA-Z0-9_-]{0,39}")
            and project_probe._vector(case["inputs"])
            and len(case["inputs"]) == len(parameters)
            and type(case["expected"]) is list
            and len(case["expected"]) == len(nodes)
            and all(project_probe._vector(row) for row in case["expected"])
        )
        widths = list(map(len, case["expected"]))
        check(
            (not sizes or widths == sizes) and case["id"] not in ids and tuple(case["inputs"]) not in vectors
        )
        sizes = widths
        ids.add(case["id"])
        vectors.add(tuple(case["inputs"]))


def linked(state, run):
    return next(
        (
            plan
            for plan in state.get(LEDGER, {}).values()
            if any(n["run"] == run["key"] for n in plan["nodes"])
        ),
        None,
    )


def _node(db, state, product, node, level):
    from .project_auto import _plan

    req = state["requirements"].get(node["requirement"])
    p, ac = node["project"], node["criterion"]
    check(
        req
        and req["project"] == p
        and p in product["projects"]
        and req["active"] == node["version"]
        and re.search(r"(?<![\w-])" + re.escape(ac) + r"(?![0-9A-Za-z_-])", req["revisions"][-1]["source"])
    )
    run = decision_graph._receipt(state, req, req["revisions"][-1])
    check(
        run and link._unstarted(run) and not link._link(state, run) and not linked(state, run),
        "项目交付正在执行或已关联其他计划",
    )
    part = dict(node, run=run["key"], level=level, criteria=[ac])
    required = _plan(state, part)
    check(
        required
        and {r["repo"] for r in required} == node["paths"].keys()
        and all(set(r["paths"]) <= set(node["paths"][r["repo"]]) for r in required)
    )
    check(
        link._seal(db, state, part) and decision_graph._closed(db, state, req, req["revisions"][-1], product),
        "请先核对 Java 设计、基线、授权和四岗产出",
    )
    return part


def _business_rule(source, criterion):
    # Only the approved AC line in this project's confirmed revision may enter
    # the repair. No caller-provided prompt or neighbouring AC is accepted.
    pattern = r"^[ \t]*(?:[-*][ \t]+)?" + re.escape(criterion) + r"[ \t:：]+([^\r\n]+)"
    matches = re.findall(pattern, source, re.M)
    check(len(matches) == 1, "源码返修要求唯一的验收条款原文")
    text = matches[0].strip()
    check(0 < len(text) <= 1200 and not re.search(r"\bAC-L?[0-9]+", text))
    return text


def _install(db, platform, workspace, product, nodes, cases, parameters, adapter, repair_mode="candidate"):
    check(repair_mode in ("candidate", "source", *network_patch.FEEDBACK_MODES))
    state = platform.store.load(db, workspace)
    check(state and product in state.get("product_teams", {}))
    levels = _topology(nodes, beans=repair_mode in network_patch.BEAN_MODES)
    _contract(nodes, cases, parameters)
    identity = [workspace, product, nodes, cases, parameters, adapter]
    if repair_mode != "candidate":
        identity.append(repair_mode)
    key = digest(identity)
    plans = state.setdefault(LEDGER, {})
    if key in plans:
        check(plans[key].get("enabled"), "采集授权已失效，需为新版本登记计划")
        return key
    parts = [_node(db, state, state["product_teams"][product], n, levels[n["project"]]) for n in nodes]
    if repair_mode != "candidate":
        for part in parts:
            revision = state["requirements"][part["requirement"]]["revisions"][-1]
            part["business_rule"] = _business_rule(revision["source"], part["criterion"])
            if repair_mode != "source":
                part["repair_mode"] = repair_mode
    plan = dict(
        id=key,
        product=product,
        enabled=True,
        nodes=parts,
        parameters=parameters,
        cases=cases,
        adapter=adapter,
        owners={},
        pins={},
        phase="available",
        epoch=token_hex(16),
        revision=0,
        seals={n["project"]: link._seal(db, state, n) for n in parts},
        trials=[],
        receipts=[],
        started={},
    )
    plan["contract"] = _fingerprint(plan)
    plans[key] = plan
    platform.store.save(db, workspace, state)
    return key


def _fingerprint(plan):
    return digest(
        [plan[k] for k in ("id", "epoch", "product", "nodes", "parameters", "cases", "adapter", "seals")]
    )


def valid(db, state, plan):
    product = state.get("product_teams", {}).get(plan["product"])
    if not product or not plan["enabled"] or _fingerprint(plan) != plan["contract"]:
        return False
    for n in plan["nodes"]:
        p = n["project"]
        if p not in product["projects"] or link._seal(db, state, n) != plan["seals"][p]:
            return False
        run = state["runs"][n["run"]]
        if run.get("workflow") and not release_access.local_authorized(db, state, run):
            return False
        signer = plan["owners"].get(p)
        if not signer:
            if plan["phase"] not in ("available", "authorizing"):
                return False
            continue
        if (
            signer["role"] != "owner"
            or not signer["registered"]
            or not access.execution_allowed(db, state, signer, p, **link._scope(state, n, write=True))
            or link._pin(db, state, link._member(state, signer), n) != plan["pins"][p]
        ):
            return False
    return True


def authorized(db, state, run):
    plan = linked(state, run)
    return not plan or bool(
        plan["phase"] not in ("blocked", "authorizing", "available") and valid(db, state, plan)
    )


def completion_pin(plan):
    return digest([plan["contract"], plan["phase"], plan["owners"], plan["trials"], plan["receipts"]])


def completion_allowed(db, state, plan):
    from .network_execution import completed

    return valid(db, state, plan) and completed(db, state, plan)


def bound(db, state, run, failure, *, queuing=False):
    from .network_execution import matches

    plan = linked(state, run)
    return bool(plan and valid(db, state, plan) and matches(db, state, plan, run, failure, queuing))


def _status(db, state, plan):
    if not valid(db, state, plan):
        return "stale", "授权、基线、版本或采集计划已变化，旧任务不可继续"
    if plan["phase"] == "passed" and not completion_allowed(db, state, plan):
        return "stale", "提交或复核已变化，请重新核验"
    if any((state["runs"][n["run"]].get("workflow") or {}).get("status") == "blocked" for n in plan["nodes"]):
        return "blocked", "项目内检查未通过，请核对执行回执"
    return plan["phase"], plan.get("reason", "")


def _handoffs(state, plan, phase, nodes, skill):
    """Project test evidence onto the current workflow. Never accept a client task or verdict."""
    from .network_execution import _intact

    if not plan["trials"]:
        return []
    first = plan["trials"][0]
    if first["passed"] or not _intact(first):
        return []
    rows = []
    for i, n in enumerate(nodes):
        if "prior_group" not in n:
            continue
        failed, preserved = [], []
        for case in first["results"]:
            (preserved if case["actual"][i] == case["expected"][i] else failed).append(case["id"])
        if not failed:
            return []
        flow = state["runs"][n["run"]].get("workflow") or {}
        repair = (flow.get("repairs") or [{}])[-1]
        failure = repair.get("failure", {})
        advice = failure.get("skill") or {}
        if phase in {"stale","blocked"}:
            stage, role = phase, ""
        elif phase == "passed":
            stage, role = "verified", "product" if skill and skill["status"]=="review" else ""
        elif phase in {"review","verifying"}:
            stage, role = "review", "qa" if n["status"]!="verified" else ""
        elif n["repair_status"] == "submitted":
            stage, role = "recheck", "qa"
        else:
            stage, role = "repair", "engineering"
        stage_result = next((s.get("receipt") or {} for s in flow.get("stages", [])
                             if s["id"] == "development"), {})
        source_edits = []
        fixed = repair.get("fixed_group") or {}
        if ("business_rule" in failure and failure.get("digest") == first["digest"]
                and fixed.get("id") == n["group"] != n["prior_group"]
                and stage_result.get("failure_sha256") == first["digest"]
                and stage_result.get("commit") in {c["commit"] for c in fixed["commits"]}):
            source_edits = stage_result.get("source_edits", [])
        diagnostics = {}
        if failure.get("repair_mode") in network_patch.FEEDBACK_MODES:
            rounds = []
            if (failure.get("digest") == first["digest"] == stage_result.get("failure_sha256")
                    and (repair.get("prior_group") or {}).get("id") == n["prior_group"]
                    and phase != "stale"):
                if source_edits:
                    rounds = stage_result.get("repair_rounds", [])
                elif stage_result.get("error") and n["group"] == n["prior_group"]:
                    rounds = (stage_result.get("model_receipt") or {}).get("repair_rounds", [])
                elif stage_result.get("check", {}).get("returncode") and n["group"] == n["prior_group"]:
                    rounds = stage_result.get("repair_rounds", [])
            diagnostics["repair_rounds"] = rounds
        elif plan["nodes"][i].get("repair_mode"):
            diagnostics["repair_rounds"] = []
        rows.append(dict(
            source_edits=source_edits, **diagnostics,
            project=n["project"], criterion=n["criterion"], run=n["run"],
            from_role="qa",to_role="engineering", next_role=role,stage=stage,
            failed_cases=failed, preserved_cases=preserved, prior_group=n["prior_group"],
            current_group=n["group"], receipt=first["digest"],
            skill_version=advice.get("version") if failure.get("digest")==first["digest"] else None,
        ))
    return rows


def _public(db, state, actor, plan, side):
    own = next(n for n in plan["nodes"] if n["project"] == side)
    visible = [n for n in plan["nodes"] if link._pin(db, state, actor, n)]
    if own not in visible:
        return
    full = len(visible) == len(plan["nodes"])
    phase, reason = _status(db, state, plan)
    actions, nodes = [], []
    targets = plan.get("repair_projects", [plan["repair_project"]] if plan.get("repair_project") else [])
    for n in plan["nodes"] if full else [own]:
        row = link._side_view(db, state, n)
        if "bean_paths" in n:
            row["bean_paths"] = list(n["bean_paths"])
        row["approved"] = n["project"] in plan["owners"]
        if row["status"] == "ready" and not row["approved"]:
            row["status"] = "pending"
        if n["project"] in targets and plan["trials"]:
            first = plan["trials"][0]
            index = plan["nodes"].index(n)
            flow = state["runs"][n["run"]].get("workflow") or {}
            repair = (flow.get("repairs") or [{}])[-1]
            status = {
                "queued": "queued",
                "developing": "running",
                "rechecking": "submitted",
                "local_verified": "submitted",
                "passed": "passed",
            }.get(repair.get("status"), "blocked")
            row.update(
                repair_status="blocked" if phase in ("stale", "blocked") else status,
                prior_group=first["groups"][n["project"]],
                failed_cases=sum(v["actual"][index] != v["expected"][index] for v in first["results"]),
            )
        if not full:
            row.update(requires=[], level=1)
        nodes.append(row)
    skill = network_skills.view(state, plan) if full else None
    if full and actor.role == "owner" and link._may(state, actor, own):
        if phase in ("available", "authorizing"):
            if (
                not any(s["id"] == actor.identity for s in plan["owners"].values())
                and side not in plan["owners"]
            ):
                actions.append(SIGN)
            elif plan["owners"].get(side, {}).get("id") == actor.identity:
                actions.append(CANCEL)
        if skill and skill["status"] == "active":
            actions.append(ROLLBACK)
        if phase == "passed" and skill and skill["status"] == "review" and skill["successes"]:
            actions.append(APPROVE)
    row = dict(
        id=plan["id"],
        side=side,
        phase=phase,
        reason=reason if full else "",
        limited=not full,
        parameters=plan["parameters"] if full else [],
        repair_mode=own.get("repair_mode", "source" if "business_rule" in own else "candidate"),
        nodes=nodes,
        skill=skill,
        actions=actions,
        trials=plan["trials"] if full else [],
        receipts=plan["receipts"] if full else [],
        repair_project=plan.get("repair_project", "") if full else "",
        repair_projects=targets if full else [],
        handoffs=_handoffs(state, plan, phase, nodes, skill) if full else [],
    )
    row["token"] = digest([row, plan["revision"], link._authority(db, state, actor, own)])
    return deepcopy(row)


def preview(db, state, actor, req, rev, product):
    return [
        row
        for plan in state.get(LEDGER, {}).values()
        if plan["product"] == product["id"]
        for n in plan["nodes"]
        if n["requirement"] == req["id"] and n["version"] == rev["number"]
        if (row := _public(db, state, actor, plan, n["project"]))
    ]


def revision(db, state, actor, team):
    markers = []
    for plan in state.get(LEDGER, {}).values():
        if plan["product"] != team["id"]:
            continue
        for n in plan["nodes"]:
            if n["project"] not in team["projects"] or not link._pin(db, state, actor, n):
                continue
            phase, _ = _status(db, state, plan)
            markers.append([plan["id"], plan["revision"], phase, network_skills.view(state, plan)])
            if (
                phase in ("available", "authorizing")
                and n["project"] not in plan["owners"]
                and actor.role == "owner"
                and not any(v["id"] == actor.identity for v in plan["owners"].values())
            ):
                req = state["requirements"][n["requirement"]]
                team["reviews"].append(
                    dict(
                        role="engineering",
                        requirement=req["id"],
                        version=n["version"],
                        title=req["title"],
                        reason="多项目协同待本项目授权",
                    )
                )
    return markers


def apply(platform, actor, action, payload):
    from . import product_teams

    if set(payload) != {"requirement", "version", "id", "token"}:
        raise PlatformError("请使用当前项目的授权表单", 400)
    with platform.store.transaction() as db:
        user = maintenance.check_actor(db, actor, owner=True, registered=True)
        state = platform.store.load(db, user.workspace)
        check(state and all(isinstance(payload[k], str) for k in ("requirement", "id", "token")))
        address = {k: payload[k] for k in ("requirement", "version")}
        req, rev, product = product_teams._context(state, user, address)
        cards = preview(db, state, user, req, rev, product)
        card = next((v for v in cards if v["id"] == payload["id"]), None)
        check(card and card["token"] == payload["token"], "计划、授权或回执已变化，请刷新后核对")
        if action not in card["actions"]:
            raise PlatformError("当前项目无此操作权限", 403)
        plan = state[LEDGER][card["id"]]
        p = card["side"]
        part = next(n for n in plan["nodes"] if n["project"] == p)
        if action == SIGN:
            check(platform.project_coordinator.network.available(plan), "本机采集器未就绪")
            plan["owners"][p] = link._authority(db, state, user, part)
            plan["pins"][p] = link._pin(db, state, user, part)
            plan["phase"] = "running" if len(plan["owners"]) == len(plan["nodes"]) else "authorizing"
            check(valid(db, state, plan))
            label = "已授权本项目自动协同"
        elif action == CANCEL:
            del plan["owners"][p], plan["pins"][p]
            plan["phase"] = "authorizing" if plan["owners"] else "available"
            label = "已撤销本项目计划授权"
        else:
            label = network_skills.review(db, state, plan, user, action == APPROVE)
        plan["revision"] += 1
        activity(state, label, req["id"], req["id"], actor=user)
        platform.store.save(db, user.workspace, state)
        return product_teams.preview(db, state, user, address)


class Network:
    def __init__(self, platform):
        self.platform = platform
        self.runners = {}

    def register(self, workspace, product, nodes, cases, runner, *, parameters, repair_mode="candidate"):
        """Trusted in-process test integration. A browser cannot select a script, AC or file."""
        check(callable(runner))
        adapter = token_hex(32)
        with self.platform.store.transaction() as db:
            key = _install(db, self.platform, workspace, product, nodes, cases, parameters, adapter, repair_mode)
        self.runners[key] = (workspace, runner)
        return key

    def configure(self, setting):
        from .project_auto import script_runner

        entries = json.loads(setting, object_pairs_hook=project_probe._unique)
        check(isinstance(entries, list) and len(entries) <= 100)
        runners = {}
        with self.platform.store.transaction() as db:
            for entry in entries:
                check(
                    isinstance(entry, dict)
                    and set(entry) - {"repair_mode"}
                    == {"workspace", "product", "nodes", "cases", "parameters", "script", "sha256"}
                )
                ws, prod = entry["workspace"], entry["product"]
                check(project_probe._name(ws) and project_probe._name(prod))
                runner = script_runner(entry["script"], entry["sha256"])
                key = _install(
                    db,
                    self.platform,
                    ws,
                    prod,
                    entry["nodes"],
                    entry["cases"],
                    entry["parameters"],
                    entry["sha256"],
                    entry.get("repair_mode", "candidate"),
                )
                check(key not in runners)
                runners[key] = (ws, runner)
            for (ws,) in db.execute(
                "SELECT id FROM workspace WHERE instr(state, ?) > 0", (LEDGER,)
            ).fetchall():
                state = self.platform.store.load(db, ws)
                changed = False
                for key, plan in state.get(LEDGER, {}).items():
                    if key not in runners and plan["enabled"]:
                        plan["enabled"] = False
                        changed = True
                if changed:
                    self.platform.store.save(db, ws, state)
        self.runners = runners

    def available(self, plan):
        return plan["enabled"] and plan["id"] in self.runners

    def tick(self, *, client_id=None):
        if not self.runners:
            return False
        from .network_execution import tick

        return tick(self, client_id)
