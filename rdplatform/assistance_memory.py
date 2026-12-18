"""Project decisions are projections of confirmed checkpoints, never copies of arbitrary chat."""
from datetime import date, datetime, timedelta, timezone
import re

from . import access, ambiguity, ambiguity_context, decision_ontology, decision_rules, document_review, requirement_intake, team_evidence
from .domain import PlatformError


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def expired(row):
    return bool(row.get("valid_until") and row["valid_until"] < today().isoformat())


def shareable(item):
    if item and item["status"] == "ask" and not team_evidence._SENSITIVE.search(item["excerpt"]):
        if item.get("policy"):
            return item["key"]
        return decision_rules.scope(item["key"], item["excerpt"])
    return ""


def _value(item, text, *, criterion=False):
    if item.get("policy"):
        return decision_ontology.read(item, text, criterion=criterion)
    return decision_rules.value(item["key"], text, criterion=criterion)


def _same_scope(item, text):
    if item.get("policy"):
        return bool(_value(item, text))
    return bool(shareable(item) and decision_rules.scope(item["key"], text) == shareable(item))


def check_answer(state, run, row, decision, answer, share, until):
    item = finding(state, run, row["index"])
    scene = shareable(item)
    if decision == "confirm" and item and item.get("policy") and item["status"] == "conflict":
        # A disagreement over units, an exception or multiple answers requires a new review.
        raise PlatformError("存在冲突，请选择要求修订需求，重新核对本版的取值和单位。", 409)
    if decision == "confirm" and item and item["key"] in decision_rules.TOPICS and item["status"] == "conflict":
        # Only the explicit current clause can be confirmed. History cannot silently win.
        key = item["key"]
        scope = decision_rules.scope(key, item["excerpt"])
        declared = {decision_rules.value(key, e["text"], criterion=True) for e in item["evidence"]
                    if e["kind"] == "document"}
        if (not scope or decision_rules.scope(key, answer) != scope or "" in declared
                or declared != {decision_rules.value(key, answer)}):
            raise PlatformError("请按本版原文确认唯一口径，无法确认时请选择要求修订需求。", 409)
    if not share and (decision != "confirm" or not scene):
        return
    if not scene or decision != "confirm":
        raise PlatformError("只有适用范围明确、无冲突的确认答复可跨需求复用。", 400)
    if until:
        try:
            end = date.fromisoformat(until)
            if end.isoformat() != until or end < today():
                raise ValueError
        except ValueError:
            raise PlatformError("有效期请填写今天或之后的日期，格式为 YYYY-MM-DD。", 400) from None
    if (not _value(item, answer) or not _same_scope(item, answer)
            or team_evidence._SENSITIVE.search(answer)
            or (share and team_evidence._SENSITIVE.search(state["requirements"][run["requirement"]]["title"]))):
        if item.get("policy"):
            raise PlatformError("请保留原有业务对象和条件，填写唯一取值并核对单位。", 400)
        raise PlatformError("请在答复中写清适用对象、唯一数值及单位，核对无误后再提交。", 400)


def finding(state, run, index):
    plan = run.get("business_policy", {}).get("plan", {})
    questions = plan.get("clarifications", [])
    if not 1 <= index <= len(questions):
        return
    item = questions[index-1]
    if item.get("origin") != "inferred":
        return
    key = f"{run['requirement']}/{run['version']}"
    row = state.get("acceptance_reviews", {}).get(key, {})
    if row.get("token") == plan.get("review_sha256"):
        return next((v for v in row.get("scan", {}).get("items", [])
                     if v["criterion"] == item["criterion"] and v["key"] == item["topic"]), None)


def record(db, state, run, row, answer):
    item = finding(state, run, row["index"])
    if not item:
        return
    key = item["key"]
    if key == "coupon":
        source = state["requirements"][run["requirement"]]["revisions"][run["version"]-1]["source"]
        crosses = ambiguity.crosses_expiry("\n".join(ambiguity._rows(source).values()))
        declined = re.search(r"(?:不|无需|禁止|拒绝)(?:再|应|予|得|用)?(?:退券|返券|退回|返还|发放|发券|补发)|取消发放|作废|返券\s*0", answer)
        if declined or (crosses and "补发时" in ambiguity.values(key, answer)):
            raise PlatformError("答复与已审返券结果不符，请选择要求修订需求。", 409)
    if (team_evidence._SENSITIVE.search(answer) or team_evidence._SENSITIVE.search(item["excerpt"])
            or team_evidence._SENSITIVE.search(state["requirements"][run["requirement"]]["title"])):
        row["memory"] = "private"
    elif (key in decision_rules.TOPICS and (not shareable(item)
          or decision_rules.scope(key, answer) != shareable(item))):
        row["memory"] = "review"
    elif item["status"] != "conflict" and (
            (item.get("policy") and _value(item, answer)) or
            (key in ambiguity.TOPICS and len(ambiguity.values(key, answer)) == 1)):
        row["memory"] = "recorded"
        if link := state.get("document_links", {}).get(f"{run['requirement']}/{run['version']}"):
            row["document_pin"] = ambiguity_context._document_pin(db, state, access.project_for_run(state, run), link)
    else:
        row["memory"] = "review"


