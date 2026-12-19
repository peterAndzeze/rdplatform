"""Revision-local rule edges and feedback derived only from verified execution.

A source version identifies its own nodes. Related requirements are read-only
neighbors, never an authorization to edit their source or enlarge the job.
"""
import ast
from collections import Counter
from copy import deepcopy
from decimal import Decimal

from . import (acceptance_examples, access, business_gates, decision_ontology, document_review,
               impact_neighbors, impact_rules, java_impact, quality_gates, rule_code, team_evidence, team_memory)
from .domain import Actor, PlatformError

ROLES = tuple(team_memory.ROLES)
REVIEWS = "impact_reviews"
BINDINGS = "impact_bindings"


def _changes(req, rev):
    n = rev["number"]
    if n < 2 or n != len(req["revisions"]):
        return []
    # Bare historical declarations remain under their own conflict/ruling
    # workflow. A delivery edge needs a grounded acceptance criterion.
    return [d for d in impact_rules.changes(req["revisions"][n-2]["source"], rev["source"]) if d["criteria"]]


def pending_source(state, item, target):
    if item["kind"] not in {"decision", "output"} or item["requirement"] == target:
        return False
    req = state["requirements"].get(item["requirement"])
    return bool(req and _changes(req, req["revisions"][item["version"] - 1]))


def locations(source):
    """Definition lines, not textual guesses, from a bounded immutable Git blob."""
    try:
        module = ast.parse(source.decode("utf-8"))
    except (UnicodeError, ValueError, SyntaxError, RecursionError):
        return {}
    funcs = [node for node in module.body if isinstance(node, ast.FunctionDef)]
    counts = Counter(node.name for node in funcs)
    return {node.name:node.lineno for node in funcs if counts[node.name] == 1}


def _addresses(change, cases):
    return {(case["repo"], case["function"]) for case in cases if case["id"] in change["criteria"]}


def freeze(tracked, state, req, run):
    """Identify existing methods at delivery start. A new method has no baseline line."""
    if run["version"] < 2 or not any(
            req["project"] in p["projects"] for p in state.get("product_teams", {}).values()):
        return
    rev = req["revisions"][run["version"]-1]
    changes = _changes(req, rev)
    if binding := java_impact.freeze(tracked, state, run, rev, changes):
        state.setdefault(BINDINGS, {})[run["key"]] = binding
        return
    plan = run.get(business_gates.POLICY, {}).get("plan", {})
    if (plan.get("profile") != acceptance_examples.PROFILE or (run.get("requirement_design") or {}).get("rulings")
            or not all(t.get("managed_repo") for t in run["tasks"])):
        return
    targets = set().union(*(_addresses(d, plan["cases"]) for d in changes))
    if not targets:
        return
    anchors = []
    for task in run["tasks"]:
        repo = task["repo"]
        methods = {name for r, name in targets if r == repo}
        if not methods:
            continue
        binding = tracked.binding_for_task(state["workspace"], task)
        tracked.require_source(binding, task)
        _, src = tracked.original_file(binding, task["base"], "service.py", maximum=131072, local_only=True)
        for name, line in locations(src).items():
            if name in methods:
                anchors.append(dict(repo=repo, path="service.py", method=name, line=line, commit=task["base"]))
    if anchors:
        state.setdefault(BINDINGS, {})[run["key"]] = dict(plan=run[business_gates.POLICY]["plan_sha256"],
                                                           anchors=anchors)


def _binding(state, run):
    row = state.get(BINDINGS, {}).get(run.get("key"))
    if not row or row.get("kind") == "java" or row["plan"] != run.get(business_gates.POLICY, {}).get("plan_sha256"):
        return []
    bases = {t["repo"]:t["base"] for t in run["tasks"]}
    if all(bases.get(e["repo"]) == e["commit"] for e in row["anchors"]):
        return row["anchors"]
    return []


def _key(req, rev):
    return f"{req['id']}/{rev['number']}"


def _receipt(state, req, rev):
    return team_evidence._delivery(state, req, rev["number"],
                                   access.project_repositories(state["projects"][req["project"]]))


def _signed(db, state, req, rev, role):
    key = _key(req, rev)
    stamp = state.get(REVIEWS, {}).get(key, {}).get(role)
    records = state.get("team_outputs", {}).get(key, {}).get(role, [])
    return bool(stamp and records and stamp["digest"] == team_memory.digest(records[-1])
                and records[-1]["status"] == "shared" and records[-1]["reviewed"]
                and access.execution_allowed(db, state, stamp["authority"], req["project"],
                    repos=access.project_repositories(state["projects"][req["project"]]), environment="test"))


