"""Read-only comparison of adopted requirement items and archived delivery evidence."""

import json
import re
from collections import Counter, defaultdict, deque
from hashlib import sha256

from . import access, remote_pr, requirement_review
from .coordination import commit_group
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID
from .improvement_events import VISIBLE_CI_ATTEMPTS


CLAUSE_FIELDS = ("id", "kind", "text", "start_line", "end_line", "repos", "note")
CLAUSE_ID = re.compile(r"^[|\s`*_]*(AC|BR|FR|NFR|RULE|TC)[- _]?(\d+)\b", re.I)
PR_FIELDS = ("repo", "repository", "commit", "base", "pull", "branch", "target", "at")
CI_FIELDS = ("id", "workflow_id", "run_attempt", "status", "conclusion")


def _body(row):
    return " ".join(requirement_review.LIST.sub("", row["text"], count=1).split())


def _clause_id(row):
    match = CLAUSE_ID.match(_body(row))
    return (match[1].upper(), match[2].lstrip("0")) if match else None


def _clause_delta(previous, current):
    # Derive matches from unique explicit identifiers or identical normalized source.
    # Line numbers and generated ids change across revisions.
    groups = defaultdict(deque)
    totals = [Counter(map(_clause_id, rows)) for rows in (previous, current)]

    def key(row):
        label = _clause_id(row)
        if label and all(counts[label] == 1 for counts in totals):
            return ("identifier", label)
        return ("text", row["kind"], _body(row))

    def adopted(row):
        return {**{field: row[field] for field in CLAUSE_FIELDS}, "repos": list(row["repos"])}

    for index, row in enumerate(previous):
        groups[key(row)].append(index)
    matches = {}
    delta = {"added": [], "removed": [], "changed": [], "unchanged": 0}
    for row in current:
        same = groups[key(row)]
        if not same:
            if row["decision"] == "adopted":
                delta["added"].append(adopted(row))
            continue
        index = same.popleft()
        matches[index] = row
        before = previous[index]
        pair = (before["decision"], row["decision"])
        if pair == ("adopted", "adopted"):
            if (_body(before), before["kind"], set(before["repos"]), before["note"]) != (
                    _body(row), row["kind"], set(row["repos"]), row["note"]):
                delta["changed"].append({"before": adopted(before), "after": adopted(row)})
            else:
                delta["unchanged"] += 1
        elif pair == ("dismissed", "adopted"):
            delta["added"].append(adopted(row))
    for index, row in enumerate(previous):
        if row["decision"] == "adopted" and (index not in matches or matches[index]["decision"] == "dismissed"):
            delta["removed"].append(adopted(row))
    return delta


def _plan(state, actor, project_id, req, version, sheet):
    if version is None:
        return "not_applicable", None
    plan = (sheet or {}).get("plan")
    if not plan:
        return "missing", None
    tasks = plan["tasks"]
    repos = {name for task in tasks for name in (task["repo"], *task["requires"])}
    if not access.allowed(state, actor, project_id, repos=repos):
        return "restricted", None
    status = plan["status"]
    expected_revision = sheet["revision"] - (1 if status == "approved" else 0)
    if (plan["based_on"] != expected_revision or (plan["requirement"], plan["version"]) != (req["id"], version["number"])
            or plan["source_sha256"] != sha256(version["source"].encode()).hexdigest()):
        return "stale", None
    return status, {task["repo"]: {"repo": task["repo"], "baseline": task["baseline"], "requires": sorted(task["requires"])}
                    for task in tasks}


def _repository_delta(previous, current, clauses):
    changed_clauses = [*clauses["added"], *clauses["removed"],
                       *(item for change in clauses["changed"] for item in (change["before"], change["after"]))]
    affected = {repo for item in changed_clauses for repo in item["repos"]}
    added, removed, changed = [], [], []
    if previous is not None and current is not None:
        added = [current[name] for name in sorted(current.keys() - previous.keys())]
        removed = [previous[name] for name in sorted(previous.keys() - current.keys())]
        changed = [{"before": previous[name], "after": current[name]} for name in sorted(previous.keys() & current.keys())
                   if previous[name] != current[name]]
        affected.update(name for row in added + removed for name in (row["repo"], *row["requires"]))
        for pair in changed:
            before, after = pair["before"], pair["after"]
            affected.add(after["repo"])
            affected.update(set(before["requires"]).symmetric_difference(after["requires"]))
    return {"added": added, "removed": removed, "changed": changed, "affected": sorted(affected)}


