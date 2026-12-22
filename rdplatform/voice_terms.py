"""Short, project-local vocabulary for Qwen dictation. Never pass source text as a prompt."""
from collections import defaultdict
import json
import re
import unicodedata

from . import product_teams, rule_semantics, team_evidence, voice_worker
from .domain import PlatformError


LIMIT = 12
_LABEL = re.compile(r"^(?:(?:业务|专业|项目)?术语|关键词|热词|词汇)[：:]\s*(.+)$")
_NAMES = re.compile(r"[·，,、/；;：:|]+|\s+[—–-]\s+")
_CJK = re.compile(r"[\u3400-\u9fff]{3,20}")
_PROTECTED = frozenset("不无非未勿否禁止仅只")


def _name(value):
    if not isinstance(value, str) or len(value) > 48 or not value.isprintable():
        return ""
    text = " ".join(unicodedata.normalize("NFKC", value).split())
    return text if voice_worker.term_ok(text) and not team_evidence._SENSITIVE.search(text) else ""


def validate_custom(terms):
    if not isinstance(terms, list) or len(terms) > LIMIT:
        raise PlatformError("专业术语最多填写 12 项", 400)
    valid = {}
    for raw in terms:
        word = _name(raw)
        if not word:
            raise PlatformError("每项请填写不超过 20 字的专业名词，不含指令、凭据或换行", 400)
        valid.setdefault(word.casefold(), word)
    return list(valid.values())


def _sources(db, state, actor, scope):
    """Called only after documents._offline_scope, in the same read transaction."""
    pid = scope["project"]
    if doc := scope.get("document"):
        row = db.execute("""SELECT v.title,v.blocks FROM project_documents d JOIN document_versions v
                         USING(workspace,id) WHERE d.workspace=? AND d.project=? AND d.id=? AND v.version=d.latest""",
                         (actor.workspace, pid, doc)).fetchone()
        if row:
            content = "\n".join(b["text"] for b in json.loads(row[1]) if b["type"] != "code")
            yield row[0], content
    product = product_teams._assigned(state, pid)
    if not product:
        return
    library = product_teams.read_library(db, state, actor, dict(project=pid, product=product["id"]))
    for item in library["items"]:
        if item["project"] != pid or not item["current"] or item["role"] != "product":
            continue
        fields = item["fields"]
        if fields.get("复用范围") == "同题同条款":
            continue
        parts = [fields[key] for key in ("业务规则", "产品决策") if key in fields]
        parts.extend("关键词：" + fields[key] for key in ("匹配关键词", "适用对象") if key in fields)
        yield item["title"], "\n".join(parts)


def collect(db, state, current, scope):
    """Prefer explicit vocabulary. Do not promote either side of conflicting definitions."""
    words, titles, definitions = [], [], defaultdict(set)
    for title, text in _sources(db, state, current, scope):
        if not team_evidence._SENSITIVE.search(title):
            titles.extend(_NAMES.split(title))
        for _, _, line in rule_semantics._rows(text):
            if match := rule_semantics.TERM.fullmatch(line):
                word = _name(match[1])
                definitions[word.casefold()].add(match[2].rstrip("。").strip().casefold())
                words.append(word)
            elif match := _LABEL.fullmatch(line):
                words.extend(_NAMES.split(match[1]))
    chosen = {}
    for value in words + titles:
        word = _name(value)
        if len(word) >= 2 and len(definitions.get(word.casefold(), ())) < 2:
            chosen.setdefault(word.casefold(), word)
        if len(chosen) == LIMIT:
            break
    return list(chosen.values())


def suggestions(text, terms):
    """Suggest one-character Chinese lookalikes for review, never rewrite a transcript."""
    choices = defaultdict(set)
    pinned = set()
    for term in terms:
        if not _CJK.fullmatch(term):
            continue
        width = len(term)
        for start in range(len(text) - width + 1):
            end = start + width
            original = text[start:end]
            if term == original:
                pinned.update(range(start, end))
            elif _CJK.fullmatch(original) and (term[:2] == original[:2] or term[-2:] == original[-2:]):
                changed = [(a, b) for a, b in zip(term, original) if a != b]
                if len(changed) == 1 and _PROTECTED.isdisjoint(changed[0]):
                    choices[start, end].add(term)
    result = []
    for (start, end), candidates in sorted(choices.items()):
        if len(candidates) == 1 and pinned.isdisjoint(range(start, end)):
            result.append(dict(start=start, end=end, original=text[start:end], suggested=next(iter(candidates))))
            pinned.update(range(start, end))
            if len(result) == 5:
                break
    return result
