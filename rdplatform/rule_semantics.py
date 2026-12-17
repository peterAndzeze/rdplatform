"""Ground a limited set of policy statements in their own document, never in a global glossary."""
from dataclasses import dataclass
import re
import unicodedata

from . import team_evidence

TOPIC = "券状态判定时间"
STOCK_TOPIC = "库存释放数量"
MAX_HOPS = 8
NUMBER = re.compile(r"^BR[-_ ]?(\d{1,6})(?!\d)\s*[：:、.．]?\s*(.+)", re.I)
NAMED = re.compile(r"^(?:规则|业务规则)[【\[]([^】\]]{2,40})[】\]]\s*[：:]?\s*(.+)")
BULLET = re.compile(r"^\s*(?:[-+*]\s+)?")
TERM = re.compile(r"^(?:(?:业务)?术语\s*)?[【「“\[]([\w-]{2,30})[】」”\]]\s*(?:是指|定义为|指|即|[:：])\s*(.{1,160})$")
EXCLUDED = re.compile(r"示例|举例|例如|反例|历史版本|废弃|待确认|待澄清|AC[-_ ]?\d", re.I)
SUBJECT = (r"(?:(?:优惠|代金)?券(?:的)?(?:状态|有效性|是否有效|是否过期|有效期|过期与否)"
           r"|(?:退券|返券|退回优惠券|返还优惠券)(?:资格|条件|判定|规则|(?=按|以|依据))|是否(?:返券|退券))")
POINTS = {
    "首次受理时间": r"(?:首次|初次|第一次|首笔)受理(?:取消申请|申请)?",
    "支付回执时间": r"(?:支付回执|支付回调|支付回单)(?:到达)?",
    "支付完成时间": r"(?:付款|支付)(?:完成|成功)",
    "退款完成时间": r"退款(?:完成|成功)",
    "取消申请时间": r"(?:取消申请|提交取消申请)",
    "重试到达时间": r"重试到达",
}
CLOCKS = {name: re.compile(pattern + r"(?:的?(?:时刻|时间点?|时点))?") for name, pattern in POINTS.items()}
DAYS = re.compile(r"([0-9]{1,5}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])个?(工作日|自然日|日|天)")
SLOT = r"(?P<value>(?:术语)?[【「“\[][\w-]{2,30}[】」”\]]|[\w-]{2,30}?)"
REFUND = re.compile(rf"(退款时限|退款期限|退货期限|可退期)(?:为|是|按照|按|以){SLOT}(?:为准)?")
STOCK = re.compile(rf"(?:库存(?:的)?释放(?:数量|件数|量)(?:为|是|按照|按|以)|库存(?:仅|只能|只)?释放){SLOT}(?:为准)?")
RELEASE_ONLY = re.compile(rf"(?:仅|只能|只)释放{SLOT}的库存")
RELEASE = re.compile(rf"(?:库存)?(?:仅|只)?(?:按照|按){SLOT}释放(?:库存)?")
QUANTITIES = {
    "本次取消数量": re.compile(r"(?:本次|当次)(?:实际)?取消(?:的)?(?:商品)?(?:数量|件数)"),
    "整单数量": re.compile(r"(?:整单|订单总|整单商品|订单全部商品)(?:数量|件数)"),
}
ACTION = r"(?:判断|判定|确定|认定|计算|核定|校验)"
PREDICATE = re.compile(
    rf"(?:{SUBJECT}(?:的?(?:判定|判断|计算|校验)?(?:时点|基准|时间|依据)?)?(?:应|仍|均|改)?(?:以|按照|按|依据|取|采用|使用|为|：)|"
    rf"(?:按照|按|依据|以)){SLOT}(?:为准|为依据|为基准|为判定依据|{ACTION}(?:{SUBJECT})?)?$")
TITLE = re.compile(rf"{SUBJECT}(?:判定|判断|校验)?(?:规则|时间|时点|依据)?")
CONTINUATION = re.compile(r"(?:判断|判定|校验)?(?:的?依据|时点|时间|基准)?(?:为|是|采用|取|以|按照|按|依据|:|：)(.+)")
QUANTITY_TITLES = {"退款时限", "退款期限", "库存释放数量"}
NEGATIVE = re.compile(r"(?:不(?:再)?|不得|不能|禁止)(?:以|按|依据|采用|使用)[^，,。;；]{1,35}(?:为准|判断|判定|改判|为依据)")