def _archived_ci(state, run, group, policy, targets):
    workflow = run["workflow"]
    checks = {repo: [] for repo in targets}
    rounds = [*workflow.get("history", ()), workflow]
    verified = {}
    for round_row in rounds:
        for step in round_row.get("stages", ()):
            stage, receipt = step["id"], step.get("remote_ci")
            if stage not in {"review", "test"} or step["status"] != "completed" or not receipt:
                continue
            try:
                remote_pr._require_ci_receipt(receipt, group, policy, targets)
            except PlatformError:
                continue
            verified[stage] = receipt
    for stage, receipt in verified.items():
        for row in receipt["repositories"]:
            checks[row["repo"]].append({"stage": stage, "status": "success", "at": receipt.get("at"),
                                        **({"commit_status": row["status"]} if "status" in row else {}),
                                        "checks": [{key: item[key] for key in CI_FIELDS} for item in row["runs"]]})

    board = state.get("delivery_improvements", {}).get(run["key"], {})
    for repo, target in targets.items():
        attempts = [row for row in board.get("ci_attempts", {}).values()
                    if (row.get("repo"), row.get("group"), row.get("pull"), row.get("head"), row.get("branch"))
                    == (repo, group["id"], target["pull"], target["commit"], target["branch"])
                    and "actions_api" in row.get("channels", ()) and row.get("workflow_id") in policy[repo]["workflows"]
                    and row.get("conclusion") in remote_pr.FAILURE_CONCLUSIONS | {"success"}
                    and all(type(row.get(field)) is int and row[field] > 0 for field in ("id", "run_attempt"))]
        if attempts:
            recent = sorted(attempts, key=remote_pr.ci_order, reverse=True)[:VISIBLE_CI_ATTEMPTS]
            checks[repo].append({"stage": "archive", "status": "completed", "checks": [
                {**{field: row[field] for field in CI_FIELDS if field != "status"}, "status": "completed",
                 "channels": list(row["channels"]), "at": row.get("observed_at")} for row in recent]})
    return checks, verified.keys() == {"review", "test"}


def _remote(state, run):
    delivery = run.get("remote_delivery")
    policy = ((run.get("workflow") or {}).get("development") or {}).get("remote_pr")
    if not delivery or not isinstance(policy, dict):
        return [], False
    tasks = run["tasks"]
    source_pins = {task["repo"]: task.get("git_source") for task in tasks}
    for task in tasks:
        base, commit = task.get("base"), (task.get("change") or {}).get("commit")
        source = source_pins[task["repo"]]
        scope = policy.get(task["repo"], {})
        if (any(not isinstance(value, str) or not GIT_OBJECT_ID.fullmatch(value) for value in (base, commit))
                or len(base) != len(commit) or not isinstance(source, dict) or source.get("kind") != "remote"
                or not re.fullmatch(r"[0-9a-f]{64}", str(source.get("id"))) or not isinstance(scope, dict)
                or scope.get("source") != source or scope.get("target") != source.get("branch")):
            return [], False
    if not tasks or len(source_pins) != len(tasks):
        return [], False
    group = commit_group(state["workspace"], run["key"], tasks)
    stored_group = run.get("commit_group")
    if (stored_group or len(tasks) > 1) and stored_group != group:
        return [], False
    try:
        targets = remote_pr._targets(group, policy, delivery)
    except PlatformError:
        return [], False
    for repo, row in targets.items():
        expected = f"{policy[repo]['branch_prefix']}/{state['workspace']}/{run['key']}/{row['commit']}"
        if row["branch"] != expected or not remote_pr.REPOSITORY.fullmatch(row["repository"]):
            return [], False
    ci, verified = _archived_ci(state, run, group, policy, targets)
    return [{**{field: row.get(field) for field in PR_FIELDS}, "group": group["id"],
             "source": {field: source_pins[repo][field] for field in ("kind", "id", "branch")},
             "ci": ci[repo]} for repo, row in targets.items()], verified


def _delivery(state, actor, project_id, req, version):
    result = {"run": None, "status": "not_applicable", "prs": []}
    if version is None:
        return result, None
    key = f"{req['id'].lower()}-v{version['number']}"
    if not access.allowed(state, actor, project_id, environment="test"):
        return {**result, "status": "restricted"}, "当前授权未覆盖该版交付证据。"
    run = state["runs"].get(key)
    if (not run or (run["key"], run["requirement"], run["version"], run.get("kind"))
            != (key, req["id"], version["number"], "tracked")):
        return {**result, "status": "missing"}, "该版尚无可关联的跟踪交付。"
    if not access.allowed(state, actor, project_id, repos=access.repositories(run), environment="test"):
        return {**result, "status": "restricted"}, "当前授权未覆盖该版交付证据。"
    prs, ci_verified = _remote(state, run)
    if not prs:
        return {**result, "run": key, "status": "unrecorded"}, "未归档与该版固定提交组匹配的完整 PR 回执。"
    result = {"run": key, "status": "recorded", "prs": prs}
    if run.get("release_policy"):
        result["has_acceptance"] = True
    return result, None if ci_verified else "固定提交组缺少完整的研发或测试 CI 回执。"