def _entries(db, state, project, *, include_expired=False, relevant=None):
    from . import acceptance_reviews, assistance
    repos = access.project_repositories(state["projects"][project])
    for run in state["runs"].values():
        flow = run.get("workflow") or {}
        if not flow.get(assistance.RECORDS):
            continue
        req = state["requirements"].get(run.get("requirement"))
        if (not req or req["project"] != project or not req.get("revisions")
                or flow.get("status") in assistance.STOPPED or flow.get("status") == "superseded"
                or req["active"] != run["version"] or req["revisions"][-1]["number"] != run["version"]):
            continue
        for row in flow.get(assistance.RECORDS, []):
            if relevant and not relevant(req, row):
                continue
            if ((not include_expired and expired(row)) or row.get("memory") != "recorded" or row.get("decision") != "confirm"
                    or row["round"] != flow["round"] or row["status"] not in {"answered", "resumed"}
                    or row.get("confirmation") != assistance._confirmed(row)
                    or not access.execution_allowed(db, state, row["authority"], project, repos=repos,
                                                    environment="test", permission="test")):
                continue
            item = finding(state, run, row["index"])
            if not item or item["question"] != row["question"] or item["criterion"] != row["criterion"]:
                continue
            key = f"{req['id']}/{req['active']}"
            approval = state["acceptance_reviews"][key]
            link = state.get("document_links", {}).get(key)
            if (approval.get("status") != "approved"
                    or not acceptance_reviews._intact(state, req, req["revisions"][-1], approval)
                    or approval["scan"]["scope"] != ambiguity_context.scope(state, req, req["revisions"][-1])
                    or not ambiguity_context.current(db, state, project, approval["scan"])
                    or not access.execution_allowed(db, state, approval["review_authority"], project,
                                                    repos=repos, environment="test")):
                continue
            pin = ambiguity_context._document_pin(db, state, project, link) if link else None
            if link and (not pin or pin != row.get("document_pin")):
                continue
            token = ambiguity.digest([state["workspace"], project, run["key"], row["confirmation"], pin])
            yield req, item, row, token


def library(db, state, actor, project):
    if not access.allowed(state, actor, project, repos=access.project_repositories(state["projects"][project]),
                          environment="test"):
        return
    for req, item, row, token in _entries(db, state, project):
        if document_review.visible_requirement(state, actor, req):
            yield dict(id=row["id"], project=project, requirement=req["id"], title=req["title"],
                       version=req["active"], role="product", revision=row["index"], kind="decision",
                       label="求助决策", at=row["answered_at"], current=True, digest=token,
                       fields={**({"适用对象":item["policy"]["subject"], "适用条件":item["policy"]["condition"] or "原文未限定"}
                                  if item.get("policy") else {}),
                               "判定事项":item["topic"], "关联验收":row["criterion"], "产品决策":row["answer"],
                               "复用范围": "本项目同场景" if row.get("share_decision") else "同题同条款",
                               "有效期": row.get("valid_until") or "随来源版本与授权"})


def _matches(db, state, req, rev, *, include_expired=False):
    from .acceptance_examples import criteria
    title = requirement_intake._title_key(req["title"])
    labels = {r["text"] for r in criteria(rev["source"])}
    clauses = ambiguity._rows(rev["source"]).values()
    scenes = {scene for clause in clauses
              for key in decision_rules.TOPICS if (scene := decision_rules.scope(key, clause))}
    scenes.update(p.key for text in clauses if (p := decision_ontology.parse(text, criterion=True)))

    def relevant(origin, row):
        # Cheap exclusion only. All positive matches still need live authority and document checks.
        if origin["id"] == req["id"]:
            return False
        if row.get("share_decision"):
            if p := decision_ontology.parse(row.get("answer")):
                return p.key in scenes or any(decision_rules.scope(k, row["answer"]) in scenes
                                              for k in decision_rules.TOPICS)
            return bool(scenes)
        return title and requirement_intake._title_key(origin["title"]) == title and row["rule"] in labels

    for origin, item, row, token in _entries(db, state, req["project"], include_expired=include_expired,
                                              relevant=relevant):
        scene = shareable(item)
        if row.get("share_decision"):
            if (not scene or scene not in scenes or not _same_scope(item, row["answer"])
                    or not _value(item, row["answer"])):
                continue
        yield origin, item, row, token, scene


def citations(db, state, actor, req, rev):
    """Owner opt-in permits only a bounded, typed scene within this project."""
    from . import decision_graph
    yield from decision_graph.citations(db, state, req, rev, actor)
    for origin, item, row, token, scene in _matches(db, state, req, rev):
        if not document_review.visible_requirement(state, actor, origin):
            continue
        label = f"求助决策 · {origin['id']} v{origin['active']}"
        if row.get("share_decision"):
            label += " · 项目同场景"
        if until := row.get("valid_until"):
            label += f" · 有效至 {until}"
        yield dict(kind="memory", label=label, text=row["answer"], digest=token, topic=item["key"],
                   **({"scene":scene} if scene else {}))


