"""Connect an immutable document, local analysis and peer review to a requirement."""
from contextlib import contextmanager
from hashlib import sha256
import json
from uuid import uuid4

from . import access, document_blocks, document_catalog, document_decisions, documents, maintenance
from .domain import CASE_V2, PlatformError, activity, now, seed, text

ANALYZE = "analyze_document"
APPROVE = "approve_document"
TRANSFER = "transfer_document"
CHECK = "review_document_suggestions"
ACTIONS = {ANALYZE, APPROVE, TRANSFER, CHECK}


def initialize(store):
    with store.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS document_analyses (
            workspace TEXT, document TEXT, version INTEGER, digest TEXT, result TEXT, scope TEXT,
            requested_by TEXT, created TEXT, PRIMARY KEY(workspace,document,version))""")
        db.execute("""CREATE TABLE IF NOT EXISTS document_approvals (
            workspace TEXT, document TEXT, version INTEGER, digest TEXT, comments INTEGER,
            reviewer TEXT, approved TEXT, receipt TEXT PRIMARY KEY)""")
        db.execute("""CREATE INDEX IF NOT EXISTS approvals_by_version
                      ON document_approvals(workspace, document, version, digest, comments)""")


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _key(actor, doc):
    return actor.workspace, doc["id"], doc["version"]


def _scope(state, doc):
    return list(access.project_repositories(state["projects"][doc["project"]]))


def _latest_approval(db, key, digest, comments):
    return db.execute("""SELECT reviewer,approved,receipt FROM document_approvals
        WHERE workspace=? AND document=? AND version=? AND digest=? AND comments=?
        ORDER BY rowid DESC LIMIT 1""", (*key, digest, comments)).fetchone()


def _linked(state, doc, *, exact):
    links = state.get("document_links", {})
    candidates = [row for row in links.values() if row["document"] == doc["id"]
                  and (not exact or row["version"] == doc["version"])]
    return max(candidates, key=lambda row: row["number"], default=None)


def view(db, state, actor, doc):
    """Called on open and poll. Both projections must use the current caller's grants."""
    key = _key(actor, doc)
    row = db.execute("""SELECT result,digest,scope FROM document_analyses
                        WHERE workspace=? AND document=? AND version=?""", key).fetchone()
    result, digest, scope = (json.loads(row[0]), row[1], json.loads(row[2])) if row else (None, None, None)
    linked = _linked(state, doc, exact=True)
    target = None
    if linked:
        req = state["requirements"][linked["requirement"]]
        number = linked["number"]
        target = {"requirement": req["id"], "version": number, "status": req["revisions"][number-1]["status"]}
    approval = _latest_approval(db, key, digest, doc["comment_revision"]) if row else None
    live = doc["latest"] == doc["version"]
    frozen = target is not None and target["status"] == "confirmed"
    authorized = actor.role in {"owner", "editor"} and live and not frozen
    matches = scope == _scope(state, doc)
    pending = any(not thread["resolved"] for thread in doc["comments"])
    current = bool(approval and matches and not pending and access.execution_allowed(
        db, state, json.loads(approval[0]), doc["project"], repos=scope))
    unique = doc["author_id"] != actor.identity
    approved_by = json.loads(approval[0])["name"] if current else None
    approved_at = approval[1] if current else None
    transferred = bool(linked and current and linked["confirmation"] == approval[2])
    if frozen:
        approved_by, approved_at = linked["approved_by"], linked["approved_at"]
        reason = "已确认的需求保留转入时的评审记录。"
    elif not live:
        reason = "历史版本只供查阅，请在最新版本继续评审。"
    elif not authorized:
        reason = "当前为只读模式。"
    elif not result or not matches:
        reason = "本机 Qwen 将分析当前版本的正文和项目仓库名。" if not result else "仓库范围已变化，请重新分析。"
    elif pending:
        reason = "请先处理所有未解决的评论。"
    elif transferred:
        reason = "已转入需求草稿，请核对原文并确认。"
    elif current:
        reason = "评审已通过，可转入需求草稿。"
    elif not unique:
        reason = "请由另一位有编辑权限的成员评审本版。"
    else:
        reason = "请核对文档、分析建议和评论，确认已处理所有疑问。"
    return {"analysis": result, "digest": digest, "approved_by": approved_by, "approved_at": approved_at,
            "can_analyze": authorized and not current, "can_approve": bool(authorized and unique and matches
                and not current and not pending), "can_transfer": authorized and current and not transferred,
            "reason": reason, "target": target}


