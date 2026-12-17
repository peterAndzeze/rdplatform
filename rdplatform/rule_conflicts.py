"""Conservative clause matching, separate from storage, authorization and approval."""
from hashlib import sha256
import json

from . import rule_semantics
from .domain import PlatformError

coupon_clock = rule_semantics.coupon_clock


def _lines(value):
    for clause in rule_semantics.clauses(value):
        yield clause.subject, clause.text, clause.meaning


def _prior_subject(clause, candidates):
    """An unnumbered rule can match one known policy, never a different BR number."""
    key = clause.subject
    if key in candidates or not clause.policy:
        return key
    topic = clause.meaning.partition("/")[0]
    if key != topic:
        return topic if topic in candidates else key
    related = [k for k, (_, prior) in candidates.items() if prior.policy == clause.policy]
    return related[0] if len(related) == 1 else key


def _shared_lines(clause, source):
    """Do not rewrite definitions needed by any other use, including indirect uses."""
    if clause.kind != "跨段术语":
        return []
    other = "\n".join(rule_semantics.norm(row) for _, n, row in rule_semantics._rows(source)
                      if n not in clause.lines)
    protected = []
    shared = False
    for n, row in reversed(list(zip(clause.lines, clause.evidence))):
        if term := rule_semantics.TERM.fullmatch(row):
            shared = shared or rule_semantics.norm(term[1]) in other
            if shared:
                protected.append(n)
    return sorted(protected)


def detect(req, version, references, history):
    """Only compare an explicit, stable subject from a relevant prior source."""
    candidates = {}
    for item in references:
        if item["kind"] not in {"output", "decision", "ruling", "promotion"}:
            continue
        for label in ("业务规则", "产品决策"):
            for clause in rule_semantics.clauses(item["fields"].get(label, "")):
                if clause.subject not in candidates or item["kind"] == "ruling":
                    candidates[clause.subject] = (item, clause)
    conflicts = []
    proposed = {}
    for clause in rule_semantics.clauses(version["source"]):
        subject = _prior_subject(clause, candidates)
        if subject in candidates:
            proposed.setdefault(subject, {})[clause.meaning] = clause
    for subject, alternatives in proposed.items():
        previous, prior = candidates[subject]
        ambiguous = len(alternatives) > 1 or any(c.issue for c in alternatives.values())
        if not ambiguous and set(alternatives) == {prior.meaning}:
            continue
        clause = next(iter(alternatives.values()))
        old = prior.text
        new = "\n".join(c.text for c in alternatives.values())
        proof = [req["id"], version["number"], version["source"], subject, new,
                 previous["id"], previous["digest"], old]
        cid = sha256(json.dumps(proof, ensure_ascii=False).encode()).hexdigest()
        record = next((d for d in reversed(history) if d["subject"] == subject), None)
        decision = record if record and record["conflict"] == cid else None
        external = previous["kind"] == "promotion"
        origin = ("已批准的跨项目规则" if external else
                  f"{previous['title']} · {previous['requirement']} v{previous['version']} · {previous['label']} r{previous['revision']}")
        conflicts.append(dict(id=cid, subject=subject, old=old, new=new, origin=origin,
                              lines=list(clause.lines), kind=clause.kind, evidence=list(clause.evidence),
                              proposal=clause.evidence[-1],
                              shared_lines=_shared_lines(clause, version["source"]),
                              decision=decision if not ambiguous else None, ambiguous=ambiguous, imported=external))
    return conflicts


def _replacements(c, clauses):
    decision = c["decision"]
    keep = decision["rule"]
    losing = c["new"] if decision["choice"] == "old" else c["old"]
    yield losing, keep, None
    # Also cover a second, synonymous statement of the same rejected policy.
    prior = next(rule_semantics.clauses(losing), None)
    if prior and prior.value:
        for row in clauses:
            if (row.subject in {prior.subject, c["subject"], prior.meaning.partition("/")[0]}
                    and row.meaning == prior.meaning and row.text != losing):
                yield row.evidence[-1], keep, None
    if c.get("proposal") and c["proposal"] != c["new"]:
        yield c["proposal"], keep, c["lines"][-1]
    if c.get("kind") == "跨段术语" and decision["choice"] == "old":
        # Carry the same ruling into the defining clause even if design split it
        # from the referring sentence. Never globally rename a payment timestamp.
        point = next((r.value for r in rule_semantics.clauses(keep) if r.value), None)
        for line, raw in zip(c["lines"][:-1], c["evidence"][:-1]):
            if point and line not in c.get("shared_lines", ()) and (term := rule_semantics.TERM.fullmatch(raw)):
                yield raw, raw[:term.start(2)] + point + "。", line


def effective(text, conflicts, *, start_line=None):
    """Apply a ruling to complete operative lines, leaving examples and unrelated mentions alone."""
    if not any(c["decision"] for c in conflicts):
        return text
    lines = text.splitlines(keepends=True)
    rows = {}
    for _, n, raw in rule_semantics._rows(text):
        # An intake change list carries a diff prefix before the original bullet.
        if raw.startswith(("+", "-")):
            raw = rule_semantics.BULLET.sub("", raw[1:]).strip()
        rows.setdefault(raw, []).append(n)
    clauses = list(rule_semantics.clauses(text))
    for c in conflicts:
        if not c["decision"]:
            continue
        for old, new, location in _replacements(c, clauses):
            indices = rows.get(old, [])
            for n in indices:
                if location and start_line is not None and start_line + n - 1 != location:
                    continue
                if location and start_line is None and len(indices) > 1 and n != location:
                    continue
                lines[n - 1] = lines[n - 1].replace(old, new, 1)
    return "".join(lines)


def product_fields(fields, conflicts):
    for c in conflicts:
        decision = c["decision"]
        if not decision:
            raise PlatformError("请先完成业务规则裁决", 409)
        winner = decision["rule"]
        rows = [line for subject, line, _ in _lines(fields["rules"]) if subject == c["subject"] or line == winner]
        if not rows or set(rows) != {winner} or any(effective(v, [c]) != v for v in fields.values()):
            raise PlatformError(f"请在业务规则中单独一行保留 {c['subject']} 裁决原句，移除冲突提案", 409)


def required(conflicts):
    if any(not c["decision"] for c in conflicts):
        raise PlatformError("存在未裁决的业务规则，请先在产品团队完成裁决", 409)
    return [dict(id=c["id"], rule=c["decision"]["rule"], revision=c["decision"]["revision"]) for c in conflicts]
