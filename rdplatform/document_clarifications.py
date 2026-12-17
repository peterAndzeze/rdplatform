"""Check for missing measurable conditions after local model inference."""
import re

_NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|[零〇一二三四五六七八九十百千万两半]+)"
_TIME = _NUMBER + r"\s*(?:秒钟?|分钟|小时|个?工作日|天|周|个?月|年)"
# A cue isn't enough: look for a specified value in the same clause.
_CHECKS = [
    (r"尽快|(?<![不未])及时|短时间内|稍后|尽早|尽速|第一时间", _TIME + r"|截止至|当天|次日",
     r"时限|多久|几分钟|多少分钟|多长时间|截止|何时|最迟", "完成时限是多少，从哪个事件开始计时？"),
    (r"(?:重试|尝试|重新发送|重发|补发).{0,6}(?:若干|几|多|数)次|(?:若干|多)次重试",
     _NUMBER + r"\s*次", r"几次|多少次|次数", "最多允许的次数是多少，达到上限后如何处理？"),
    (r"定期(?!存款|理财|合同|产品)|不定时|每隔一段时间|周期性|隔一段时间", _TIME + r"|每(?:日|天|周|月|小时)",
     r"周期|间隔|频率|多久", "执行间隔是多少，首次执行从何时算起？"),
    (r"大额|高额|金额较大|较高额度|超过一定(?:金额|数量|额度)|超出一定范围",
     _NUMBER + r"\s*(?:万?元|积分|笔|份|件|%|个)|(?:大于|满足|超过|不少于|达到|[≥>])\s*" + _NUMBER,
     r"阈值|金额|门槛|界限|多少|达到|超过", "触发阈值是多少，等于阈值时是否触发？"),
]
_CHECKS = [(re.compile(cue), re.compile(value), re.compile(intent), prompt)
           for cue, value, intent, prompt in _CHECKS]


def complete(sources, scenarios, questions):
    """Keep the original anchor and avoid asking twice about the same missing condition."""
    needed = set()
    for index, row in enumerate([*sources, *scenarios.values()], 1):
        for part in re.split(r"[。；;！\n]", row["text"]):
            if not part or re.search(r"(?:禁止|不要|不得)(?:使用|写|采用)|(?:示例|反例|样例)[:：]", part):
                continue
            for cue, value, intent, prompt in _CHECKS:
                match = cue.search(part)
                if not match:
                    continue
                # A retention period in a preceding clause cannot resolve how
                # soon a notification in this clause needs to be sent.
                begin = max(part.rfind(mark, 0, match.start()) for mark in ("，", ",")) + 1
                if value.search(part, begin):
                    continue
                if index <= len(sources):
                    needed.add(index)
                if not any(q["block"] == row["block"] and q.get("line") == row.get("line")
                           and q["excerpt"] == row["text"] and intent.search(q["text"]) for q in questions):
                    questions.append({**{k: row[k] for k in ("block", "line") if k in row},
                                      "excerpt": row["text"], "text": prompt})
    return needed
