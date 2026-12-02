"""Review, publish and reuse project-scoped knowledge from confirmed delivery friction."""

import re
from hashlib import sha256
from time import monotonic
from unicodedata import normalize
from uuid import uuid4

from . import access, delivery_trace, improvement_events
from .domain import PlatformError, now, text
from .git_workspace import GitWorkspace


PROPOSE = "propose_delivery_knowledge"
EVALUATE = "evaluate_delivery_knowledge"
APPROVE = "approve_delivery_knowledge"
REJECT = "reject_delivery_knowledge"
ROLLBACK = "rollback_delivery_knowledge"
EDITOR_ACTIONS = {PROPOSE, EVALUATE}
OWNER_ACTIONS = {APPROVE, REJECT, ROLLBACK}
ACTIONS = EDITOR_ACTIONS | OWNER_ACTIONS
CATEGORIES = {
    "product_decision": "产品决策",
    "technical_decision": "技术决策",
    "project_standard": "项目规范",
    "module_knowledge": "模块知识",
    "general_knowledge": "通用知识",
}
ELIGIBLE = {"knowledge_missing", "knowledge_outdated"}
MAX_REFERENCES = 3


def literal_text(value):
    return isinstance(value, str) and value.isprintable() and re.fullmatch(r"""[^'"\\`]{1,240}""", value) is not None


def requested_literal(source):
    anchor = re.search(r"(?:replace only this exact string|仅替换以下原文)\s*[:：]\s*`([^`]+)`",
                       source, flags=re.IGNORECASE)
    return anchor.group(1) if anchor else None


