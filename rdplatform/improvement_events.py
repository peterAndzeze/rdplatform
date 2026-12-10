"""Route scoped delivery evidence into persistent improvement tasks."""

import hmac
import json
import os
import re
from collections import Counter, defaultdict
from hashlib import sha256
from heapq import merge
from time import time

from . import access, remote_pr, repair_skills
from .coordination import commit_group
from .domain import PlatformError, now, text
from .git_workspace import GIT_OBJECT_ID


RESOLVE = "resolve_delivery_improvement"
ROUTE = "route_delivery_improvement"
RECORD_CONVERSATION_OUTCOME = "record_conversation_outcome"
TEMPLATE_FOLLOWUP_FAILURE = "template_followup_failure"
MODEL_PRECHECK = "local_model_precheck"
NATIVE_ROLE_INTERRUPTION = "native_role_interruption"
QUALITY_GATE_FAILURE = "security_quality_gate"
PRECHECK_INPUT_FIELDS = ("request", "suite", "check_sha256", "draft_commit")
ACTIONS = {RESOLVE, ROUTE, RECORD_CONVERSATION_OUTCOME}
CI_ATTEMPT_KEY = ("repo", "group", "workflow_id", "id", "run_attempt")
CI_ATTEMPT_FIELDS = (*CI_ATTEMPT_KEY, "pull", "head", "branch", "conclusion")
CI_NOTICE_FIELDS = ("repo", "workflow_id", "id", "run_attempt", "head", "branch", "conclusion")
VISIBLE_CI_ATTEMPTS = 30
VISIBLE_CONVERSATION_OUTCOME_OPTIONS = 20
CONVERSATION_PAIR_SCOPE_ERROR = "返工须引用同阶段和仓库范围、提交发生变化的失败与通过回执"
KINDS = {
    "review": {"label": "评审评论待研判", "role": "研发"},
    "conversation_review": {"label": "会话反馈待复核", "role": "研发"},
    "native_recovery_review": {"label": "岗位中断待复核", "role": "研发"},
    "quality_gate_review": {"label": "安全与质量门禁", "role": "测试"},
    "knowledge": {"label": "知识改进", "role": "产品"},
    "diagnosis": {"label": "执行诊断", "role": "测试"},
    "workflow": {"label": "流程与工具改进", "role": "研发"},
}


def _id(*parts):
    return sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:28]


def _board(state, run, *, create=False):
    if create:
        return state.setdefault("delivery_improvements", {}).setdefault(run["key"], {"children": {}, "events": {}})
    return state.get("delivery_improvements", {}).get(run["key"])


def _child(board, kind, repo, event_id):
    isolated = {"review", "conversation_review", "native_recovery_review", "quality_gate_review"}
    key = _id(kind, repo, event_id if kind in isolated else "")
    return board["children"].setdefault(key, {"id": key, "kind": kind, "repo": repo,
                                               "revision": 0, "decisions": []})


def _assign(board, event, kind, repo):
    previous = board["children"].get(event.get("child"))
    child = _child(board, kind, repo, event["id"])
    if previous and previous is not child:
        previous["revision"] += 1
    child["revision"] += 1
    for field in ("knowledge", "template_changes", "completed_at", "resolved_by", "withdrawn_at"):
        event.pop(field, None)
    event.update(child=child["id"], active=True, state="open")


def _insert(state, run, source, key, kind, repo, evidence):
    board = _board(state, run, create=True)
    identifier = _id(source, key)
    if identifier in board["events"]:
        return False
    event = {"id": identifier, "source": source, "evidence": evidence, "at": now()}
    _assign(board, event, kind, repo)
    board["events"][identifier] = event
    return True


def note_friction(state, run, review):
    source = "confirmed_friction"
    identifier = _id(source, review["candidate"])
    board = _board(state, run)
    event = (board or {}).get("events", {}).get(identifier)
    if event and event.get("review_revision", event["evidence"]["revision"]) == review["revision"]:
        return
    if event:
        revision = {key: value for key, value in event.items() if key != "history"}
        event["history"] = [*event.get("history", [])[-9:], revision]
    if review["status"] != "confirmed":
        if event:
            event.update(active=False, state="withdrawn", withdrawn_at=now(), review_revision=review["revision"])
            board["children"][event["child"]]["revision"] += 1
        return
    kind = ("knowledge" if review["classification"].startswith("knowledge_")
            else "workflow" if review["classification"] == "workflow_tool" else "diagnosis")
    evidence = {key: review[key] for key in ("candidate", "classification", "revision", "evidence")}
    if event is None:
        _insert(state, run, source, review["candidate"], kind, None, evidence)
    else:
        event.update(evidence=evidence, at=now(), review_revision=review["revision"])
        _assign(board, event, kind, None)


def registered_group(state, run):
    delivery = run.get("remote_delivery") or {}
    group = run.get("commit_group")
    tasks = run["tasks"]
    if not group and delivery and len(tasks) == 1 and (tasks[0].get("change") or {}).get("commit"):
        group = commit_group(state["workspace"], run["key"], tasks)
    return group if group and delivery.get("group") == group else None


def reviewed_pr_source(state, run, identifier, kind):
    board = _board(state, run)
    event = (board or {}).get("events", {}).get(identifier)
    if (not event or event["source"] != "reviewed_pr_comment" or not event["active"]
            or board["children"][event["child"]]["kind"] != kind
            or (event["state"] != "open" and not event.get("knowledge" if kind == "knowledge" else "template_changes"))):
        return None
    proof = event["evidence"]
    parent = board["events"].get(proof["intake"])
    group = registered_group(state, run)
    delivery = run.get("remote_delivery") or {}
    if (not parent or parent["source"] != "pull_request_review_comment" or not parent["active"]
            or parent["state"] != "done" or not proof.get("body_sha256")
            or not group or proof.get("group") != group["id"]):
        return None
    revision = parent.get("comment_revision", 1)
    coordinates = ("repo", "branch", "head", "pull", "comment", "body_sha256")
    if (proof.get("comment_revision", 1) != revision
            or any(proof[key] != parent["evidence"][key] for key in coordinates)):
        return None
    lifecycle = board.get("pr_lifecycle", {}).get(_id(proof["repo"], proof["pull"]))
    if lifecycle and lifecycle["invalid"]:
        return None
    if not any(row["repo"] == proof["repo"] and row["commit"] == proof["head"]
               and row["branch"] == proof["branch"] and row["pull"] == proof["pull"]
               for row in delivery.get("repositories", ())):
        return None
    decisions = board["children"][parent["child"]]["decisions"]
    if not decisions or decisions[-1]["resolution"] != kind:
        return None
    route = decisions[-1]
    return {"revision": revision, "evidence": [parent["id"], identifier],
            "pr": {**{key: proof[key] for key in (*coordinates, "group")},
                   "reviewed_by": route["actor"], "reviewed_at": route["at"],
                   "model_request": (route.get("model_suggestion") or {}).get("request")}}


def knowledge_source(state, run, identifier):
    return reviewed_pr_source(state, run, identifier, "knowledge")


