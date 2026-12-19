"""Operator-only measurement channel for two immutable deliveries.

The workspace API re-derives a challenge from current grants, cases and groups.
Neither a browser nor a collector can choose the expected values at publication.
"""
from hashlib import sha256
import hmac
import json
import re
import secrets
import sqlite3
import time

from . import access, manual_completion, rule_runtime, team_evidence
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, SLUG

TTL = 900
_LIMIT = 128_000
_SIDES = ("source", "target")
_MATERIAL = {*_SIDES, "scope", "attempt"}
_CASE = {"id", "source_ac", "target_ac", "inputs"}
_json, _mac = rule_runtime._json, rule_runtime._mac


def _check(ok, message="跨项目采集范围、场景或实测值不匹配"):
    if not ok:
        raise PlatformError(message, 409)


def _name(value, pattern=r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}"):
    return (isinstance(value, str) and re.fullmatch(pattern, value) is not None
            and not team_evidence._SENSITIVE.search(value))


def _vector(value):
    return isinstance(value, list) and 1 <= len(value) <= 16 and all(
        type(item) is int and -(2**31) <= item < 2**31 for item in value)


def _cases(cases):
    _check(isinstance(cases, list) and 1 <= len(cases) <= 64)
    ids, samples = set(), set()
    for row in cases:
        _check(isinstance(row, dict) and row.keys() == _CASE | {"expected"}
               and _name(row["id"], r"[a-zA-Z][a-zA-Z0-9_-]{0,39}")
               and all(_name(row[s + "_ac"], r"AC-L?[0-9]{1,8}") for s in _SIDES)
               and _vector(row["inputs"]) and _vector(row["expected"]))
        sample = (row["source_ac"], row["target_ac"], tuple(row["inputs"]))
        _check(row["id"] not in ids and sample not in samples)
        ids.add(row["id"])
        samples.add(sample)


def _state(db, workspace, origin, target):
    row = db.execute("SELECT state FROM workspace WHERE id=?", (workspace,)).fetchone()
    state = json.loads(row[0]) if row else {}
    _check(state.get("workspace") == workspace and origin != target and {origin, target} <= state.get("projects", {}).keys()
           and any({origin, target} <= set(p["projects"]) for p in state.get("product_teams", {}).values()),
           "请先核对空间及两个项目的产品归属")
    return state


