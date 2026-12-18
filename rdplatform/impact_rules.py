"""Project rule graph inputs. Keep evidence lines and AC IDs local to each revision."""
import re

from . import acceptance_examples, ambiguity, decision_ontology, decision_rules, rule_semantics
from .domain import PlatformError


_METHOD = re.compile(r"仓\s+([A-Za-z0-9_-]+)\s*的\s*service\.py\s*中\s*([A-Za-z][A-Za-z0-9_]*)(?![a-zA-Z0-9_])")
_NUMBER = re.compile(r"(?<![a-zA-Z0-9])BR[-_ ]?(\d{1,6})(?![a-zA-Z0-9_-])", re.I)
_LEGACY = {"refund": "退款", "stock": "库存", "coupon": "返券"}


def _legacy(source, heads):
    # The semantic reader knows local terminology and multi-line statements. A heading
    # or excluded line between two assertions must remain a boundary in this view.
    text = "\n".join(heads.get(i, "#" if raw.strip() else "")
                     for i, raw in enumerate(source.splitlines(), 1))
    seen = set()
    for clause in rule_semantics.clauses(text):
        key = clause.policy
        if key in _LEGACY:
            line = clause.lines[-1]
            seen.add(line)
            yield clause.lines, key, clause.value, bool(clause.issue)
    for line, raw in heads.items():
        if line in seen:
            continue
        _, body = rule_semantics._label(raw)
        # The historical answer grammar also supports hourly cutoffs and retry clocks.
        if ambiguity._UNSAFE.search(body) or ambiguity._RETIRED.search(body):
            continue
        for key in _LEGACY:
            if not re.match(ambiguity.TOPICS[key][1], body):
                continue
            values = ambiguity.values(key, body)
            if values:
                yield (line,), key, next(iter(values)), len(values) != 1
            elif ambiguity._REFERENCE.search(body):
                yield (line,), key, "", False


def _edges(item, lines, rows, criteria, methods):
    """Follow an explicit BR reference or identical scoped AC, then the same repository and method."""
    labels = {label for n in lines if (label := rule_semantics._label(rows[n])[0])}
    anchors = set(lines).intersection(criteria)
    key = item["key"]
    for n in criteria:
        text = rows[n]
        if any("BR-" + number in labels for number in _NUMBER.findall(text)):
            anchors.add(n)
        elif key in _LEGACY and re.search(ambiguity.TOPICS[key][1], text):
            anchors.add(n)
        elif not item["condition"] and item["subject"] + "的" + item["topic"] in text:
            # A differently qualified assertion is a separate rule even with identical words.
            if not decision_ontology.parse(text, criterion=True) and text.startswith(item["subject"]):
                anchors.add(n)
    functions = {methods[n] for n in anchors if n in methods}
    return [ac for n, ac in criteria.items() if n in anchors or methods.get(n) in functions]


def extract(source):
    """One fact per scope. An empty value represents a reference, never a decision."""
    rows = ambiguity._rows(source)
    try:
        criteria = {r["line"]: r["id"] for r in acceptance_examples.criteria(source) if r["line"] in rows}
    except PlatformError:
        # A malformed or duplicate AC cannot be used as a trustworthy line anchor.
        return []
    methods = {}
    heads = {}
    for n, raw in rows.items():
        if n in criteria:
            paths = _METHOD.findall(raw)
            if len(paths) == 1:
                methods[n] = paths[0]
            raw = decision_rules._EXAMPLE.split(raw, maxsplit=1)[0]
        # On an example-only AC the first number belongs to the function input.
        if "service.py" not in raw:
            heads[n] = raw

    facts, origins, blocked = {}, {}, set()

    def collect(line, key, topic, subject, condition, value):
        origins.setdefault(key, set()).add(line)
        old = facts.get(key)
        if not old or (value and not old["value"]):
            facts[key] = dict(key=key, topic=topic, subject=subject, condition=condition, value=value, line=line)
        elif value and old["value"] != value:
            blocked.add(key)

    units, uncertain = {}, set()
    for n, raw in rows.items():
        if n not in heads:
            continue
        _, body = rule_semantics._label(raw)
        # Match the same priority as reviewed acceptance. A scoped row must
        # not also become an unqualified policy via an embedded keyword.
        for key, (topic, _, _) in decision_rules.TOPICS.items():
            if scene := decision_rules.scope(key, body):
                _, subject, *conditions = scene.split("/")
                collect(n, scene, topic, subject, "/".join(conditions), decision_rules.value(key, body, criterion=True))
                break
        else:
            clause = decision_ontology.parse(body, criterion=n in criteria)
            if not clause:
                # An alternative or unsupported value in a second assertion makes
                # the fact uncertain, even if one other row was well-formed.
                head = rule_semantics.norm(rule_semantics._label(heads[n])[1])
                if match := re.fullmatch(r"(.+的.+?)(?:为|是|:).+", head):
                    uncertain.add(match[1])
                continue
            collect(n, clause.key, clause.attribute, clause.subject, clause.condition, clause.value)
            for unit in (clause.unit, clause.example_unit):
                if unit and unit != units.setdefault(clause.key, unit):
                    blocked.add(clause.key)
        del heads[n]
    for lines, key, value, issue in _legacy(source, heads):
        if issue:
            blocked.add(key)
        else:
            collect(lines[-1], key, ambiguity.TOPICS[key][0], _LEGACY[key], "", value)
            origins[key].update(lines)
    result = []
    for key, item in facts.items():
        prefix = item["condition"] + "," if item["condition"] else ""
        if key not in blocked and prefix + item["subject"] + "的" + item["topic"] not in uncertain:
            item["criteria"] = _edges(item, origins[key], rows, criteria, methods)
            result.append(item)
    return sorted(result, key=lambda r: r["line"])


def changes(before, after):
    """A value change needs two unambiguous facts. Renaming AC IDs does not change a rule."""
    prior = {item["key"]: item for item in extract(before) if item["value"]}
    result = []
    for item in extract(after):
        old = prior.get(item["key"])
        if old and item["value"] and old["value"] != item["value"]:
            result.append(dict(item, before=old["value"], previous_line=old["line"],
                               previous_criteria=old["criteria"]))
    return result
