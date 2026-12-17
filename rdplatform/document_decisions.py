"""Human checks of versioned document proposals, prior to requirement confirmation."""

from collections import Counter
from hashlib import sha256

from . import access
from .domain import PlatformError, now
from .requirement_review import MAX_NOTE


def facts(link, analysis, repositories):
    """Pin original recommendations separately from later human decisions."""
    result = []
    for index, row in enumerate(link["rules"]):
        if row.get("attachment"):
            continue
        if "rule_repos" in analysis:
            candidates = analysis["rule_repos"][index]
        else:
            candidates = [task["repo"] for task in link["tasks"] if not task.get("attachment")
                          and task["start_line"] <= row["end_line"] and task["end_line"] >= row["start_line"]]
        result.append({**row, "kind": "rule", "proposed_repos": [r for r in repositories if r in candidates]})
    for row in link["scenarios"]:
        if not row.get("attachment"):
            repo = row.get("repo")
            result.append({**row, "kind": "scenario", "proposed_repos": [repo] if repo in repositories else []})
    return result


def _validate(rows, sources, repos=None):
    if not isinstance(rows, list) or len(rows) != len(sources):
        raise PlatformError("请逐条核对全部规则、场景和问题", 400)
    choices = ("answered", "dismissed") if repos is None else ("adopted", "dismissed")
    fields = {"decision", "note"} if repos is None else {"decision", "note", "repos"}
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != fields or row["decision"] not in choices:
            raise PlatformError("请逐条确认处理方式", 400)
        decision, note = row["decision"], row["note"]
        if (not isinstance(note, str) or len(note) > MAX_NOTE or "\0" in note
                or (decision != "adopted" and not note.strip())):
            raise PlatformError(f"请填写澄清结论或忽略理由，说明最多 {MAX_NOTE} 字", 400)
        try:
            note.encode()
        except UnicodeEncodeError:
            raise PlatformError("请检查核对说明中的特殊字符", 400) from None
        item = {"decision": decision, "note": note.strip()}
        if repos is not None:
            supplied = row["repos"]
            if (not isinstance(supplied, list) or bool(supplied) != (decision == "adopted")
                    or len(supplied) > len(repos) or any(repo not in repos for repo in supplied)
                    or len(supplied) != len(set(supplied))):
                raise PlatformError("采纳时请选择项目内的仓库，忽略时请清空仓库", 400)
            item["repos"] = [repo for repo in repos if repo in supplied]
        result.append(item)
    return result


def record(db, state, actor, project, link, payload):
    revision = link.get("check", {}).get("revision", 0)
    if type(payload["expected_revision"]) is not int or payload["expected_revision"] != revision:
        raise PlatformError("核对记录已更新，请刷新后重试")
    repos = access.project_repositories(project)
    decisions = _validate(payload["decisions"], link["facts"], repos)
    answers = _validate(payload["answers"], link["questions"])
    link["check_subject"] = access.subject(db, state, actor, project["id"])
    link["check"] = {"revision": revision + 1, "decisions": decisions, "answers": answers,
                     "reviewed_by": {"id": actor.identity, "name": actor.name}, "reviewed_at": now()}
    return link["check"]


def valid(db, state, project, link):
    return bool(link.get("check") and link.get("check_subject") and access.execution_allowed(
        db, state, link["check_subject"], project["id"], repos=access.project_repositories(project)))


def prior_assignments(db, state, req, link):
    """Read-only comparison with exactly the preceding confirmed document transfer."""
    current = link.get("facts", [])
    number = link["number"] - 1
    previous = state.get("document_links", {}).get(f"{req['id']}/{number}")
    project = state["projects"][req["project"]]
    if (not previous or number < 1 or number != req.get("active")
            or req["revisions"][number - 1]["status"] != "confirmed"
            or previous.get("requirement") != req["id"] or link["requirement"] != req["id"]
            or previous.get("number") != number or previous["document"] != link["document"]
            or previous["version"] >= link["version"]
            or previous["source_sha256"] != sha256(req["revisions"][number - 1]["source"].encode()).hexdigest()
            or not valid(db, state, project, previous)):
        return current
    old = previous.get("facts", [])
    decisions = previous["check"]["decisions"]
    if len(decisions) != len(old):
        return current

    def key(row):
        return row["kind"], row.get("id"), row["text"]

    before, after = Counter(map(key, old)), Counter(map(key, current))
    known = set(access.project_repositories(project))
    hints = {}
    for fact, decision in zip(old, decisions, strict=True):
        token = key(fact)
        repos = decision["repos"]
        if (before[token] == after[token] == 1 and decision["decision"] == "adopted"
                and repos and set(repos) <= known):
            hints[token] = {"version": number, "repos": list(repos)}
    return [dict(fact, prior=hints[key(fact)]) if key(fact) in hints else fact for fact in current]


def annotate(items, link, repos):
    """Only intersecting source lines inherit corrections. Design decisions stay independent."""
    check = link["check"]
    for item in items:
        def overlaps(source):
            return (not source.get("attachment") and source["start_line"] <= item["end_line"]
                    and source["end_line"] >= item["start_line"])

        proposals = [decision for fact, decision in zip(link["facts"], check["decisions"], strict=True)
                     if overlaps(fact)]
        accepted = [row for row in proposals if row["decision"] == "adopted"]
        if proposals and item["decision"] == "pending":
            item["proposed_repos"] = [r for r in repos if any(r in row["repos"] for row in accepted)]
        notes = [row["note"] for row in accepted if row["note"]]
        notes.extend(answer["note"] for question, answer in zip(link["questions"], check["answers"], strict=True)
                     if answer["decision"] == "answered" and overlaps(question))
        if notes:
            item["document_notes"] = list(dict.fromkeys(notes))