def java_binding(state, run):
    binding = state.get(BINDINGS, {}).get(run.get("key"), {})
    return binding if binding.get("kind") == "java" else None


def _reviewed(db, state, req, rev, role, run):
    if not _signed(db, state, req, rev, role):
        return False
    if role in team_memory.PROTECTED and java_binding(state, run):
        return state[REVIEWS][_key(req, rev)][role].get("scan") == java_impact.stamp(state, run)
    return True


def sign(db, state, actor, board, role, entry):
    """Keep authority private, separate from the visible output history."""
    if not board.get("impact") or not entry["reviewed"] or entry["status"] != "shared":
        return
    key = f"{board['requirement']}/{board['version']}"
    state.setdefault(REVIEWS, {}).setdefault(key, {})[role] = dict(
        digest=team_memory.digest(entry), authority=access.subject(db, state, actor, board["project"]))
    if board["impact"].get("java") and role in team_memory.PROTECTED:
        run = state["runs"][board["impact"]["run"]]
        state[REVIEWS][key][role]["scan"] = java_impact.stamp(state, run)


def _assertion(change):
    return ((change["condition"] + "，" if change["condition"] else "")
            + change["subject"] + "的" + change["topic"] + "为" + change["value"] + "。")


def check_product(board, fields):
    for change in (board.get("impact") or {}).get("changes", []):
        if not (change["key"].startswith("policy-") or change["key"] in {"refund", "stock", "coupon"}):
            continue
        actual = {f["key"]: f["value"] for f in impact_rules.extract(fields["rules"])}
        if actual.get(change["key"]) != change["value"]:
            raise PlatformError("产品规则需单独一行写明本版口径，请核对「" + _assertion(change) + "」", 409)


def _verified(db, state, run):
    from . import release_access
    if (not _binding(state, run) or not business_gates.passed(run)
            or not business_gates.valid_policy(state, run) or not quality_gates.deployment_passed(run)
            or rule_code.blocks_completion(db, state, run)
            or not release_access.delivery_authorized(db, state, run)):
        return
    return rule_code._proof(state, run)


def _closed(db, state, req, rev, product):
    """An edit, revoked authority or stale upstream invalidates the entire dependency chain."""
    key = _key(req, rev)
    ledger = state.get("team_outputs", {}).get(key, {})
    if not ledger or not all(_signed(db, state, req, rev, role) for role in ROLES):
        return False
    # Reuse the team's status resolver, including revoked promotions, replaced
    # citations, current signatures, receipt fingerprints and upstream revisions.
    from . import product_teams
    reviewer = state[REVIEWS][key]["qa"]["authority"]
    member = Actor(reviewer["name"], state["workspace"], reviewer["role"], reviewer["id"])
    library = product_teams._library(db, state, member, product)
    return all(library.status.get((req["id"], rev["number"], role), ("", ""))[0] == "shared"
               for role in ROLES)


def _case_rows(change, cases, results):
    addresses = _addresses(change, cases)
    return [dict(id=c["id"], repo=c["repo"], method=c["function"], status=results.get(c["id"], "pending"))
            for c in cases if (c["repo"], c["function"]) in addresses]


def _reasons(changes):
    summary = "、".join(d["subject"] + " · " + d["topic"] for d in changes)
    delta = "、".join(d["before"] + " → " + d["value"] for d in changes)
    affected = {r["requirement"] for d in changes for r in d["related"]}
    methods = sorted({c["repo"] + "/" + c["method"] for d in changes for c in d["code"]})
    cases = sorted({ac for d in changes for ac in d["criteria"]})
    return [
        (summary + f"，关联 {len(affected)} 条其他需求", "核对受影响的原文、适用范围和版本"),
        (delta, "确认新口径，核对旧规则不再适用的条件"),
        ("、".join(methods) or "等待固定基线定位实现", "核对分仓方法并按新规则修复，保留无关行为"),
        ("、".join(cases) or "缺少可定位的验收编号", "核对临界值两侧，复验同一组提交"),
    ]


