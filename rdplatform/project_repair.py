"""Bilateral repair of an adopted decision. The two Git work queues remain independent.

The link lives outside either public run. A participant receives only their own
assignment unless they can read the other project's current revision as well.
"""
from copy import deepcopy
from secrets import token_hex

from . import (access, decision_graph, impact_neighbors, java_impact, maintenance,
               manual_completion, project_probe, rule_code, team_memory)
from .domain import Actor, PlatformError, activity, now

INVITE = "invite_project_repair"
ACCEPT = "accept_project_repair"
VERIFY = "verify_project_repair"
CANCEL = "cancel_project_repair"
AUTOMATE = "automate_project_repair"
ACTIONS = {INVITE, ACCEPT, VERIFY, CANCEL, AUTOMATE}
LEDGER = "project_repairs"
SIDES = ("source", "target")


def _link(state, run):
    return next((r for r in state.get(LEDGER, {}).values() if not r.get("cancelled")
                 and (r["source"]["run"] == run["key"] or
                      r.get("accepted") and r["target"]["run"] == run["key"])), None)


def _scope(state, part, *, write=False):
    pid = part["project"]
    run = state["runs"][part["run"]]
    return dict(repos=access.project_repositories(state["projects"][pid]), environment="test",
                write_repos=access.repositories(run) if write else (), permission="test" if write else "read")


def _may(state, actor, part):
    return actor.role in {"editor", "owner"} and access.allowed(
        state, actor, part["project"], **_scope(state, part, write=True))


def _member(state, authority):
    return Actor(authority["name"], state["workspace"], authority["role"], authority["id"])


def _pin(db, state, actor, part):
    req = state["requirements"].get(part["requirement"])
    if (req and req["project"] == part["project"] and impact_neighbors._confirmed(req)
            and req["active"] == part["version"]):
        return impact_neighbors._source_pin(db, state, actor, req)


def _part(state, req, change):
    rev = req["revisions"][-1]
    run = decision_graph._receipt(state, req, rev)
    binding = decision_graph.java_binding(state, run)
    if not binding or change["key"] not in binding["keys"] or run.get("status") == "superseded":
        return
    return dict(project=req["project"], requirement=req["id"], version=rev["number"],
                run=run["key"], criteria=change["criteria"])


def _authority(db, state, actor, part):
    return access.subject(db, state, actor, part["project"])


def _collector(db, state, pair):
    return project_probe.source(db, state["workspace"], pair["source"]["project"], pair["target"]["project"])


def _matching(collector, pair):
    return collector and all(set(pair[s]["criteria"]) == {c[s+"_ac"] for c in collector["cases"]} for s in SIDES)


def _seal(db, state, part):
    """Pin the approved design, employees, baseline scan and pre-execution signatures.

    Candidate rechecks may replace the last two role outputs. An active job
    keeps the original four signatures; their grant generations stay live.
    """
    run = state.get("runs", {}).get(part["run"])
    req = state["requirements"].get(part["requirement"])
    if (not req or not run or run["version"] != part["version"] or run["requirement"] != req["id"]
            or run["status"] == "superseded" or not impact_neighbors._confirmed(req)
            or req["active"] != part["version"] or req["project"] != part["project"]):
        return
    binding = decision_graph.java_binding(state, run)
    scan = java_impact.basis(db, state, run, binding) if binding else None
    if not scan:
        return
    p = part["project"]
    try:
        developer = access.require_employee_role(state, "业务系统开发", p, repos=access.repositories(run),
                                                 write_repos=access.repositories(run))
        access.require_employee_role(state, "测试", p, repos=access.repositories(run), environment="test",
                                     permission="test")
    except PlatformError:
        return
    rev = req["revisions"][-1]
    if binding.get("reviews"):
        if not decision_graph.authorized(db, state, run):
            return
        signed = binding["reviews"]
    else:
        signed = state.get(decision_graph.REVIEWS, {}).get(decision_graph._key(req, rev))
        if not all(decision_graph._reviewed(db, state, req, rev, role, run) for role in decision_graph.ROLES):
            return
    return team_memory.digest([scan, signed, developer["id"], part])


