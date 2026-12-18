"""Bind reviewed contracts, frozen scenario checks and releases to one Git group."""

import json
import re
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256

from . import api_compatibility, business_gates, canary, remote_pr, service_catalog, service_rollout
from .coordination import commit_group
from .domain import PlatformError


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


SCENARIO = re.compile(r"^\s*(?:[-*+]\s*)?(AC-[0-9]{1,8})(?![A-Za-z0-9_-])", re.I)


def freeze(state, run):
    design = run.get("requirement_design") or {}
    if len(run["tasks"]) < 2 or not design.get("catalog_sha256"):
        return
    sheet = state["requirement_reviews"][run["requirement"]][str(run["version"])]
    profiles = sheet.get("service_context", {}).get("profiles")
    if not profiles or service_catalog._hash(profiles) != design["catalog_sha256"]:
        raise PlatformError("已批准的服务证据不完整，请重新核对设计", 409)
    facts = {}
    for task in run["tasks"]:
        repo = task["repo"]
        profile = profiles.get(repo)
        if not profile:
            continue
        if profile["baseline"] != task["base"]:
            raise PlatformError("服务契约与本次 Git 基线不一致", 409)
        selected = [row for row in profile["facts"] if row["kind"] in api_compatibility.KINDS]
        if selected:
            facts[repo] = deepcopy(selected)
    if not facts:
        return
    scenarios = []
    for clause in design["clauses"]:
        if clause["kind"] != "scenario":
            continue
        match = SCENARIO.match(clause["text"])
        if not match or any(row["id"] == match[1].upper() for row in scenarios):
            raise PlatformError("跨仓验收场景须以唯一编号开头，例如 AC-03，修改需求后请重新确认设计", 409)
        scenarios.append({"id": match[1].upper(), "title": clause["text"][match.end():].lstrip(" ：:-")})
    if not scenarios:
        raise PlatformError("已核实接口的跨仓设计需要至少一条已采纳的编号验收场景", 409)
    run["release_policy"] = {"design": design["sha256"], "facts": facts, "scenarios": scenarios}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate receipt field")
    return data


def parse(output, group, scenarios):
    """The last line of the base-pinned integration driver is the complete verdict."""
    try:
        if not isinstance(output, str) or not group or not scenarios:
            raise ValueError()
        record = json.loads(output.strip().splitlines()[-1], object_pairs_hook=_unique)
        if (not isinstance(record, dict) or set(record) != {"group", "scenarios"}
                or record["group"] != group or not isinstance(record["scenarios"], list)):
            raise ValueError()
        expected = [row["id"] for row in scenarios]
        found = {}
        for row in record["scenarios"]:
            if (not isinstance(row, dict) or set(row) != {"id", "passed"} or type(row["passed"]) is not bool
                    or row["id"] in found):
                raise ValueError()
            found[row["id"]] = row
        if len(found) != len(expected) or set(found) != set(expected):
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        return [], "验收回执缺失或格式错误，请核对提交组、场景编号和布尔结果"
    rows = [found[key] for key in expected]
    failed = [r["id"] for r in rows if not r["passed"]]
    return rows, ("验收场景未通过 · " + "、".join(failed)) if failed else ""


def evaluate(tracked, workspace, run, receipt, is_current):
    policy = run.get("release_policy")
    if not policy:
        return
    checks, errors = [], []
    tasks = {t["repo"]: t for t in run["tasks"]}
    for repo, facts in policy["facts"].items():
        tracked._require_current(is_current)
        result = api_compatibility.check(tracked, workspace, tasks[repo], facts)
        checks.extend({**r, "repo": repo} for r in result["checks"])
        if not result["passed"]:
            errors.append(repo + " · " + result["error"])
    tracked._require_current(is_current)
    scenarios, error = parse(receipt["output"], receipt["group"], policy["scenarios"])
    if error:
        errors.append(error)
    if receipt["returncode"] != 0:
        errors.append("固定联调脚本执行失败")
    receipt.update(contracts=checks, scenarios=scenarios, policy_sha256=_digest(policy),
                   round=run["release_round"], stage=run["release_stage"], release_error="；".join(errors))
    if errors:
        receipt["passed"] = False
        receipt.setdefault("failure_kind", "contract_or_scenario")