def _managed(state, db, run, changes):
    anchors = _binding(state, run)
    plan = run.get(business_gates.POLICY, {}).get("plan", {})
    cases = plan.get("cases", []) if plan.get("profile") == acceptance_examples.PROFILE else []
    history = run.get(business_gates.RECEIPTS, [])
    group = (run.get("commit_group") or {}).get("id", "")
    proof = _verified(db, state, run)
    results = {}
    passed = 0
    if history and history[-1]["group"] == group:
        passed = sum(r["passed"] is True for r in history[-1]["results"])
        for case in history[-1]["results"]:
            if not case["passed"]:
                results[case["id"]] = "failed"
            elif proof:
                results[case["id"]] = "passed"
    for change in changes:
        methods = _addresses(change, cases)
        change.update(cases=_case_rows(change, cases, results),
                      code=[a for a in anchors if (a["repo"], a["method"]) in methods])
    return plan, cases, history, proof, results, passed


def _adopted(req, rev, conflicts):
    if any(not c["decision"] for c in conflicts):
        return []
    rejected = {line for c in conflicts if c["decision"]["choice"] == "old" for line in c["lines"]}
    return [c for c in _changes(req, rev) if c["line"] not in rejected]


def preview(db, state, actor, req, rev, stages, conflicts, *, implementation=None, all_conflicts=None):
    if not access.allowed(state, actor, req["project"], environment="test"):
        return
    changes = _adopted(req, rev, conflicts)
    if not changes:
        return
    related, pins = impact_neighbors.related(db, state, actor, req, changes, conflicts=all_conflicts)
    for change in changes:
        change["related"] = related[change["key"]]
    run = _receipt(state, req, rev)
    group = (run.get("commit_group") or {}).get("id", "")
    java = java_binding(state, run)
    if java:
        feedback = java_impact.describe(db, state, run, java, rev, changes, implementation)
        if implementation and implementation["status"] == "verified" and not feedback["verified"]:
            implementation.update(status="stale", group="", commits=[], corrections=[], tasks=[],
                                  blocked="提交组或岗位授权已变化，请重新核对交付依据")
            if implementation["runtime"]:
                implementation["runtime"]["candidate_static"] = []
        pins.append(java_impact.stamp(state, run))
    else:
        plan, cases, history, proof, results, passed = _managed(state, db, run, changes)
    roles = []
    waiting = ""
    for stage, (reason, action) in zip(stages, _reasons(changes), strict=True):
        role = stage["role"]
        if role == "product":
            rules = stage["suggestions"]["rules"]
            lines = [_assertion(c) for c in changes if c["key"].startswith("policy-")]
            stage["suggestions"]["rules"] = "\n".join([s for s in lines if s not in rules.splitlines()] +
                                                      ([rules] if rules else []))[:2000]
        reviewed = not waiting and stage["status"] == "shared" and _reviewed(db, state, req, rev, role, run)
        status = "reviewed" if reviewed else "blocked" if waiting or not stage["can_share"] else "pending"
        roles.append(dict(role=role, reason=reason, action=action, status=status))
        if not reviewed:
            stage["review_reason"] = stage["review_reason"] or "规则变化，" + action
            if stage["status"] == "shared":
                stage["status"] = "stale"
            if waiting:
                stage.update(can_share=False, blocked="请先复核" + waiting)
            waiting = waiting or team_memory.ROLES[role]["output"]
        stage["token"] = team_memory.digest([stage["token"], changes, roles, group, pins])
    if java:
        status = ("review" if waiting else "verified" if feedback["verified"] else "verify" if group else "repair")
        return dict(status=status, changes=changes, roles=roles, feedback=feedback, run=run["key"], java=True)
    failed = sorted(k for k,v in results.items() if v == "failed")
    repairs = sum(bool(r.get("fixed_group")) for r in (run.get("workflow") or {}).get("repairs", []))
    reusable = bool(proof and not waiting and all(_learnable(d, plan["cases"]) for d in changes))
    feedback = dict(group=group, repairs=repairs, passed=passed,
                    total=len(cases), failed=failed, reusable=reusable,
                    regressions=[r for c in changes for r in regressions(run, c)] if proof else [])
    status = ("learned" if reusable else "blocked" if failed or (history and not proof) else
              "review" if waiting else "verify" if group else "repair")
    return dict(status=status, changes=changes, roles=roles, feedback=feedback, run=run.get("key", ""))



def _learnable(change, cases):
    """Do not infer a changed threshold from a green suite that never exercised it."""
    if (not change["key"].startswith("policy-") or not change["code"] or not change["cases"]
            or any(c["status"] != "passed" for c in change["cases"])):
        return False
    old, new = (decision_ontology._NUMBER.fullmatch(change[k]) for k in ("before", "value"))
    if not old or not new or old[2] != new[2]:
        return False
    low, high = sorted((Decimal(old[1]), Decimal(new[1])))
    for address in change["code"]:
        if not any(c["id"] in change["criteria"] and (c["repo"], c["function"]) ==
                   (address["repo"], address["method"]) and len(c["args"]) == 1
                   and type(c["args"][0]) in (int, float) and low < Decimal(str(c["args"][0])) <= high
                   for c in cases):
            return False
    return True


