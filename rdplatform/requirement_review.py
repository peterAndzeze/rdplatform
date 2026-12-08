"""Review deterministic, source-linked requirement items within a project."""

import json
import re
from hashlib import sha256

from . import access
from .domain import PlatformError, now


HEADING = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
LIST = re.compile(r"^\s*(?:[-+*]\s+|(?:\d{1,4}|[一二三四五六七八九十]+)(?:[.)]\s+|[、）]\s*)|[（(][一二三四五六七八九十\d]+[）)]\s*)")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
REPO_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
SECTION_KINDS = (
    ("clarification", re.compile(r"澄清|待确认|待定|待补充|未决|疑问|开放问题|clarifications?|questions?|open issues?|\bTBD\b", re.I)),
    ("scenario", re.compile(r"验收|场景|用例|测试|acceptance|scenarios?|test cases?", re.I)),
    ("rule", re.compile(r"规则|约束|限制|校验|兼容|rules?|constraints?|validation", re.I)),
    ("service", re.compile(r"服务|仓库|模块|组件|services?|repositor(?:y|ies)|modules?|components?", re.I)),
    ("requirement", re.compile(r"需求|范围|目标|背景|overview|scope|requirements?|objectives?", re.I)),
)
EXPLICIT_ITEM = (
    ("clarification", re.compile(r"^(?:待确认|待澄清|待定|待补充|未决|疑问|问题\s*[:：]|\bTBD\b|\bclarify\b)", re.I)),
    ("scenario", re.compile(r"^(?:AC[-_ ]?\d+\b|场景|验收[:：]|用例|\b(?:given|when|then|scenario)\b)", re.I)),
    ("service", re.compile(r"^(?:影响服务|受影响服务|(?:服务|仓库|模块|组件)\s*[:：]|\b(?:service|repo|repository|module)\s*:)", re.I)),
    ("rule", re.compile(r"^(?:业务规则|规则[:：]|必须|不得|禁止|不能|\b(?:must|shall|never)\b)", re.I)),
)
DECISIONS = {"adopted", "dismissed", "clarify"}
REQUIRED = {"requirement", "version", "item", "decision", "expected_revision"}
OPTIONAL = {"repos", "note"}
MAX_SOURCE = 20_000
MAX_NOTE = 500


def _table_row(line):
    return line.strip().startswith("|") and line.count("|") > 1


def _table_divider(line):
    return _table_row(line) and bool(re.fullmatch(r"[\s|:\-]+", line))


def _kind(body, context):
    plain = LIST.sub("", body, count=1).lstrip()
    if plain.rstrip().endswith(("?", "？")):
        return "clarification"
    return next((kind for kind, pattern in EXPLICIT_ITEM if pattern.match(plain)), context)


def _blocks(lines, *, word):
    headings, index = [], 0
    while index < len(lines):
        line = lines[index]
        start = index
        index += 1
        if not line.strip() or _table_divider(line):
            continue
        if heading := HEADING.fullmatch(line):
            level, label = len(heading[1]), heading[2]
            while headings and headings[-1][0] >= level:
                headings.pop()
            parent = headings[-1][1] if headings else "requirement"
            headings.append((level, next((kind for kind, pattern in SECTION_KINDS if pattern.search(label)), parent)))
            continue
        context = headings[-1][1] if headings else "requirement"
        if fence := FENCE.fullmatch(line):
            while index < len(lines):
                closing = FENCE.fullmatch(lines[index])
                index += 1
                if closing and closing[1].startswith(fence[1]) and not closing[2].strip():
                    break
        else:
            if not word and not _table_row(line):
                is_list = LIST.match(line)
                while index < len(lines):
                    next_line = lines[index]
                    if (not next_line.strip() or HEADING.fullmatch(next_line) or LIST.match(next_line)
                            or _table_row(next_line) or FENCE.fullmatch(next_line)
                            or (is_list and not next_line.startswith(("  ", "\t")))):
                        break
                    index += 1
        body = "\n".join(lines[start:index])
        yield start + 1, index, context if fence else _kind(body, context), body


