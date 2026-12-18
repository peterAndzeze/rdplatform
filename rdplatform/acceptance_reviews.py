"""Version-bound, human-reviewed examples. Only the local model can create a candidate."""

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from time import time
from uuid import uuid4

from . import ambiguity, assistance_memory
from . import access, assistance_cases, acceptance_examples as examples, development, maintenance, models, spring_cases, transaction_cases
from .domain import PlatformError, activity, entity, now

GENERATE = "generate_acceptance_cases"
REVIEW = "review_acceptance_cases"
ACTIONS = {GENERATE, REVIEW}
LEDGER = "acceptance_reviews"
UNAVAILABLE = "受管本机 Qwen 不可用，未切换到外部模型。"
PENDING = "请先生成业务验收用例，并由负责人复核通过后再启动交付。"
STALE = "验收依据已变化，请刷新当前版本后重新核对。"


def adapter(source):
    if spring_cases.declared(source):
        return spring_cases
    return transaction_cases if transaction_cases.declared(source) else examples


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _key(req, rev):
    return f"{req['id']}/{rev['number']}"


def _started(state, req, rev):
    return f"{req['id'].lower()}-v{rev['number']}" in state["runs"]


def _row(state, req, rev):
    if req.get("id") and rev.get("number"):
        return state.get(LEDGER, {}).get(_key(req, rev))
    return None


def _service_pins(state, req, repos):
    service = spring_cases.spring_service
    return service.trust_digest({repo:service.trusted_versions(state["workspace"], req["project"], repo)
                                 for repo in repos})


def _scope(state, req, rev):
    project = state["projects"][req["project"]]
    link = state.get("document_links", {}).get(_key(req, rev)) or {}
    engine = adapter(rev["source"])
    repos = list(access.project_repositories(project))
    runtime = engine.SCRIPT
    if engine is spring_cases:
        runtime = [runtime, _service_pins(state, req, repos)]
    return _hash([state["workspace"], req["project"], req["id"], rev["number"], rev["source"],
                  [link.get(k) for k in ("document", "version", "digest", "source_sha256")],
                  repos, engine.PROFILE, runtime])


def _inputs(state, req, rev):
    project = state["projects"][req["project"]]
    if req.get("sample") or not isinstance(rev.get("source"), str):
        return [], ""
    if assistance_cases.declared(rev["source"]) and not spring_cases.declared(rev["source"]) and project.get("mode") != "new":
        return [], "执行前澄清需要可复核的业务验收方案。"
    if spring_cases.declared(rev["source"]):
        if project.get("mode") != "existing":
            return [], "Spring Boot 事务验收需要从已有业务接入独立 Git 仓库。"
    elif project.get("mode") != "new":
        return [], ""
    try:
        rows = adapter(rev["source"]).criteria(rev["source"])
        if not rows and assistance_cases.declared(rev["source"]):
            return [], "执行前澄清须关联可复核的验收标准。"
        return rows, ""
    except PlatformError as error:
        return [], str(error)


def _required(rev, row, criteria, error):
    return bool(row or assistance_cases.declared(rev.get("source")) or ((criteria or error) and adapter(rev["source"]).declared(rev["source"])))


def _seal(data):
    return _hash({k: v for k, v in data.items() if k != "token"})


def _intact(state, req, rev, row):
    return row.get("scope") == _scope(state, req, rev) and row.get("token") == _seal(row)


def _expired(row):
    return row.get("status") == "generating" and row.get("until", 0) < time()


def _questions(state, req, rev, row):
    from . import ambiguity_context
    source = rev["source"]
    entries = row.get("clarifications", [])
    if not isinstance(entries, list) or any(not isinstance(q, dict) for q in entries):
        raise PlatformError(STALE)
    declared = assistance_cases.validate(source, [q for q in entries if q.get("origin") != "inferred"],
                                          legacy_roles="question_format" not in row)
    questions = list(declared)
    if "scan" in row:
        scan = row["scan"]
        if scan.get("scope") != ambiguity_context.scope(state, req, rev):
            raise PlatformError(STALE)
        questions += ambiguity.validate(source, scan, declared)
    questions.sort(key=assistance_cases._order)
    if _hash(questions) != _hash(entries):
        raise PlatformError(STALE)
    return questions


