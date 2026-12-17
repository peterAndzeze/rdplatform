"""Authorized business decisions and selective, revocable publication inside one product."""
from uuid import uuid4

from . import access, maintenance, rule_semantics, team_evidence, team_memory
from .domain import Actor, PlatformError, activity, now, text


RESOLVE = "resolve_team_rule"
PROPOSE = "propose_team_rule"
REVIEW = "review_team_rule"
ACTIONS = {RESOLVE, PROPOSE, REVIEW}
FIELDS = {RESOLVE: {"conflict", "choice", "reason"}, PROPOSE: {"conflict", "target", "scope", "keyword"},
          REVIEW: {"promotion", "action", "note"}}


def _clean(payload, name, limit=500):
    value = text(payload, name, limit)
    if "\0" in value or team_evidence._SENSITIVE.search(value):
        raise PlatformError("请移除特殊字符和疑似凭据", 400)
    try:
        value.encode()
    except UnicodeError:
        raise PlatformError("文本编码无效", 400) from None
    return value


def _full(state, actor, project):
    return access.allowed(state, actor, project, repos=access.project_repositories(state["projects"][project]))


def _authors(db, state, actor, projects):
    return {project: access.subject(db, state, actor, project) for project in projects}


def _valid(db, state, subjects):
    return all(access.execution_allowed(db, state, identity, project,
                                        repos=access.project_repositories(state["projects"][project]))
               for project, identity in subjects.items())


def _source_valid(db, state, row, check, cache):
    """Reconstruct only the authorized origin. Imported content cannot be promoted again."""
    req = state["requirements"].get(row["requirement"])
    if not req or req["project"] != row["source"] or len(req["revisions"]) != row["version"]:
        return False
    if not _valid(db, state, row["applicant_auth"]) or not _valid(db, state, row.get("review_auth", {})):
        return False
    source = row["source"]
    identity = row["applicant_auth"][source]
    key = (source, identity["id"])
    if key not in cache:
        member = Actor(identity["name"], state["workspace"], identity["role"], identity["id"])
        cache[key] = team_memory.Library(state, member, {"id": row["product"], "projects": [source]},
                                         lambda *args: check(member, *args))
    library = cache[key]
    origin = library.active.get(row["output"])
    ruling = library.active.get(row["ruling"])
    return bool(origin and ruling and origin["current"] and ruling["current"]
                and origin["digest"] == row["output_digest"] and ruling["digest"] == row["ruling_digest"]
                and row["rule"] == ruling["fields"]["业务规则"])


def publications(db, state, actor, product, check):
    """Do not include origin identity, reasons, links or source revisions in a target projection."""
    projected, statuses, cache = [], {}, {}
    projects = state["product_teams"][product["id"]]["projects"]
    for row in state.get("team_promotions", {}).values():
        target, source = row["target"], row["source"]
        if row["product"] != product["id"] or target not in projects or source not in projects:
            continue
        if not _full(state, actor, target):
            continue
        status = row["status"]
        if status in ("active", "pending") and not _source_valid(db, state, row, check, cache):
            status = "stale"
        statuses[row["id"]] = status
        if status == "active":
            fields = {"业务规则": row["rule"], "匹配关键词": row["keyword"], "适用范围": row["scope"]}
            projected.append(dict(id=row["id"], digest=team_memory.digest([row["id"], target, fields]),
                                  project=target, requirement="", version=0, title=row["subject"],
                                  role="product", revision=1, kind="promotion", label="跨项目规则",
                                  fields=fields, at=row["reviewed_at"], current=True))
    return projected, statuses


def _row(row, keys):
    return {k: row[k] for k in keys}


def _decision(row):
    return _row(row, ("subject", "choice", "rule", "reason", "by", "at", "revision")) if row else None


def _record(req, version):
    return f"{req['id']}/{version['number']}"


def view(db, state, actor, product, req, version, library):
    rid, number, project = req["id"], version["number"], req["project"]
    key = _record(req, version)
    editable = (actor.role in {"editor", "owner"} and number == len(req["revisions"])
                and version["status"] == "confirmed")
    targets = [dict(id=t, name=state["projects"][t]["name"]) for t in product["projects"]
               if t != project and _full(state, actor, t)]
    sheet = state.get("requirement_reviews", {}).get(rid, {}).get(str(number), {})
    locked = (sheet.get("plan") or {}).get("status") == "approved" or f"{rid.lower()}-v{number}" in state["runs"]
    shared = library.status.get((rid, number, "product"), ("", ""))[0] == "shared"
    history = state.get("team_rulings", {}).get(key, [])
    conflicts = []
    for c in library.conflicts.get((rid, number), []):
        conflicts.append(dict(_row(c, ("id", "subject", "old", "new", "origin", "ambiguous")),
                              **{k: c[k] for k in ("kind", "lines", "evidence", "proposal", "shared_lines") if k in c},
                              decision=_decision(c["decision"]), can_decide=editable and not locked and not c["ambiguous"],
                              can_propose=bool(editable and targets and c["decision"] and shared and not c["imported"])))
    promotions = []
    for row in state.get("team_promotions", {}).values():
        if (row["requirement"], row["version"]) != (rid, number) or row["id"] not in library.publication_status:
            continue
        status = library.publication_status[row["id"]]
        independent = actor.identity != row["applicant_auth"][project]["id"]
        promotions.append(dict(_row(row, ("id", "subject", "rule", "scope", "keyword", "target", "applicant",
                                          "at", "reviewer", "note")),
                               target_name=state["projects"][row["target"]]["name"], status=status,
                               can_review=actor.role == "owner" and independent and status == "pending",
                               can_withdraw=actor.role == "owner" and status == "active"))
    out = dict(conflicts=conflicts, targets=targets, promotions=promotions, history=[_decision(d) for d in history],
               issues=rule_semantics.issues(version["source"]))
    ledger = state.get("team_outputs", {}).get(key, {})
    auth = _authors(db, state, actor, [project, *(r["id"] for r in targets)])
    token = team_memory.digest([state["workspace"], product["id"], key, auth, out,
                                len(ledger.get("product", [])), len(ledger.get("intake", []))])
    return dict(out, token=token)


