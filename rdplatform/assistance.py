"""Durable, version-scoped questions at authorized handoffs and service boundaries."""
from hashlib import sha256
import json
import re
from time import time
from uuid import uuid4

from . import assistance_memory, assistance_ledger as ledger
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
    assignee = step["assignee"]
    employee = dict(kind="employee", id=assignee["id"], role=assignee["role"],
                    generation=access.grant_generation(state, req["project"], "employee", assignee["id"]))
    if not _questions(run) or step["role"] != employee["role"]:
        return None
    if step["id"] != "test":
        repos = access.repositories(run)
        write = repos if step["id"] == "development" and flow.get("development") else ()
        if not access.execution_allowed(db, state, employee, req["project"], repos=repos, write_repos=write):
            return None
        # Product and development are bound to bases before the commits exist.
        # The review is bound to the commits, but cannot yet require a review receipt.
        group = None
        if step["id"] == "review":
            group = commit_group(state["workspace"], run["key"], run["tasks"])
            if not group or group != run.get("commit_group"):
                return None
        return _hash([state["workspace"], req["project"], run["key"], run["version"], link,
                      run.get("requirement_design"), flow["id"], flow["round"], step["id"],
                      flow.get("initiator"), flow.get("development"), employee, step.get("handoff"),
                      run["business_policy"], run.get("quality_policy"), run.get("release_policy"), group,
                      sorted((t["repo"], t["base"]) for t in run["tasks"])])
    group = commit_group(state["workspace"], run["key"], run["tasks"])
    review = run.get("integration_review") or {}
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


def _stage(question):
    return {"需求":"product", "产品":"product", "开发":"development", "研发":"review",
            "测试":"test"}[question.get("role", "测试")]


def _test(run):
    return next(s for s in run["workflow"]["stages"] if s["id"] == "test")


def _active(run):
    return next((s for s in run["workflow"]["stages"] if s["status"] != "completed"), _test(run))


def _confirmed(row):
    fields = [row["id"], row["checkpoint"], row["index"], row["criterion"], row["question"],
              row["decision"], row["answer"], row["message"], row["authority"], row["answered_at"]]
    # The original receipt is still verifiable. Any new sharing terms are part of the signed answer.
    if "share_decision" in row or "valid_until" in row:
        fields.extend([row.get("share_decision"), row.get("valid_until")])
    return _hash(fields)


def _position(run):
    return _hash([run.get("evidence_revision", 0), run.get("code_revision", 0), run.get("commit_group"),
                  [t.get("change") for t in run["tasks"]]])


def _matches(row, question):
    return (row["stage"] == _stage(question) and row["role"] == question.get("role", "测试")
            and row.get("timing", "before") == question.get("timing", "before")
            and row["question"] == question["question"] and row["criterion"] == question["criterion"]
            and row["rule"] == question["label"])


def valid(db, state, run):
    """Re-evaluate every handoff, including the grant generations of prior roles."""
    records = _current(run)
    journal = ledger.current(run)
    if not records and journal is None:
        return True
    try:
        owners = _responsible(db, state)
        scopes = {}
        stages = {s["id"]:s for s in run["workflow"]["stages"]}
        if journal is not None:
            scopes["test"] = _scope(db, state, run, stages["test"])
            if not ledger.verify(run, scopes["test"]):
                return False
        for i, row in enumerate(records):
            question = _questions(run)[i]
            stage = _stage(question)
            if stage not in scopes:
                scopes[stage] = _scope(db, state, run, stages[stage])
            if (not scopes[stage] or row["checkpoint"] != scopes[stage] or row["index"] != i+1
                    or not _matches(row, question)):
                return False
            if row["status"] in {"waiting", "answered"}:
                if (row is not records[-1] or _active(run)["id"] != stage
                        or row.get("position", _position(run)) != _position(run)):
                    return False
                if row.get("timing") == "during" and row.get("progress") != ledger.progress(run):
                    return False
            if row["status"] == "waiting":
                return any(owners.get(k) == v for k, v in row["owners"].items())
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


