"""Durable, version-scoped questions between a successful review and the first test effect."""
from hashlib import sha256
import json
import re
from time import time
from uuid import uuid4

from . import access, acceptance_reviews, document_decisions, document_library, release_access
from .coordination import commit_group
from .domain import PlatformError, activity, now

ANSWER = "answer_assistance"
RECORDS = "assistance_records"
WAIT = "waiting_assistance"
STALE = "版本、交付证据或人员授权已变化，原求助不能恢复。"
UNKNOWN = "业务验收已开始但结果未确认，已停止自动重放。请核对原始账本后重新发起。"
REVISE = "负责人要求修订验收规则，请创建新需求版本并重新复核。"
STOPPED = {"revision_required", "assistance_stale"}
_MESSAGE = re.compile(r"[A-Za-z0-9_-]{8,96}")


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _questions(run):
    return run.get("business_policy", {}).get("plan", {}).get("clarifications", [])


def _current(run):
    flow = run["workflow"]
    return [r for r in flow.get(RECORDS, ()) if r["round"] == flow["round"]]


def _responsible(db, state):
    # Freeze all current workspace owners. A newly granted role cannot answer an old request.
    return dict(db.execute("""SELECT principal,auth_revision FROM workspace_members
        WHERE workspace=? AND enabled=1 AND available=1 AND role='owner'""", (state["workspace"], )))


def _scope(db, state, run, step):
    from . import business_gates
    flow = run["workflow"]
    req = state["requirements"][run["requirement"]]
    if (run["status"] == "superseded" or req["active"] != run["version"]
            or req["revisions"][-1]["number"] != run["version"] or not business_gates.valid_policy(state, run)
            or not release_access.delivery_authorized(db, state, run)):
        return None
    key = f"{req['id']}/{run['version']}"
    approval = state.get(acceptance_reviews.LEDGER, {}).get(key, {})
    authority = approval.get("review_authority")
    if not authority or not access.execution_allowed(db, state, authority, req["project"],
                                                      repos=access.repositories(run), environment="test"):
        return None
    link = state.get("document_links", {}).get(key)
    if link:
        doc = link["document"]
        current = db.execute("SELECT project,latest FROM project_documents WHERE workspace=? AND id=?",
                             (state["workspace"], doc)).fetchone()
        if (current != (req["project"], link["version"]) or document_library.is_trashed(db, state["workspace"], doc)
                or not document_decisions.valid(db, state, state["projects"][req["project"]], link)):
            return None
    group = commit_group(state["workspace"], run["key"], run["tasks"])
    review = run.get("integration_review") or {}
    assignee = step["assignee"]
    employee = dict(kind="employee", id=assignee["id"], role=assignee["role"],
                    generation=access.grant_generation(state, req["project"], "employee", assignee["id"]))
    if (step["id"] != "test" or step["role"] != employee["role"]
            or not access.execution_allowed(db, state, employee, req["project"], repos=access.repositories(run),
                                            environment="test", permission="test")
            or not _questions(run) or group != run.get("commit_group")
            or review.get("passed") is not True or review.get("group") != group["id"]
            or review.get("commits") != group["commits"] or not review.get("script_sha256")
            or review["script_sha256"] != flow["development"]["integration"]["sha256"]):
        return None
    return _hash([state["workspace"], req["project"], run["key"], run["version"], link, run.get("requirement_design"),
                  flow["id"], flow["round"], run.get("evidence_revision", 0), run.get("code_revision", 0), group, review,
                  flow.get("initiator"), flow.get("committer"), flow.get("development"), employee, step.get("handoff"),
                  run["business_policy"], run.get("quality_policy"), run.get("release_policy")])


def _test(run):
    return next(s for s in run["workflow"]["stages"] if s["id"] == "test")


def _confirmed(row):
    return _hash([row["id"], row["checkpoint"], row["index"], row["criterion"], row["question"],
                  row["decision"], row["answer"], row["message"], row["authority"], row["answered_at"]])