@dataclass(frozen=True)
class Clause:
    subject: str
    text: str
    meaning: str
    lines: tuple
    evidence: tuple
    kind: str = "业务规则"
    value: str = ""
    policy: str = ""
    issue: str = ""

    @property
    def clock(self):
        return self.value if self.value in CLOCKS else ""


def norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).rstrip("。.!！;；")


def _point(value):
    return next((name for name, pattern in CLOCKS.items() if pattern.fullmatch(value)), "")


def _quantity(value):
    return next((name for name, pattern in QUANTITIES.items() if pattern.fullmatch(value)), "")


def _unquote(value):
    bracket = re.fullmatch(r"(?:术语)?[【「“\[]([\w-]{2,30})[】」”\]]", value)
    return bracket[1] if bracket else value


def _duration(value):
    match = DAYS.fullmatch(value)
    if not match:
        return ""
    number, unit = match.groups()
    digits = "零一二三四五六七八九"
    if "十" in number:
        tens, ones = number.split("十")
        count = digits.index(tens or "一") * 10 + digits.index(ones or "零")
    else:
        count = int(number) if number.isdecimal() else digits.index(number)
    return str(count) + ("工作日" if unit == "工作日" else "天")


def _rows(value):
    """Retain 1-based positions. Never learn a definition from an example or credential line."""
    fence, excluded, section = "", 0, 0
    for number, raw in enumerate(value.splitlines(), 1):
        text = BULLET.sub("", raw).strip()
        if fence:
            if text.startswith(fence) and not text.strip(fence[0]).strip():
                fence = ""
            continue
        if match := re.match(r"^\x60{3,}|^~{3,}", text):
            fence = match[0]
            section += 1
            continue
        if match := re.match(r"^(#+)\s*(.*)", text):
            level = len(match[1])
            section += 1
            if not excluded or level <= excluded:
                excluded = level if EXCLUDED.match(match[2]) else 0
            continue
        if not text:
            continue
        if (excluded or len(text) > 500 or text.startswith(">") or EXCLUDED.match(text)
                or text.endswith(("?", "？")) or team_evidence._SENSITIVE.search(text)):
            section += 1
            continue
        yield section, number, text


def _assignment(value):
    """Only a positive predicate in a coupon clause may identify the policy clock."""
    parts = re.split(r"[，,。;；]", value)
    if len(parts) == 2 and (head := re.match(SUBJECT, parts[0])) and NEGATIVE.fullmatch(parts[0][head.end():]):
        return _assignment(head[0] + parts[1])
    policy = "".join(part for part in parts if part and not NEGATIVE.fullmatch(part))
    if not re.search(SUBJECT, policy):
        return ""
    match = PREDICATE.fullmatch(policy)
    return match["value"] if match else ""


def _label(text):
    if match := NUMBER.match(text):
        return "BR-" + match[1], match[2]
    if match := NAMED.match(text):
        return match[1], match[2]
    return "", text


def _policy(meaning):
    if match := REFUND.fullmatch(meaning):
        topic = "退款时限" if match[1] == "退款期限" else match[1]
        # Return eligibility and refund completion are separate decisions.
        return "refund" if topic == "退款时限" else "", topic, match["value"], _duration
    if "库存" in meaning and (match := STOCK.fullmatch(meaning) or RELEASE.fullmatch(meaning)
                            or RELEASE_ONLY.fullmatch(meaning)):
        return "stock", STOCK_TOPIC, match["value"], _quantity
    return "coupon", TOPIC, _assignment(meaning), _point


def _glossary(rows):
    glossary = {}
    for _, n, raw in rows:
        if term := TERM.fullmatch(raw):
            target = _unquote(norm(term[2]))
            # Preserve links to redefined literal names. Fold synonyms only at a leaf.
            definitions = glossary.setdefault(norm(term[1]), {})
            definitions.setdefault(target, (n, raw))
    return glossary


def _resolve(token, glossary, normalize, used):
    """Walk one document-local reference chain. Never guess a branch or a unit."""
    name, seen, path = _unquote(token), set(), []
    while name in glossary:
        if name in seen:
            return "", path, f"术语【{name}】存在循环指代"
        if len(seen) >= MAX_HOPS:
            return "", path, f"术语指代超过 {MAX_HOPS} 层，请简化后复核"
        seen.add(name)
        used.add(name)
        choices = {}
        for target, row in glossary[name].items():
            key = (target in glossary, target if target in glossary else normalize(target) or target)
            choices.setdefault(key, (target, row))
            if len(choices) > 1:
                path.extend(r for _, r in choices.values())
                return "", path, f"术语【{name}】有多个不同定义"
        target, row = next(iter(choices.values()))
        path.append(row)
        if normalize(name) and normalize(name) != normalize(target):
            return "", path, f"术语【{name}】与其字面含义冲突"
        name = target
    literal = normalize(name)
    if not literal and (path or name != token or "或" in name or name.endswith(("口径", "基准", "窗口", "时点"))):
        return "", path, f"术语【{name}】缺少可核对的明确定义"
    return literal, path, ""


