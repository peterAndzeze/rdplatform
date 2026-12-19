"""Project rule graph inputs. Keep evidence lines and AC IDs local to each revision."""
import re

from . import acceptance_examples, ambiguity, decision_ontology, decision_rules, rule_semantics
from .domain import PlatformError


_METHOD = re.compile(r"仓\s+([A-Za-z0-9_-]+)\s*的\s*service\.py\s*中\s*([A-Za-z][A-Za-z0-9_]*)(?![a-zA-Z0-9_])")
_NUMBER = re.compile(r"(?<![a-zA-Z0-9])BR[-_ ]?(\d{1,6})(?![a-zA-Z0-9_-])", re.I)
_HAS_NUMBER = re.compile(r"(?<![a-zA-Z0-9])BR[-_ ]?\d", re.I)
_NEGATIVE = re.compile(r"(?:不(?:再)?(?:按|适用|参考|采用|依赖|遵循|执行)|排除|忽略|废弃|撤销|作废)\s*$")
_SAMPLE = re.compile(r"示例|样例|样本|举例|反例|测试数据|运行回执|历史版本|旧版规则|消息体|消息内容|消息记录|"
                     r"^(?:消息|通知|日志|测试用例|事件记录|聊天记录)[：:]?$")
_LEGACY = {"refund": "退款", "stock": "库存", "coupon": "返券"}
_CUTOFF = re.compile(r"退款(?:的)?(?:时限|期限|窗口期?)(?:为|是|按|限|:)?[1-9]\d{0,4}(?:小时|天|日|工作日|自然日|分钟)")


def _active_source(source):
    """Mask sample sections before checking unique AC IDs. Preserve source line numbers."""
    lines = source.splitlines()
    excluded = 0
    for n, _, text, depth, *_ in acceptance_examples._lines(source):
        if depth and (not excluded or depth <= excluded):
            title = text.lstrip("#").strip()
            excluded = depth if _SAMPLE.search(title) or rule_semantics.EXCLUDED.match(title) else 0
        if excluded:
            lines[n-1] = ""
    return "\n".join(lines)


def _legacy(source, heads):
    # The semantic reader knows local terminology and multi-line statements. A heading
    # or excluded line between two assertions must remain a boundary in this view.
    conditions = {}
    for n, raw in heads.items():
        _, body = rule_semantics._label(raw)
        if scope := decision_ontology._CONDITIONAL.fullmatch(rule_semantics.norm(body)):
            if rule_semantics.CONTINUATION.fullmatch(scope[2]):
                continue
            conditions[n] = scope[1]
            heads[n] = scope[2]
    text = "\n".join(heads.get(i, "#" if raw.strip() else "")
                     for i, raw in enumerate(source.splitlines(), 1))
    seen = set()
    for clause in rule_semantics.clauses(text):
        key = clause.policy
        if key in _LEGACY:
            line = clause.lines[-1]
            seen.add(line)
            # A glossary path can precede the assertion. A split assertion may
            # instead carry its scope on the first evidence line (the title).
            condition = conditions.get(line, conditions.get(clause.lines[0], ""))
            yield clause.lines, key, condition, clause.value, bool(clause.issue)
    for line, raw in heads.items():
        if line in seen:
            continue
        _, body = rule_semantics._label(raw)
        # The historical answer grammar also supports hourly cutoffs and retry clocks.
        if ambiguity._UNSAFE.search(body) or ambiguity._RETIRED.search(body):
            continue
        assertion = rule_semantics.norm(body)
        condition = conditions.get(line, "")
        if _CUTOFF.fullmatch(assertion):
            values = ambiguity.values("refund", body)
            if values:
                yield (line,), "refund", condition, next(iter(values)), len(values) != 1
        elif clock := ambiguity._CLOCK.fullmatch(rule_semantics._assignment(assertion)):
            yield (line,), "coupon", condition, ambiguity._time(clock[0]), False
        elif ambiguity._REFERENCE.search(body):
            for key in _LEGACY:
                if re.match(ambiguity.TOPICS[key][1], body):
                    yield (line,), key, condition, "", False


def _edges(item, lines, rows, criteria, methods, labels):
    """Follow an explicit BR reference or identical scoped AC, then the same repository and method."""
    anchors = set(lines).intersection(criteria)
    key = item["key"]
    for n in criteria:
        text = rows[n]
        if _HAS_NUMBER.search(text):
            # Explicit references are authoritative. Even an unresolved identifier
            # prevents falling back to incidental keywords from another policy.
            if any(labels.get("BR-" + match[1]) in lines and not _NEGATIVE.search(text[:match.start()])
                   for match in _NUMBER.finditer(text)):
                anchors.add(n)
        elif key in _LEGACY and re.search(ambiguity.TOPICS[key][1], text):
            anchors.add(n)
        elif clause := decision_ontology.parse(text, criterion=True):
            if clause.key == key:
                anchors.add(n)
        elif not item["condition"] and item["subject"] + "的" + item["topic"] in text:
            # A differently qualified assertion is a separate rule even with identical words.
            if text.startswith(item["subject"]):
                anchors.add(n)
    functions = {methods[n] for n in anchors if n in methods}
    return [ac for n, ac in criteria.items() if n in anchors or methods.get(n) in functions]


def extract(source):
    """One fact per scope. An empty value represents a reference, never a decision."""
    source = _active_source(source)
    rows = ambiguity._rows(source)
    try:
        criteria = {r["line"]: r["id"] for r in acceptance_examples.criteria(source) if r["line"] in rows}
    except PlatformError:
        # A malformed or duplicate AC cannot be used as a trustworthy line anchor.
        return []
    methods, labels = {}, {}
    heads = {}
    for n, raw in rows.items():
        if n in criteria:
            paths = _METHOD.findall(raw)
            if len(paths) == 1:
                methods[n] = paths[0]
            # A case supplies an edge, never its own rule value. Only the reviewed
            # service.py syntax separates a leading policy from the actual case.
            if len(paths) != 1 or not decision_rules._EXAMPLE.search(raw):
                continue
            raw = decision_rules._EXAMPLE.split(raw, maxsplit=1)[0]
        elif label := rule_semantics._label(raw)[0]:
            labels[label] = 0 if label in labels else n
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
    for lines, policy, condition, value, issue in _legacy(source, heads):
        key = policy + "/" + condition if condition else policy
        if issue:
            blocked.add(key)
        else:
            collect(lines[-1], key, ambiguity.TOPICS[policy][0], _LEGACY[policy], condition, value)
            origins[key].update(lines)
    result = []
    for key, item in facts.items():
        prefix = item["condition"] + "," if item["condition"] else ""
        if key not in blocked and prefix + item["subject"] + "的" + item["topic"] not in uncertain:
            item["criteria"] = _edges(item, origins[key], rows, criteria, methods, labels)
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