def valid(db, state, run):
    """Called at the answer, claim, renew and commit boundaries, inside the same SQLite transaction."""
    records = _current(run)
    if not records:
        return True
    try:
        scope = _scope(db, state, run, _test(run))
        owners = _responsible(db, state)
        if not scope:
            return False
        for i, row in enumerate(records):
            question = _questions(run)[i]
            if (row["checkpoint"] != scope or row["index"] != i+1
                    or row["question"] != question["question"] or row["criterion"] != question["criterion"]
                    or row["rule"] != question["label"]):
                return False
            if row["status"] == "waiting":
                return row is records[-1] and any(owners.get(k) == v for k, v in row["owners"].items())
            authority = row["authority"]
            if (row["status"] not in {"answered", "resumed"} or row["decision"] != "confirm"
                    or row["confirmation"] != _confirmed(row)
                    or owners.get(authority["id"]) != row["owners"][authority["id"]]
                    or not access.execution_allowed(db, state, authority, access.project_for_run(state, run),
                                                    repos=access.repositories(run), environment="test", permission="test")):
                return False
        return True
    except (KeyError, ValueError, IndexError, TypeError, StopIteration, PlatformError):
        return False


def proof(run):
    """Reconstruct the decision digest for the business receipt without exposing private answers."""
    if not (questions := _questions(run)):
        return None
    rows = _current(run)
    if len(rows) != len(questions):
        raise ValueError("missing assistance")
    for i, (row, question) in enumerate(zip(rows, questions, strict=True)):
        if (row["status"] != "resumed" or row["decision"] != "confirm" or row["index"] != i+1
                or row["confirmation"] != _confirmed(row) or row["question"] != question["question"]
                or row["criterion"] != question["criterion"]):
            raise ValueError("unconfirmed assistance")
    return _hash([r["confirmation"] for r in rows])


def stop(state, run, reason=STALE):
    flow, step = run["workflow"], _test(run)
    if records := _current(run):
        records[-1].update(status="stale", reason=reason)
    step.pop("lease", None)
    step.pop("executor", None)
    step.update(status="assistance_stale", detail=reason)
    flow["status"] = "assistance_stale"
    activity(state, "求助恢复已停止", reason, run["key"])


def guard(db, state, run):
    """Return a dispatch result only if the run must stay parked or stop."""
    flow = run["workflow"]
    if flow["status"] in STOPPED:
        return False, None
    if flow["status"] not in {"active", WAIT}:
        return
    if records := _current(run):
        row = records[-1]
        if not valid(db, state, run):
            stop(state, run)
            return True, None
        if flow["status"] == WAIT:
            return False, None
        # Once external effects might have happened, an expired lease must never trigger automatic replay.
        lease = _test(run).get("lease", {})
        if row.get("executing") and lease.get("until", 0) <= time():
            stop(state, run, UNKNOWN)
            return True, None
    elif flow["status"] == WAIT:
        stop(state, run)
        return True, None


def pause(db, state, run, step, employee):
    if step["id"] != "test" or not (questions := _questions(run)):
        return False
    flow = run["workflow"]
    previous = _current(run)
    if len(previous) == len(questions):
        if previous[-1]["status"] == "waiting":
            return True
        if previous[-1]["status"] == "answered":
            previous[-1].update(status="resumed", resumed_at=now())
            activity(state, "测试岗从原提交组继续", previous[-1]["criterion"], run["key"], actor=employee)
        return False
    scope = _scope(db, state, run, step)
    owners = _responsible(db, state)
    if not scope or not owners:
        stop(state, run)
        return True
    i = len(previous)
    if previous:
        previous[-1].update(status="resumed", resumed_at=now())
    item = questions[i]
    row = dict(id="ASK-"+uuid4().hex, stage=step["id"], role=step["role"], employee=employee.name,
               round=flow["round"], index=i+1, total=len(questions), criterion=item["criterion"],
               question=item["question"], rule=item["label"], opened_at=now(), status="waiting", reason="",
               owners=owners, checkpoint=scope, group=run["commit_group"]["id"])
    flow.setdefault(RECORDS, []).append(row)
    flow["status"] = WAIT
    for key in ("lease", "executor", "queued_at", "lock_retry_at", "retry_at"):
        step.pop(key, None)
    step.update(status=WAIT, detail="正在等待负责人核对验收依据，已释放执行资源")
    activity(state, "测试岗发起求助", f"{item['criterion']} · 等待负责人答复", run["key"], actor=employee)
    return True