def _conversation_workflow_source(state, run, board, event):
    intake_id = event["evidence"].get("intake")
    intake = board["events"].get(intake_id)
    if (not intake or intake["source"] != "conversation_feedback" or not intake["active"]
            or intake["state"] != "done" or event["id"] != _id("reviewed_conversation_feedback", intake_id)
            or event["state"] == "open" and run.get("status") == "superseded"
            or event["state"] != "open" and not event.get("template_changes")):
        return None
    outcome = intake.get("conversation_outcome")
    decisions = board["children"][intake["child"]]["decisions"]
    if not outcome or not decisions or decisions[-1]["resolution"] != "workflow":
        return None
    failed, passed = outcome["failed"], outcome["passed"]
    receipts = state.get("delivery_interactions", {}).get(run["key"], {})
    for frozen, expected in ((failed, False), (passed, True)):
        actual = receipts.get(frozen["id"], {})
        if (actual.get("kind") != "check" or actual.get("passed") is not expected
                or any(actual.get(key) != frozen[key] for key in ("stage", "group", "commits"))):
            return None
        if actual.get("suites") and not frozen["suites"].items() <= actual["suites"].items():
            return None
    decision = decisions[-1]
    return {"kind": "conversation_rework", "revision": outcome["revision"],
            "evidence": [intake_id, event["id"], failed["id"], passed["id"]],
            "conversation": {"intake": intake_id, "failed": failed, "passed": passed,
                             "reviewed_by": decision["actor"], "reviewed_at": decision["at"],
                             "review_revision": decision["revision"]}}


def workflow_source(state, run, identifier):
    board = _board(state, run)
    event = (board or {}).get("events", {}).get(identifier)
    if not event or not event["active"] or board["children"][event["child"]]["kind"] != "workflow":
        return None
    if event["source"] == "reviewed_pr_comment":
        candidate = reviewed_pr_source(state, run, identifier, "workflow")
        return {**candidate, "kind": "pr_review"} if candidate else None
    if event["source"] == "reviewed_conversation_feedback":
        return _conversation_workflow_source(state, run, board, event)
    if event["source"] != "confirmed_friction" or (event["state"] != "open" and not event.get("template_changes")):
        return None
    proof = event["evidence"]
    reviews = state.get("delivery_friction_reviews", {}).get(run["key"], {}).get(proof["candidate"])
    if (not reviews or reviews[-1]["status"] != "confirmed" or reviews[-1]["classification"] != "workflow_tool"
            or proof["revision"] != reviews[-1]["revision"]):
        return None
    return {"kind": "friction", "revision": proof["revision"], "evidence": [identifier, *proof["evidence"]]}


def finish_template_source(state, run, identifier, change):
    board = _board(state, run)
    event = board["events"][identifier]
    linked = event.setdefault("template_changes", [])
    if change not in linked:
        linked.append(change)
        if event["source"] == NATIVE_ROLE_INTERRUPTION:
            board["children"][event["child"]]["revision"] += 1
        else:
            _resolve_event(board, event, {"template_change": change})


def reopen_knowledge_recheck(state, item):
    source = item["source"]
    run = state["runs"].get(source["run"])
    board = _board(state, run) if run else None
    if not board:
        return
    identifier = _id("knowledge_source_recheck", item["id"])
    event = board["events"].get(identifier)
    if event is None:
        pr = source["pr"]
        _insert(state, run, "knowledge_source_recheck", item["id"], "knowledge", pr["repo"],
                {**{key: pr[key] for key in ("repo", "pull", "comment", "group", "head")},
                 "affected_knowledge": item["id"], "change": "rollback"})
    elif event["state"] == "done":
        event["last_resolution"] = event.get("resolved_by")
        _assign(board, event, "knowledge", event["evidence"]["repo"])


def _resolve_knowledge_rechecks(state, run, item):
    if item["status"] != "approved" or not item["baseline"]:
        return
    project = state["requirements"][run["requirement"]]["project"]
    ledger = state.get("delivery_knowledge", {}).get(project, {})
    previous = ledger.get("candidates", {}).get(item["baseline"])
    if not previous or ledger["topics"][item["topic"]]["active"] != item["id"]:
        return
    old_run = state["runs"].get(previous["source"]["run"])
    board = _board(state, old_run) if old_run else None
    for event in (board or {}).get("events", {}).values():
        if (event["source"] == "knowledge_source_recheck" and event["state"] == "open"
                and event["evidence"].get("affected_knowledge") == previous["id"]):
            _resolve_event(board, event, {"knowledge": item["id"]})


def note_knowledge(state, run, item):
    if item["status"] not in {"approved", "merged"}:
        return
    _resolve_knowledge_rechecks(state, run, item)
    board = _board(state, run)
    if not board:
        return
    source = item["source"]
    if source.get("kind") == "pr_review":
        identifier = source["candidate"]
        version = knowledge_source(state, run, identifier)
        if not version or version["revision"] != source["review_revision"]:
            return
        event = board["events"][identifier]
    else:
        event = board["events"].get(_id("confirmed_friction", source["candidate"]))
        if not event or not event["active"] or event["evidence"]["revision"] != source["review_revision"]:
            return
    related = event.setdefault("knowledge_items", [event["knowledge"]] if event.get("knowledge") else [])
    if item["id"] in related:
        return
    related.append(item["id"])
    event.update(state="done", knowledge=item["id"], completed_at=now())
    board["children"][event["child"]]["revision"] += 1


def _contract_event(event):
    return event["source"] == "local_validation" and bool(event["evidence"].get("receipt_sha256"))


def _verified_ci(event):
    return event["source"] == "workflow_run" and "actions_api" in event.get("channels", ())


def _manual_event(event):
    return (event["state"] == "open" and event["source"] not in {TEMPLATE_FOLLOWUP_FAILURE, NATIVE_ROLE_INTERRUPTION, QUALITY_GATE_FAILURE}
            and not (_contract_event(event) or _verified_ci(event)))


def note_local_check(state, run, trace, integration, results):
    if not trace["commits"]:
        return
    if trace.get("passed") is True:
        board = _board(state, run)
        for event in (board or {}).get("events", {}).values():
            failure = event["evidence"]
            required_stage = "test" if _contract_event(event) else failure.get("stage")
            if (event["source"] == "local_validation" and event["state"] == "open"
                    and failure["group"] == trace["group"] and required_stage == trace["stage"]
                    and failure["commits"].items() <= trace["commits"].items()):
                _resolve_event(board, event, {"trace": trace["id"], "group": trace["group"], "commits": trace["commits"]})
        return
    if trace.get("passed") is not False:
        return
    failures = [row for row in results if row.get("passed") is False]
    if not failures and integration and integration.get("passed") is False:
        failures = [integration]
    for receipt in failures:
        repo = receipt.get("repo")
        evidence = {"trace": trace["id"], "stage": trace["stage"], "group": trace["group"],
                    "commits": {repo: trace["commits"][repo]} if repo in trace["commits"] else trace["commits"],
                    "suite": receipt.get("suite")}
        if receipt is integration and receipt.get("failure_kind") == "contract":
            evidence["receipt_sha256"] = repair_skills._digest(receipt)
        _insert(state, run, "local_validation", (trace["id"], repo), "diagnosis", repo, evidence)


def _quality_evidence(receipt):
    return {"gate": receipt["id"], "group": receipt["group"], "policy": receipt["policy"],
            "suite": "安全与质量门禁", "commits": {row["repo"]: row["commit"] for row in receipt["commits"]}}


def note_quality_failure(state, run, receipt):
    if receipt["passed"] is False:
        _insert(state, run, QUALITY_GATE_FAILURE, receipt["id"], "quality_gate_review", None,
                _quality_evidence(receipt))


def _quality_event(state, run, receipt):
    board = _board(state, run)
    if board:
        return board, board["events"].get(_id(QUALITY_GATE_FAILURE, receipt["id"]))
    return None, None


def review_quality_failure(state, run, receipt, review):
    board, event = _quality_event(state, run, receipt)
    if event and event["state"] == "open" and "review" not in event["evidence"]:
        event["evidence"]["review"] = dict(review)
        board["children"][event["child"]]["revision"] += 1