def require_reviews(db, state, actor, run):
    """An actual change to an existing managed method requires reviewed instructions."""
    if run.get("key") not in state.get(BINDINGS, {}):
        return
    if java := java_binding(state, run):
        scan = java_impact.basis(db, state, run, java)
        if not scan:
            raise PlatformError("请先完整核对 Java 基线和跨服务调用，并裁决运行差异", 409)
    elif not _binding(state, run):
        raise PlatformError("规则对应的基线或验收方案已变化，请重新核对", 409)
    from . import product_teams
    req = state["requirements"][run["requirement"]]
    rev = req["revisions"][run["version"]-1]
    product = product_teams._assigned(state, req["project"])
    if not product:
        raise PlatformError("交付项目已失去产品关联", 409)
    board = product_teams.preview(db, state, actor, dict(requirement=req["id"], version=rev["number"]))
    graph = board.get("impact")
    if not graph or any(row["status"] != "reviewed" for row in graph["roles"]):
        raise PlatformError("业务规则影响已有方法，请先在产品团队依次复核需求、产品、研发和测试产出。", 409)
    binding = state[BINDINGS][run["key"]]
    if java:
        binding.setdefault("scan", scan)
    binding.setdefault("reviews", deepcopy(state[REVIEWS][_key(req, rev)]))
    if not authorized(db, state, run):
        raise PlatformError("原岗位复核已经失效，请重新发起交付", 409)


def require_manual_commit(db, state, actor, run):
    binding = java_binding(state, run)
    if not binding:
        return
    if not binding.get("reviews"):
        require_reviews(db, state, actor, run)
        return
    # Each registered commit changes the engineering draft. Pin the original
    # four signatures across repositories and review the complete group afterwards.
    if not authorized(db, state, run):
        raise PlatformError("交付依据或原岗位授权已变化，请重新核对", 409)


def authorized(db, state, run):
    binding = state.get(BINDINGS, {}).get(run.get("key"))
    if binding is None:
        return True
    if java_binding(state, run):
        if not binding.get("scan") or java_impact.basis(db, state, run, binding) != binding["scan"]:
            return False
    elif not _binding(state, run):
        return False
    req = state["requirements"][run["requirement"]]
    rev = req["revisions"][run["version"]-1]
    original = binding.get("reviews")
    current = state.get(REVIEWS, {}).get(_key(req, rev), {})
    if not original or not all(_signed(db, state, req, rev, role) for role in ROLES):
        return False
    if original == current:
        return True
    # New evidence requires a fresh engineering/QA review after delivery. Those
    # signatures cannot replace or revive the permissions that started a job.
    flow = run.get("workflow") or {}
    if flow.get("status") != "completed" and not (
            not flow and java_binding(state, run) and rule_code._proof(state, run)):
        return False
    return all(original.get(role) == current[role] or (role in team_memory.PROTECTED
               and role in original and access.execution_allowed(
                   db, state, original[role]["authority"], req["project"],
                   repos=access.project_repositories(state["projects"][req["project"]]), environment="test"))
               for role in ROLES)


def java_closed(db, state, run):
    from . import product_teams
    java = java_binding(state, run)
    if not java:
        return True
    req = state["requirements"][run["requirement"]]
    rev = req["revisions"][run["version"]-1]
    product = product_teams._assigned(state, req["project"])
    return bool(product and java_impact.verified(db, state, run, java)
                and all(_reviewed(db, state, req, rev, role, run) for role in team_memory.PROTECTED)
                and _closed(db, state, req, rev, product))


