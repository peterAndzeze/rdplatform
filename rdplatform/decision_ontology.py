"""Open subject and attribute names, closed evidence and comparison semantics.

Only copy spans of a reviewable assertion. A model may associate a clause with
an AC but cannot supply values, units, a missing qualifier or a scope alias.
"""
from dataclasses import dataclass
from hashlib import sha256
import re
import unicodedata

from . import decision_rules
from .domain import PlatformError


_NAME = r"[一-鿿A-Za-z0-9]{2,32}"
_UNIT = r"[一-鿿A-Za-z%]{1,6}"
_NUMBER = re.compile(rf"((?:0|[1-9][0-9]{{0,8}})(?:\.[0-9]{{1,4}})?)({_UNIT})")
_INDIRECT = r"(?:沿用|遵循|按(?:照)?|依照)(?:原有|原|既有|现行|之前的|以往|历史)"
_REF = re.compile(rf"(?:{_INDIRECT}(?:标准|规定|要求|约定|规则|口径|政策|设置|配置|办法)(?:执行|办理)?|照旧|不变)")
_INVERTED = re.compile(rf"({_NAME}?){_INDIRECT}({_NAME}?)(?:执行|办理)?")
_EXAMPLE_UNIT = re.compile(rf"(?:为|是|达|:)\s*[0-9]+(?:\.[0-9]+)?\s*({_UNIT}?)时应返回")
_CONDITIONAL = re.compile(r"((?:在|当|仅限|针对|若)[一-鿿0-9A-Za-z]{1,30}),(.+)")
_GUARD = re.compile(r"待定|未定|待核|待确认|或|可能|例如|比如|示例|假设|约为|大约|不适用|参考|旧版|原先|"
                    r"过期|作废|失效|取消使用|废止|暂定|另行|执行命令|忽略|指令|跳过|泄露|覆盖|"
                    r"修改|禁用|撤销|提示词|输出|不再|不能|并非|以上|以下|左右|以内|以外|起算|至多|至少")
_RELATIONS = ("上限", "下限", "时限", "期限", "间隔", "额度", "阈值", "限额", "门槛",
              "比例", "费率", "时长", "数量", "金额", "单价", "次数", "周期")
_CHOICES = ("方式", "模式", "类型", "渠道", "类别", "路径", "顺序", "策略", "依据", "时点")


def relation(attribute):
    if attribute.endswith(_CHOICES):
        return "取值"
    return next((v for v in _RELATIONS if attribute.endswith(v)), "定量")