def _load(platform, db, actor, payload):
    actor = maintenance.check_actor(db, actor, registered=True)
    state = platform.store.load(db, actor.workspace) or seed(actor.workspace)
    doc = documents._read(db, state, actor, payload["document"])
    if "edit_token" in payload:
        from .document_library import check_token
        check_token(db, state, actor, doc, payload)
    if doc["version"] != payload["version"]:
        raise PlatformError("文档已更新，请打开最新版本重新核对")
    return actor, state, doc


def _analyze(platform, actor, payload):
    from . import document_analysis

    with platform.store.transaction(write=False) as db:
        current, state, doc = _load(platform, db, actor, payload)
        if not doc["review"]["can_analyze"]:
            raise PlatformError("已通过评审，请在新版本发起分析")
        _source(doc)  # Reject a draft that cannot fit the requirement before spending local inference time.
        subject = access.subject(db, state, current, doc["project"])
        scope = _scope(state, doc)
        # Comments, prior analyses, credentials and other document versions never enter the model input.
        content = {k: doc[k] for k in ("title", "blocks")}
        key = _key(current, doc)
        previous = doc["review"]["digest"]

    def check(db):
        user, state, item = _load(platform, db, actor, payload)
        if subject != access.subject(db, state, user, item["project"]) or scope != _scope(state, item):
            raise PlatformError("分析授权或项目范围已经变化", 403)
        if (item["review"]["digest"] != previous or not item["review"]["can_analyze"]
                or any(item[k] != v for k, v in content.items())):
            raise PlatformError("文档或评审已变化，请重新打开")
        return user, state

    @contextmanager
    def authorize():
        # model_transport holds this guard for request submission, never during inference.
        with platform.store.transaction() as db:
            check(db)
            yield

    result = document_analysis.analyze(platform, actor.workspace, content, scope, authorize)
    if not isinstance(result, dict) or result.get("model") != "local-qwen":
        raise PlatformError("未收到有效的本机 Qwen 分析结果", 502)
    digest = _hash([key, content, scope, result])
    with platform.store.transaction() as db:
        current, state = check(db)
        db.execute("""INSERT OR REPLACE INTO document_analyses
                      VALUES(?,?,?,?,?,?,?,?)""", (*key, digest, json.dumps(result), json.dumps(scope),
                                                    current.identity, now()))
        return documents._read(db, state, current, doc["id"])


def _source(doc, *, sample=False):
    """Serialize block structure once, keeping exact source line ranges for design suggestions."""
    blocks, spans = [], {}
    line = 1
    ordered = 0
    for i, block in enumerate(doc["blocks"], 1):
        kind, body = block["type"], document_blocks.description(block)
        # The built-in exercise keeps a fixed textual fixture. Its embedded blocks stay
        # in the approved snapshot, never relabel an attachment as a fixture line.
        if sample and kind in {"drawing", "image", "table"}:
            continue
        # Match the analyzer's content lines, excluding synthetic fences and trailing separators.
        start = line + int(kind == "code")
        spans[i] = (start, start + max(0, len(body.splitlines()) - 1))
        ordered = ordered + 1 if kind == "ordered" else 0
        if kind == "quote":
            body = "> " + body.replace("\n", "\n> ")
        elif kind == "code":
            fence = "\x60" * 3
            while fence in body:
                fence += "\x60"
            body = fence + "\n" + body + "\n" + fence
        else:
            prefixes = {"heading1": "# ", "heading2": "## ", "heading3": "### ", "bullet": "- ",
                        "ordered": f"{ordered}. ", "todo": "- [x] " if block.get("checked") else "- [ ] "}
            body = prefixes.get(kind, "") + body
        line += len((body+"\n").splitlines())
        blocks.append(body)
    raw = "\n".join(blocks)
    offset = len((raw[:len(raw)-len(raw.lstrip())]+"_").splitlines()) - 1
    if len(raw) > 20_000:
        raise PlatformError("转入需求的正文最多 20,000 字，请拆分后再分析", 400)
    source = text({"source": raw}, "source")
    return source, {i: (a-offset, b-offset) for i, (a, b) in spans.items()}