def finish_quality_failure(state, run, predecessor, passed):
    board, event = _quality_event(state, run, predecessor)
    if (not event or event["state"] != "open" or "review" not in event["evidence"]
            or passed["passed"] is not True or passed["policy"] != predecessor["policy"]
            or passed["group"] == predecessor["group"]):
        return
    proof = _quality_evidence(passed)
    if proof["commits"].keys() != event["evidence"]["commits"].keys():
        return
    _resolve_event(board, event, proof)


def contract_diagnosis(state, run, trace, failure):
    identifier = _id("local_validation", (trace, failure.get("repo")))
    return identifier if valid_repair_source(state, run, identifier, failure["group"], repair_skills._digest(failure)) else None


def valid_repair_source(state, run, identifier, group, digest):
    board = _board(state, run)
    event = (board or {}).get("events", {}).get(identifier)
    if not event or not event["active"] or not _contract_event(event):
        return False
    proof = event["evidence"]
    return proof["group"] == group and proof.get("receipt_sha256") == digest


def finish_contract_repair(state, run, trace):
    board = _board(state, run)
    head = run.get("commit_group")
    if (not board or trace["passed"] is not True or not head or trace["group"] != head["id"]
            or trace["commits"] != {row["repo"]: row["commit"] for row in head["commits"]}):
        return
    for attempt in reversed(run["workflow"]["repairs"]):
        if attempt.get("fixed_group") != head:
            break
        event = board["events"].get(attempt.get("diagnosis_event"))
        if event and event["active"] and event["state"] == "open":
            _resolve_event(board, event, {"trace": trace["id"], "group": trace["group"], "commits": trace["commits"],
                                          "repair_attempt": attempt["number"]})
        head = attempt["prior_group"]


def note_model_precheck(state, run, event, receipt):
    repo, base = event["repo"], receipt.get("base")
    returncode, suite = receipt["check"].get("returncode"), receipt["check"].get("suite")
    if type(returncode) is not int or returncode == 0 or not isinstance(base, str) or not GIT_OBJECT_ID.fullmatch(base):
        return
    if not any(task["repo"] == repo and task["base"] == base for task in run.get("tasks", ())):
        return
    evidence = {"trace": event["id"], "repo": repo, "base": base, "request": event["request"], "suite": suite}
    pinned = receipt.get("precheck_failure")
    if (pinned and all(pinned.get(key) == evidence[key] for key in ("repo", "base", "request", "suite"))):
        evidence.update({key: pinned[key] for key in ("check_sha256", "draft_commit")})
    _insert(state, run, MODEL_PRECHECK, event["id"], "diagnosis", repo, evidence)


def bind_model_precheck_recovery(state, run, feedback, receipt):
    """Link a registered retry to the exact failed event accepted by the dispatcher."""
    proof = {key: feedback[key] for key in PRECHECK_INPUT_FIELDS}
    if (receipt.get("precheck_input") != proof or not receipt.get("request")
            or receipt["request"] == proof["request"] or receipt["check"].get("suite") != proof["suite"]
            or any(receipt[key] != feedback[key] for key in ("repo", "base"))):
        return None
    anchor = {**proof, "repo": feedback["repo"], "base": feedback["base"]}
    board = _board(state, run)
    matches = [event["id"] for event in (board or {}).get("events", {}).values()
               if event["source"] == MODEL_PRECHECK and event["active"] and event["state"] == "open"
               and all(event["evidence"].get(key) == value for key, value in anchor.items())]
    if len(matches) == 1:
        return {"event": matches[0], "commit": receipt["commit"], "request": receipt["request"]}


def finish_model_precheck(state, run, trace, results, recovery):
    if trace["stage"] != "test" or trace["passed"] is not True or len(run["tasks"]) != 1 or len(results) != 1:
        return
    board = _board(state, run)
    event = board["events"].get(recovery["event"]) if board else None
    if not event or event["source"] != MODEL_PRECHECK or not event["active"] or event["state"] != "open":
        return
    task, result = run["tasks"][0], results[0]
    change, evidence = task.get("change") or {}, event["evidence"]
    repo, commit = task["repo"], recovery["commit"]
    if (not change.get("candidate_ref") or change.get("commit") != commit or trace["commits"] != {repo: commit}
            or (evidence["repo"], evidence["base"]) != (repo, task["base"])
            or (result.get("repo"), result.get("commit"), result.get("input"), result.get("suite"))
            != (repo, commit, "git_archive", evidence["suite"])
            or result.get("passed") is not True or type(result.get("returncode")) is not int or result["returncode"] != 0):
        return
    _resolve_event(board, event, {"trace": trace["id"], "request": recovery["request"], "commits": trace["commits"]})


def _resolve_event(board, event, evidence):
    event.update(state="done", completed_at=now(), resolved_by=evidence)
    board["children"][event["child"]]["revision"] += 1


def _active_events(board, child):
    return [item for item in board["events"].values() if item["child"] == child["id"] and item["active"]]


def _present(board, child, evaluations=None, conversation_links=None):
    active = _active_events(board, child)
    status = "withdrawn" if not active else "open" if any(row["state"] == "open" for row in active) else "done"
    manual_resolution = any(_manual_event(event) for event in active)
    evidence = []
    for event in board["events"].values():
        past = [revision for revision in event.get("history", ()) if revision["child"] == child["id"]]
        if event["child"] == child["id"]:
            row = {key: value for key, value in event.items() if key not in {"history", "analysis"}}
            if analysis := event.get("analysis"):
                row["analysis"] = {key: value for key, value in analysis.items() if key not in {"lease", "not_before"}}
            if evaluations and event["id"] in evaluations:
                row["repair_evaluation"] = evaluations[event["id"]]
            if conversation_links and event["id"] in conversation_links:
                row["conversation_links"] = conversation_links[event["id"]][-10:]
            evidence.append(row)
        elif past:
            evidence.append({**past[-1], "active": False, "state": "withdrawn"})
    return {**child, **KINDS[child["kind"]], "status": status, "event_count": len(evidence),
            "manual_resolution_available": manual_resolution, "events": evidence[-20:], "decisions": child["decisions"][-10:]}


def _conversation_review_counts(board):
    counts = Counter()
    for event in board["events"].values():
        if event["source"] != "conversation_feedback" or not event["evidence"].get("turn_semantics"):
            continue
        if event["state"] == "withdrawn":
            counts["withdrawn"] += 1
        if event["state"] == "open":
            counts["pending"] += 1
        if event.get("completed_at"):
            decisions = board["children"][event["child"]]["decisions"]
            if decisions:
                counts["reviewed"] += 1
                counts["dismissed" if decisions[-1]["resolution"] == "dismiss" else "adopted"] += 1
    return {key: counts[key] for key in ("pending", "reviewed", "adopted", "dismissed", "withdrawn")} if counts else None