def clauses(value):
    rows = list(_rows(value))
    glossary = _glossary(rows)
    used = set()
    for i, (section, number, raw) in enumerate(rows):
        if TERM.fullmatch(raw):
            continue
        subject, body = _label(raw)
        meaning = norm(body)
        context = []
        head = re.match(SUBJECT, meaning)
        if EXCLUDED.match(meaning) or (head and NEGATIVE.fullmatch(meaning[head.end():])):
            continue
        if TITLE.fullmatch(meaning) or meaning in QUANTITY_TITLES:
            if i + 1 == len(rows) or section != rows[i + 1][0]:
                continue
            _, following, next_line = rows[i + 1]
            if not (match := CONTINUATION.fullmatch(norm(next_line))):
                continue
            context = [(number, raw)]
            number, raw = following, next_line
            meaning = (meaning + "为" if meaning in QUANTITY_TITLES else "券状态以") + match[1]
        policy, topic, token, normalize = _policy(meaning)
        point, path, issue = _resolve(token, glossary, normalize, used)
        if not point and not issue:
            if subject:
                yield Clause(subject, raw, norm(body), (number,), (raw,))
            continue
        evidence = context + path[::-1] + [(number, raw)]
        kind = "跨段术语" if path else "跨段" if context else "业务规则"
        text = raw
        if point and context:
            rule = f"券状态以{point}为准。" if policy == "coupon" else f"{topic}为{point}。"
            text = (subject + " " if subject else "") + rule
        elif point and path:
            # The same term can also appear in the rule name or subject.
            prefix, slot, suffix = raw.rpartition(token)
            if not slot:
                issue = "未能定位术语原文，请核对引用格式"
                point = ""
            else:
                text = prefix + point + suffix
        yield Clause(subject or topic, text, topic + "/" + (point or meaning),
                     tuple(n for n, _ in evidence), tuple(row for _, row in evidence),
                     kind, point, policy, issue)
    for alias, definitions in glossary.items():
        if alias not in used:
            for target, (n, raw) in definitions.items():
                meaning = _point(target) or _duration(target) or _quantity(target) or target
                yield Clause(f"术语【{alias}】", raw, meaning, (n,), (raw,), "业务术语")


def _source(clause):
    return dict(subject=clause.subject, lines=list(clause.lines), evidence=list(clause.evidence))


def issues(text):
    """Unresolved references also need clarification on a project's first version."""
    result, seen = [], {}
    for c in clauses(text):
        if c.issue:
            result.append(dict(_source(c), reason=c.issue))
        elif c.policy:
            previous = seen.setdefault(c.policy, c)
            if previous.value != c.value:
                result.append(dict(subject=c.subject, lines=list(previous.lines + c.lines),
                                   evidence=list(previous.evidence + c.evidence),
                                   reason="同一规则存在不同取值，请明确适用范围和唯一依据"))
    return result


def policies(text):
    """Only one unambiguous, supported value per policy can select an implementation."""
    candidates = {}
    for clause in clauses(text):
        if clause.policy:
            candidates.setdefault(clause.policy, {}).setdefault(clause.value, clause)
    result = {}
    for key, options in candidates.items():
        if len(options) != 1 or "" in options:
            continue
        point, clause = next(iter(options.items()))
        if key == "refund":
            value = point[:-1] if re.fullmatch(r"[1-9]\d*天", point) else None
        else:
            value = {"首次受理时间": "acceptedAt", "支付回执时间": "paidAt",
                     "本次取消数量": "cancelledQty", "整单数量": "orderQty"}.get(point)
        if value:
            result[key] = dict(_source(clause), value=value)
    return result


def coupon_clock(text):
    """Unknown, conflicting and unsupported clocks must not select a Git field."""
    value = policies(text).get("coupon", {}).get("value")
    return {"acceptedAt": "accepted_at", "paidAt": "paid_at"}.get(value)