def _draft(platform, state, doc, source):
    previous = _linked(state, doc, exact=False)
    origin = doc.get("source")
    filename = doc["title"] + ".md"
    if not previous and not origin:
        req = platform.create_requirement(state, dict(title=doc["title"], project=doc["project"], source=source))
        req["revisions"][0]["filename"] = filename
        return req, req["revisions"][0]
    reference = previous or origin
    req = state["requirements"].get(reference["requirement"])
    if not req or req["project"] != doc["project"]:
        raise PlatformError("关联需求已不可用", 404)
    last = req["revisions"][-1]
    if last["number"] != (previous["number"] if previous else origin["version"]):
        raise PlatformError("关联需求已经修订，请核对最新需求并重新起草")
    if req.get("sample") and (source != CASE_V2 or last["number"] > 2):
        raise PlatformError("门店演练只支持预设 v2 原文。自定义内容请在业务项目中起草。")
    if last["status"] == "draft":
        if state.get("requirement_reviews", {}).get(req["id"], {}).get(str(last["number"])):
            raise PlatformError("需求草稿已有核对记录，请先处理原草稿")
        rename = previous and not origin and last["number"] == 1 and req["title"] != doc["title"]
        if last["source"] != source or rename:
            if not previous:
                raise PlatformError("已存在其他需求草稿或核对记录，请先处理原草稿")
            # An unconfirmed, unreviewed draft can be refreshed only from its own document.
            # The prior source and its approval remain accessible via document history.
            if last["number"] == 1:
                from .domain import revision
                if not origin:
                    req["title"] = doc["title"]
                last = req["revisions"][-1] = revision(1, source, filename)
            else:
                req["revisions"].pop()
                last = platform._revision(state, req, source, filename)
        return req, last
    return req, platform._revision(state, req, source, filename)


def _transfer(platform, db, state, actor, doc):
    review = doc["review"]
    origin = (doc.get("source") or {}).get("requirement")
    source, spans = _source(doc, sample=bool(state["requirements"].get(origin, {}).get("sample")))
    req, version = _draft(platform, state, doc, source)
    target = f"{req['id']}/{version['number']}"
    links = state.setdefault("document_links", {})
    if target in links and links[target]["document"] != doc["id"]:
        raise PlatformError("该需求草稿已绑定另一份评审文档")
    proof = _latest_approval(db, _key(actor, doc), review["digest"], doc["comment_revision"])
    analysis = review["analysis"]
    def located(rows):
        result = []
        for row in rows:
            span = spans.get(row["block"])
            if not span:
                result.append(dict(row, attachment=True))
                continue
            start, end = span
            if "line" in row:
                start = end = start + row["line"] - 1
            result.append(dict(row, start_line=max(1, start), end_line=max(1, end)))
        return result
    links[target] = {"document": doc["id"], "version": doc["version"], "requirement": req["id"],
                     "number": version["number"], "digest": review["digest"], "confirmation": proof[2],
                     "source_sha256": sha256(source.encode()).hexdigest(), "title": doc["title"],
                     "approved_by": review["approved_by"], "approved_at": review["approved_at"],
                     "transferred_by": actor.name, "transferred_at": now(), "model": analysis["model_name"],
                     "rules": located(analysis.get("rules", [])), "questions": located(analysis.get("questions", [])),
                     "tasks": located(analysis["tasks"]), "scenarios": located(analysis["scenarios"])}
    if analysis.get("review_protocol") == 1 and not req.get("sample"):
        links[target]["facts"] = document_decisions.facts(links[target], analysis, _scope(state, doc))
    if doc.get("catalog"):
        links[target]["filing_revision"] = doc["catalog"]["revision"]
    activity(state, "文档评审已转入需求草稿", f"{req['id']} · v{version['number']}", req["id"], actor=actor)
    platform.store.save(db, actor.workspace, state)


def _check(platform, actor, payload):
    fields = {"requirement", "version", "document_digest", "expected_revision", "decisions", "answers"}
    if (payload.keys() != fields or type(payload["version"]) is not int
            or not isinstance(payload["requirement"], str)):
        raise PlatformError("请提供当前需求版本和完整核对结果", 400)
    with platform.store.transaction() as db:
        actor = maintenance.check_actor(db, actor, registered=True)
        state = platform.store.load(db, actor.workspace) or seed(actor.workspace)
        req = state["requirements"].get(payload["requirement"])
        if not req or not accessible(state, actor, req):
            raise PlatformError("需求不存在或超出授权范围", 404)
        current = req["revisions"][-1]
        link = state.get("document_links", {}).get(f"{req['id']}/{payload['version']}")
        if not link or "facts" not in link or current["number"] != payload["version"] or current["status"] != "draft":
            raise PlatformError("请核对最新转入的需求草稿")
        _guard_source(db, state, actor, payload, link, current)
        check = document_decisions.record(db, state, actor, state["projects"][req["project"]], link, payload)
        activity(state, "文档建议已核对", f"{req['id']} · v{current['number']} · 第 {check['revision']} 次",
                 req["id"], actor=actor)
        platform.store.save(db, actor.workspace, state)
        return check