def record(run, receipt):
    if run.get("release_policy") and receipt:
        row = {k: receipt[k] for k in ("stage", "group", "round", "passed", "at")}
        row["error"] = receipt["release_error"]
        run["release_history"] = [*run.get("release_history", [])[-49:], row]


def _matches(run, stage, proof):
    policy, flow, group = run["release_policy"], run["workflow"], run["commit_group"]
    return (proof.get("round") == flow["round"] and proof.get("stage") == stage
            and proof.get("group") == group["id"] and proof.get("commits") == group["commits"]
            and proof.get("policy_sha256") == _digest(policy)
            and proof.get("script_sha256") == flow["development"]["integration"]["sha256"])


def matches_reuse(plan, commits):
    expected = (plan or {}).get("reuse")
    if not expected:
        return True
    actual = {row["repo"]: row["commit"] for row in commits}
    return (isinstance(expected, dict) and len(actual) == len(commits)
            and all(sha and actual.get(repo) == sha for repo, sha in expected.items()))


def _compatible_schema(schema):
    """The old inline-200 format has none of the optional coverage fields."""
    basic = {"path", "passed", "checked", "issues"}
    extra = {"statuses", "candidate_statuses", "references"}
    if (not isinstance(schema, dict) or schema.keys() not in (basic, basic | extra)
            or schema["path"] != "openapi.json" or schema["passed"] is not True
            or type(schema["checked"]) is not int or schema["checked"] < 0 or schema["issues"] != []):
        return False
    if schema.keys() == basic:
        return True
    codes = schema["statuses"]
    return (type(schema["references"]) is int and 0 <= schema["references"] <= 2048
            and isinstance(codes, list) and 1 <= len(codes) <= 506
            and all(isinstance(code, str) and re.fullmatch(r"default|[1-5](?:[0-9]{2}|XX)", code) for code in codes)
            and codes == sorted(set(codes)) == schema["candidate_statuses"])


def gate(run):
    policy = run.get("release_policy")
    if not policy:
        return None
    try:
        if (policy["design"] != run["requirement_design"]["sha256"] or not policy["facts"]
                or not service_rollout.policy_matches(run)):
            return None
        plan = run.get("iteration_plan") or {}
        if "iteration_sha256" in policy or plan.get("reuse"):
            if (not plan.get("reuse") or policy.get("iteration_sha256") != _digest(plan)
                    or not matches_reuse(plan, run["commit_group"]["commits"])):
                return None
        required = {(repo, row["id"]): row for repo, facts in policy["facts"].items() for row in facts}
        proofs = {}
        schemas = {}
        for stage, key in (("review", "integration_review"), ("test", "integration_validation")):
            proof = run[key]
            if (not _matches(run, stage, proof) or proof["passed"] is not True or proof["returncode"] != 0
                    or proof["release_error"] or not required or len(proof["contracts"]) != len(required)):
                return None
            checks = {(r["repo"], r["id"]): r for r in proof["contracts"]}
            if checks.keys() != required.keys():
                return None
            for identity, fact in required.items():
                row = checks[identity]
                if row["passed"] is not True or any(row[k] != fact[k] for k in ("kind", "value", "path", "line")):
                    return None
                schema = row.get("schema")
                if "schema" in row and not _compatible_schema(schema):
                    return None
                if stage == "review":
                    schemas[identity] = schema
                elif schemas[identity] != schema:
                    return None
            rows, error = parse(proof["output"], proof["group"], policy["scenarios"])
            if error or rows != proof["scenarios"] or any(r["passed"] is not True for r in proof["scenarios"]):
                return None
            proofs[stage] = _digest(proof)
        gate = {"sha256": _digest(proofs), "scenarios": deepcopy(policy["scenarios"])}
        if "services" in policy:
            gate["services"] = deepcopy(policy["services"])
        if "canary" in policy:
            gate["canary"] = deepcopy(policy["canary"])
        return gate
    except (KeyError, TypeError, AttributeError, ValueError):
        return None