def _approved(state, req, rev):
    row = _row(state, req, rev)
    if not row or row["status"] != "approved" or not _intact(state, req, rev, row):
        return None
    repos = access.project_repositories(state["projects"][req["project"]])
    engine = adapter(rev["source"])
    try:
        cases = engine.validate(rev["source"], list(repos), row["cases"])
        # Approved pre-routing records can contain literal "研发：" text. Preserve their exact test-only plan.
        questions = _questions(state, req, rev, row)
        if engine in (transaction_cases, spring_cases) and _hash(cases) != _hash(row["candidate"]):
            return None
    except (KeyError, ValueError, TypeError, PlatformError):
        return None
    pins = {"service_pins_sha256": _service_pins(state, req, repos)} if engine is spring_cases else {}
    if "scan" in row:
        pins["discovery_sha256"] = ambiguity.digest(row["scan"])
    if questions:
        pins["clarifications"] = questions
    return dict(profile=engine.PROFILE, cases=deepcopy(cases), script_sha256=engine.SCRIPT, blocked="", **pins,
                review_sha256=row["token"], reviewer=row["reviewer"], reviewed_at=row["reviewed_at"])


def approved_plan(state, req, rev):
    return _approved(state, req, rev) if _row(state, req, rev) else None


def require_approval(state, req, rev, repos):
    criteria, error = _inputs(state, req, rev)
    if not _required(rev, _row(state, req, rev), criteria, error):
        return
    plan = _approved(state, req, rev)
    if not plan:
        raise PlatformError(error or PENDING)
    if any(case["repo"] not in repos for case in plan["cases"]):
        raise PlatformError("已批准的验收用例包含本次交付范围外的仓库，请核对需求设计。")


def _stale_scan(db, state, req, rev, row):
    from . import ambiguity_context
    scan = row.get("scan")
    return scan is not None and (scan["scope"] != ambiguity_context.scope(state, req, rev)
        or (db is not None and not assistance_memory.current(db, state, req["project"], scan)))


def view(state, actor, req, rev, *, db=None):
    project = state["projects"][req["project"]]
    repos = list(access.project_repositories(project))
    if not access.allowed(state, actor, req["project"], repos=repos, environment="test"):
        return None
    criteria, error = _inputs(state, req, rev)
    row = _row(state, req, rev) or {}
    if not (criteria or error or row):
        return None
    if not row and _started(state, req, rev):
        return None
    latest = req["revisions"][-1]["number"] == rev["number"]
    current = latest and req["active"] == rev["number"] and not _started(state, req, rev)
    status = row.get("status", "ready")
    reason = error or row.get("reason", "")
    expired_basis = _stale_scan(db, state, req, rev, row)
    if error or (row and not _intact(state, req, rev, row)) or expired_basis:
        status, reason = "blocked", error or STALE
    elif _expired(row):
        status, reason = "failed", "上次生成已超时，可以重新生成。"
    elif not latest:
        reason = "历史版本仅供查阅。"
    elif req["active"] != rev["number"]:
        reason = "确认当前需求版本后即可由本机 Qwen 生成用例。"
    mutable = current and actor.role in ("owner", "editor")
    return dict(requirement=req["id"], version=rev["number"], repos=repos, criteria=criteria, status=status,
                profile=adapter(rev["source"]).PROFILE,
                can_generate=mutable and (status in ("ready", "rejected", "failed")
                                         or (expired_basis and row.get("status") == "pending" and _intact(state, req, rev, row))),
                can_review=mutable and actor.role == "owner" and status == "pending",
                required=_required(rev, row, criteria, error), reason=reason, model=models.QWEN_ID,
                discovery=assistance_memory.discovery(db, state, actor, req, rev, row.get("scan", {}))
                if status != "blocked" else [],
                clarifications=deepcopy(row.get("clarifications", [])) if status != "blocked" else [],
                cases=deepcopy(row.get("cases", [])) if status != "blocked" else [], usage=row.get("usage", {}),
                **{k: row.get(k, "") for k in ("token", "note", "reviewer", "reviewed_at", "generated_at")})


