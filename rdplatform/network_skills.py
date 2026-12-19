"""Versioned, non-executable repair guidance. No source, user text or peer vectors enter a skill."""

from itertools import combinations
from . import access, team_memory
from .domain import now, PlatformError

LEDGER = "network_repair_skills"
digest = team_memory.digest


def _scope(plan):
    return digest(
        [
            plan["product"],
            plan["parameters"],
            [[n[k] for k in ("project", "criterion", "requires", "paths")] for n in plan["nodes"]],
            [len(v) for v in plan["cases"][0]["expected"]],
        ]
    )


def patterns(names, rows, project_index):
    """Summarize only discriminating observations. Never replay source or a prior patch."""
    if len(rows) < 3:
        return []
    pairs = list(combinations(range(len(names)), 2))
    inputs = [row["inputs"] for row in rows]

    def product(values):
        matches = [
            f"{names[i]} × {names[j]}"
            for i, j in pairs
            if all(x[i] * x[j] == v for x, v in zip(inputs, values))
        ]
        return matches[0] if len(matches) == 1 else None

    rules = []
    for k in range(len(rows[0]["expected"][project_index])):
        before = [r["actual"][project_index][k] for r in rows]
        after = [r["expected"][project_index][k] for r in rows]
        changed = [x for x, b, a in zip(inputs, before, after) if b != a]
        if not changed or len(changed) == len(rows):
            continue
        if set(before + after) <= {0, 1}:
            ties = [
                f"{names[i]} = {names[j]}"
                for i, j in pairs
                if all(x[i] == x[j] for x in changed)
                and any(x[i] < x[j] for x in inputs)
                and any(x[i] > x[j] for x in inputs)
            ]
            if len(ties) == 1:
                rules.append(f"第{k + 1}列在 {ties[0]} 时出现偏差，保留其余条件")
        else:
            old, new = product(before), product(after)
            if old and new:
                rules.append(f"第{k + 1}列原实测符合 {old}，期望符合 {new}")
    return rules


def _lesson(plan):
    failures = [row for row in plan["trials"] + plan["receipts"] if not row["passed"]]
    if not failures:
        return None
    rows = failures[0]["results"]
    # Use only column positions and error directions from this project's observations.
    affected = []
    for i, n in enumerate(plan["nodes"]):
        signs = []
        for j in range(len(rows[0]["expected"][i])):
            diffs = [r["actual"][i][j] - r["expected"][i][j] for r in rows]
            if any(diffs):
                signs.append([j + 1, min(diffs) < 0, max(diffs) > 0])
        if signs:
            affected.append([n["project"], signs])
    rules = []
    if len(affected) == 1:
        i = next(i for i, n in enumerate(plan["nodes"]) if n["project"] == affected[0][0])
        rules = patterns(plan["parameters"], rows, i)
    if len(affected) > 1:
        indices = {n["project"]: i for i, n in enumerate(plan["nodes"])}
        rules = {p: patterns(plan["parameters"], rows, indices[p]) for p, _ in affected}
    return digest([_scope(plan), affected, rules]), affected, rules


def _guidance(affected, verified):
    if len(affected) != 1:
        return f"{len(affected)} 个项目出现偏差，按各仓原始输入复现，保留未出错项目的提交，整组重新验收。"
    directions = [
        f"第{j}列" + ("双向偏差" if lo and hi else "偏低" if lo else "偏高") for j, lo, hi in affected[0][1]
    ]
    detail = "、".join(directions)
    prefix = "复验有效" if verified else "待复核"
    return f"{prefix}。{detail}。逐列重放原输出，区分边界条件和计算基数。只联改能独立解释差异的文件，保留正确样本，再按原输入联调。"


def _current(state, plan):
    return state.get(LEDGER, {}).get(plan.get("skill_id"), {})


def capture(state, plan):
    lesson = _lesson(plan)
    if not lesson:
        return
    match, affected, rules = lesson
    skills = state.setdefault(LEDGER, {})
    key = digest([plan["id"], plan["epoch"], match])
    if key not in skills:
        version = 1 + max((s["version"] for s in skills.values() if s["match"] == match), default=0)
        skills[key] = dict(id=key, match=match, version=version, status="review", uses=0, created=now())
    s = skills[key]
    plan["skill_id"] = key
    s["negative"] = [r["digest"] for r in plan["trials"] + plan["receipts"] if not r["passed"]]
    s["positive"] = [r["digest"] for r in plan["receipts"] if r["passed"] and plan["phase"] == "passed"]
    s["failures"], s["successes"] = len(s["negative"]), len(s["positive"])
    verified = s["successes"] > 0
    s["guidance"] = _guidance(affected, verified)
    if len(affected) > 1:
        s["by_project"] = {
            p: _guidance([(p, signs)], verified) + "".join(r + "。" for r in rules[p][:3])
            for p, signs in affected
        }
    else:
        s["guidance"] += "".join(r + "。" for r in rules[:3])


def view(state, plan):
    row = _current(state, plan)
    if row:
        return {k: row[k] for k in ("id", "version", "guidance", "status", "uses", "failures", "successes")}


def _seal(row):
    fields = [row[k] for k in ("match", "id", "version", "guidance", "negative", "positive", "approved")]
    if "by_project" in row:
        fields.append(row["by_project"])
    return digest(fields)


def _live(db, state, row):
    return bool(
        row["status"] == "active"
        and row["seal"] == _seal(row)
        and all(
            access.execution_allowed(db, state, authority, project, environment="test", permission="test")
            for project, authority in row["approved"].items()
        )
    )


def select(db, state, plan):
    lesson = _lesson(plan)
    if not lesson:
        return
    for row in state.get(LEDGER, {}).values():
        if row["match"] == lesson[0] and _live(db, state, row):
            return {k: row[k] for k in ("id", "version", "guidance", "by_project") if k in row}


def review(db, state, plan, actor, approve):
    skills = state.get(LEDGER, {})
    row = _current(state, plan)
    if (
        not row
        or actor.role != "owner"
        or row["status"] != ("review" if approve else "active")
        or not row["positive"]
        or approve
        and plan["phase"] != "passed"
    ):
        raise PlatformError("技能尚未通过正式验证或状态已变化", 409)
    if approve:
        for other in skills.values():
            if other["match"] == row["match"] and other["status"] == "active":
                if other["version"] >= row["version"]:
                    raise PlatformError("已有更高版本生效", 409)
                row["previous"] = other["id"]
                other["status"] = "superseded"
        row["approved"] = {
            n["project"]: access.subject(db, state, actor, n["project"]) for n in plan["nodes"]
        }
        row.update(status="active", seal=_seal(row), reviewed=now())
        return "已审批并启用多项目返修技能"
    row.update(status="rolled_back", rolled_back=now(), operator=actor.identity)
    previous = skills.get(row.get("previous"))
    if previous and previous["status"] == "superseded" and _live(db, state, {**previous, "status": "active"}):
        previous["status"] = "active"
    return "已回退多项目返修技能"