def eligible(run):
    if not business_gates.passed(run):
        return False
    if "release_policy" in run:
        return gate(run) is not None
    return not any("policy_sha256" in (run.get(key) or {}) for key in ("integration_review", "integration_validation"))


def canary_digest(release):
    # Withdrawal mutates service rows after the incident, never its sealed observation.
    rollout = release["rollout"]
    if (rollout.get("canary") or {}).get("state") == "stopped":
        rollout = rollout["canary"]
    return _digest([release["id"], release["previous"], release["group"], release["release_gate"],
                    rollout, release["acceptance"], release.get("remote_preflight"), release.get("remote_acceptance")])


def accepted(release):
    if "release_gate" not in release:
        return "rollout" not in release
    try:
        proof = release["acceptance"]
        if "rollout" in release or "services" in release["release_gate"]:
            if release.get("test_release") and release["id"].startswith("PP-"):
                if not release.get("test_rollout_sha256"):
                    return False
            elif ("canary" in release["release_gate"] or "canary" in release["rollout"]) and (
                    release["release_gate"].get("canary") != canary.policy()
                    or not canary.valid(release["rollout"].get("canary"))
                    or release["rollout"]["canary"]["state"] != "passed" or release.get("canary_pending")
                    or release.get("canary_sha256") != canary_digest(release)):
                return False
            elif (not service_rollout.intact(release, ready=True)
                  or release["rollout"]["traffic"] != "switched"
                  or proof.get("rollout_sha256") != _digest(release["rollout"])):
                return False
        if (proof["passed"] is not True or proof["group"] != release["group"]["id"]
                or not proof["checks"] or any(check["returncode"] != 0 for check in proof["checks"])):
            return False
        rows, error = parse(proof["checks"][0]["output"], proof["group"], release["release_gate"]["scenarios"])
        return not error and rows == proof["scenarios"] and all(r["passed"] is True for r in proof["scenarios"])
    except (KeyError, TypeError, IndexError):
        return False


def _repositories(workspace, run):
    group, flow = run.get("commit_group"), run.get("workflow") or {}
    if not group:
        return [{"repo": t["repo"], "commit": None, "ci": []} for t in run["tasks"]]
    rows = {c["repo"]: {"repo": c["repo"], "commit": c["commit"], "ci": []} for c in group["commits"]}
    policy = (flow.get("development") or {}).get("remote_pr")
    if not policy or commit_group(workspace, run["key"], run["tasks"]) != group:
        return list(rows.values())
    try:
        targets = remote_pr._targets(group, policy, run.get("remote_delivery"))
        for task in run["tasks"]:
            repo = task["repo"]
            branch = f"{policy[repo]['branch_prefix']}/{workspace}/{run['key']}/{task['change']['commit']}"
            if (targets[repo]["branch"] != branch or not task.get("git_source")
                    or task["git_source"] != policy[repo].get("source")):
                return list(rows.values())
        for repo, target in targets.items():
            rows[repo].update(repository=target["repository"], pull=target["pull"])
        known = {}
        for step in flow["stages"]:
            if step["id"] not in ("review", "test") or not step.get("remote_ci"):
                continue
            remote_pr._require_ci_receipt(step["remote_ci"], group, policy, targets, known=known)
            known = remote_pr.ci_floor({step["id"]: step["remote_ci"]})
            for receipt in step["remote_ci"]["repositories"]:
                ci = rows[receipt["repo"]]["ci"]
                ci.extend({"stage": step["id"], **{k: r[k] for k in ("id", "workflow_id", "run_attempt", "conclusion")}}
                          for r in receipt["runs"])
                if status := receipt.get("status"):
                    ci.append({"stage": step["id"], "status": status})
    except PlatformError:
        pass  # Never link unverified evidence.
    return list(rows.values())