def public(state, run):
    board = _board(state, run)
    if not board or not (board["children"] or board.get("ci_attempts")):
        return None
    project = access.project_for_run(state, run)
    jobs = state.get("repair_explorations", {}).get(project, {}).get("jobs", {})
    versions = state.get("repair_skills", {}).get(project, {}).get("versions", {})
    evaluations = {}
    for job in jobs.values():
        source = job.get("diagnosis_event")
        if not source or job["run"] != run["key"] or not valid_repair_source(
                state, run, source, job["group"], job["receipt_sha256"]):
            continue
        revalidation = job.get("revalidation") or {}
        version = job.get("pending_version") or job.get("regression_for") or revalidation.get("active_version")
        fields = ("id", "status", "group", "receipt_sha256", "order", "comparison", "verdict", "reason", "detail",
                  "regression_registered", "arms")
        evaluations[source] = {key: job[key] for key in fields if key in job}
        if version in versions:
            evaluations[source]["skill"] = {"version": version, "status": versions[version]["status"]}
        if revalidation:
            evaluations[source]["revalidation"] = {key: revalidation[key] for key in ("previous_version", "active_version")}
    links = {}
    for event in board["events"].values():
        target = (event.get("resolved_by") or {}).get("conversation_reference")
        if event["source"] == "conversation_feedback" and event["active"] and target:
            proof = event["evidence"]
            links.setdefault(target, []).append({key: proof[key] for key in ("conversation_source", "conversation_kind", "message", "category")})
    children = [_present(board, child, evaluations, links) for child in board["children"].values()]
    counts = Counter(row["status"] for row in children)
    visible_children = sorted(children, key=lambda row: row["status"] != "open")[:60]
    _project_conversation_outcome_options(state, run, board, visible_children)
    result = {"id": "IMP-" + run["key"], "status": "in_progress" if counts["open"] else "completed",
              "summary": {key: counts[key] for key in ("open", "done", "withdrawn")},
              "children": visible_children,
              "truncated": len(children) > 60}
    if attempts := board.get("ci_attempts"):
        result["ci_attempts"] = {"total": len(attempts),
                                 "attempts": [attempts[key] for key in list(reversed(attempts))[:VISIBLE_CI_ATTEMPTS]]}
    if review_counts := _conversation_review_counts(board):
        result["conversation_review"] = review_counts
        result["conversation_outcomes"] = {
            "measured": sum("conversation_outcome" in event for event in board["events"].values())}
    return result


def observe_review_automation(state, run, kind, method, *, adopted=None):
    project = state["requirements"][run["requirement"]]["project"]
    ledger = state.setdefault("pr_review_observations", {})
    clock = time()
    records = [entry for entry in ledger.get(project, ()) if entry["at"] > clock - 172_800]
    ledger[project] = [*records, {"at": clock, "kind": kind, "method": method, "adopted": adopted}]


def _conversation_failure_references(board, intake):
    proof = intake["evidence"]
    references = set()
    for receipt in (proof, *proof.get("turn_receipts", ())):
        for key in ("reference", "diagnosis_anchor"):
            identifier = receipt.get(key)
            if not identifier:
                continue
            references.add(identifier)
            event = board["events"].get(identifier)
            if event and event["source"] == "local_validation" and event["evidence"].get("trace"):
                references.add(event["evidence"]["trace"])
    return references


def _conversation_pair_key(failed, passed):
    return failed["stage"], frozenset(failed["commits"].items()), frozenset(passed["commits"].items())


def _failure_diagnoses(board, receipt):
    return [event for event in board["events"].values()
            if event["source"] == "local_validation" and event["evidence"].get("trace") == receipt["id"]]


def _conversation_board_evidence(board):
    diagnoses, linked = defaultdict(list), set()
    for event in board["events"].values():
        if event["source"] == "local_validation":
            diagnoses[event["evidence"].get("trace")].append(event)
        if outcome := event.get("conversation_outcome"):
            linked.add(_conversation_pair_key(outcome["failed"], outcome["passed"]))
    return diagnoses, linked


def _conversation_recorded_suites(receipt):
    suites = receipt.get("suites")
    if isinstance(suites, dict) and all(isinstance(key, str) and isinstance(value, str) for key, value in suites.items()):
        return suites
    return {}


def _conversation_failure_suites(board, receipt, diagnoses):
    if "suites" in receipt:
        return _conversation_recorded_suites(receipt)
    suites = {}
    for event in diagnoses:
        proof = event["evidence"]
        if suite := proof.get("suite"):
            if not isinstance(suite, str):
                return {}
            repo = board["children"][event["child"]]["repo"]
            suites["repo:" + repo if repo else "integration"] = suite
    return suites


def _conversation_outcome_intake(state, run, child, intake):
    decision = child["decisions"][-1] if child["decisions"] else {}
    requirement = state["requirements"][run["requirement"]]
    if (run.get("kind") != "tracked" or run["status"] == "superseded" or requirement["active"] != run["version"]
            or child["kind"] != "conversation_review" or not intake or intake["source"] != "conversation_feedback"
            or not intake["evidence"].get("turn_semantics") or intake["state"] != "done"
            or decision.get("resolution") not in ("knowledge", "diagnosis", "workflow") or not decision.get("actor")):
        return None, None
    return intake, decision


def _conversation_check(receipt, repos, *, passed):
    commits = receipt.get("commits", {})
    return (receipt["kind"] == "check" and receipt.get("passed") is passed
            and receipt.get("stage") in ("review", "test") and isinstance(commits, dict) and bool(commits)
            and commits.keys() <= repos and all(isinstance(commit, str) and GIT_OBJECT_ID.fullmatch(commit)
                                                for commit in commits.values()))


def _conversation_check_scope(receipt):
    return receipt["stage"], frozenset(receipt["commits"])


def _conversation_failure_details(board, intake, receipt, diagnoses):
    proof = intake["evidence"]
    anchor = proof.get("diagnosis_anchor", proof["reference"])
    targeted = next((event for event in diagnoses if event["id"] == anchor), None)
    failed_repos = {board["children"][event["child"]]["repo"] for event in ([targeted] if targeted else diagnoses)}
    failed_repos.intersection_update(receipt["commits"])
    return _conversation_failure_suites(board, receipt, diagnoses), failed_repos


def _conversation_pair_error(failed, passed, details, decision, positions, linked):
    failed_commits, passed_commits = failed["commits"], passed["commits"]
    if failed_commits == passed_commits or _conversation_check_scope(failed) != _conversation_check_scope(passed):
        return CONVERSATION_PAIR_SCOPE_ERROR
    failed_suites, failed_repos = details
    if failed_repos and not any(failed_commits[repo] != passed_commits[repo] for repo in failed_repos):
        return "通过回执须包含失败诊断对应仓库的变更提交"
    if not failed_suites or not failed_suites.items() <= _conversation_recorded_suites(passed).items():
        return "通过回执须覆盖失败检查使用的测试套件"
    passed_order = positions[passed["id"]]
    if "outcome_after" in decision:
        last_receipt = decision["outcome_after"]
        after_route = last_receipt is None or positions.get(last_receipt, passed_order) < passed_order
    else:
        after_route = passed["at"] > decision["at"]
    if positions[failed["id"]] >= passed_order or not after_route:
        return "通过回执须发生在失败检查及人工分派之后"
    if _conversation_pair_key(failed, passed) in linked:
        return "此交付的同一组返工提交已关联到另一条候选"
    return None