def _context(platform, db, actor, payload, *, owner=False):
    from . import business_checks, document_review
    user = maintenance.check_actor(db, actor, registered=True, owner=owner)
    state = platform.store.load(db, user.workspace)
    if not state:
        raise PlatformError("工作空间不可用", 404)
    req = entity(state["requirements"], payload.get("requirement"), "需求")
    project = state["projects"][req["project"]]
    repos = list(access.project_repositories(project))
    access.require(state, user, req["project"], repos=repos, environment="test")
    if not document_review.visible_requirement(state, user, req):
        raise PlatformError("文档不在授权范围内", 403)
    rev = req["revisions"][-1]
    if (type(payload.get("version")) is not int or payload["version"] != req["active"]
            or payload["version"] != rev["number"] or _started(state, req, rev)):
        raise PlatformError("仅可在已确认且尚未交付的最新需求版本核对验收用例。")
    criteria, error = _inputs(state, req, rev)
    if not criteria:
        raise PlatformError(error or "当前版本缺少可用的验收条款，请核对验收段落。")
    if adapter(rev["source"]) is examples and business_checks.compile_plan(req, rev, repos):
        raise PlatformError("此版本已有固定业务验收方案，不能覆盖。")
    return state, user, req, rev, repos


def _save(platform, db, state, req, rev, row):
    row["token"] = _seal(row)
    state.setdefault(LEDGER, {})[_key(req, rev)] = row
    platform.store.save(db, state["workspace"], state)


def _model(platform, workspace):
    model = development.default_model(platform.models, workspace)
    if (not model or model.get("id") != models.QWEN_ID or model.get("runtime") != "managed-qwen"
            or model.get("model") != models.QWEN_MODEL):
        raise PlatformError(UNAVAILABLE, 503)
    return deepcopy(model)


def generate(platform, actor, payload):
    from . import ambiguity_context
    if set(payload) != {"requirement", "version"}:
        raise PlatformError("生成验收仅接受需求编号和版本。", 400)
    with platform.store.transaction() as db:
        state, user, req, rev, repos = _context(platform, db, actor, payload)
        prior = _row(state, req, rev) or {}
        if prior and (not _intact(state, req, rev, prior) or prior["status"] == "approved"):
            raise PlatformError("已批准或已失效的用例不能覆盖，请创建新需求版本。")
        if prior.get("status") == "generating" and not _expired(prior):
            raise PlatformError("本版用例正在生成，请勿重复提交。")
        if prior.get("status") == "pending" and not _stale_scan(db, state, req, rev, prior):
            raise PlatformError("请先复核或退回当前用例，再重新生成。")
        subject = access.subject(db, state, user, req["project"])
        scan = None
        link = state.get("document_links", {}).get(_key(req, rev)) or {}
        if ambiguity.needed(rev["source"], link):
            context = ambiguity_context.collect(platform, db, state, user, req, rev, repos)
            context.extend(ambiguity.checked_times(rev["source"], link))
            context.extend(assistance_memory.citations(db, state, user, req, rev))
            scan = dict(scope=ambiguity_context.scope(state, req, rev), context=context,
                        decision_target=[req["id"], rev["number"]])
        attempt = dict(status="generating", scope=_scope(state, req, rev), job=uuid4().hex,
                       until=time()+300, generator=user.identity)
        if prior.get("decision") == "reject":
            attempt["previous_review"] = {k: prior[k] for k in ("note", "reviewer", "reviewed_at", "token")}
        _save(platform, db, state, req, rev, attempt)
        key = _key(req, rev)
        source = rev["source"]

    def verify(db):
        current, member, requirement, revision, _ = _context(platform, db, actor, payload)
        if (attempt != _row(current, requirement, revision) or _expired(attempt)
                or not _intact(current, requirement, revision, attempt)
                or subject != access.subject(db, current, member, requirement["project"])
                or (scan is not None and (
                    scan["scope"] != ambiguity_context.scope(current, requirement, revision)
                    or not assistance_memory.current(db, current, requirement["project"], scan)))
                or _model(platform, actor.workspace) != model):
            raise PlatformError(STALE)
        return current, member, requirement, revision

    @contextmanager
    def authorize():
        with platform.store.transaction() as db:
            verify(db)
            yield

    try:
        model = _model(platform, actor.workspace)
        engine = adapter(source)
        cases, usage = engine.generate(model, source, repos, authorize)
        cases = engine.validate(source, repos, cases)
        questions, matching_usage = assistance_cases.generate(model, source, authorize)
        if scan is not None:
            scan.update(ambiguity.generate(model, source, authorize, scan["context"], questions))
            questions = sorted(questions+scan["questions"], key=assistance_cases._order)
        with platform.store.transaction() as db:
            state, user, req, rev = verify(db)
            candidate = dict(attempt, status="pending", generated_at=now(), cases=cases, usage=usage)
            candidate.pop("until")
            if scan is not None:
                candidate["scan"] = scan
            if assistance_cases.declared(source) or scan is not None:
                candidate["question_format"] = "role-routed/v1"
            if questions:
                candidate.update(clarifications=questions, matching_usage=matching_usage)
            activity(state, "业务验收用例待复核", f"v{rev['number']} · {len(cases)} 项", req["id"], actor=user)
            _save(platform, db, state, req, rev, candidate)
            return view(state, user, req, rev, db=db)
    except Exception as error:
        with platform.store.transaction() as db:
            state = platform.store.load(db, actor.workspace)
            if state and state.get(LEDGER, {}).get(key) == attempt:
                failed = dict(attempt, status="failed", reason="未取得完整有效的本机用例，请核对授权、条款和模型后重试。")
                failed.pop("until")
                _save(platform, db, state, req, rev, failed)
        if isinstance(error, PlatformError):
            raise
        raise PlatformError(UNAVAILABLE, 503) from None