def proof(run, *, partial=False):
    """Only the execution lease may carry a prefix. Completion requires every answer."""
    if not (questions := _questions(run)):
        return None
    rows = _current(run)
    if len(rows) != len(questions):
        if not partial or len(rows) > len(questions) or any(
                q.get("timing") != "during" for q in questions[len(rows):]):
            raise ValueError("missing assistance")
    for i, row in enumerate(rows):
        if (row["status"] != "resumed" or row["decision"] != "confirm" or row["index"] != i+1
                or row["confirmation"] != _confirmed(row) or not _matches(row, questions[i])):
            raise ValueError("unconfirmed assistance")
    return _hash([r["confirmation"] for r in rows])


def stop(state, run, reason=STALE):
    flow, step = run["workflow"], _active(run)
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
    records, book = _current(run), ledger.current(run)
    if records or book is not None:
        if not valid(db, state, run):
            stop(state, run)
            return True, None
        if flow["status"] == WAIT:
            return False, None
        lease = _test(run).get("lease", {})
        if ((records and records[-1].get("executing")) or (book and book["inflight"])) and lease.get("until", 0) <= time():
            stop(state, run, UNKNOWN)
            return True, None
    elif flow["status"] == WAIT:
        stop(state, run)
        return True, None


def limit(run):
    n = len(_current(run))
    questions = _questions(run)
    if n == len(questions):
        return len(run["business_policy"]["plan"]["cases"])
    return ledger.boundary(run, questions[n])


def pause(db, state, run, step, employee):
    questions = _questions(run)
    if not questions:
        return False
    flow = run["workflow"]
    previous = _current(run)
    i = len(previous)
    if previous and previous[-1]["status"] == "answered":
        last = previous[-1]
        last.update(status="resumed", resumed_at=now())
        activity(state, f"{last['role']}岗从确认处继续", last["criterion"], run["key"], actor=employee)
    if i == len(questions):
        return False
    item = questions[i]
    if _stage(item) != step["id"]:
        if step["id"] == "test":
            stop(state, run)
            return True
        return False
    timing = item.get("timing", "before")
    progress = ledger.progress(run)
    if timing == "during":
        if not progress or progress["checked"] < limit(run):
            return False
        if progress["checked"] != limit(run):
            stop(state, run)
            return True
    scope = _scope(db, state, run, step)
    owners = _responsible(db, state)
    if not scope or not owners:
        stop(state, run)
        return True
    row = dict(id="ASK-"+uuid4().hex, stage=step["id"], role=item.get("role","测试"), employee=employee.name,
               round=flow["round"], index=i+1, total=len(questions), criterion=item["criterion"],
               question=item["question"], rule=item["label"], opened_at=now(), status="waiting", reason="",
               timing=timing, position=_position(run), owners=owners, checkpoint=scope,
               group=(run.get("commit_group") or {}).get("id",""))
    if progress:
        row["progress"] = progress
    flow.setdefault(RECORDS, []).append(row)
    flow["status"] = WAIT
    for key in ("lease", "executor", "queued_at", "lock_retry_at", "retry_at"):
        step.pop(key, None)
    step.update(status=WAIT, detail="正在等待负责人核对验收依据，已释放执行资源")
    activity(state, f"{row['role']}岗发起求助", f"{item['criterion']} · 等待负责人答复", run["key"], actor=employee)
    return True


def authorize_job(db, state, run, job):
    if job.stage == "development" and job.snapshot.get("verified_decisions", []) != list(
            assistance_memory.development_rules(state, run)):
        return False
    if not (_questions(run) or job.snapshot.get("assistance_sha256") or _current(run)):
        return True
    try:
        if not valid(db, state, run):
            return False
        if job.stage != "test":
            return all(r["status"] == "resumed" for r in _current(run))
        return job.snapshot.get("assistance_sha256") == proof(run, partial=True)
    except (KeyError, ValueError, TypeError):
        return False


def mark_started(run):
    """Persist the single-use start before any sandbox effects, independently of process lifetime."""
    row = _current(run)[-1]
    if row.get("executing"):
        raise PlatformError(UNKNOWN)
    row["executing"] = now()