def _project_conversation_outcome_options(state, run, board, children):
    intakes = []
    for child in children:
        if child["kind"] == "conversation_review":
            active = next((event for event in child["events"] if event["active"]), None)
            intake, decision = _conversation_outcome_intake(state, run, child, active)
            if intake is not None and not intake.get("conversation_outcome"):
                intakes.append((child, intake, decision))
    if not intakes:
        return

    repos = set(access.repositories(run))
    receipts = state.get("delivery_interactions", {}).get(run["key"], {})
    diagnoses, linked = _conversation_board_evidence(board)
    positions, passes = {}, defaultdict(list)
    for index, (identifier, receipt) in enumerate(receipts.items()):
        positions[identifier] = index
        if _conversation_check(receipt, repos, passed=True):
            scope = _conversation_check_scope(receipt)
            passes[scope].append((scope, receipt))

    def order(receipt):
        return positions[receipt["id"]]

    def option(receipt):
        return {"id": receipt["id"], "commits": dict(receipt["commits"])}

    for child, intake, decision in intakes:
        failures = defaultdict(list)
        for identifier in _conversation_failure_references(board, intake):
            if (failed := receipts.get(identifier)) and _conversation_check(failed, repos, passed=False):
                details = _conversation_failure_details(board, intake, failed, diagnoses[identifier])
                if details[0]:
                    failures[_conversation_check_scope(failed)].append((failed, details))
        for scope in failures.values():
            scope.sort(key=lambda item: order(item[0]), reverse=True)
        earliest_failure = min((order(scope[-1][0]) for scope in failures.values()), default=len(receipts))
        if last_receipt := decision.get("outcome_after"):
            earliest_pass = max(earliest_failure, positions.get(last_receipt, len(receipts)))
        else:
            earliest_pass = earliest_failure
        shown_failed, shown_passed = {}, []
        for scope, passed in merge(*(reversed(passes[key]) for key in failures),
                                   key=lambda pair: order(pair[1]), reverse=True):
            if order(passed) <= earliest_pass:
                break
            matched = False
            for failed, details in failures[scope]:
                identifier = failed["id"]
                if len(shown_failed) == VISIBLE_CONVERSATION_OUTCOME_OPTIONS and identifier not in shown_failed:
                    continue
                if _conversation_pair_error(failed, passed, details, decision, positions, linked) is None:
                    shown_failed[identifier] = failed
                    matched = True
            if matched:
                shown_passed.append(option(passed))
                if len(shown_passed) == VISIBLE_CONVERSATION_OUTCOME_OPTIONS:
                    break
        failed_options = [option(row) for row in sorted(shown_failed.values(), key=order, reverse=True)]
        child["conversation_outcome_options"] = {"failed": failed_options, "passed": shown_passed}


def _record_conversation_outcome(state, run, board, child, actor, revision, reason, payload):
    failed_id = text(payload, "failed", 80)
    passed_id = text(payload, "passed", 80)
    intake, decision = _conversation_outcome_intake(state, run, child, next(iter(_active_events(board, child)), None))
    if intake is None:
        raise PlatformError("当前交付的模型语义候选须经人工分派后才能登记返工结果", 409)

    recorder = {"id": actor.identity, "name": actor.name}
    if previous := intake.get("conversation_outcome"):
        if (previous["failed"]["id"], previous["passed"]["id"], previous["recorded_by"]["id"],
                previous["reason"], previous["revision"]) == (failed_id, passed_id, actor.identity, reason, revision):
            return previous
        raise PlatformError("该会话候选已经登记返工结果", 409)
    if revision != child["revision"]:
        raise PlatformError("改进任务已有新的事件，请刷新后处理", 409)

    receipts = state.get("delivery_interactions", {}).get(run["key"], {})
    failed, passed = receipts.get(failed_id), receipts.get(passed_id)
    if not failed or not passed:
        raise PlatformError("所选验收回执不属于当前交付", 404)
    if failed_id not in _conversation_failure_references(board, intake):
        raise PlatformError("失败回执须来自该会话候选固定的证据", 409)
    repos = set(access.repositories(run))
    if not (_conversation_check(failed, repos, passed=False) and _conversation_check(passed, repos, passed=True)):
        raise PlatformError(CONVERSATION_PAIR_SCOPE_ERROR, 409)
    diagnoses, linked = _conversation_board_evidence(board)
    details = _conversation_failure_details(board, intake, failed, diagnoses[failed_id])
    positions = {identifier: index for index, identifier in enumerate(receipts)}
    if error := _conversation_pair_error(failed, passed, details, decision, positions, linked):
        raise PlatformError(error, 409)

    fields = ("id", "stage", "group", "commits", "at")
    outcome = {"failed": {key: failed[key] for key in fields} | {"suites": details[0]},
               "passed": {key: passed[key] for key in fields} | {"suites": passed["suites"]},
               "recorded_by": recorder, "reason": reason, "revision": revision, "at": now()}
    intake["conversation_outcome"] = outcome
    child["revision"] += 1
    if decision["resolution"] == "workflow":
        event = board["events"].get(_id("reviewed_conversation_feedback", intake["id"]))
        if event and event["active"] and event["state"] == "open":
            board["children"][event["child"]]["revision"] += 1
    return outcome


def decide(state, run, actor, action, payload):
    board = _board(state, run)
    child = board["children"].get(text(payload, "child", 32)) if board else None
    if not child:
        raise PlatformError("改进任务不存在或超出当前交付范围", 404)
    if child["kind"] == "native_recovery_review":
        raise PlatformError("岗位中断须逐条核对恢复回执", 409)
    if child["kind"] == "quality_gate_review":
        raise PlatformError("安全与质量门禁须逐条复核并通过新提交的验证", 409)
    version = payload.get("revision")
    if type(version) is not int or version < 1:
        raise PlatformError("改进任务版本无效", 400)
    reason = text(payload, "reason", 400)
    if not reason.isprintable():
        raise PlatformError("处理依据使用单行可见文本", 400)
    if action == RECORD_CONVERSATION_OUTCOME:
        return _record_conversation_outcome(state, run, board, child, actor, version, reason, payload)
    route = payload.get("resolution")
    conversation = child["kind"] == "conversation_review"
    review = child["kind"] == "review" or conversation
    valid = ("knowledge", "diagnosis", "workflow", "dismiss") if review else ("done",)
    if route not in valid or review != (action == ROUTE):
        raise PlatformError("改进任务处理方式无效", 400)
    decision = {"actor": {"id": actor.identity, "name": actor.name}, "reason": reason,
                "resolution": route, "revision": version}
    if (history := child["decisions"]) and all(history[-1][key] == value for key, value in decision.items()):
        return _present(board, child)
    if version != child["revision"]:
        raise PlatformError("改进任务已有新的事件，请刷新后处理", 409)
    active = [event for event in _active_events(board, child) if event["state"] == "open"]
    if not active:
        raise PlatformError("当前没有待处理的事件", 409)
    manual = [event for event in active if _manual_event(event)]
    if not manual and any(_verified_ci(event) for event in active):
        raise PlatformError("该 CI 诊断须由同组的托管重跑通过回执结清", 409)
    if not manual and any(event["source"] == TEMPLATE_FOLLOWUP_FAILURE for event in active):
        raise PlatformError("模板同套件失败须逐条复核", 409)
    if not manual:
        raise PlatformError("原联调契约需由固定提交组的测试通过回执结清", 409)
    for event in manual:
        suggestion = (event.get("analysis") or {}).get("suggestion") or {}
        if review and suggestion:
            accepted = suggestion["category"] == route
            decision["model_suggestion"] = {"category": suggestion["category"], "accepted": accepted,
                                            "request": suggestion.get("request")}
            observe_review_automation(state, run, "reviewed", suggestion["method"], adopted=accepted)
        if conversation and route != "dismiss":
            proof = event["evidence"]
            if proof.get("turn_semantics"):
                decision["outcome_after"] = next(reversed(state.get("delivery_interactions", {}).get(run["key"], {})), None)
            if route == "diagnosis" and proof.get("multiple_diagnoses"):
                raise PlatformError("该回执关联多条诊断，请用明确的诊断证据重新提交", 409)
            reference = proof.get("diagnosis_anchor", proof["reference"])
            parent = board["events"].get(reference)
            if (route == "diagnosis" and parent and parent["active"]
                    and board["children"][parent["child"]]["kind"] == "diagnosis"):
                event["resolved_by"] = {"conversation_reference": reference}
            else:
                _insert(state, run, "reviewed_conversation_feedback", event["id"], route, child["repo"],
                        {**proof, "intake": event["id"]})
        elif review and route != "dismiss":
            _insert(state, run, "reviewed_pr_comment", (event["id"], event.get("comment_revision", 1)), route, child["repo"],
                    {**event["evidence"], "intake": event["id"], "comment_revision": event.get("comment_revision", 1),
                     "decision": reason})
        event.update(state="done", completed_at=now())
        if analysis := event.get("analysis"):
            analysis.pop("lease", None)
            analysis.pop("not_before", None)
            analysis.update(status="manual", reason=None, at=now())
    child["revision"] += 1
    history.append({**decision, "at": now()})
    return _present(board, child)


