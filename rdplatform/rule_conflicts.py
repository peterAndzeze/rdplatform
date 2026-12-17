"""Conservative clause matching, separate from storage, authorization and approval."""
from hashlib import sha256
import json
import re
import unicodedata

from . import team_evidence
from .domain import PlatformError

NUMBER = re.compile(r"^BR[-_ ]?(\d{1,6})(?!\d)\s*[：:、.．]?\s*(.+)", re.I)
NAMED = re.compile(r"^(?:规则|业务规则)[【\[]([^】\]]{2,40})[】\]]\s*[：:]?\s*(.+)")
CLOCK = re.compile(r"券.{0,14}(?:以|按)(首次受理|支付回执|支付完成|退款完成|取消申请|重试到达)(?:时刻|时间)?(?:为准|判定|判断)")
BULLET = re.compile(r"^\s*(?:[-+*]\s+)?")
TOPIC = "券状态判定时间"


def _lines(value):
    in_code = False
    for raw in value.splitlines():
        text = BULLET.sub("", raw).strip()
        if text.startswith(("\x60\x60\x60", "~~~")):
            in_code = not in_code
        if (in_code or not text or len(text) > 500 or text.startswith((">", "#", "示例", "例如", "AC-"))
                or text.endswith(("?", "？")) or team_evidence._SENSITIVE.search(text)):
            continue
        match = NUMBER.match(text)
        if match:
            yield "BR-" + match[1], text, match[2]
        elif match := NAMED.match(text):
            yield match[1], text, match[2]
        elif match := CLOCK.search(text):
            yield TOPIC, text, match[1]


def _norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).rstrip("。.!！;；")


def detect(req, version, references, history):
    """Only compare an explicit, stable subject from a relevant prior source."""
    candidates = {}
    for item in references:
        if item["kind"] not in {"output", "decision", "ruling", "promotion"}:
            continue
        for label in ("业务规则", "产品决策"):
            for subject, line, meaning in _lines(item["fields"].get(label, "")):
                if subject not in candidates or item["kind"] == "ruling":
                    candidates[subject] = (item, line, meaning)
    conflicts = []
    proposed = {}
    for subject, new, meaning in _lines(version["source"]):
        if subject in candidates:
            proposed.setdefault(subject, {})[_norm(meaning)] = new
    for subject, alternatives in proposed.items():
        previous, old, prior = candidates[subject]
        if set(alternatives) == {_norm(prior)}:
            continue
        ambiguous = len(alternatives) > 1
        new = "\n".join(alternatives.values())
        proof = [req["id"], version["number"], version["source"], subject, new,
                 previous["id"], previous["digest"], old]
        cid = sha256(json.dumps(proof, ensure_ascii=False).encode()).hexdigest()
        record = next((d for d in reversed(history) if d["subject"] == subject), None)
        decision = record if record and record["conflict"] == cid else None
        external = previous["kind"] == "promotion"
        origin = ("已批准的跨项目规则" if external else
                  f"{previous['title']} · {previous['requirement']} v{previous['version']} · {previous['label']} r{previous['revision']}")
        conflicts.append(dict(id=cid, subject=subject, old=old, new=new, origin=origin,
                              decision=decision if not ambiguous else None, ambiguous=ambiguous, imported=external))
    return conflicts


def effective(text, conflicts):
    for c in conflicts:
        if d := c["decision"]:
            losing = c["new"] if d["choice"] == "old" else c["old"]
            text = text.replace(losing, d["rule"])
    return text


def product_fields(fields, conflicts):
    for c in conflicts:
        decision = c["decision"]
        if not decision:
            raise PlatformError("请先完成业务规则裁决", 409)
        rows = [line for subject, line, _ in _lines(fields["rules"]) if subject == c["subject"]]
        if not rows or set(rows) != {decision["rule"]} or any(effective(v, [c]) != v for v in fields.values()):
            raise PlatformError(f"请在业务规则中单独一行保留 {c['subject']} 裁决原句，移除冲突提案", 409)


def required(conflicts):
    if any(not c["decision"] for c in conflicts):
        raise PlatformError("存在未裁决的业务规则，请先在产品团队完成裁决", 409)
    return [dict(id=c["id"], rule=c["decision"]["rule"], revision=c["decision"]["revision"]) for c in conflicts]