def finished(db, state, run, step, employee, outcome):
    rows, data = _current(run), ledger.current(run)
    if data or (rows and rows[-1].get("executing")):
        from .spring_sandbox import ISSUES, PHASES
        phase = outcome.get("sandbox_phase") if isinstance(outcome, dict) else None
        issue = outcome.get("sandbox_issue") if isinstance(outcome, dict) else None
        context = f"中断阶段「{phase}」。" if phase in PHASES else ""
        if issue in ISSUES.values():
            context += issue + "。"
        result = outcome.get("business_gate") if isinstance(outcome, dict) else None
        if result is None and data and ledger.allow_recovery(data):
            reason = f"已对账 {len(data['results'])} 项，将从安全检查点恢复"
            reason = context + reason
            step.pop("executor", None)
            step.update(status="queued", queued_at=now(), detail=reason)
            activity(state, "已安排对账恢复", reason, run["key"], actor=employee)
            return False
        if not isinstance(result, dict) or (data and (data["inflight"] or data["results"] != result.get("results")
                                    or len(data["results"]) != limit(run))):
            stop(state, run, context + UNKNOWN)
            return False
        if data:
            if len(rows) < len(_questions(run)):
                if not pause(db, state, run, step, employee):
                    stop(state, run)
                return False
            run["workflow"].pop(ledger.KEY)
        else:
            rows[-1].pop("executing")
    return True


def _eligible(db, state, actor, row):
    return (actor.role == "owner" and actor.identity in row["owners"]
            and row["owners"][actor.identity] == _responsible(db, state).get(actor.identity))


def answer(db, state, run, actor, payload):
    if (set(payload) - {"share_decision", "valid_until"} != {"run", "assistance", "message", "answer", "decision"}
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
    share, until = payload.get("share_decision", False), payload.get("valid_until", "")
    if type(share) is not bool or not isinstance(until, str) or (until and not share):
        raise PlatformError("请核对决策复用范围和有效期。", 400)
    result = dict(id=row["id"], decision=decision)
    if any(r.get("message") == message for r in rows):
        if (row.get("message") == message and row["authority"]["id"] == actor.identity
                and row["decision"] == decision and row["answer"] == answer_text
                and share == row.get("share_decision", False) and until == row.get("valid_until", "")):
            return dict(result, duplicate=True)
        raise PlatformError("消息编号已使用，未改变原答复。")
    if row is not rows[-1] or flow["status"] != WAIT or row["status"] != "waiting":
        raise PlatformError("该求助已处理或失效，请刷新交付。")
    if not valid(db, state, run):
        raise PlatformError(STALE, 403)
    step = _active(run)
    if step["status"] != WAIT or step.get("lease"):
        raise PlatformError(STALE)
    assistance_memory.check_answer(state, run, row, decision, answer_text, share, until)
    if share:
        row.update(share_decision=True, valid_until=until)
    row.update(answer=answer_text, decision=decision, answered_at=now(), answered_by=actor.name, message=message,
               authority=access.subject(db, state, actor, access.project_for_run(state, run)))
    row["confirmation"] = _confirmed(row)
    if decision == "revise":
        row.update(status="revision_required", reason=REVISE)
        flow["status"] = "revision_required"
        step.update(status="revision_required", detail=REVISE)
    else:
        assistance_memory.record(db, state, run, row, answer_text)
        row.update(status="answered")
        flow["status"] = "active"
        step.update(status="queued", queued_at=now(), detail=f"负责人已确认原依据，等待{row['role']}岗继续")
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
        if finding := assistance_memory.finding(state, run, row["index"]):
            row = dict(row, discovery=finding, can_share=bool(assistance_memory.shareable(finding)))
        if assistance_memory.expired(row):
            row = dict(row, memory="expired")
        return {k: v for k, v in row.items() if k not in {"message", "authority", "owners", "executing", "checkpoint", "position", "document_pin"}}
    last = rows[-1]
    item = public(last)
    if (item["status"] in {"waiting", "answered"} and
            (flow["status"] == "superseded" or last["round"] != flow["round"] or not valid(db, state, run))):
        item.update(status="stale", reason=STALE)
    return dict(item, can_answer=item["status"] == "waiting" and flow["status"] == WAIT and _eligible(db, state, actor, last),
                history=[public(row) for row in rows[:-1]])