def _items(req, version_row, project):
    source = version_row["source"]
    if req["project"] != project["id"]:
        raise PlatformError("需求不属于当前项目", 404)
    if not isinstance(source, str) or len(source) > MAX_SOURCE:
        raise PlatformError("用于核对的原文大小不符合要求", 400)
    repos = access.project_repositories(project)
    word = version_row.get("filename", "").lower().endswith(".docx")
    for start, end, kind, body in _blocks(source.splitlines(), word=word):
        identity = json.dumps([req["id"], version_row["number"], kind, start, end, body], separators=(",", ":")).encode()
        tokens = {token.rstrip(".") for token in REPO_TOKEN.findall(body)}
        yield {"id": sha256(identity).hexdigest()[:24], "kind": kind, "text": body,
               "start_line": start, "end_line": end, "proposed_repos": [repo for repo in repos if repo in tokens]}


def public(req, version_row, project, sheet):
    """Project the frozen source and its recorded decisions without modifying the sheet."""
    sheet = sheet or {}
    decisions = sheet.get("decisions", {})
    items = []
    for item in _items(req, version_row, project):
        saved = decisions.get(item["id"], {})
        item.update(decision=saved.get("decision", "pending"), repos=list(saved.get("repos", ())), note=saved.get("note", ""))
        if "reviewed_by" in saved:
            item.update(reviewed_by=dict(saved["reviewed_by"]), reviewed_at=saved["reviewed_at"])
        items.append(item)
    return {"revision": sheet.get("revision", 0), "items": items}


def _note(payload):
    note = payload.get("note", "")
    if not isinstance(note, str) or len(note) > MAX_NOTE or "\0" in note:
        raise PlatformError(f"核对说明须为 {MAX_NOTE} 字以内的文本", 400)
    try:
        note.encode("utf-8")
    except UnicodeEncodeError as error:
        raise PlatformError("核对说明包含无法保存的字符", 400) from error
    return note.strip()


def _target_repos(payload, item, decision, project):
    default = item["proposed_repos"] if decision == "adopted" and item["kind"] != "clarification" else []
    repos = payload.get("repos", default)
    known = access.project_repositories(project)
    if (not isinstance(repos, list) or len(repos) > len(known)
            or not all(isinstance(repo, str) and repo in known for repo in repos) or len(set(repos)) != len(repos)):
        raise PlatformError("请只选择当前项目的仓库，每个仓库只能选择一次", 400)
    if decision == "adopted" and item["kind"] != "clarification" and not repos:
        raise PlatformError("请为采纳的条目至少选择一个项目仓库", 400)
    return [repo for repo in known if repo in repos]


def review(req, version_row, project, sheet, actor, payload):
    """Validate and record a single decision in the caller's write transaction."""
    if actor.role not in {"owner", "editor"}:
        raise PlatformError("当前身份不能核对需求条目", 403)
    if (not isinstance(payload, dict) or not REQUIRED <= payload.keys() <= REQUIRED | OPTIONAL
            or type(payload["version"]) is not int or not isinstance(payload["item"], str)
            or not re.fullmatch(r"[0-9a-f]{24}", payload["item"]) or type(payload["expected_revision"]) is not int
            or not isinstance(payload["decision"], str) or payload["decision"] not in DECISIONS):
        raise PlatformError("需求核对字段不完整或无效", 400)
    if (payload["requirement"], payload["version"]) != (req["id"], version_row["number"]):
        raise PlatformError("需求版本不属于当前核对表", 404)
    if (sheet.get("plan") or {}).get("status") == "approved":
        raise PlatformError("已批准设计方案的核对表不能修改", 409)
    if payload["expected_revision"] != sheet.get("revision", 0):
        raise PlatformError("核对表已更新，请重新查看后提交", 409)
    result = public(req, version_row, project, sheet)
    item = next((item for item in result["items"] if item["id"] == payload["item"]), None)
    if item is None:
        raise PlatformError("条目不属于当前需求版本", 404)
    decision = payload["decision"]
    note = _note(payload)
    if not note and (decision != "adopted" or item["kind"] == "clarification"):
        raise PlatformError("请填写澄清结论或处理理由", 400)
    stored = {"decision": decision, "repos": _target_repos(payload, item, decision, project), "note": note,
              "reviewed_by": {"id": actor.identity, "name": actor.name}, "reviewed_at": now()}
    sheet.setdefault("decisions", {})[item["id"]] = stored
    sheet["revision"] = result["revision"] = result["revision"] + 1
    item.update({**stored, "repos": list(stored["repos"]), "reviewed_by": dict(stored["reviewed_by"])})
    return result