def _valid(db, state, pair):
    from . import project_auto, release_access
    if not project_auto.authorized(db, state, pair):
        return False
    product = state.get("product_teams", {}).get(pair["product"])
    if not product or pair.get("cancelled"):
        return False
    if any(pair[s]["project"] not in product["projects"] for s in SIDES):
        return False
    collector = _collector(db, state, pair)
    if not _matching(collector, pair) or collector["id"] != pair["collector"]:
        return False
    actor = _member(state, pair["invited"])
    for side in SIDES:
        part = pair[side]
        authority = pair["invited"] if side == "source" else pair["reader"]
        if not access.execution_allowed(db, state, authority, part["project"],
                                        **_scope(state, part, write=side == "source")):
            return False
        if (_pin(db, state, actor, part) != pair["pins"][side]
                or _seal(db, state, part) != pair["seals"][side]):
            return False
        run = state["runs"][part["run"]]
        if run.get("workflow") and not release_access.local_authorized(db, state, run):
            return False
        if side == "target" and pair.get("accepted") and not access.execution_allowed(
                db, state, pair["accepted"], part["project"], **_scope(state, part, write=True)):
            return False
    return True


def authorized(db, state, run):
    """Called at lease, model, commit, integration and completion boundaries."""
    pair = _link(state, run)
    from . import project_network
    return (pair is None or bool(pair.get("accepted") and _valid(db, state, pair))) and project_network.authorized(db, state, run)


def guard(db, state, run, action, payload):
    from . import project_network
    if project_network.linked(state, run):
        if not project_network.authorized(db, state, run):
            raise PlatformError("多项目授权未齐全或已失效", 403)
        raise PlatformError("已关联多项目计划，不能单独派发或修改", 409)
    pair = _link(state, run)
    if not pair:
        return
    if not pair.get("accepted"):
        raise PlatformError("等待另一项目独立授权后再派发", 409)
    if not _valid(db, state, pair):
        raise PlatformError("协同修复的版本、岗位授权或项目依据已失效", 403)
    if pair.get("automation"):
        raise PlatformError("已交由自动计划协调，请勿单独派发或更换任务", 409)
    if payload.get("deploy_to_test") in (True, "true"):
        raise PlatformError("协同任务须先完成两项目联调复验，再单独申请部署", 409)
    if action in {"tracked_commit", "switch_development_model"} or payload.get("model_approval"):
        raise PlatformError("协同修复只允许已授权的本机 Qwen 岗位交付", 403)


def linked(state, run):
    from . import project_network
    return _link(state, run) is not None or project_network.linked(state, run) is not None


def _unstarted(run):
    return not (run.get("workflow") or run.get("commit_group") or run.get(manual_completion.RECORDS)
                or any(t.get("change") for t in run["tasks"]))


def _side_view(db, state, part):
    run = state["runs"][part["run"]]
    req = state["requirements"][part["requirement"]]
    flow = (run.get("workflow") or {}).get("status")
    group = manual_completion._registered_group(state, run)
    if not flow:
        status = "review" if not _seal(db, state, part) else "ready"
    elif flow == "completed":
        status = "verified" if group and decision_graph.java_closed(db, state, run) else "retest"
    else:
        status = "running" if flow == "active" else "blocked"
    return dict(part, title=req["title"], project_name=state["projects"][part["project"]]["name"],
                status=status, group=group["id"] if group else "", commits=group["commits"] if group else [])