def citations(db, state, req, rev, actor=None):
    """Only project-local upstream versions can teach a later requirement.

    Require an explicit, reviewed assertion at the source and a verified case
    at the pinned method. Re-evaluate these edges on every authorization.
    """
    if not state.get(BINDINGS):
        return
    project = req["project"]
    product = next((p for p in state.get("product_teams", {}).values() if project in p["projects"]), None)
    if not product or (actor and not access.allowed(state, actor, project,
            repos=access.project_repositories(state["projects"][project]), environment="test")):
        return
    keys = {d["key"] for d in impact_rules.extract(rev["source"]) if d["key"].startswith("policy-")}
    if not keys:
        return
    for prior in team_memory._requests(state):
        if prior["id"] == req["id"]:
            break
        if (prior["project"] != project or prior["active"] != len(prior["revisions"])
                or (actor and not document_review.visible_requirement(state, actor, prior))):
            continue
        version = prior["revisions"][-1]
        run = _receipt(state, prior, version)
        anchors = _binding(state, run)
        if not anchors:
            continue
        changes = _changes(prior, version)
        if (not any(d["key"] in keys for d in changes) or not _closed(db, state, prior, version, product)
                or not (proof := _verified(db, state, run))):
            continue
        policy = run[business_gates.POLICY]
        receipt = run[business_gates.RECEIPTS][-1]
        results = {r["id"]:"passed" for r in receipt["results"] if r["passed"]}
        for d in changes:
            methods = _addresses(d, policy["plan"]["cases"])
            d.update(cases=_case_rows(d, policy["plan"]["cases"], results),
                     code=[a for a in anchors if (a["repo"], a["method"]) in methods])
        if not all(_learnable(d, policy["plan"]["cases"]) for d in changes):
            continue
        key = _key(prior, version)
        origin = {}
        if link := state.get("document_links", {}).get(key):
            from . import ambiguity_context
            if not (pin := ambiguity_context._document_pin(db, state, project, link)):
                continue
            origin = dict(source_key=key, document_pin=pin)
        for change in changes:
            if change["key"] not in keys:
                continue
            text = _assertion(change)
            assertion = decision_ontology.parse(text)
            if not assertion or assertion.key != change["key"] or assertion.value != change["value"]:
                continue
            checks = regressions(run, change)
            tested = " · 复测 " + "、".join(row["id"] for row in checks) if checks else ""
            token = team_memory.digest([state["workspace"], project, key, state[REVIEWS][key], checks, origin,
                                        policy["plan_sha256"], receipt["digest"], proof, change])
            yield dict(kind="memory", label=f"交付复验 · {prior['id']} v{version['number']} · {proof['group']}{tested}",
                       regressions=checks, text=text, topic=change["key"], scene=change["key"], group=proof["group"], digest=token, **origin)

def regressions(run, change):
    """Trace only an actual failed case fixed in the verified group. Never learn arbitrary logs."""
    receipts = run.get(business_gates.RECEIPTS, [])
    if len(receipts) < 2:
        return []
    fixed = receipts[-1]
    output = []
    for step in (run.get("workflow") or {}).get("repairs", []):
        if (step.get("status") != "passed" or not fixed["passed"]
                or step.get("fixed_group") != dict(id=fixed["group"], commits=fixed["commits"])):
            continue
        for failed in receipts[:-1]:
            if (failed["passed"] or failed["group"] == fixed["group"]
                    or step.get("prior_group") != dict(id=failed["group"], commits=failed["commits"])
                    or any(failed[k] != fixed[k] for k in ("plan_sha256", "script_sha256"))
                    or any(r.get("digest") != business_gates._digest({k:v for k,v in r.items() if k != "digest"})
                           for r in (failed, fixed))):
                continue
            broken = {(r["id"],r["repo"]) for r in failed["results"] if r["passed"] is False}
            passed = {(r["id"],r["repo"]) for r in fixed["results"] if r["passed"] is True}
            for row in change["cases"]:
                if (row["id"], row["repo"]) in broken & passed and row["status"] == "passed":
                    output.append(dict(id=row["id"], repo=row["repo"], method=row["method"],
                                       failed_group=failed["group"], group=fixed["group"]))
    return output


def notices(db, state, actor, product, library):
    """Pending roles are projections. Reopening a workspace does not enqueue duplicates."""
    existing = {(r["requirement"], r["version"], r["role"]) for r in library.reviews}
    for req in library.requests.values():
        if (req["project"] not in product["projects"] or not access.allowed(
                state, actor, req["project"], environment="test")):
            continue
        rev = req["revisions"][-1]
        if (rev["number"] < 2 or rev["status"] != "confirmed"
                or not document_review.visible_requirement(state, actor, req)
                or not _adopted(req, rev, library.conflicts.get((req["id"], rev["number"]), []))):
            continue
        run = _receipt(state, req, rev)
        upstream = True
        for role in ROLES:
            edge = (req["id"], rev["number"], role)
            upstream = (upstream and library.status.get(edge, ("", ""))[0] == "shared"
                        and _reviewed(db, state, req, rev, role, run))
            if not upstream and edge not in existing:
                yield dict(requirement=req["id"], title=req["title"], version=rev["number"],
                           role=role, reason="业务规则变化，请核对本岗影响范围与上游结论")