def _normalized(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def _contains(source, phrase):
    return _normalized(phrase) in _normalized(source)


def _actor(actor):
    return {"id": actor.identity, "name": actor.name}


def _ledger(state, run):
    project = access.project_for_run(state, run)
    return state.get("delivery_knowledge", {}).get(project, {"candidates": {}, "topics": {}})


def _review(state, run, candidate):
    decisions = state.get("delivery_friction_reviews", {}).get(run["key"], {}).get(candidate)
    return decisions[-1] if decisions else None


def _eligible(review):
    return bool(review and review["status"] == "confirmed" and review["classification"] in ELIGIBLE)


def _topic(repos, title):
    return sha256("\0".join([*repos, _normalized(title)]).encode()).hexdigest()


def _active(ledger, topic):
    return ledger["candidates"].get(ledger["topics"].get(topic, {}).get("active"))


def _asset(item):
    return {"id": item["id"], "topic": item["topic"], "version": item["version"],
            "category": item["category"], "title": item["title"], "trigger": item["trigger"],
            "rule": item["rule"], "boundary": item["boundary"], "replace_exact": item.get("replace_exact", ""),
            "literal_source_sha256": item["evaluations"][-1]["source_sha256"] if item.get("replace_exact") else None}


def _matches(item, source):
    return _contains(source, item["trigger"])


def _same_rule(left, right):
    keys = ("trigger", "rule", "boundary")
    return (all(_normalized(left[key]) == _normalized(right[key]) for key in keys)
            and left.get("replace_exact", "") == right.get("replace_exact", ""))


def _source(state, run, kind, identifier):
    if kind == "pr_review":
        return improvement_events.knowledge_source(state, run, identifier)
    review = _review(state, run, identifier)
    if _eligible(review):
        return {"revision": review["revision"], "evidence": review["evidence"]}
    return None


def _still_supported(state, run, item):
    source = item["source"]
    current = _source(state, run, source.get("kind", "friction"), source["candidate"])
    return bool(current and current["revision"] == source["review_revision"])


def _reusable(state, item):
    if not item:
        return False
    source = item["source"]
    if source.get("kind") != "pr_review":
        return True
    original = state["runs"].get(source["run"])
    return bool(original and _still_supported(state, original, item))


def _require_current(state, run, ledger, item):
    if not _still_supported(state, run, item):
        raise PlatformError("知识来源已变化，请根据最新结论重提知识候选", 409)
    if (_active(ledger, item["topic"]) or {}).get("id") != item["baseline"]:
        raise PlatformError("同主题的生效版本已变化，请根据当前版本重提候选", 409)


def propose(state, run, actor, payload, tracked):
    origin = text(payload, "candidate", 80)
    kind = payload.get("source_kind", "friction")
    if kind not in ("friction", "pr_review"):
        raise PlatformError("知识来源类型无效", 400)
    review = _source(state, run, kind, origin)
    if not review:
        raise PlatformError("所选记录没有当前有效的知识来源", 404)
    if type(payload.get("revision")) is not int or payload["revision"] != review["revision"]:
        raise PlatformError("知识来源版本已变化，请刷新后重试", 409)
    category = text(payload, "category", 32)
    if category not in CATEGORIES:
        raise PlatformError("请选择知识目录", 400)
    fields = {key: text(payload, key, limit) for key, limit in (
        ("title", 70), ("trigger", 100), ("rule", 600), ("rationale", 400),
        ("boundary", 240), ("reusable", 240),
    )}
    if any(len(value.splitlines()) != 1 or not value.isprintable() for value in fields.values()):
        raise PlatformError("知识字段使用单行可见文本", 400)
    if len(_normalized(fields["trigger"])) < 2:
        raise PlatformError("匹配短语至少需要两个有效字符", 400)
    alternative = ""
    if category in {"product_decision", "technical_decision"}:
        alternative = text(payload, "alternative", 300)
        if not alternative.isprintable():
            raise PlatformError("备选方案使用单行可见文本", 400)
    exact = payload.get("replace_exact", "")
    if not isinstance(exact, str) or exact and not all(map(literal_text, (exact, fields["rule"]))):
        raise PlatformError("逐字替换的原文与规则须为 240 字以内的单行字符串，且不含引号或反斜线", 400)
    fields.update(category=category, alternative=alternative, replace_exact=exact)
    project = access.project_for_run(state, run)
    repos = sorted(access.repositories(run))
    topic = _topic(repos, fields["title"])
    ledger = state.setdefault("delivery_knowledge", {}).setdefault(project, {"candidates": {}, "topics": {}})
    baseline = _active(ledger, topic)
    baseline_id = baseline["id"] if baseline else None
    for prior in ledger["candidates"].values():
        source = prior["source"]
        if (source["run"], source.get("kind", "friction"), source["candidate"], source["review_revision"]) != (
                run["key"], kind, origin, review["revision"]):
            continue
        if (prior["status"] in {"submitted", "merged"} and prior["baseline"] == baseline_id
                and prior["author"]["id"] == actor.identity
                and all(prior.get(key, "") == value for key, value in fields.items())):
            return prior
    for prior in ledger["candidates"].values():
        if prior["status"] not in {"submitted", "approved"} or prior["repos"] != repos or prior["topic"] == topic:
            continue
        if prior["status"] == "approved":
            if _active(ledger, prior["topic"]) != prior or not _reusable(state, prior):
                continue
        elif not _still_supported(state, state["runs"][prior["source"]["run"]], prior):
            continue
        if _same_rule(prior, fields):
            raise PlatformError("同一范围已有相同规则，请沿用该条目的标题合并证据", 409)

    git = []
    for task in run["tasks"]:
        binding = tracked._repository(state["workspace"], task["repo"])
        tracked.require_source(binding, task)
        scanned = GitWorkspace.git(binding.path, "grep", "-q", "-I", "-F", "-e", fields["rule"],
                                   task["base"], check=False, local_only=True)
        if scanned.returncode == 0:
            raise PlatformError("固定 Git 基线已包含这段原文，请引用现有代码或文档", 409)
        if scanned.returncode != 1:
            raise PlatformError("无法完成固定 Git 基线的重复检查", 502)
        git.append({"repo": task["repo"], "base": task["base"]})
    status = "merged" if _reusable(state, baseline) and _same_rule(baseline, fields) else "submitted"
    item = {**fields, "id": "KN-" + uuid4().hex, "topic": topic, "repos": repos,
            "baseline": baseline_id, "status": status, "author": _actor(actor), "at": now(),
            "source": {"run": run["key"], "requirement": run["requirement"], "version": run["version"],
                       "candidate": origin, "review_revision": review["revision"], "evidence": review["evidence"],
                       "git": git, **({"kind": kind, "pr": review["pr"]} if kind == "pr_review" else {})},
            "evaluations": []}
    if status == "merged":
        item["merged_into"] = baseline_id
    ledger["candidates"][item["id"]] = item
    return item


def _revision(requirement, version):
    if type(version) is not int:
        raise PlatformError("请选择已确认的需求版本", 400)
    rev = next((row for row in requirement["revisions"]
                if row["number"] == version and row["status"] == "confirmed"), None)
    if rev is None:
        raise PlatformError("需求版本不存在或尚未确认", 404)
    return rev


def evaluate(state, run, actor, payload, ledger, item):
    if item["status"] != "submitted":
        raise PlatformError("只有待审候选可以进行独立校验", 409)
    if actor.identity == item["author"]["id"]:
        raise PlatformError("提交人不能为自己的知识候选做独立校验", 403)
    _require_current(state, run, ledger, item)
    req_id = text(payload, "requirement", 64)
    requirement = state["requirements"].get(req_id)
    if not requirement or requirement["project"] != access.project_for_run(state, run):
        raise PlatformError("评测需求不存在或超出当前项目范围", 404)
    if req_id == run["requirement"]:
        raise PlatformError("独立校验须使用项目内另一条已确认需求", 400)
    rev = _revision(requirement, payload.get("version"))
    target = state["runs"].get(f"{req_id.lower()}-v{rev['number']}")
    repos = access.repositories(target) if target else access.project_repositories(state["projects"][requirement["project"]])
    if sorted(repos) != item["repos"]:
        raise PlatformError("评测交付与知识候选的仓库范围不同", 400)
    excerpt = text(payload, "excerpt", 240)
    expected = text(payload, "expected_rule", 600)
    basis = text(payload, "basis", 400)
    negative = text(payload, "negative", 240)
    if len(_normalized(excerpt)) < 4 or not _contains(rev["source"], excerpt):
        raise PlatformError("请使用至少四字的独立需求原文摘录", 400)
    if any(not value.isprintable() for value in (excerpt, expected, basis, negative)):
        raise PlatformError("独立校验使用单行可见文本", 400)
    if _contains(rev["source"], negative):
        raise PlatformError("反例须来自适用范围之外", 400)
    if item["evaluations"]:
        previous = item["evaluations"][-1]
        if (previous["actor"]["id"], previous["requirement"], previous["version"],
                previous["excerpt"], previous["negative"], previous.get("expected_rule"), previous.get("basis")) == (
                actor.identity, req_id, rev["number"], excerpt, negative, expected, basis):
            return previous

    started = monotonic()
    baseline = _active(ledger, item["topic"])
    pairs = (("baseline", baseline if _reusable(state, baseline) else None), ("candidate", item))
    comparison = {label: bool(asset and _matches(asset, rev["source"])
                              and (asset["rule"] == expected and asset["replace_exact"] == requested_literal(rev["source"])
                                   if asset.get("replace_exact") else _normalized(asset["rule"]) == _normalized(expected)))
                  for label, asset in pairs}
    negatives = {label: bool(asset and _matches(asset, negative)) for label, asset in pairs}
    improved = not comparison["baseline"] or negatives["baseline"]
    passed = comparison["candidate"] and not negatives["candidate"] and improved
    proof = {"actor": _actor(actor), "requirement": req_id, "version": rev["number"],
             "source_sha256": sha256(rev["source"].encode()).hexdigest(), "excerpt": excerpt, "negative": negative,
             "expected_rule": expected, "basis": basis,
             "comparison": comparison, "unexpected_match": negatives["candidate"],
             "negative_matches": negatives, "checks": 2,
             "passed": passed, "at": now(), "elapsed_ms": round((monotonic() - started) * 1000, 3)}
    item["evaluations"].append(proof)
    return proof


def _decide(state, run, actor, payload, ledger, item, action):
    if action == REJECT:
        reason = text(payload, "reason", 400)
        if not reason.isprintable():
            raise PlatformError("驳回说明使用单行可见文本", 400)
        if item["status"] == "rejected" and item["decision"]["reason"] == reason:
            return item
        if item["status"] != "submitted":
            raise PlatformError("只有待审候选可以驳回", 409)
        item.update(status="rejected", decision={"actor": _actor(actor), "at": now(), "reason": reason})
        return item
    if action == APPROVE:
        if item["status"] == "approved":
            if item["source"].get("kind") == "pr_review" and (
                    _active(ledger, item["topic"]) != item or not _reusable(state, item)):
                raise PlatformError("该版本当前已暂停引用或已停用", 409)
            return item
        if item["status"] != "submitted":
            raise PlatformError("该知识候选已结束", 409)
        _require_current(state, run, ledger, item)
        if not item["evaluations"] or not item["evaluations"][-1].get("expected_rule") or not item["evaluations"][-1]["passed"]:
            raise PlatformError("生效前须通过最近一次独立校验", 409)
        topic = ledger["topics"].setdefault(item["topic"], {"active": None, "versions": [], "changes": []})
        topic["versions"].append(item["id"])
        item.update(status="approved", version=len(topic["versions"]),
                    decision={"actor": _actor(actor), "at": now()})
        previous, topic["active"] = topic["active"], item["id"]
    else:
        topic = ledger["topics"].get(item["topic"])
        if not topic or item["status"] != "approved" or topic["active"] != item["id"]:
            if topic and topic["changes"] and topic["changes"][-1]["action"] == ROLLBACK and (
                    topic["changes"][-1]["from"] == item["id"]):
                return item
            raise PlatformError("只能回退当前生效版本", 409)
        previous, topic["active"] = item["id"], item["baseline"]
    topic["changes"].append({"action": action, "from": previous, "to": topic["active"], "at": now(),
                             "actor": _actor(actor)})
    return item


def apply(state, run, actor, action, payload, tracked):
    if action == PROPOSE:
        return propose(state, run, actor, payload, tracked)
    ledger = _ledger(state, run)
    item = ledger["candidates"].get(text(payload, "knowledge", 40))
    if not item or item["source"]["run"] != run["key"]:
        raise PlatformError("知识候选不存在或超出当前交付范围", 404)
    if action == EVALUATE:
        return evaluate(state, run, actor, payload, ledger, item)
    result = _decide(state, run, actor, payload, ledger, item, action)
    if action == ROLLBACK:
        fallback = _active(ledger, item["topic"])
        if fallback and not _reusable(state, fallback):
            improvement_events.reopen_knowledge_recheck(state, fallback)
    return result


def freeze(state, run):
    ledger = _ledger(state, run)
    requirement = state["requirements"][run["requirement"]]
    source = _revision(requirement, run["version"])["source"]
    refs = []
    repos = sorted(access.repositories(run))
    for topic in ledger["topics"].values():
        item = ledger["candidates"].get(topic["active"])
        if (_reusable(state, item) and item["repos"] == repos
                and (item["source"]["requirement"] != run["requirement"]
                     or item["source"]["version"] < run["version"])
                and _matches(item, source)):
            refs.append(_asset(item))
    return refs[:MAX_REFERENCES]


def _effect(state, item):
    matches = [run for run in state["runs"].values()
               if any(ref["id"] == item["id"] for ref in run.get("knowledge_snapshot", ()))]
    receipts = []
    for run in matches:
        evidence = delivery_trace.evidence(state, run)
        commits = {task["repo"]: (task.get("change") or {}).get("commit") for task in run["tasks"]}
        group = (run.get("commit_group") or {}).get("id")
        validation = [row for row in evidence.values() if row["kind"] == "check"
                      and row["stage"] == "test" and type(row["passed"]) is bool and all(commits.values())
                      and row["commits"] == commits and row["group"] == group]
        sent = [row["id"] for row in evidence.values() if row["kind"] == "model"
                and {"id": item["id"], "version": item["version"]} in row.get("knowledge_versions", ())]
        reviews = state.get("delivery_friction_reviews", {}).get(run["key"], {})
        recurred = sum(history[-1].get("knowledge") == item["id"] for history in reviews.values() if history)
        receipts.append({"run": run["key"], "requirement": run["requirement"], "version": run["version"],
                         "verified": validation[-1]["passed"] if validation else None,
                         "validation": validation[-1]["id"] if validation else None,
                         "model_receipts": sent, "recurrences": recurred})
    return {"deliveries": len(matches), "observed": sum(row["verified"] is not None for row in receipts),
            "passed": sum(row["verified"] is True for row in receipts),
            "with_model_receipt": sum(bool(row["model_receipts"]) for row in receipts),
            "confirmed_recurrences": sum(row["recurrences"] for row in receipts),
            "deliveries_with_recurrence": sum(bool(row["recurrences"]) for row in receipts),
            "recent": receipts[-10:]}


def public(state, run):
    ledger = _ledger(state, run)
    candidates = []
    for item in ledger["candidates"].values():
        if item["source"]["run"] != run["key"]:
            continue
        topic = ledger["topics"].get(item["topic"], {})
        supported = _still_supported(state, run, item)
        active = topic.get("active") == item["id"]
        candidates.append({**item, "active": active, "source_status": "current" if supported else "changed",
                           "reusable_version": active and _reusable(state, item),
                           "usable": item["status"] == "submitted" and supported
                           and topic.get("active") == item["baseline"],
                           "history": [decision for decision in topic.get("changes", ())
                                       if item["id"] in {decision["from"], decision["to"]}][-10:],
                           "effect": _effect(state, item) if item["status"] == "approved" else None})
    project = access.project_for_run(state, run)
    targets = [{"id": req["id"], "title": req["title"], "version": rev["number"]}
               for req in state["requirements"].values() if req["project"] == project and req["id"] != run["requirement"]
               for rev in req["revisions"] if rev["status"] == "confirmed"]
    events = (improvement_events._board(state, run) or {}).get("events", {})
    pr_sources = {identifier: source for identifier in events
                  if (source := improvement_events.knowledge_source(state, run, identifier))}
    return {"candidates": candidates[-60:], "truncated": len(candidates) > 60,
            "categories": CATEGORIES, "targets": targets, "pr_sources": pr_sources,
            "snapshot": run.get("knowledge_snapshot", [])}
