"""Bounded policy grammars for reusing an owner decision across requirement titles.

A scope is an applicability key, not a prediction. Unknown qualifiers must not
collapse to the default service, calendar or customer tier. A test input is
never an assertion of a threshold.
"""
import re

TOPICS = {
    "shipping": ("包邮门槛", r"包邮|免运费|免邮", "该配送方式的包邮门槛是多少元，按什么金额计算？"),
    "overtime": ("加班申报时限", r"加班.{0,40}(?:申请|申报)|(?:申请|申报).{0,12}加班",
                 "这类加班结束后，员工应在多少小时内申报？"),
    "support": ("首次响应时限", r"首次响应|首次回复|首响", "该服务从哪个时点起算，首次响应时限是多少分钟？"),
}
DIMENSIONS = {"shipping": r"门槛|满|多少|金额", "overtime": r"几小时|多少|时限|多久|何时",
              "support": r"分钟|多长|多久|时限|何时|计时"}

# Each head keeps the business qualifier. Queue admission, ticket receipt, and
# chat connection are different clocks even when all three belong to support.
_HEAD = {
    "shipping": re.compile(r"(?P<channel>普通快递|加急快递|普通配送|同城配送|次日达)(?:的)?(?:订单|包裹)?"),
    "overtime": re.compile(r"(?P<channel>工作日|休息日|周末|法定节假日)(?:的)?加班(?:结束后|结束起)?"),
    "support": re.compile(r"(?P<channel>普通工单|紧急工单|优先工单|在线客服)(?:在|自|从)?"
                          r"(?P<start>转入队列|进入队列|入队|收到工单|接入新会话)?(?:后|起)?"),
}
# Mapping a sentence in the body to an unrelated AC cannot transfer a decision.
_RELATED = {"shipping": r"包邮|运费|配送|快递|免邮|shipping_fee|freight",
            "overtime": r"加班|考勤|出勤|attendance|overtime",
            "support": r"客服|工单|坐席|首次响应|首响|support|response"}
_TIME = r"(?:时限|期限|时间窗口)"
_REPORT = r"(?:提交)?(?:加班)?(?:申报|申请)"
_FIRST = r"(?:首次响应|首次回复|首响)"
_FREE = r"(?:包邮|免运费|免邮)"
# Only a definite positive assertion with the expected unit can decide a value.
_COUNT = r"([1-9][0-9]{0,5})"
_DECISION = {
    "shipping": re.compile(rf"(?:(?:实付(?:金额)?|金额)?(?:满|达到){_COUNT}元(?:即可|可|享)?{_FREE}|"
                           rf"{_FREE}门槛(?:为|是|:)(?:实付满?)?{_COUNT}元)"),
    "overtime": re.compile(rf"(?:{_COUNT}小时内(?:完成)?{_REPORT}|{_REPORT}{_TIME}(?:为|是|:){_COUNT}小时)"),
    "support": re.compile(rf"(?:在?{_COUNT}分钟内(?:完成)?{_FIRST}|{_FIRST}{_TIME}(?:为|是|:){_COUNT}分钟)"),
}
_UNIT = {"shipping":"元", "overtime":"小时", "support":"分钟"}

_REFERENCE = r"(?:按(?:照)?|沿用|遵循)?(?:原有|原|既有|以往|现行|历史|之前的)(?:规则|标准|口径|约定|要求|门槛|时限|期限)"
_IMPLICIT = {
    "shipping": re.compile(rf"(?:在)?(?:重新结算时|支付前|结算时|下单时)?(?:{_REFERENCE}|照旧|照常)"
                           rf"(?:判断是否|判断|判定是否)?{_FREE}|{_FREE}(?:门槛)?(?:照旧|沿用原规则)"),
    "overtime": re.compile(rf"(?:员工|移动端|系统|平台)?(?:{_REFERENCE}|照旧|照常|尽快|及时)"
                           rf"(?:受理|完成)?{_REPORT}|{_REPORT}时限(?:照旧|沿用原规则)"),
    "support": re.compile(rf"(?:客服|坐席|在线客服)?(?:{_REFERENCE}|照旧|照常|尽快|及时)"
                          rf"(?:完成)?{_FIRST}|{_FIRST}时限(?:照旧|沿用原规则)"),
}
_AC = re.compile(r"^AC-[0-9]{1,8}(?![0-9])[\s:：、.-]*", re.I)
_EXAMPLE = re.compile(r"。(?=[^。]{1,60}仓\s+[A-Za-z0-9_-]+\s*的\s*service\.py\s*中[^。]+。?$)")