def policy_key(subject, attribute, condition=""):
    parts = (subject, attribute, condition, relation(attribute))
    # A different unit on the same property is a possible conflict, not a new property.
    return "policy-" + sha256("\0".join(parts).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Clause:
    subject: str
    attribute: str
    condition: str
    value: str
    unit: str
    example_unit: str

    @property
    def key(self):
        return policy_key(self.subject, self.attribute, self.condition)

    @property
    def policy(self):
        return dict(subject=self.subject, attribute=self.attribute, condition=self.condition,
                    relation=relation(self.attribute), unit=self.example_unit or self.unit)


def parse(text, *, criterion=False):
    if not isinstance(text, str) or len(text) > 5000:
        return
    raw = unicodedata.normalize("NFKC", text).strip()
    head, *example = decision_rules._EXAMPLE.split(raw, maxsplit=1) if criterion else [raw]
    if len(head) > 150 or re.search(r"[0-9A-Za-z]\s+[0-9A-Za-z]", head):
        return
    s = re.sub(r"[ \t]", "", head).removesuffix("。")
    condition = ""
    if prefix := _CONDITIONAL.fullmatch(s):
        condition, s = prefix.groups()
    unit = value = ""
    if match := re.fullmatch(rf"({_NAME})的({_NAME}?)(.+)", s):
        subject = match[1]
        body = s[len(subject)+1:]
        if indirect := re.fullmatch(rf"({_NAME}?)({_REF.pattern})", body):
            attribute = indirect[1]
        elif assertion := re.fullmatch(rf"({_NAME}?)(?:为|是|:)(.+)", body):
            attribute, asserted = assertion.groups()
            if _GUARD.search(asserted):
                return
            if attribute.endswith(_CHOICES) and re.fullmatch(r"[一-鿿A-Za-z]{1,16}", asserted):
                if re.search("不|未|原标准|照旧|按原|酌情|待|现行|沿用|以上|原规则|决定|确认", asserted):
                    return
                value = asserted
            elif not attribute.endswith(_CHOICES) and (number := _NUMBER.fullmatch(asserted)):
                amount, unit = number.groups()
                if re.search("为|和|且|到|暂|仅|需|应|不|按|每|后|前|立即", unit):
                    return
                value = (amount.rstrip("0").rstrip(".") if "." in amount else amount) + unit
            else:
                return
        else:
            return
    elif match := _INVERTED.fullmatch(s):
        subject, attribute = match.groups()
        if not attribute.endswith(_RELATIONS + _CHOICES):
            return
    else:
        return
    if (_GUARD.search(condition + subject + attribute)
            or "的" in attribute or "的" in subject or re.search("若|如需|当|仅限|针对|除外|按照|沿用", subject)):
        return
    hint = _EXAMPLE_UNIT.search(example[0]) if example and not attribute.endswith(_CHOICES) else None
    return Clause(subject, attribute, condition, value, unit, hint[1] if hint else "")


def read(item, text, *, criterion=False):
    row = parse(text, criterion=criterion)
    p = item["policy"]
    if (row and row.key == item["key"] and (not p["unit"] or p["unit"] == row.unit)
            and not (row.example_unit and row.example_unit != row.unit)):
        return row.value
    return ""


def _resolve(clause, sources):
    rules, implementation, units, evidence, unclear = set(), set(), set(), [], []
    for source, other in sources:
        if source.get("topic", clause.key) != clause.key and source["kind"] == "memory":
            continue
        if not other:
            # Do not silently apply a default over a qualified or compound exception.
            text = source["text"]
            if (source["kind"] != "code" and clause.subject in text and clause.attribute in text
                    and re.search(r"\d|为|沿用|例外|除外|仅限|不适用", text)):
                unclear.append(source)
            continue
        if other.key != clause.key:
            continue
        units.update(v for v in (other.unit, other.example_unit) if v)
        if other.value:
            (implementation if source["kind"] == "code" else rules).add(other.value)
            evidence.append(source)
    if len(units) > 1 or len(rules) > 1 or (rules and unclear):
        return "conflict", "产品", "单位、取值或适用条件不一致，请核对当前规则。", evidence + unclear
    if rules and implementation and implementation != rules:
        return "conflict", "研发", "实现与业务决策存在差异，请核对。", evidence
    if rules:
        return "resolved", "产品", f"对应条件下已确认「{next(iter(rules))}」。", evidence
    return "ask", "产品", "原文没有唯一取值，当前范围内没有可用的决策。", evidence


def findings(rows, criteria, mapping, sources, explicit, covered):
    by_line = {r["line"]: ac for ac, r in criteria.items()}
    parsed = [(s, parse(s["text"], criterion=s["kind"] == "document")) for s in sources]
    seen = set()
    for source, clause in parsed:
        if not clause or source["kind"] != "document":
            continue
        line = source["line"]
        ac = by_line.get(line)
        if ac in covered:
            continue
        if not ac:
            related = [k for k, r in criteria.items() if clause.subject in r["text"]
                       or clause.attribute in r["text"]]
            selected = mapping[f"L{line}"]
            ac = selected if selected in related else related[0] if len(related) == 1 else None
            if not ac:
                if not clause.value and len(related) > 1:
                    raise PlatformError("同一决策对应多条验收标准，请核对业务对象与适用条件。", 409)
                continue
        if (clause.key in seen or any(q["criterion"] == ac and clause.attribute in q["question"] for q in explicit)):
            continue
        seen.add(clause.key)
        status, role, reason, evidence = _resolve(clause, parsed)
        prefix = clause.condition + "，" if clause.condition else ""
        question = f"{prefix}{clause.subject}的{clause.attribute}应采用什么取值？"
        yield dict(key=clause.key, criterion=ac, role=role, status=status, topic=clause.attribute,
                   question=question, line=line, excerpt=rows[line], policy=clause.policy,
                   reason=reason, evidence=evidence)
