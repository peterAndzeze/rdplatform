"""Project decisions are projections of confirmed checkpoints, never copies of arbitrary chat."""
import re

from . import access, ambiguity, ambiguity_context, document_review, requirement_intake, team_evidence
from .domain import PlatformError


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
        expired = ambiguity.crosses_expiry("\n".join(ambiguity._rows(source).values()))
        declined = re.search(r"(?:不|无需|禁止|拒绝)(?:再|应|予|得|用)?(?:退券|返券|退回|返还|发放|发券|补发)|取消发放|作废|返券\s*0", answer)
        if declined or (expired and "补发时" in ambiguity.values(key, answer)):
            raise PlatformError("答复与已审返券结果不符，请选择要求修订需求。", 409)
    if (team_evidence._SENSITIVE.search(answer) or team_evidence._SENSITIVE.search(item["excerpt"])
            or team_evidence._SENSITIVE.search(state["requirements"][run["requirement"]]["title"])):
        row["memory"] = "private"
    elif key in ambiguity.TOPICS and len(ambiguity.values(key, answer)) == 1 and item["status"] != "conflict":
        row["memory"] = "recorded"
        if link := state.get("document_links", {}).get(f"{run['requirement']}/{run['version']}"):
            row["document_pin"] = ambiguity_context._document_pin(db, state, access.project_for_run(state, run), link)


def _entries(db, state, project):
    from . import assistance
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
            if (row.get("memory") != "recorded" or row.get("decision") != "confirm"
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
            if (approval["scan"]["scope"] != ambiguity_context.scope(state, req, req["revisions"][-1])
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
                       fields={"判定事项":item["topic"], "关联验收":row["criterion"], "产品决策":row["answer"]})


def citations(db, state, actor, req, rev):
    """Exact project, business title, action and acceptance boundary. Never transfer a bare 'yes'."""
    from .acceptance_examples import criteria
    title = requirement_intake._title_key(req["title"])
    labels = {r["text"] for r in criteria(rev["source"])}
    for origin, item, row, token in _entries(db, state, req["project"]):
        if (origin["id"] == req["id"] or not title or requirement_intake._title_key(origin["title"]) != title
                or row["rule"] not in labels or not document_review.visible_requirement(state, actor, origin)):
            continue
        yield dict(kind="memory", label=f"求助决策 · {origin['id']} v{origin['active']}", text=row["answer"],
                   digest=token, topic=item["key"])


def current(db, state, project, scan):
    if not ambiguity_context.current(db, state, project, scan):
        return False
    pins = {e["digest"] for e in scan.get("context", []) if e["kind"] == "memory"}
    return not pins or pins <= {token for _,_,_,token in _entries(db, state, project)}


def authorized(db, state, run):
    plan = run.get("business_policy", {}).get("plan", {})
    if not plan.get("discovery_sha256"):
        return True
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