def act(db, state, actor, action, payload, req, version, product, library):
    actor = maintenance.check_actor(db, actor, registered=True, owner=action == REVIEW)
    if payload.keys() != FIELDS[action] | {"requirement", "version", "token"}:
        raise PlatformError("规则操作字段无效", 400)
    board = view(db, state, actor, product, req, version, library)
    if board["token"] != payload["token"] or version["number"] != len(req["revisions"]):
        raise PlatformError("版本、权限或裁决依据已变化，请刷新")
    key, project = _record(req, version), req["project"]
    if action == REVIEW:
        row = next((r for r in board["promotions"] if r["id"] == payload["promotion"]), None)
        if not row:
            raise PlatformError("晋升申请不存在或已无权查看", 404)
        op = payload["action"]
        record = state["team_promotions"][row["id"]]
        if op in ("approve", "reject") and actor.identity == record["applicant_auth"][project]["id"]:
            raise PlatformError("须由申请人之外的负责人审批", 403)
        if not ((op in ("approve", "reject") and row["can_review"]) or (op == "withdraw" and row["can_withdraw"])):
            raise PlatformError("申请已处理或依据已失效")
        note = _clean(payload, "note")
        stamp = now()
        record.update(status={"approve": "active", "reject": "rejected", "withdraw": "withdrawn"}[op],
                      reviewer=actor.name, note=note, reviewed_at=stamp)
        record["events"].append(dict(action=op, at=stamp, by=actor.identity, name=actor.name, note=note))
        if op == "approve":
            record["review_auth"] = _authors(db, state, actor, [project, row["target"]])
        label = {"approve": "跨项目规则已批准", "reject": "跨项目规则已驳回", "withdraw": "跨项目规则已停用"}[op]
    else:
        c = next((r for r in board["conflicts"] if r["id"] == payload["conflict"]), None)
        if not c:
            raise PlatformError("冲突依据已变化，请重新核对")
        if action == RESOLVE:
            if c["ambiguous"]:
                raise PlatformError("同一主题存在多条不同提案，请先修订需求再裁决")
            if not c["can_decide"]:
                raise PlatformError("请先确认当前需求；已批准设计或已交付的规则须另建版本")
            choice = payload["choice"]
            if choice not in ("old", "new"):
                raise PlatformError("请选择保留旧规则或采用新规则", 400)
            reason = _clean(payload, "reason")
            history = state.setdefault("team_rulings", {}).setdefault(key, [])
            history.append(dict(conflict=c["id"], subject=c["subject"], old=c["old"], new=c["new"],
                                choice=choice, rule=c[choice], reason=reason, revision=len(history)+1,
                                at=now(), by=actor.name, author=actor.identity))
            label = "业务规则已裁决"
        else:
            target = payload["target"]
            if not any(target == t["id"] for t in board["targets"]):
                raise PlatformError("目标项目不属于本产品或缺少完整授权", 403)
            if not c["can_propose"]:
                raise PlatformError("请先共享已裁决的本项目产品规格")
            keyword = _clean(payload, "keyword", 40)
            scope = _clean(payload, "scope")
            if len(keyword) < 2 or "\n" in keyword or not any(ch.isalnum() for ch in keyword):
                raise PlatformError("请填写 2 至 40 字的明确匹配关键词", 400)
            for row in state.get("team_promotions", {}).values():
                if (row["target"] == target and row["subject"] == c["subject"]
                        and library.publication_status.get(row["id"]) in ("active", "pending")):
                    raise PlatformError("目标项目的同主题规则已在审批或生效，请先核对或停用")
            stage = state["team_outputs"][key]["product"][-1]
            if any(p["kind"] == "promotion" for p in stage.get("references", [])):
                raise PlatformError("不可将引用的跨项目规则再次晋升")
            output = library.active[f"{key}/output/product/{stage['revision']}"]
            ruling = library.active[f"{key}/ruling/product/{c['decision']['revision']}"]
            identifier = "KP-" + uuid4().hex
            state.setdefault("team_promotions", {})[identifier] = dict(
                id=identifier, product=product["id"], source=project, target=target, requirement=req["id"],
                version=version["number"], output=output["id"], output_digest=output["digest"],
                ruling=ruling["id"], ruling_digest=ruling["digest"], subject=c["subject"], rule=c["decision"]["rule"],
                scope=scope, keyword=keyword, applicant=actor.name, at=now(), status="pending",
                applicant_auth=_authors(db, state, actor, [project, target]), reviewer="", note="", events=[])
            label = "跨项目规则已申请"
    activity(state, label, key, req["id"], actor=actor)
