"""Read-only, grant-bound neighbors of a changed decision within the same product."""
from hashlib import sha256

from . import (access, ambiguity_context, document_review, impact_rules, rule_code,
               rule_semantics, team_evidence, team_memory)


def _source_pin(db, state, actor, req):
    project = req["project"]
    if project not in state["projects"] or not access.allowed(
            state, actor, project, repos=access.project_repositories(state["projects"][project]), environment="test"):
        return
    if not document_review.visible_requirement(state, actor, req):
        return
    latest = req["revisions"][-1]
    key = f"{req['id']}/{latest['number']}"
    doc = None
    if link := state.get("document_links", {}).get(key):
        if (link["requirement"] != req["id"] or link["number"] != latest["number"]
                or link.get("source_sha256") != sha256(latest["source"].encode()).hexdigest()):
            return
        doc = ambiguity_context._document_pin(db, state, project, link)
        if not doc:
            return
    return team_memory.digest([state["workspace"], project, key, latest["source"], doc,
                               access.subject(db, state, actor, project)])


def _checked_java(db, state, req, version):
    repos = access.project_repositories(state["projects"][req["project"]])
    run = team_evidence._delivery(state, req, version, repos)
    if (run.get("kind") != "tracked" or run.get("status") == "superseded"
            or (run.get("requirement_design") or {}).get("rulings")):
        return
    record = rule_code._record(state, run)
    if (not record or not record.get("java") or record.get("status") not in {"matched", "repair"}
            or record.get("basis") != rule_code._basis(state, run)
            or not rule_code._valid(db, state, run, record)):
        return
    return record, {task["repo"]: task["base"] for task in run["tasks"]}


def _confirmed(req):
    latest = req["revisions"][-1]
    return (latest["status"] == "confirmed"
            and req.get("active") == latest["number"] == len(req["revisions"]))


def related(db, state, actor, req, changes, *, conflicts=None):
    """Return public rows and separate opaque pins for the review form, never edit authority."""
    from . import product_teams

    prior = {c["key"]: c for c in changes}
    matches = {key: [] for key in prior}
    origin = req["project"]
    product = product_teams._assigned(state, origin)
    if not product or actor.workspace != state["workspace"] or not prior:
        return matches, []
    source_pin = _source_pin(db, state, actor, req)
    if not source_pin:
        return matches, []
    pins = [source_pin]
    for other in team_memory._requests(state):
        project = other["project"]
        cross = project != origin
        if (project not in product["projects"] or other["id"] == req["id"]
                or not _confirmed(other) or cross and not _confirmed(req)
                or team_evidence._SENSITIVE.search(other["title"])):
            continue
        pin = _source_pin(db, state, actor, other)
        if not pin:
            continue
        latest = other["revisions"][-1]
        number = latest["number"]
        facts = []
        for fact in impact_rules.extract(latest["source"]):
            change = prior.get(fact["key"])
            if change and (not cross or (fact["value"] and fact["value"] == change["before"]
                                         and fact["condition"] == change["condition"])):
                facts.append(fact)
        if not facts:
            continue
        if cross:
            # Use the same conflict projections (including promoted decisions) as the
            # target's role review. A proposed or ruled-over value is not a safe link.
            if conflicts is None:
                conflicts = product_teams._library(db, state, actor, product).conflicts
            if conflicts.get((other["id"], number)) or rule_semantics.issues(latest["source"]):
                continue
        checked = _checked_java(db, state, other, number)
        pins.append(team_memory.digest([pin, checked]))
        for fact in facts:
            key = fact["key"]
            code = []
            if checked:
                from . import java_impact
                record, bases = checked
                code = java_impact.paths(record, key, bases, corrected=False)
            matches[key].append(dict(requirement=other["id"], version=number, title=other["title"],
                                     line=fact["line"], project=project, project_name=state["projects"][project]["name"],
                                     cross_project=cross, criteria=fact["criteria"], code=code,
                                     condition=fact["condition"]))
    return matches, pins


def incoming(db, state, actor, req, revision, library):
    """An authorized reverse link opens the source review, never edits this project's instructions."""
    if (len({r["project"] for r in library.requests.values()}) < 2
            or not _confirmed(req) or revision["number"] != req["active"]
            or library.conflicts.get((req["id"], req["active"]))
            or team_evidence._SENSITIVE.search(req["title"])
            or rule_semantics.issues(revision["source"]) or not _source_pin(db, state, actor, req)):
        return []
    from . import decision_graph
    local = {f["key"]: f for f in impact_rules.extract(revision["source"]) if f["value"]}
    if not local:
        return []
    rows = []
    for source in library.requests.values():
        if (source["project"] == req["project"] or not _confirmed(source) or source["active"] < 2
                or team_evidence._SENSITIVE.search(source["title"]) or not _source_pin(db, state, actor, source)):
            continue
        rev = source["revisions"][-1]
        conflicts = library.conflicts.get((source["id"], source["active"]), [])
        for rule in decision_graph._adopted(source, rev, conflicts):
            fact = local.get(rule["key"])
            if not fact or rule["before"] != fact["value"] or fact["condition"] != rule["condition"]:
                continue
            rows.append(dict(requirement=source["id"], version=source["active"], title=source["title"],
                             project=source["project"], project_name=state["projects"][source["project"]]["name"],
                             line=rule["line"], topic=rule["topic"], before=rule["before"], value=rule["value"],
                             criteria=rule["criteria"], target_line=fact["line"], target_criteria=fact["criteria"]))
    return rows