def configure(data_dir, workspace, source_project, target_project, cases):
    """Bind an ordered project pair and approved test vectors. Rebinding rotates the key."""
    _check(all(_name(v) for v in (workspace, source_project, target_project)))
    _cases(cases)
    with rule_runtime._local(data_dir) as db:
        _state(db, workspace, source_project, target_project)
        db.execute("""CREATE TABLE IF NOT EXISTS project_probe_sources(
            workspace TEXT, origin TEXT, target TEXT, collector TEXT NOT NULL, secret BLOB NOT NULL,
            cases TEXT NOT NULL, PRIMARY KEY(workspace,origin,target))""")
        db.execute("""CREATE TABLE IF NOT EXISTS project_probe_receipts(
            nonce TEXT PRIMARY KEY, payload TEXT NOT NULL, signature TEXT NOT NULL, expires INTEGER NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS project_probe_seen (fingerprint TEXT PRIMARY KEY)")
        db.execute("INSERT OR REPLACE INTO project_probe_sources VALUES (?,?,?,?,?,?)",
                   (workspace, source_project, target_project, secrets.token_hex(16), secrets.token_bytes(32), _json(cases)))


def source(db, workspace, source_project, target_project):
    """Internal operator credential. Never serialize this object into workspace state."""
    if db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_probe_sources'").fetchone():
        return
    row = db.execute("SELECT collector,secret,cases FROM project_probe_sources WHERE workspace=? AND origin=? AND target=?",
                     (workspace, source_project, target_project)).fetchone()
    if row:
        return dict(workspace=workspace, source=source_project, target=target_project,
                    id=row[0], key=row[1], cases=json.loads(row[2]))


def challenge(collector, workspace, material):
    """Deterministic until permissions, either delivery or the retry number changes."""
    _check(collector and workspace == collector["workspace"] and isinstance(material, dict)
           and material.keys() == _MATERIAL and _name(material["scope"], r"[a-f0-9]{64}")
           and type(material["attempt"]) is int and 1 <= material["attempt"] < 2**31)
    _cases(collector["cases"])
    for side in _SIDES:
        row = material[side]
        _check(isinstance(row, dict) and row.keys() == {"project", "run", "group", "commits", "criteria"}
               and row["project"] == collector[side] and _name(row["run"]) and _name(row["group"], r"CG-[a-f0-9]{64}"))
        commits, criteria = row["commits"], row["criteria"]
        required = {c[side + "_ac"] for c in collector["cases"]}
        _check(isinstance(commits, dict) and 1 <= len(commits) <= 64
               and all(_name(repo, SLUG) and _name(sha, GIT_OBJECT_ID) and sha.strip("0")
                       for repo, sha in commits.items()))
        _check(isinstance(criteria, list) and len(criteria) == len(required)
               and all(isinstance(ac, str) for ac in criteria) and set(criteria) == required,
               "采集计划与两项目的验收编号不一致")
    _check(all(material["source"][field] != material["target"][field] for field in ("project", "run", "group")))
    ticket = dict(material, workspace=workspace, collector=collector["id"])
    return dict(ticket, nonce=_mac(collector["key"], "probe:" + _json([ticket, collector["cases"]])))


def _binding(db, ticket):
    _check(isinstance(ticket, dict) and ticket.keys() == _MATERIAL | {"workspace", "collector", "nonce"}
           and _name(ticket["workspace"]) and _name(ticket["collector"], r"[a-f0-9]{32}")
           and _name(ticket["nonce"], r"[a-f0-9]{64}")
           and all(isinstance(ticket[s], dict) and _name(ticket[s].get("project")) for s in _SIDES))
    pair = (ticket["workspace"], ticket["source"]["project"], ticket["target"]["project"])
    binding = source(db, *pair)
    _check(binding and binding["id"] == ticket["collector"], "采集来源已变化，请刷新")
    material = {k: ticket[k] for k in _MATERIAL}
    expected = challenge(binding, pair[0], material)
    _check(hmac.compare_digest(expected["nonce"], ticket["nonce"]))
    state = _state(db, *pair)
    for side in _SIDES:
        part = ticket[side]
        run = state.get("runs", {}).get(part["run"])
        req = state["requirements"].get(run["requirement"]) if run else None
        _check(req and run["key"] == part["run"] and req["project"] == part["project"]
               and req["active"] == run["version"] == len(req["revisions"]) and run["status"] != "superseded"
               and set(part["commits"]) <= set(access.project_repositories(state["projects"][part["project"]])))
        group = manual_completion._registered_group(state, run)
        _check(group and group["id"] == part["group"]
               and {r["repo"]:r["commit"] for r in group["commits"]} == part["commits"],
               "本轮交付提交组已变化，请重新采集")
    # The operator may have been offline while a participant lost access. Re-read
    # both authorization chains inside this same transaction, including re-grants.
    if "project_repairs" in state:
        from . import project_repair
        links = [r for r in state[project_repair.LEDGER].values() if not r.get("cancelled")
                 and all(r[s]["run"] == ticket[s]["run"] for s in _SIDES)]
        _check(len(links) == 1 and not links[0].get("automation") and project_repair._material(db, state, links[0]) == material
               and not project_repair._passed(db, state, links[0], material),
               "协同修复的项目授权、签名或复验轮次已变化，请刷新")
    _check(not db.execute("SELECT 1 FROM project_probe_seen WHERE fingerprint=?", (ticket["nonce"],)).fetchone(),
           "本轮采集单已归档")
    return binding


def _evaluate(binding, nonce, results):
    """Allow only bounded numerical observations from the exact configured RPCs."""
    _check(isinstance(results, list) and len(results) == len(binding["cases"]))
    measured, seen = [], set()
    for obs, case in zip(results, binding["cases"], strict=True):
        _check(isinstance(obs, dict) and obs.keys() == _CASE | {"actual", "trace", "nonce"}
               and obs["nonce"] == nonce and _name(obs["trace"], r"[a-f0-9]{32}")
               and obs["trace"].strip("0") and obs["trace"] not in seen
               and _vector(obs["actual"]) and len(obs["actual"]) == len(case["expected"])
               and _vector(obs["inputs"]) and all(obs[k] == case[k] for k in _CASE))
        seen.add(obs["trace"])
        measured.append(dict(case, actual=obs["actual"], passed=obs["actual"] == case["expected"]))
    return measured


def _receipt(db, ticket, binding):
    stored = db.execute("SELECT payload,signature FROM project_probe_receipts WHERE nonce=?", (ticket["nonce"],)).fetchone()
    _check(stored, "未收到本轮跨项目实测，请采集后重试")
    body, signature = stored
    _check(isinstance(body, str) and len(body) <= _LIMIT and _name(signature, r"[a-f0-9]{64}")
           and hmac.compare_digest(signature, _mac(binding["key"], "receipt:" + body)))
    raw = json.loads(body)
    _check(raw["ticket"] == ticket and 0 <= time.time() - raw["issued"] < TTL,
           "本轮实测已过期或与采集单不符，请重新采集")
    rows = _evaluate(binding, ticket["nonce"], raw["results"])
    return dict(digest=sha256(body.encode()).hexdigest(), collected=raw["issued"],
                passed=all(row["passed"] for row in rows), results=rows)


def publish(data_dir, ticket, results):
    """Trusted local collector only. Preserve the first measurement even if it failed."""
    with rule_runtime._local(data_dir) as db:
        binding = _binding(db, ticket)
        return _publish(db, ticket, results, binding)


def _publish(db, ticket, results, binding):
    nonce = ticket["nonce"]
    _evaluate(binding, nonce, results)
    issued = int(time.time())
    db.execute("DELETE FROM project_probe_receipts WHERE expires<=?", (issued,))
    saved = db.execute("SELECT payload FROM project_probe_receipts WHERE nonce=?", (nonce,)).fetchone()
    if saved:
        receipt = _receipt(db, ticket, binding)
        _check(json.loads(saved[0])["results"] == results, "采集单已有不同实测，请先归档")
        return receipt
    body = _json(dict(ticket=ticket, results=results, issued=issued))
    _check(len(body.encode()) <= _LIMIT)
    try:
        db.executemany("INSERT INTO project_probe_seen VALUES (?)", [
            (sha256(_json([ticket["workspace"], "rpc", obs["trace"]]).encode()).hexdigest(),) for obs in results])
    except sqlite3.IntegrityError:
        raise PlatformError("检测到已使用的调用记录，请重新实测", 409) from None
    db.execute("INSERT INTO project_probe_receipts VALUES (?,?,?,?)",
               (nonce, body, _mac(binding["key"], "receipt:" + body), issued + TTL))
    return _receipt(db, ticket, binding)


def consume(db, ticket):
    """Call only with a freshly recomputed challenge inside the review write transaction."""
    binding = _binding(db, ticket)
    return _consume(db, ticket, binding)


def archive_automatic(db, binding, material, ticket, results):
    """Only called by the lease owner after re-deriving live material in the write transaction."""
    _check(challenge(binding, binding["workspace"], material) == ticket)
    _check(not db.execute("SELECT 1 FROM project_probe_seen WHERE fingerprint=?", (ticket["nonce"],)).fetchone())
    _publish(db, ticket, results, binding)
    return _consume(db, ticket, binding)


def _consume(db, ticket, binding):
    receipt = _receipt(db, ticket, binding)
    db.execute("INSERT INTO project_probe_seen VALUES (?)", (ticket["nonce"],))
    db.execute("DELETE FROM project_probe_receipts WHERE nonce=?", (ticket["nonce"],))
    return receipt


def _unique(pairs):
    row = dict(pairs)
    _check(len(row) == len(pairs))
    return row


def main():
    """Only a local operator with database access can configure or publish."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="本机跨项目验收采集器，从标准输入读取一份 JSON")
    parser.add_argument("action", choices=("configure", "publish"))
    parser.add_argument("--data", required=True, help="平台数据目录")
    args = parser.parse_args()
    try:
        data = sys.stdin.buffer.read(_LIMIT + 1)
        _check(len(data) <= _LIMIT)
        form = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        _check(isinstance(form, dict))
        if args.action == "configure":
            _check(form.keys() == {"workspace", "source_project", "target_project", "cases"})
            configure(args.data, **form)
        else:
            _check(form.keys() == {"ticket", "results"})
            publish(args.data, **form)
    except (PlatformError, ValueError, TypeError, KeyError, RecursionError, OSError, sqlite3.Error):
        parser.error("采集输入或授权无效，请核对当前配置、采集单和实测数据")
    print("已绑定跨项目采集计划" if args.action == "configure" else "已登记实测回执，等待平台核验")


if __name__ == "__main__":
    main()