def _material(db, state, pair):
    if not pair.get("accepted") or not _valid(db, state, pair):
        return
    parts, pins = {}, []
    for s in SIDES:
        part = pair[s]
        run = state["runs"][part["run"]]
        if (run.get("workflow") or {}).get("status") != "completed" or not decision_graph.java_closed(db, state, run):
            return
        proof = rule_code._proof(state, run)
        if not proof:
            return
        parts[s] = dict(project=part["project"], run=part["run"], group=proof["group"],
                        commits={x["repo"]: x["commit"] for x in proof["commits"]}, criteria=part["criteria"])
        pins.append([proof, java_impact.stamp(state, run), state[decision_graph.REVIEWS][
            f"{part['requirement']}/{part['version']}"]])
    from . import project_auto
    if not project_auto.final_ready(pair, parts):
        return
    if plan := pair.get("automation"):
        pins.append([plan["owners"],plan["adapter"],plan["trials"]])
    return dict(parts, scope=team_memory.digest([pair["id"], pair["epoch"], pair["seals"], pair["accepted"],
                                               pair["invited"], pair["collector"], pins]),
                attempt=len(pair["receipts"])+1)


def _passed(db, state, pair, material):
    if not material or not pair["receipts"]:
        return False
    last = pair["receipts"][-1]
    if pair.get("automation") and pair["automation"]["phase"] != "passed":
        return False
    return bool(last["result"]["passed"] and last["scope"] == material["scope"]
                and last["digest"] == team_memory.digest(last["result"])
                and all(access.execution_allowed(db, state, last["authority"][s], pair[s]["project"],
                        repos=access.project_repositories(state["projects"][pair[s]["project"]]),
                        environment="test", permission="test") for s in SIDES))


def completion_pin(state, run):
    from . import project_network
    if graph := project_network.linked(state, run):
        return project_network.completion_pin(graph)
    pair = _link(state, run)
    if pair:
        last = pair["receipts"][-1] if pair["receipts"] else {}
        return team_memory.digest([pair["epoch"], len(pair["receipts"]), last.get("digest"), last.get("scope")])


def completion_allowed(db, state, run):
    from . import project_network
    if graph := project_network.linked(state, run):
        return project_network.completion_allowed(db, state, graph)
    pair = _link(state, run)
    return not pair or _passed(db, state, pair, _material(db, state, pair))


def _available(db, state, actor, req, rev, product, library):
    """Intersect two independently adopted deltas with the operator's approved AC mapping."""
    if (len(product["projects"]) < 2 or rev["number"] < 2 or req.get("active") != rev["number"]
            or not impact_neighbors._confirmed(req) or not impact_neighbors._source_pin(db, state, actor, req)):
        return
    current = decision_graph._receipt(state, req, rev)
    if not decision_graph.java_binding(state, current) or not _unstarted(current) or linked(state, current):
        return
    changes = decision_graph._adopted(req, rev, library.conflicts.get((req["id"], rev["number"]), []))
    for other in library.requests.values():
        if (req["project"] == other["project"] or not impact_neighbors._confirmed(other)
                or other["active"] < 2 or not impact_neighbors._source_pin(db, state, actor, other)):
            continue
        collector = project_probe.source(db, state["workspace"], req["project"], other["project"])
        if not collector:
            continue
        remote = decision_graph._adopted(other, other["revisions"][-1],
                                        library.conflicts.get((other["id"], other["active"]), []))
        for change in changes:
            if not change["previous_criteria"]:
                continue
            for peer in remote:
                if (not set(peer["criteria"]).intersection(peer["previous_criteria"])
                        or any(change[k] != peer[k] for k in ("key", "before", "value", "condition"))):
                    continue
                left = _part(state, req, change)
                right = _part(state, other, peer)
                if not left or not right:
                    continue
                target = state["runs"][right["run"]]
                if not _unstarted(target) or linked(state, target):
                    continue
                pair = dict(source=left, target=right, product=product["id"], collector=collector["id"],
                            topic=change["topic"], before=change["before"], value=change["value"],
                            key=change["key"], receipts=[])
                if not _matching(collector, pair):
                    continue
                pair["id"] = team_memory.digest([state["workspace"], pair])
                pair["seals"] = {s:_seal(db, state, pair[s]) for s in SIDES}
                yield pair