def _paths(affected, tasks):
    dependents = defaultdict(list)
    for name, task in (tasks or {}).items():
        for upstream in task["requires"]:
            dependents[upstream].append(name)
    paths = {name: [name] for name in affected}
    pending = deque(paths)
    while pending:
        upstream = pending.popleft()
        for repo in sorted(dependents[upstream]):
            if repo not in paths:
                paths[repo] = [*paths[upstream], repo]
                pending.append(repo)
    return paths


def _matching_prs(state, evidence, design, sheet):
    """PR links require both authenticated group receipts and the exact approved design."""
    if design != "approved" or not evidence["prs"]:
        return {}
    plan = sheet["plan"]
    run = state["runs"][evidence["run"]]
    if run.get("requirement_design") != plan:
        return {}
    frozen = {k: v for k, v in plan.items() if k not in {"sha256", "approved_at", "approved_by", "status"}}
    if sha256(json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != plan.get("sha256"):
        return {}
    prs = {p["repo"]: p for p in evidence["prs"]}
    if set(prs) != {r["repo"] for r in plan["tasks"]} or len(prs) != len(plan["tasks"]):
        return {}
    return {task["repo"]: prs[task["repo"]] for task in plan["tasks"]
            if task["baseline"] == prs[task["repo"]]["base"]
            and task.get("git_source") == prs[task["repo"]]["source"]}


def _scenario_trace(state, sides, items, tasks, designs, delivery, clauses, affected):
    if None in items.values():
        return [], []
    reasons = {row["id"]: reason for reason in ("added", "removed") for row in clauses[reason]}
    reasons.update({row["id"]: "changed" for change in clauses["changed"] for row in change.values()})
    rows, downstream = [], set()
    for side, (version, sheet) in sides.items():
        if not version:
            continue
        paths = _paths(affected, tasks[side])
        downstream.update(paths.keys() - set(affected))
        prs = _matching_prs(state, delivery[side], designs[side], sheet)
        plan = (sheet or {}).get("plan") or {}
        for row in items[side]:
            if row["kind"] != "scenario" or row["decision"] != "adopted":
                continue
            targets = []
            for name in row["repos"]:
                if name not in paths:
                    continue
                pr = prs.get(name, {})
                if not any(task["repo"] == name and row["id"] in task["items"] for task in plan.get("tasks", ())):
                    pr = {}
                targets.append({"repo": name, "path": paths[name], "pull": pr.get("pull"),
                                "repository": pr.get("repository"), "commit": pr.get("commit")})
            if targets:
                rows.append({"id": row["id"], "version": version["number"], "line": row["start_line"],
                             "text": row["text"], "reason": reasons.get(row["id"], "retest"), "targets": targets})
    return rows, sorted(downstream)


def project(state, actor, project, req, current, current_sheet, current_review):
    previous = max((row for row in req["revisions"] if row["number"] < current["number"]),
                   key=lambda row: row["number"], default=None)
    previous_sheet = state.get("requirement_reviews", {}).get(req["id"], {}).get(str(previous["number"])) if previous else None
    sides = {"previous": (previous, previous_sheet), "current": (current, current_sheet)}
    items, tasks, designs, delivery, gaps = {}, {}, {}, {}, []
    for side, (version, sheet) in sides.items():
        designs[side], tasks[side] = _plan(state, actor, project["id"], req, version, sheet)
        delivery[side], delivery_gap = _delivery(state, actor, project["id"], req, version)
        items[side] = []
        if version is None:
            continue
        prefix = f"v{version['number']} · "
        try:
            reviewed = current_review if side == "current" else requirement_review.public(req, version, project, sheet)
        except PlatformError:
            reviewed = None
        if reviewed is None or not access.allowed(state, actor, project["id"],
                repos={repo for row in reviewed["items"] for repo in row["repos"]}):
            items[side] = None
            gaps.append(prefix + "无可用于比较的完整授权条款核对记录。")
        else:
            items[side] = reviewed["items"]
            if any(row["decision"] in {"pending", "clarify"} for row in items[side]):
                gaps.append(prefix + "部分条款尚未完成核对，变化依据已采纳或明确处理的条款。")
        if designs[side] in {"missing", "stale", "restricted"}:
            gaps.append(prefix + "缺少可用于比较的完整授权仓库设计。")
        elif designs[side] == "draft":
            gaps.append(prefix + "仓库设计为草案，依赖与基线尚待批准。")
        if delivery_gap:
            gaps.append(prefix + delivery_gap)

    clauses = (_clause_delta(items["previous"], items["current"]) if None not in items.values()
               else _clause_delta([], []))
    repositories = _repository_delta({} if previous is None else tasks["previous"], tasks["current"], clauses)
    scenarios, downstream = _scenario_trace(state, sides, items, tasks, designs, delivery, clauses, repositories["affected"])
    return {"previous_version": previous["number"] if previous else None, "current_version": current["number"],
            "scenarios": scenarios, "downstream": downstream,
            "clauses": clauses, "repositories": repositories, "designs": designs, "delivery": delivery, "gaps": gaps}
