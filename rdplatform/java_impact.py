"""Join reviewed rules to existing Java calls, without inferring execution from static reachability."""
from . import (acceptance_examples, business_gates, quality_gates, release_evidence,
               rule_code, rule_evidence, team_memory, tracked_knowledge)
from .domain import PlatformError

# The candidate changes these fields only. All pre-delivery evidence, including
# collector and arbitrator identities, remains bound to the original workflow.
_RETEST = {"candidate_static", "candidate_capture", "candidate_collected",
           "proof", "corrections", "tested_at", "tester"}
_LOCATION = ("repo", "path", "method", "line", "commit")


def freeze(tracked, state, run, revision, changes):
    if not changes or not run.get("tasks") or all(t.get("managed_repo") for t in run["tasks"]):
        return
    policies = rule_code._policies(revision, run)
    keys = [d["key"] for d in changes if d["key"] in policies
            and policies[d["key"]]["proposed"] == policies[d["key"]]["value"]]
    if not keys:
        return
    for task in run["tasks"]:
        binding = tracked.binding_for_task(state["workspace"], task)
        tracked.require_source(binding, task)
        files, partial = tracked_knowledge._baseline_files(binding.path, task["base"], [".java"])
        if any(path.endswith(".java") and not path.endswith(("Test.java", "Tests.java"))
               and not {"test", "tests", "testFixtures"}.intersection(path.split("/")[:-1])
               for path, _, _ in files):
            return dict(kind="java", basis=rule_code._basis(state, run), keys=keys)
        if partial:
            raise PlatformError("无法完整识别存量代码的规则影响范围，请缩小仓库核对范围", 409)


def paths(record, key, bases, corrected=False):
    """Allowlist a path only if *every* hop belongs to the pinned Git snapshot."""
    if not record or not record.get("java") or record.get("limited"):
        return []
    rows = record.get("corrections" if corrected else "rows", [])
    sources = [("static", rows)]
    if record.get("source"):
        sources = [("runtime", rows), ("static", record.get("candidate_static" if corrected else "static", []))]
    result = []
    for mode, source in sources:
        for row in source:
            if row.get("kind") != key:
                continue
            chain = row.get("chain")
            if (not chain or any(row.get(k) != chain[-1].get(k) for k in _LOCATION)
                    or any(not h.get("commit") or bases.get(h.get("repo")) != h["commit"]
                           or not all(h.get(k) for k in _LOCATION)
                           or type(h["line"]) is not int or h["line"] < 1 for h in chain)):
                return []
            hops = [{k:h[k] for k in (*_LOCATION, "service", "transport") if k in h} for h in chain]
            result.append(dict({k:row[k] for k in _LOCATION}, mode=mode, chain=hops))
    return result


def _complete(rows, record):
    return {r["mode"] for r in rows} == ({"static", "runtime"} if record.get("source") else {"static"})


def basis(db, state, run, binding):
    """A missing scan, unresolved dispute, different Git history or revoked reviewer cannot start work."""
    record = rule_code._record(state, run)
    if (not record or record.get("status") not in {"repair", "matched"}
            or binding["basis"] != record.get("basis") or record["basis"] != rule_code._basis(state, run)
            or not rule_code._valid(db, state, run, record)):
        return
    bases = {t["repo"]:t["base"] for t in run["tasks"]}
    if not all(_complete(paths(record, k, bases), record) for k in binding["keys"]):
        return
    return team_memory.digest({k:v for k,v in record.items() if k not in _RETEST})


def stamp(state, run):
    return team_memory.digest(rule_code._record(state, run))


def verified(db, state, run, binding):
    from . import release_access
    record = rule_code._record(state, run)
    if (not record or not release_evidence.eligible(run) or not business_gates.valid_policy(state, run)
            or not quality_gates.deployment_passed(run) or not release_access.delivery_authorized(db, state, run)
            or not rule_code._verified(db, state, run, record, proof := rule_code._proof(state, run))):
        return
    commits = {t["repo"]:t["commit"] for t in proof["commits"]}
    if not all(_complete(paths(record, key, commits, True), record) for key in binding["keys"]):
        return
    if not rule_evidence.corrected(record["rows"], record["corrections"], record["expected"]):
        return
    if record.get("source") and not rule_evidence.corrected(
            record["static"], record["candidate_static"], record["expected"]):
        return
    return proof


def describe(db, state, run, binding, rev, changes, implementation):
    record = rule_code._record(state, run)
    if (not implementation or implementation["run"] != run["key"] or implementation["status"] == "stale"
            or binding["basis"] != rule_code._basis(state, run)):
        record = None
    proof = verified(db, state, run, binding) if record and implementation["status"] == "verified" else None
    bases = {t["repo"]:t["base"] for t in run["tasks"]}
    commits = {t["repo"]:t["commit"] for t in proof["commits"]} if proof else {}
    lines = {r["id"]:r["line"] for r in acceptance_examples.criteria(rev["source"])}
    gate = release_evidence.gate(run) if proof else None
    passed = {r["id"] for r in gate["scenarios"]} if gate else set()
    affected = set()
    for change in changes:
        key = change["key"]
        before = paths(record, key, bases) if key in binding["keys"] else []
        after = paths(record, key, commits, True) if before and proof else []
        affected.update(change["criteria"])
        cases = [dict(id=ac, line=lines.get(ac), repo=before[0]["repo"] if before else "",
                      method=before[0]["method"] if before else "", status="passed" if ac in passed else "linked")
                 for ac in change["criteria"]]
        change.update(cases=cases, code=before, corrections=after)
    return dict(group=proof["group"] if proof else "", verified=bool(proof), repairs=sum(
        bool(r.get("fixed_group")) for r in (run.get("workflow") or {}).get("repairs", [])),
        scenario_receipts=bool(affected and affected <= passed), passed=len(affected & passed),
        total=len(affected), failed=[], reusable=False, regressions=[])