def _idle(state, pair):
    return all(_unstarted(state["runs"][pair[s]["run"]]) for s in SIDES)


def _can_test(state, actor, pair):
    return actor.role in {"owner", "editor"} and all(
        access.allowed(state, actor, pair[s]["project"], environment="test", permission="test",
                       repos=access.project_repositories(state["projects"][pair[s]["project"]])) for s in SIDES)


def _public(db, state, actor, side, pair):
    from . import project_auto
    pins = {s:_pin(db, state, actor, pair[s]) for s in SIDES}
    if not pins[side]:
        return
    dual = all(pins.values())
    editable = _may(state, actor, pair[side])
    actions, receipts, blocked, ticket = [], [], "", None
    stored = "invited" in pair
    if not stored:
        if not dual:
            return
        status = "available"
        if not all(pair["seals"].values()):
            blocked = "请先在两个项目分别核对基线，按顺序复核四岗产出"
        elif editable:
            actions.append(INVITE)
        else:
            blocked = "需本项目仓库写入和测试执行权限"
    elif not _valid(db, state, pair):
        status, blocked = "stale", "版本、采集配置或授权已变化，旧协同任务不可继续"
    elif not pair.get("accepted"):
        status = "invited"
        if side == "target" and editable and _idle(state, pair) and not _link(state, state["runs"][pair[side]["run"]]):
            actions.append(ACCEPT)
        else:
            blocked = "等待接收项目独立确认授权"
    else:
        material = _material(db, state, pair)
        if not material:
            status = "active" if _idle(state, pair) else "waiting"
            blocked = "按项目分别派发，双方完成修复、复验和终审后核验联调结果"
        elif _passed(db, state, pair, material):
            status = "passed"
        else:
            status = "failed" if pair["receipts"] and not pair["receipts"][-1]["result"]["passed"] else "ready"
            if pair.get("automation"):
                blocked = "由已授权测试岗自动执行跨项目核验"
            elif dual and _can_test(state, actor, pair):
                ticket = project_probe.challenge(_collector(db, state, pair), state["workspace"], material)
                actions.append(VERIFY)
            else:
                blocked = "由可执行双方测试的成员核验跨项目回执"
        if dual:
            receipts = [deepcopy(item["result"]) for item in pair["receipts"]]
    if (stored and editable and (_idle(state, pair)
            or not pair.get("accepted") and _unstarted(state["runs"][pair["source"]["run"]]))):
        actions.append(CANCEL)
    ends = {s: _side_view(db, state, pair[s]) if pins[s] else None for s in SIDES}
    auto = project_auto.project(db, state, actor, pair, side, dual, status, actions)
    revision = state.get(LEDGER, {}).get(pair["id"], {}).get("epoch")
    token = team_memory.digest([pair, revision, side, status, actions, pins, ends, ticket, auto,
                                project_auto._registration(db, pair["collector"]) if auto else None])
    return dict(ends, id=pair["id"], token=token, side=side, status=status, actions=actions,
                topic=pair["topic"], before=pair["before"], value=pair["value"],
                blocked=blocked, challenge=ticket, receipts=receipts,
                **({"automation": auto} if auto else {}))


def _pairs(db, state, actor, req, rev, product, library):
    for pair in state.get(LEDGER, {}).values():
        if not pair.get("cancelled") and pair["product"] == product["id"]:
            for s in SIDES:
                if pair[s]["requirement"] == req["id"] and pair[s]["version"] == rev["number"]:
                    yield s, pair
    for item in _available(db, state, actor, req, rev, product, library):
        yield "source", item


def preview(db, state, actor, req, rev, product, library):
    return [row for side, pair in _pairs(db, state, actor, req, rev, product, library)
            if (row := _public(db, state, actor, side, pair))]