def authorize_job(db, state, run, job):
    if job.stage != "test" or not (_questions(run) or job.snapshot.get("assistance_sha256")):
        return True
    try:
        return valid(db, state, run) and job.snapshot.get("assistance_sha256") == proof(run)
    except (KeyError, ValueError, TypeError):
        return False


def mark_started(run):
    """Persist the single-use start before any sandbox effects, independently of process lifetime."""
    row = _current(run)[-1]
    if row.get("executing"):
        raise PlatformError(UNKNOWN)
    row["executing"] = now()


def finished(state, run, outcome):
    rows = _current(run)
    if rows and rows[-1].get("executing"):
        if not isinstance(outcome, dict) or not outcome.get("business_gate"):
            stop(state, run, UNKNOWN)
            return False
        rows[-1].pop("executing")
    return True


def _eligible(db, state, actor, row):
    return (actor.role == "owner" and actor.identity in row["owners"]
            and row["owners"][actor.identity] == _responsible(db, state).get(actor.identity))


def answer(db, state, run, actor, payload):
    if (set(payload) != {"run", "assistance", "message", "answer", "decision"}
            or not isinstance(payload["message"], str) or not _MESSAGE.fullmatch(payload["message"])
            or payload["decision"] not in ("confirm", "revise") or not isinstance(payload["answer"], str)
            or not payload["answer"].strip() or len(payload["answer"]) > 500 or re.search(r"[\x00\ud800-\udfff]", payload["answer"])):
        raise PlatformError("请提交当前求助编号、唯一消息编号和 1 至 500 字的依据。", 400)
    flow = run.get("workflow") or {}
    rows = flow.get(RECORDS, [])
    row = next((r for r in rows if r["id"] == payload["assistance"]), None)
    if not row:
        raise PlatformError("求助与此次交付不匹配。")
    if not _eligible(db, state, actor, row):
        raise PlatformError("仅求助时和当前均获授权的负责人可答复。", 403)
    answer_text = payload["answer"].strip()
    decision, message = payload["decision"], payload["message"]
    result = dict(id=row["id"], decision=decision)
    if any(r.get("message") == message for r in rows):
        if (row.get("message") == message and row["authority"]["id"] == actor.identity
                and row["decision"] == decision and row["answer"] == answer_text):
            return dict(result, duplicate=True)
        raise PlatformError("消息编号已使用，未改变原答复。")
    if row is not rows[-1] or flow["status"] != WAIT or row["status"] != "waiting":
        raise PlatformError("该求助已处理或失效，请刷新交付。")
    if not valid(db, state, run):
        raise PlatformError(STALE, 403)
    step = _test(run)
    if step["status"] != WAIT or step.get("lease"):
        raise PlatformError(STALE)
    row.update(answer=answer_text, decision=decision, answered_at=now(), answered_by=actor.name, message=message,
               authority=access.subject(db, state, actor, access.project_for_run(state, run)))
    row["confirmation"] = _confirmed(row)
    if decision == "revise":
        row.update(status="revision_required", reason=REVISE)
        flow["status"] = "revision_required"
        step.update(status="revision_required", detail=REVISE)
    else:
        row.update(status="answered")
        flow["status"] = "active"
        step.update(status="queued", queued_at=now(), detail="负责人已确认原依据，等待测试岗继续")
    activity(state, "负责人已确认原依据" if decision == "confirm" else "负责人要求修订规则",
             row["criterion"], run["key"], actor=actor)
    return dict(result, duplicate=False)


def view(db, state, run, actor):
    flow = run.get("workflow") or {}
    rows = flow.get(RECORDS)
    if not rows or not access.allowed(state, actor, access.project_for_run(state, run),
                                     repos=access.repositories(run), environment="test"):
        return None
    def public(row):
        return {k: v for k, v in row.items() if k not in {"message", "authority", "owners", "executing", "checkpoint"}}
    last = rows[-1]
    item = public(last)
    if (item["status"] in {"waiting", "answered"} and
            (flow["status"] == "superseded" or last["round"] != flow["round"] or not valid(db, state, run))):
        item.update(status="stale", reason=STALE)
    return dict(item, can_answer=item["status"] == "waiting" and flow["status"] == WAIT and _eligible(db, state, actor, last),
                history=[public(row) for row in rows[:-1]])