def discovery(db, state, actor, req, rev, scan):
    """Only counters for excluded decisions are exposed. Never add their text to a prompt."""
    from copy import deepcopy
    items = deepcopy(scan.get("items", []))
    if db is not None and any(shareable(item) for item in items):
        from collections import Counter
        counts = Counter(scene for origin, _, row, _, scene in _matches(db, state, req, rev, include_expired=True)
                         if expired(row) and document_review.visible_requirement(state, actor, origin))
        for item in items:
            if count := counts[shareable(item)]:
                item["expired_count"] = count
    return items


def current(db, state, project, scan):
    if not ambiguity_context.current(db, state, project, scan):
        return False
    pins = {e["digest"] for e in scan.get("context", []) if e["kind"] == "memory"}
    if target := scan.get("decision_target"):
        req = state["requirements"].get(target[0])
        if not req or req["project"] != project or not 1 <= target[1] <= len(req["revisions"]):
            return False
        # Recompute both sides: a new competing decision also invalidates a frozen review.
        from . import decision_graph
        rev = req["revisions"][target[1]-1]
        expected = {t for _, _, _, t, _ in _matches(db, state, req, rev)}
        expected.update(item["digest"] for item in decision_graph.citations(db, state, req, rev))
        return pins == expected
    return not pins or pins <= {token for _,_,_,token in _entries(db, state, project)}


def _items(state, run):
    plan = run.get("business_policy", {}).get("plan", {})
    review = state.get("acceptance_reviews", {}).get(f"{run['requirement']}/{run['version']}", {})
    if plan.get("discovery_sha256") and plan.get("review_sha256") == review.get("token"):
        return review.get("scan", {}).get("items", [])
    return []


def metrics(state, run):
    from . import assistance
    flow = run["workflow"]
    rows = flow.get(assistance.RECORDS, [])
    if not rows and not run.get("business_policy", {}).get("plan", {}).get("discovery_sha256"):
        return
    answered = [row for row in rows if row.get("message") and row.get("confirmation") == assistance._confirmed(row)]
    return dict(answers=len(answered), revisions=sum(row["decision"] == "revise" for row in answered),
                repairs=sum(bool(r.get("fixed_group")) for r in flow.get("repairs", [])),
                reused=sum(item["status"] == "resolved" and any(e["kind"] == "memory" for e in item["evidence"])
                           for item in _items(state, run)))


def development_rules(state, run):
    """Only normalized values and approved AC bindings leave the answer ledger."""
    from . import assistance
    from .models import QWEN_ID
    model = (run["workflow"].get("development") or {}).get("model", {})
    plan = run.get("business_policy", {}).get("plan", {})
    if (model.get("id") != QWEN_ID or model.get("transport") != "managed-qwen"
            or not plan.get("discovery_sha256")):
        return
    cases = {case["id"]: case for case in plan["cases"]}
    for item in _items(state, run):
        key = item["key"]
        if key not in decision_rules.TOPICS and not item.get("policy"):
            continue
        if item["status"] == "resolved":
            values = {_value(item, e["text"], criterion=e["kind"] == "document")
                      for e in item["evidence"] if e["kind"] != "code"}
        else:
            values = {_value(item, row["answer"]) for row in assistance._current(run)
                      if (row.get("memory") == "recorded" or (item["status"] == "conflict"
                          and row.get("memory") == "review" and row.get("decision") == "confirm"))
                      and not expired(row)
                      and row.get("confirmation") == assistance._confirmed(row)
                      and finding(state, run, row["index"]) == item}
        case = cases.get(item["criterion"])
        if len(values) == 1 and "" not in values and case:
            fields = {k:v for k,v in item.get("policy", {}).items() if k in {"subject","condition","relation"} and v}
            yield dict(repo=case["repo"], criterion=item["criterion"], topic=item["topic"], value=values.pop(), **fields)


def authorized(db, state, run):
    plan = run.get("business_policy", {}).get("plan", {})
    if not plan.get("discovery_sha256"):
        return True
    from . import assistance
    if run.get("workflow") and any(expired(row) for row in assistance._current(run)):
        return False
    req = state["requirements"][run["requirement"]]
    review = state["acceptance_reviews"].get(f"{req['id']}/{run['version']}", {})
    scan = review.get("scan", {})
    authority = review.get("review_authority")
    return bool(authority and plan.get("review_sha256") == review.get("token")
                and ambiguity.digest(scan) == plan["discovery_sha256"]
                and scan.get("scope") == ambiguity_context.scope(state, req, req["revisions"][run["version"]-1])
                and access.execution_allowed(db, state, authority, req["project"], repos=access.repositories(run),
                                             environment="test")
                and current(db, state, req["project"], scan))