def _contract_rows(run, checks):
    """Project only frozen facts in this delivery. Repository overlap is a retest hint."""
    policy = run["release_policy"]
    design = run.get("requirement_design") or {}
    participants = {task["repo"] for task in run["tasks"]}
    sources, clients = defaultdict(set), defaultdict(set)
    evidence = {(row["repo"], row["id"]): row for row in checks}
    facts = []
    for repo, rows in policy["facts"].items():
        if repo not in participants:
            continue
        for row in rows:
            kind = row["kind"]
            key = ("http" if kind in {"route", "call"} else "event", row["value"])
            (sources if kind in {"route", "publish"} else clients)[key].add(repo)
            facts.append((repo, row, key))

    covered = defaultdict(set)
    if design.get("sha256") == policy["design"]:
        bindings = {t["repo"]: set(t.get("items", ())) for t in design.get("tasks", ())}
        for clause in design.get("clauses", ()):
            if clause["kind"] == "scenario" and (match := SCENARIO.match(clause["text"])):
                for repo in clause.get("repos", ()):
                    if clause.get("id") in bindings.get(repo, ()):
                        covered[match[1].upper()].add(repo)

    for repo, fact, key in facts:
        providers, consumers = sources[key], clients[key]
        names = providers | consumers
        scenarios = [s["id"] for s in policy["scenarios"] if covered[s["id"]] & names]
        impact = {"providers": sorted(providers), "consumers": sorted(consumers),
                  "scenarios": scenarios, "ambiguous": len(providers) > 1}
        row = evidence.get((repo, fact["id"]))
        if not row or any(row.get(k) != fact[k] for k in ("kind", "value", "path", "line")):
            row = {**fact, "repo": repo, "passed": None, "reason": "等待同组提交的契约检查回执"}
        yield {**row, "impact": impact}


def failed_contracts(workspace, run):
    """Re-check the archived group before showing its outstanding risks on a later design."""
    risks = defaultdict(set)
    if not (run.get("release_policy") and run.get("commit_group") and run.get("workflow")
            and all(t.get("change") for t in run["tasks"])
            and run["commit_group"] == commit_group(workspace, run["key"], run["tasks"])):
        return risks
    for stage, key in (("review", "integration_review"), ("test", "integration_validation")):
        proof = run.get(key)
        if proof and proof.get("passed") is False and _matches(run, stage, proof):
            for row in _contract_rows(run, proof["contracts"]):
                if row["passed"] is False:
                    impact = row["impact"]
                    for repo in impact["providers"] + impact["consumers"]:
                        risks[repo].add(row["value"])
    return risks


def public(state, run, project):
    policy = run.get("release_policy")
    if not policy:
        return None
    group = (run.get("commit_group") or {}).get("id")
    env = state.get("test_environments", {}).get(project, {})
    releases = []
    for release in sorted(env.get("releases", {}).values(), key=lambda r: r["created_at"], reverse=True):
        if release["run"] != run["key"]:
            continue
        row = {"id": release["id"], "group": release["group"]["id"], "status": release["status"],
               "at": release.get("finished_at", release["created_at"]),
               "scenarios": (release.get("acceptance") or {}).get("scenarios", [])}
        if rollback := release.get("rollback"):
            row["rollback"] = {k: rollback[k] for k in ("target", "group", "passed")}
        if release.get("rollout"):
            row["rollout"] = deepcopy(release["rollout"])
            if release.get("error") and not row["rollout"].get("error"):
                row["rollout"]["error"] = release["error"]
        releases.append(row)
    results, errors, contracts = {}, [], []
    for stage, key in (("review", "integration_review"), ("test", "integration_validation")):
        proof = run.get(key)
        if not group or not proof or not _matches(run, stage, proof):
            continue
        contracts = proof["contracts"]
        results[stage] = {r["id"]: r["passed"] for r in proof["scenarios"]}
        if proof["release_error"]:
            errors.append(proof["release_error"])
    latest = next((row for row in releases if row["group"] == group), None)
    if latest:
        results["deployment"] = {r["id"]: r["passed"] for r in latest["scenarios"]}
    scenarios = [{**s, **{k: results.get(k, {}).get(s["id"]) for k in ("review", "test", "deployment")}}
                 for s in policy["scenarios"]]
    return {"group": group, "repositories": _repositories(state["workspace"], run), "contracts": list(_contract_rows(run, contracts)),
            "scenarios": scenarios, "releases": releases, "history": list(reversed(run.get("release_history", []))),
            "passed": False if errors else eligible(run) if "test" in results else None, "error": "；".join(errors)}