def review(platform, actor, payload):
    if not {"requirement", "version", "token", "decision"} <= payload.keys() <= {
            "requirement", "version", "token", "decision", "note", "cases"}:
        raise PlatformError("请复核原用例与需求版本。", 400)
    decision, note = payload["decision"], payload.get("note", "")
    if (decision not in ("approve", "reject") or not isinstance(note, str) or len(note) > 500
            or "\0" in note or (decision == "reject" and not note.strip())):
        raise PlatformError("请选择通过或退回。退回需填写原因，最多 500 字。", 400)
    with platform.store.transaction() as db:
        state, user, req, rev, repos = _context(platform, db, actor, payload, owner=True)
        prior = _row(state, req, rev) or {}
        if (prior.get("status") != "pending" or not _intact(state, req, rev, prior)
                or prior["token"] != payload["token"]):
            raise PlatformError(STALE)
        cases = prior["cases"]
        if decision == "approve":
            engine = adapter(rev["source"])
            _questions(state, req, rev, prior)
            if "scan" in prior and not assistance_memory.current(db, state, req["project"], prior["scan"]):
                raise PlatformError(STALE)
            submitted = payload.get("cases", cases)
            if engine in (transaction_cases, spring_cases) and _hash(submitted) != _hash(cases):
                raise PlatformError("事务边界须整组复核，修改请退回并重新生成。", 409)
            cases = engine.validate(rev["source"], repos, submitted)
        reviewed = dict(prior, cases=deepcopy(cases), candidate=prior["cases"], candidate_token=prior["token"],
                        reviewer=user.name, reviewer_id=user.identity, reviewed_at=now(), note=note.strip(),
                        decision=decision, status="approved" if decision == "approve" else "rejected")
        if decision == "approve" and (prior.get("clarifications") or "scan" in prior):
            reviewed["review_authority"] = access.subject(db, state, user, req["project"])
        label = "已复核业务验收用例" if decision == "approve" else "业务验收用例已退回"
        activity(state, label, f"v{rev['number']} · {len(cases)} 项", req["id"], actor=user)
        _save(platform, db, state, req, rev, reviewed)
        return view(state, user, req, rev, db=db)
