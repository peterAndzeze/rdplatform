"""Ground a limited set of policy statements in their own document, never in a global glossary."""
from dataclasses import dataclass
import re
import unicodedata

from . import team_evidence

TOPIC = "券状态判定时间"
NUMBER = re.compile(r"^BR[-_ ]?(\d{1,6})(?!\d)\s*[：:、.．]?\s*(.+)", re.I)
NAMED = re.compile(r"^(?:规则|业务规则)[【\[]([^】\]]{2,40})[】\]]\s*[：:]?\s*(.+)")
BULLET = re.compile(r"^\s*(?:[-+*]\s+)?")
TERM = re.compile(r"^(?:(?:业务)?术语\s*)?[【「“\[]([\w-]{2,30})[】」”\]]\s*(?:是指|定义为|指|即|[:：])\s*(.{1,160})$")
EXCLUDED = re.compile(r"示例|举例|例如|反例|历史版本|废弃|待确认|待澄清|AC[-_ ]?\d", re.I)
SUBJECT = (r"(?:(?:优惠|代金)?券(?:的)?(?:状态|有效性|是否有效|是否过期|有效期|过期与否)"
           r"|(?:退券|返券|退回优惠券|返还优惠券)(?:资格|条件|判定)|是否(?:返券|退券))")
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
REFUND = re.compile(r"(退款时限|退货期限|可退期)(?:为|是|按|以)([\w-]{2,30}?)(?:为准)?")
SLOT = r"(?P<value>[\w-]{2,30}?)"
ACTION = r"(?:判断|判定|确定|认定|计算|核定|校验)"
PREDICATE = re.compile(
    rf"(?:{SUBJECT}(?:的?(?:判定|判断|计算|校验)?(?:时点|基准|时间|依据)?)?(?:应|仍|均|改)?(?:以|按|按照|依据|取|采用|使用|为|：)|"
    rf"(?:按|依据|以)){SLOT}(?:为准|为依据|为基准|为判定依据|{ACTION}(?:{SUBJECT})?)?$")
TITLE = re.compile(rf"{SUBJECT}(?:判定|判断|校验)?(?:规则|时间|时点|依据)?")
CONTINUATION = re.compile(r"(?:判断|判定|校验)?(?:的?依据|时点|时间|基准)?(?:为|是|采用|取|以|按|依据|:|：)(.+)")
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

    @property
    def clock(self):
        return self.value if self.value in CLOCKS else ""


def norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).rstrip("。.!！;；")


def _point(value):
    return next((name for name, pattern in CLOCKS.items() if pattern.fullmatch(value)), "")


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


def clauses(value):
    rows = list(_rows(value))
    glossary = {}
    for _, n, raw in rows:
        if term := TERM.fullmatch(raw):
            meaning = norm(term[2])
            # Two distinct definitions suffice to require clarification.
            definitions = glossary.setdefault(term[1], {})
            if len(definitions) < 2:
                definitions.setdefault(_point(meaning) or _duration(meaning) or meaning, (n, raw))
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
        if TITLE.fullmatch(meaning):
            if i + 1 == len(rows) or section != rows[i + 1][0]:
                continue
            _, following, next_line = rows[i + 1]
            if not (match := CONTINUATION.fullmatch(norm(next_line))):
                continue
            context = [(number, raw)]
            number, raw = following, next_line
            meaning = "券状态以" + match[1]
        refund = REFUND.fullmatch(meaning)
        token = refund[2] if refund else _assignment(meaning)
        topic = refund[1] if refund else TOPIC
        normalize = _duration if refund else _point
        literal = normalize(token)
        choices = dict(glossary.get(token, {}))
        if choices:
            used.add(token)
        # A local glossary must not override a literal clock or a numeric duration.
        if literal or not choices:
            choices.setdefault(literal, None)
        for point, definition in choices.items():
            if not normalize(point):
                if subject:
                    yield Clause(subject, raw, norm(body), (number,), (raw,))
                continue
            evidence = context + ([definition] if definition else []) + [(number, raw)]
            kind = "跨段术语" if definition else "跨段" if context else "业务规则"
            if context:
                text = (subject + " " if subject else "") + f"券状态以{point}为准。"
            elif definition:
                # The same term can also appear in the rule name or subject.
                prefix, slot, suffix = raw.rpartition(token)
                if not slot:
                    continue
                text = prefix + point + suffix
            else:
                text = raw
            yield Clause(subject or topic, text, topic + "/" + point, tuple(n for n, _ in evidence),
                         tuple(row for _, row in evidence), kind, point)
    for alias, definitions in glossary.items():
        if alias not in used:
            for meaning, (n, raw) in definitions.items():
                yield Clause(f"术语【{alias}】", raw, meaning, (n,), (raw,), "业务术语")


def coupon_clock(text):
    """Unknown, conflicting and unsupported clocks must not select a Git field."""
    clocks = {c.clock for c in clauses(text) if c.clock}
    if len(clocks) != 1:
        return None
    return {"首次受理时间": "accepted_at", "支付回执时间": "paid_at"}.get(clocks.pop())