def apply(platform, actor, action, payload):
    if action == CHECK:
        return _check(platform, actor, payload)
    fields = {"document", "version"}
    if "edit_token" in payload:
        fields.add("edit_token")
    if action != ANALYZE:
        fields.update(("digest", "comment_revision"))
    if (payload.keys() != fields or type(payload["version"]) is not int or
            action != ANALYZE and type(payload["comment_revision"]) is not int):
        raise PlatformError("请使用页面当前文档、版本和评审记录", 400)
    if action == ANALYZE:
        return _analyze(platform, actor, payload)
    with platform.store.transaction() as db:
        current, state, doc = _load(platform, db, actor, payload)
        review = doc["review"]
        if (not review["analysis"] or review["digest"] != payload["digest"]
                or doc["comment_revision"] != payload["comment_revision"]):
            raise PlatformError("分析或评论发生变化，请重新核对")
        if action == APPROVE:
            if not review["can_approve"]:
                raise PlatformError(review["reason"], 403 if doc["author_id"] == current.identity else 409)
            subject = access.subject(db, state, current, doc["project"])
            db.execute("INSERT INTO document_approvals VALUES(?,?,?,?,?,?,?,?)",
                       (*_key(actor, doc), review["digest"], doc["comment_revision"],
                        json.dumps(subject), now(), uuid4().hex))
        elif review["can_transfer"]:
            _transfer(platform, db, state, current, doc)
        elif not review["target"] or not review["approved_by"]:
            raise PlatformError(review["reason"])
        return documents._read(db, state, current, doc["id"])


def guard_confirmation(db, state, actor, payload):
    key = f"{payload.get('requirement')}/{payload.get('version')}"
    link = state.get("document_links", {}).get(key)
    if not link:
        if "document_digest" in payload:
            raise PlatformError("需求评审来源已变化，请刷新")
        return
    current = state["requirements"][link["requirement"]]["revisions"][link["number"]-1]
    if current["status"] == "confirmed":
        return
    _guard_source(db, state, actor, payload, link, current)
    if "facts" in link:
        project = state["projects"][state["requirements"][link["requirement"]]["project"]]
        if (type(payload.get("check_revision")) is not int
                or payload["check_revision"] != link.get("check", {}).get("revision")
                or not document_decisions.valid(db, state, project, link)):
            raise PlatformError("文档建议未核对或核对授权已变化，请重新核对后再确认")


def _guard_source(db, state, actor, payload, link, current):
    doc = documents._read(db, state, actor, link["document"])
    review = doc["review"]
    if (link["version"] != doc["version"] or link["digest"] != review["digest"]
            or not review["approved_by"] or review["can_transfer"] or not review["target"]
            or payload.get("document_digest") != link["confirmation"]
            or sha256(current["source"].encode()).hexdigest() != link["source_sha256"]):
        raise PlatformError("文档、评论或评审授权已变化，请核对最新文档并重新转入需求")


def attachments(db, state, actor):
    visible = {}
    for key, link in state.get("document_links", {}).items():
        req = state["requirements"][link["requirement"]]
        if not accessible(state, actor, req):
            continue
        row = dict(link)
        row.pop("check_subject", None)
        if link.get("filing_revision"):
            row["catalog"] = document_catalog.filing(state, actor, link["document"], revision=link["filing_revision"])
            row["inherited_catalog"] = document_catalog.inherited_filing(state, actor, link)
        current = req["revisions"][link["number"] - 1]
        if current["status"] == "draft":
            if "check" in link and not document_decisions.valid(db, state, state["projects"][req["project"]], link):
                row["check_stale"] = True
            try:
                _guard_source(db, state, actor, {"document_digest": link["confirmation"]}, link, current)
            except PlatformError:
                row["requires_review"] = True
            else:
                if "facts" in link and not row.get("check_stale") and actor.role in {"owner", "editor"}:
                    row["facts"] = document_decisions.prior_assignments(db, state, req, link)
        visible[key] = row
    return visible


def visible_requirement(state, actor, req):
    return (not any(l["requirement"] == req["id"] for l in state.get("document_links", {}).values())
            or accessible(state, actor, req))


def accessible(state, actor, req):
    project = req["project"]
    return access.allowed(state, actor, project, repos=access.project_repositories(state["projects"][project]))