def configured_sources():
    raw = json.loads(os.environ.get("AI_RD_IMPROVEMENT_WEBHOOKS_JSON", "{}"))
    if not isinstance(raw, dict) or len(raw) > 50:
        raise ValueError("改进事件源需要最多 50 个具名配置")
    for name, row in raw.items():
        expected = {"workspace", "project", "repo", "remote_repository", "secret_env"}
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name) or not isinstance(row, dict)
                or set(row) != expected or any(not isinstance(item, str) or not item for item in row.values())
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", row["secret_env"])
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", row["remote_repository"])):
            raise ValueError("改进事件源配置无效")
    return raw


def authenticate(scope, body, signature):
    secret = os.environ.get(scope["secret_env"], "")
    if not isinstance(signature, str) or re.fullmatch(r"sha256=[a-f0-9]{64}", signature) is None or len(secret) < 32:
        raise PlatformError("事件签名无效", 401)
    expected = "sha256=" + hmac.new(secret.encode(), body, sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise PlatformError("事件签名无效", 401)


def _object(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    return value if type(value) is int and value > 0 else None


def _github_evidence(scope, event_type, raw):
    repository = _object(raw.get("repository")).get("full_name")
    remote = scope["remote_repository"]
    if not isinstance(repository, str) or repository.casefold() != remote.casefold():
        return None
    action = raw.get("action")
    if event_type == "pull_request" and action in ("synchronize", "closed", "reopened"):
        pull = _object(raw.get("pull_request"))
        head, base = _object(pull.get("head")), _object(pull.get("base"))
        number, stamp = _number(pull.get("number")), pull.get("updated_at")
        if (number and isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp)
                and all(isinstance(side.get("sha"), str) and GIT_OBJECT_ID.fullmatch(side["sha"]) for side in (head, base))
                and isinstance(head.get("ref"), str)
                and (action != "closed" or type(pull.get("merged")) is bool)):
            return {"pull": number, "head": head["sha"], "branch": head["ref"], "base": base["sha"],
                    "updated_at": stamp, "action": action, "merged": pull.get("merged") is True}, "lifecycle"
    if event_type == "pull_request_review_comment" and action in ("created", "edited", "deleted"):
        comment, pull = _object(raw.get("comment")), _object(raw.get("pull_request"))
        head = _object(pull.get("head"))
        number, identifier = _number(pull.get("number")), _number(comment.get("id"))
        commit, branch = head.get("sha"), head.get("ref")
        comment_commit = comment.get("commit_id")
        if not (number and identifier and _object(comment.get("user")).get("type") == "User"
                and isinstance(comment_commit, str) and GIT_OBJECT_ID.fullmatch(comment_commit)
                and (action != "created" or comment_commit == commit)):
            return None
        updated_at = comment.get("updated_at", "")
        if not isinstance(updated_at, str) or (updated_at and not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", updated_at)) or action == "edited" and not updated_at:
            return None
        body_hash = None
        if action != "deleted":
            body = comment.get("body")
            if not isinstance(body, str) or not body.strip():
                return None
            try:
                body_hash = sha256(body.encode()).hexdigest()
            except UnicodeError:
                return None
        return {"head": commit, "branch": branch, "pull": number, "comment": identifier,
                "comment_commit": comment_commit, "body_sha256": body_hash, "comment_action": action, "updated_at": updated_at}, "review"
    if event_type == "workflow_run" and raw.get("action") == "completed":
        job = _object(raw.get("workflow_run"))
        repo = _object(job.get("head_repository")).get("full_name")
        keys = ("id", "workflow_id", "run_attempt")
        if (job.get("status") == "completed" and job.get("event") == "push"
                and isinstance(job.get("conclusion"), str) and job["conclusion"] in remote_pr.FAILURE_CONCLUSIONS | {"success"}
                and isinstance(repo, str) and repo.casefold() == remote.casefold()
                and all(_number(job.get(key)) for key in keys)):
            return {"head": job.get("head_sha"), "branch": job.get("head_branch"),
                    **{key: job[key] for key in (*keys, "conclusion")}}, "diagnosis"
    return None


def _ci_attempt_id(evidence):
    return _id(*(evidence[key] for key in CI_ATTEMPT_KEY))


def _ci_notice_fingerprint(evidence):
    return _id(*(evidence[key] for key in CI_ATTEMPT_FIELDS))


def _archive_ci_attempt(board, evidence):
    identifier = _ci_attempt_id(evidence)
    archive = board.setdefault("ci_attempts", {})
    if identifier in archive:
        return archive[identifier]
    signed = board.get("ci_webhook_fingerprints", {}).pop(identifier, ())
    channels = ["actions_api"]
    if _ci_notice_fingerprint(evidence) in signed:
        channels.append("webhook")
    archive[identifier] = {**{key: evidence[key] for key in CI_ATTEMPT_FIELDS},
                           "observed_at": now(), "channels": channels}
    return archive[identifier]


def _confirm_ci_notice(row, evidence, fields):
    if any(row[field] != evidence[field] for field in fields):
        return "ignored"
    if "webhook" in row["channels"]:
        return "duplicate"
    row["channels"].append("webhook")
    return "observed"


def _current_ci_notice(state, run, evidence):
    board = _board(state, run, create=True)
    identifier = _ci_attempt_id(evidence)
    if row := board.get("ci_attempts", {}).get(identifier):
        receipt_status = _confirm_ci_notice(row, evidence, CI_ATTEMPT_FIELDS)
        if receipt_status == "ignored":
            return receipt_status
    else:
        signed = board.setdefault("ci_webhook_fingerprints", {}).setdefault(identifier, [])
        fingerprint = _ci_notice_fingerprint(evidence)
        receipt_status = "duplicate" if fingerprint in signed else "observed"
        if receipt_status == "observed":
            signed.append(fingerprint)
    status = _workflow_event(state, run, evidence)
    return receipt_status if status == "duplicate" else status


def _historical_ci_notice(state, run, repo, evidence):
    matching = {**evidence, "repo": repo}
    attempts = (_board(state, run) or {}).get("ci_attempts", {})
    result = "ignored"
    for row in attempts.values():
        status = _confirm_ci_notice(row, matching, CI_NOTICE_FIELDS)
        if status == "observed" or result == "ignored":
            result = status
    return result


def _workflow_event(state, run, evidence, *, via="webhook"):
    repo = evidence["repo"]
    workflow = evidence["workflow_id"]
    group = evidence["group"]
    order = remote_pr.ci_order(evidence)
    authoritative = via == "actions_api"
    board = _board(state, run)
    stream = _id(repo, group, workflow)
    key = (repo, group, workflow, *order)
    ledger = "ci_api_successes" if authoritative else "ci_successes"
    previous_success = ((board or {}).get(ledger, {})).get(stream)
    if evidence["conclusion"] == "success":
        if previous_success and order <= remote_pr.ci_order(previous_success):
            return "duplicate"
        matching = [event for event in (board or {}).get("events", {}).values()
                    if event["source"] == "workflow_run" and event["state"] == "open"
                    and (event["evidence"]["repo"], event["evidence"]["group"], event["evidence"]["workflow_id"]) == (repo, group, workflow)]
        board = _board(state, run, create=True)
        recovery = {**evidence, "via": via}
        board.setdefault(ledger, {})[stream] = recovery
        for event in matching:
            check = event["evidence"]
            verified = _verified_ci(event)
            if (authoritative and verified and remote_pr.ci_order(check) < order
                    or not verified and remote_pr.ci_order(check) <= order):
                _resolve_event(board, event, recovery)
        if not authoritative:
            for step in run["workflow"]["stages"]:
                if step["status"] == "waiting_ci" and not step.get("ci_read_failures"):
                    step["retry_at"] = 0
        return "observed"
    fresh = _insert(state, run, "workflow_run", key, "diagnosis", repo, evidence)
    board = _board(state, run)
    event = board["events"][_id("workflow_run", key)]
    channels = event.setdefault("channels", [] if fresh else ["webhook"])
    if via in channels:
        return "duplicate"
    channels.append(via)
    if authoritative:
        archived = board.get("ci_attempts", {}).get(_ci_attempt_id(evidence))
        if archived and "webhook" not in archived["channels"] and "webhook" in channels:
            channels.remove("webhook")
        event["evidence"] = evidence
        if event["state"] == "done" and (event.get("resolved_by") or {}).get("via") != "actions_api":
            _assign(board, event, "diagnosis", repo)
    api_success = board.get("ci_api_successes", {}).get(stream)
    prior = _recorded_ci(run, registered_group(state, run)).get(repo, {}).get(workflow)
    if (prior and (prior["head_sha"], prior["head_branch"]) == (evidence["head"], evidence["branch"])
            and (not api_success or remote_pr.ci_order(prior) > remote_pr.ci_order(api_success))):
        api_success = {**evidence, "id": prior["id"], "run_attempt": prior["run_attempt"],
                       "conclusion": "success", "via": "actions_api"}
    if _verified_ci(event):
        if event["state"] == "open" and api_success and order < remote_pr.ci_order(api_success):
            _resolve_event(board, event, api_success)
    elif event["state"] == "open":
        successes = [item for item in (api_success, previous_success) if item and order <= remote_pr.ci_order(item)]
        if successes:
            _resolve_event(board, event, max(successes, key=remote_pr.ci_order))
    return "accepted" if fresh else "observed"


def _recorded_ci(run, group):
    return remote_pr.ci_floor({step["id"]: receipt for step in run["workflow"]["stages"]
                               if (receipt := step.get("remote_ci")) and receipt["group"] == group})


def known_ci(state, run):
    group = registered_group(state, run)
    if not group:
        return {}
    known = _recorded_ci(run, group)
    board = _board(state, run) or {}
    for receipt in board.get("ci_api_latest", {}).values():
        if receipt["group"] == group["id"]:
            checks = known.setdefault(receipt["repo"], {})
            prior = checks.get(receipt["workflow_id"])
            if not prior or remote_pr.ci_order(receipt) >= remote_pr.ci_order(prior):
                checks[receipt["workflow_id"]] = receipt
    archived = {}
    for attempt in board.get("ci_attempts", {}).values():
        if attempt["group"] == group["id"]:
            stream = attempt["repo"], attempt["workflow_id"], attempt["id"]
            archived.setdefault(stream, []).append(attempt["run_attempt"])
    for repo, checks in known.items():
        for workflow, receipt in checks.items():
            if attempts := archived.get((repo, workflow, receipt["id"])):
                checks[workflow] = {**receipt, "archived_attempts": attempts}
    return known


def note_remote_ci(state, run, observations):
    if not observations or not (group := registered_group(state, run)):
        return
    delivery = run["remote_delivery"]
    for observation in observations:
        receipt = observation["receipt"]
        target = {key: value for key, value in observation.items() if key not in ("receipt", "backfill")}
        policy = run["workflow"]["development"]["remote_pr"].get(target["repo"], {})
        if (target not in delivery["repositories"] or receipt["workflow_id"] not in policy.get("workflows", ())
                or (receipt["head_sha"], receipt["head_branch"]) != (target["commit"], target["branch"])):
            continue
        evidence = {"repo": target["repo"], "group": group["id"], "pull": target["pull"],
                    "head": receipt["head_sha"], "branch": receipt["head_branch"],
                    **{field: receipt[field] for field in ("id", "workflow_id", "run_attempt", "status", "conclusion")}}
        board = _board(state, run, create=True)
        if observation.get("backfill"):
            if evidence["status"] == "completed":
                _archive_ci_attempt(board, evidence)
            continue
        latest = board.setdefault("ci_api_latest", {})
        stream = _id(evidence["repo"], evidence["group"], evidence["workflow_id"])
        previous = latest.get(stream)
        if previous:
            prior_order, current_order = remote_pr.ci_order(previous), remote_pr.ci_order(evidence)
            if prior_order > current_order:
                continue
            if prior_order == current_order and previous["status"] == "completed":
                if evidence["status"] == "completed" and all(previous[key] == evidence[key] for key in CI_ATTEMPT_FIELDS):
                    _archive_ci_attempt(board, evidence)
                continue
            if prior_order == current_order and evidence["status"] != "completed":
                continue
        latest[stream] = evidence
        if evidence["status"] == "completed":
            _archive_ci_attempt(board, evidence)
            _workflow_event(state, run, evidence, via="actions_api")


def _comment_event(state, run, source, reference):
    repo = reference["repo"]
    key = (repo, reference["pull"], reference["comment"])
    identifier = _id(source, key)
    board = _board(state, run, create=True)
    event = board["events"].get(identifier)
    action = reference["comment_action"]
    if event is None:
        _insert(state, run, source, key, "review", repo, reference)
        if action == "deleted":
            board["events"][identifier].update(deleted=True, active=False, state="withdrawn", withdrawn_at=now())
        return "accepted"
    if event.get("deleted") or action == "created":
        return "duplicate"
    prior = event["evidence"]
    ambiguous = False
    if action == "edited":
        stamp, previous = reference["updated_at"], prior.get("updated_at", "")
        if stamp < previous or stamp == previous and prior.get("ambiguous_edit"):
            return "duplicate"
        if reference["body_sha256"] == prior.get("body_sha256"):
            if stamp == previous:
                return "duplicate"
            event["evidence"] = reference
            return "observed"
        if stamp == previous:
            ambiguous = True
            reference = {**prior, "ambiguous_edit": True, "body_sha256": None}

    before = {key: value for key, value in event.items() if key not in {"history", "analysis"}}
    if old_analysis := event.pop("analysis", None):
        before["analysis"] = {key: value for key, value in old_analysis.items() if key not in {"lease", "not_before"}}
    event["history"] = [*event.get("history", [])[-9:], before]
    related_events = [row for row in board["events"].values()
                      if row["source"] == "reviewed_pr_comment" and row["evidence"].get("intake") == identifier]
    for related in related_events:
        if related["state"] == "open":
            related.update(active=False, state="withdrawn", withdrawn_at=now())
            board["children"][related["child"]]["revision"] += 1
        _queue_knowledge_rechecks(state, run, related, reference)
    event.update(evidence=reference, at=now(), comment_revision=event.get("comment_revision", 1) + 1)
    if action == "deleted":
        event.update(deleted=True, active=False, state="withdrawn", withdrawn_at=now())
        board["children"][event["child"]]["revision"] += 1
    else:
        _assign(board, event, "review", repo)
        if ambiguous or reference.get("head_changed"):
            reason = "ambiguous_edit" if ambiguous else "source_changed"
            event["analysis"] = {"status": "handover", "attempts": 0, "reason": reason, "at": now()}
    return "accepted"


def _queue_knowledge_rechecks(state, run, related, reference):
    project = state["requirements"][run["requirement"]]["project"]
    ledger = state.get("delivery_knowledge", {}).get(project, {})
    for identifier in related.get("knowledge_items", ()):
        item = ledger.get("candidates", {}).get(identifier)
        if not item or item["status"] != "approved" or ledger["topics"][item["topic"]]["active"] != identifier:
            continue
        evidence = {key: related["evidence"][key] for key in ("repo", "pull", "comment", "group", "head", "intake")}
        _insert(state, run, "knowledge_source_recheck", identifier, "knowledge", evidence["repo"],
                {**evidence, "affected_knowledge": identifier, "change": reference.get("pr_change", reference["comment_action"])})


def _invalidate_moved_review(state, run, repo, source, evidence):
    identifier = _id(source, (repo, evidence["pull"], evidence["comment"]))
    event = (_board(state, run) or {}).get("events", {}).get(identifier)
    if not event or evidence["comment_action"] not in {"edited", "deleted"}:
        return "ignored"
    prior = event["evidence"]
    if prior["head"] != evidence.get("comment_commit", evidence["head"]) or prior["branch"] != evidence["branch"]:
        return "ignored"
    return _comment_event(state, run, source, {**prior, "comment_action": evidence["comment_action"],
        "updated_at": evidence["updated_at"], "body_sha256": None, "head_changed": True})


def _pull_lifecycle(state, run, repo, evidence):
    delivery = run.get("remote_delivery") or {}
    group = registered_group(state, run)
    if not group:
        return "ignored"
    target = next((row for row in delivery.get("repositories", ())
                   if row["repo"] == repo and row["pull"] == evidence["pull"]), None)
    if not target:
        return "ignored"
    changed = (evidence["head"] != target["commit"] or evidence["branch"] != target["branch"]
               or evidence.get("retargeted", False))
    invalid = changed or (not evidence["merged"] and (
        evidence["action"] == "closed" or evidence["base"] != target["base"]))
    board = _board(state, run, create=True)
    states = board.setdefault("pr_lifecycle", {})
    key = _id(repo, evidence["pull"])
    old = states.get(key)
    stamp = evidence["updated_at"]
    if old and (stamp < old["updated_at"] or stamp == old["updated_at"] and (old["invalid"] or not invalid)):
        return "duplicate"
    comments = [event for event in board["events"].values()
                if event["source"] == "pull_request_review_comment" and event["active"]
                and (event["evidence"]["repo"], event["evidence"]["pull"]) == (repo, evidence["pull"])
                and event["evidence"].get("body_sha256")]
    if invalid and any(event["evidence"].get("updated_at", "") > stamp for event in comments):
        return "duplicate"
    states[key] = {**evidence, "invalid": invalid}
    if not invalid:
        return "observed"
    for event in comments:
        _comment_event(state, run, event["source"], {**event["evidence"], "comment_action": "edited",
            "updated_at": stamp, "body_sha256": None, "head_changed": True,
            "pr_change": evidence["action"]})
    return "observed"


def note_subscribed_pull(state, run, repo, evidence):
    return _pull_lifecycle(state, run, repo, evidence)


def _accept_remote(state, run, repo, event_type, evidence, kind, *, stage):
    head, branch = evidence["head"], evidence["branch"]
    delivery = run.get("remote_delivery") or {}
    group = registered_group(state, run)
    if kind == "review":
        board = _board(state, run) or {}
        lifecycle = board.get("pr_lifecycle", {}).get(_id(repo, evidence["pull"]))
        if lifecycle and lifecycle["invalid"] and evidence["comment_action"] != "deleted":
            return "ignored"
    if group:
        target = next((item for item in delivery.get("repositories", ()) if item["repo"] == repo
                       and item["commit"] == head and item["branch"] == branch), None)
        if target and (kind != "review" or (target["pull"], target["commit"]) == (evidence["pull"], evidence.get("comment_commit", head))):
            reference = {**evidence, "repo": repo, "pull": target["pull"], "group": group["id"]}
            if kind == "diagnosis":
                return _current_ci_notice(state, run, reference)
            return _comment_event(state, run, event_type, reference)
    if kind == "review":
        result = _invalidate_moved_review(state, run, repo, event_type, evidence)
        if result != "ignored" or evidence["head"] != evidence.get("comment_commit", head):
            return result

    return _stage_event(state, run, repo, event_type, evidence, kind) if stage else "ignored"


def _stage_event(state, run, repo, event_type, evidence, kind):
    flow = run["workflow"]
    step = next((row for row in flow.get("stages", ()) if row["id"] == "development"), {})
    publication = step.get("publication") or {}
    repo_policy = flow["development"]["remote_pr"][repo]
    prefix = f"{repo_policy['branch_prefix']}/{state['workspace']}/{run['key']}/"
    if not any(row["repo"] == repo and row.get("commit")
               and evidence["branch"] == prefix + row["commit"]
               and (kind == "lifecycle" or row["commit"] == evidence["head"])
               for row in publication.get("repositories", ())):
        return "ignored"
    board = _board(state, run, create=True)
    pending = board.setdefault("pending", {})
    identifier = _id(repo, event_type, evidence)
    if identifier in pending:
        return "duplicate"
    if len(pending) >= 100:
        raise PlatformError("待核对的远程事件已达上限，请稍后重新投递", 429)
    pending[identifier] = {"repo": repo, "type": event_type, "evidence": evidence, "kind": kind}
    return "queued"


def reconcile_publication(state, run):
    board = _board(state, run)
    for row in (board.pop("pending", {}) if board else {}).values():
        if row["kind"] == "lifecycle":
            _pull_lifecycle(state, run, row["repo"], row["evidence"])
        else:
            _accept_remote(state, run, row["repo"], row["type"], row["evidence"], row["kind"], stage=False)


def receive(state, scope, event_type, raw):
    normalized = _github_evidence(scope, event_type, raw)
    if normalized is None:
        return "ignored"
    evidence, kind = normalized
    head, branch = evidence["head"], evidence["branch"]
    if not isinstance(head, str) or GIT_OBJECT_ID.fullmatch(head) is None or not isinstance(branch, str):
        return "ignored"
    repo = scope["repo"]
    for run in state["runs"].values():
        req = state["requirements"][run["requirement"]]
        if req["project"] != scope["project"] or run.get("kind") != "tracked":
            continue
        current = req["active"] == run["version"]
        if not current and kind not in {"lifecycle", "diagnosis"}:
            if kind != "review" or evidence.get("comment_action") not in {"edited", "deleted"}:
                continue
            identifier = _id(event_type, (repo, evidence["pull"], evidence["comment"]))
            if identifier not in (_board(state, run) or {}).get("events", {}):
                continue
        flow = run.get("workflow", {})
        policy = (flow.get("development") or {}).get("remote_pr", {}).get(repo, {})
        allowed = kind != "diagnosis" or evidence["workflow_id"] in policy.get("workflows", ())
        if not allowed or policy.get("repository", "").casefold() != scope["remote_repository"].casefold():
            continue
        if kind == "diagnosis" and (not current or run.get("status") == "superseded"):
            result = _historical_ci_notice(state, run, repo, evidence)
            if result != "ignored":
                return result
            continue
        result = (_pull_lifecycle(state, run, repo, evidence) if kind == "lifecycle"
                  else _accept_remote(state, run, repo, event_type, evidence, kind, stage=current))
        if kind == "diagnosis":
            archive_status = _historical_ci_notice(state, run, repo, evidence)
            if result == "ignored" or (result == "duplicate" and archive_status == "observed"):
                result = archive_status
        if kind == "lifecycle" and current and result == "ignored":
            result = _stage_event(state, run, repo, event_type, evidence, kind)
        if result != "ignored":
            return result
    return "ignored"