def _parts(key, text, *, criterion):
    from . import rule_semantics
    if key not in TOPICS or not isinstance(text, str):
        return "", ""
    if criterion:
        # Only the leading policy clause, never numbers inside Python examples.
        text = _AC.sub("", rule_semantics.BULLET.sub("", text.strip()))
        text = _EXAMPLE.split(text, maxsplit=1)[0]
    if re.search(r"\d\s+\d", text):
        return "", ""
    s = rule_semantics.norm(text)
    match = _HEAD[key].match(s)
    if not match:
        return "", ""
    scene = key + "/" + match["channel"]
    if key == "support":
        clock = match["start"]
        if clock in {"转入队列", "进入队列", "入队"}:
            clock = "入队"
        scene += "/" + (clock or "默认")
    return scene, s[match.end():].removeprefix(",")


def _read(key, text, *, criterion):
    scene, rest = _parts(key, text, criterion=criterion)
    if not scene:
        return "", ""
    if amount := _DECISION[key].fullmatch(rest):
        return scene, next(n for n in amount.groups() if n) + _UNIT[key]
    if criterion and _IMPLICIT[key].fullmatch(rest):
        return scene, ""
    return "", ""


def scope(topic, clause):
    """Return an eligible scene key, or empty when applicability is uncertain."""
    return _read(topic, clause, criterion=True)[0]


def value(topic, text, *, criterion=False):
    """Never strip example tails or other statements from the actual answer."""
    return _read(topic, text, criterion=criterion)[1]


def mentions_boundary(key, text, scene):
    """Unsupported units, ranges and compound policies cannot be safely ignored."""
    subject, rest = _parts(key, text, criterion=True)
    return bool(scene and subject == scene and re.search(TOPICS[key][1], text)
                and re.search(r"[0-9一二三四五六七八九十]+.*(?:元|角|分|小时|天|日|秒)", rest))


def anchor(key, text):
    """A missing dimension is worth checking even when its scope cannot be shared."""
    if not re.search(TOPICS[key][1], text):
        return False
    return bool(scope(key, text) or re.search(r"原|沿用|照旧|照常|尽快|及时|时限|期限|门槛|规则", text))


def anchors(rows, criteria, mapping):
    """Group equivalent references once, preserving separate service/time scopes."""
    by_line = {row["line"]: ac for ac, row in criteria.items()}
    for key in TOPICS:
        groups = {}
        for n, raw in rows.items():
            if not anchor(key, raw):
                continue
            ac = by_line.get(n) or mapping[f"L{n}"]
            scene = scope(key, raw)
            if n not in by_line:
                # The model may select only a related AC. If it abstains, require
                # a unique match before attaching a statement outside the AC.
                related = [cid for cid, target in criteria.items()
                           if re.search(_RELATED[key], target["text"], re.I)
                           and (not re.search(TOPICS[key][1], target["text"])
                                or scope(key, target["text"]) == scene)]
                if ac == "none" and len(related) == 1:
                    ac = related[0]
                if ac not in related:
                    continue
            group = groups.setdefault(scene or n, [n, []])
            if ac not in group[1]:
                group[1].append(ac)
            if n in by_line and group[0] not in by_line:
                group[0] = n
        for line, candidates in groups.values():
            yield key, line, candidates