def revision(db, state, actor, team):
    """Refresh the card and route an invitation to an eligible target reviewer only."""
    from . import project_network
    markers = project_network.revision(db, state, actor, team)
    for row in state.get(LEDGER, {}).values():
        if row["product"] == team["id"] and not row.get("cancelled"):
            valid = None
            for s in SIDES:
                part = row[s]
                pin = _pin(db, state, actor, part)
                if not pin:
                    continue
                if valid is None:
                    valid = _valid(db, state, row)
                if (s == "target" and valid and not row.get("accepted") and _idle(state, row)
                        and _may(state, actor, part)):
                    req = state["requirements"][part["requirement"]]
                    team["reviews"].append(dict(role="engineering", requirement=req["id"], title=req["title"],
                                                version=part["version"], reason="协同修复待本项目确认授权"))
                markers.append([row["epoch"], pin, valid, bool(row.get("accepted")), len(row["receipts"]),
                                team_memory.digest(row.get("automation", {}))])
    return team_memory.digest(markers) if markers else ""


def _check_ready(db, state, pair, product):
    if not _idle(state, pair) or not all(pair["seals"].values()):
        raise PlatformError("两个项目需要在派发前分别完成四岗复核", 409)
    for s in SIDES:
        req = state["requirements"][pair[s]["requirement"]]
        if not decision_graph._closed(db, state, req, req["revisions"][-1], product):
            raise PlatformError("岗位依据已变化，请先复核最新产出", 409)


def apply(platform, actor, action, payload):
    from . import product_teams
    if (payload.keys() != {"requirement", "version", "id", "token"}
            or not all(isinstance(payload[k], str) for k in ("requirement", "id", "token"))):
        raise PlatformError("请使用当前版本的协同修复操作", 400)
    address = {k:payload[k] for k in ("requirement", "version")}
    with platform.store.transaction() as db:
        user = maintenance.check_actor(db, actor, registered=True)
        state = platform.store.load(db, actor.workspace)
        if not state:
            raise PlatformError("当前工作区不可用", 404)
        req, rev, product = product_teams._context(state, user, address)
        library = product_teams._library(db, state, user, product)
        for side, pair in _pairs(db, state, user, req, rev, product, library):
            if pair["id"] == payload["id"]:
                view = _public(db, state, user, side, pair)
                break
        else:
            view = None
        if not view or payload["token"] != view["token"]:
            raise PlatformError("协同修复范围、授权或回执已变化，请刷新后重试", 409)
        if action not in view["actions"]:
            raise PlatformError("当前岗位或项目无权执行该协同操作", 403)
        if action == INVITE:
            _check_ready(db, state, pair, product)
            pair.update(invited=_authority(db, state, user, pair["source"]),
                        reader=_authority(db, state, user, pair["target"]),
                        pins={s:_pin(db, state, user, pair[s]) for s in SIDES},
                        epoch=token_hex(16), invited_at=now())
            state.setdefault(LEDGER, {})[pair["id"]] = pair
            label = "已提交跨项目协同申请"
        elif action == ACCEPT:
            _check_ready(db, state, pair, product)
            pair.update(accepted=_authority(db, state, user, pair["target"]), accepted_at=now())
            label = "已授权本项目协同修复"
        elif action == AUTOMATE:
            from . import project_auto
            _check_ready(db, state, pair, product)
            project_auto.approve(platform, db, state, user, pair, side)
            label = "已授权本项目自动计划"
        elif action == CANCEL:
            pair.update(cancelled=now(), cancelled_by=user.identity)
            label = "已取消未派发的协同申请"
        else:
            ticket = view["challenge"]
            result = project_probe.consume(db, ticket)
            pair["receipts"].append(dict(result=result, scope=ticket["scope"], digest=team_memory.digest(result),
                                         authority={s:_authority(db, state, user, pair[s]) for s in SIDES}))
            label = "跨项目复验通过" if result["passed"] else "跨项目复验未通过"
        activity(state, label, req["id"], req["id"], actor=user)
        platform.store.save(db, actor.workspace, state)
        return product_teams.preview(db, state, user, address)
