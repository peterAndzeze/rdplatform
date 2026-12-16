"""Human-reviewed service evidence bound to immutable onboarding commits."""

import json
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import PurePosixPath

from . import access, tracked_knowledge
from .domain import PlatformError, activity, now, text
from .git_workspace import GIT_OBJECT_ID, GitWorkspace


PREVIEW = "preview_service_catalog"
REVIEW = "review_service_catalog"
MAX_FINDINGS = 80
FIELDS = {"project", "repo", "expected_revision", "proof", "owner", "environment", "data_scope", "selected"}
PATH = r"""['"](/[\w./{}:-]{0,160})['"]"""
VERBS = r"(get|put|post|delete|patch)"
ROUTE = re.compile(r"^@?(?:app|router|api|server)\." + VERBS + r"\(\s*" + PATH, re.I)
CLIENT = re.compile(r"\b(?:axios|requests|httpx|client)\." + VERBS + r"\(\s*" + PATH, re.I)
SPRING = re.compile(r"^@" + VERBS + r"Mapping\(\s*(?:(?:value|path)\s*=\s*)?" + PATH, re.I)
TOPIC = r"""['"]([A-Za-z][A-Za-z0-9_.-]{1,100})['"]"""
EVENT = re.compile(r"\b(publish|emit|subscribe|kafkaTemplate\.send|KafkaListener|RabbitListener)"
                   r"\(\s*(?:(?:topics|queues)\s*=\s*)?" + TOPIC)
TABLE = re.compile(r"""(?:^@Table(?:Name)?\(\s*(?:name\s*=\s*)?|^__tablename__\s*=\s*)['"]([\w.]{1,100})['"]""")
DDL = re.compile(r'^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"]?([A-Za-z_][\w.]{0,99})\b', re.I)
HANDLER = re.compile(r"^def do_(GET|POST|PUT|DELETE|PATCH)\(")
CONDITION = re.compile(r"^(?:if|elif) path == " + PATH + r"\s*:")
OWNERS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
SOURCE = {".py", ".java", ".kt", ".js", ".ts", ".mjs", ".sql", ".go"}
IGNORED = {"node_modules", "vendor", "dist", "target", ".venv", "tests", "test", "build"}


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# Discovery and delivery must use the same spelling, line numbers, literal
# boundaries and comment handling. Never import or execute repository code.
_GO_VERB = r"(GET|POST|PUT|DELETE|PATCH)"
_GO_PATH = r'"(/[\w./{}:-]{0,160})"'
_GO_PATTERN = r'"' + _GO_VERB + r' +(/[\w./{}:-]{0,160})"'
_GO_HTTP = re.compile(r"^(?:http|mux)\.Handle(?:Func)?\(\s*" + _GO_PATTERN + r"\s*,")
_GO_GIN = re.compile(r"^(r|router|engine|api|server)\." + _GO_VERB + r"\(\s*" + _GO_PATH + r"\s*,")
_GO_GROUP = re.compile(r"^[ \t]*(?:var[ \t]+)?(\w+)[ \t]*:?=[ \t]*\w+\.Group\(", re.M)
_GO_REQUEST = re.compile(
    r'\bhttp\.(?:NewRequest\(\s*|NewRequestWithContext\(\s*[\w.]+\s*,\s*)'
    r'(?:"' + _GO_VERB + r'"|http\.Method(Get|Post|Put|Delete|Patch))\s*,\s*' + _GO_PATH + r'\s*,')
_GO_CLIENT = re.compile(r"\b(?:http|client)\.(Get|Post)\(\s*" + _GO_PATH + r"\s*[,)]")
_GO_EVENT = re.compile(r'\b(Publish|Emit|Subscribe|QueueSubscribe)\(\s*"([A-Za-z][\w.-]{1,100})"\s*[,)]', re.ASCII)
_SPRING_METHOD = r"method\s*=\s*RequestMethod\.(GET|POST|PUT|DELETE|PATCH)"
_SPRING_PATH = r"(?:(?:value|path)\s*=\s*)?" + PATH
_REQUEST_MAPPING = re.compile(r"^@RequestMapping\s*\(([^)]*)\)")
_CLASS = re.compile(r"^(?:(?:public|protected|private|internal|final|abstract|open|static)\s+)*(?:class|interface)\s")
_PATH_FIRST = re.compile(_SPRING_PATH + r"\s*,\s*" + _SPRING_METHOD)
_METHOD_FIRST = re.compile(_SPRING_METHOD + r"\s*,\s*" + _SPRING_PATH)
_LITERAL = re.compile(PATH + "|" + TOPIC + "|" + _GO_PATTERN + r"""|['"][\w.]+['"]""")
_STRINGS = r'"(?:\\.|[^"\\\n])*"' + "|" + r"'(?:\\.|[^'\\\n])*'"
_TEXT_BLOCK = r'"""[\s\S]*?(?:"""|\Z)'
_PYTHON = re.compile(_TEXT_BLOCK + r"|'''[\s\S]*?(?:'''|\Z)|#[^\n]*|" + _STRINGS)
_OTHER = re.compile(_TEXT_BLOCK + r"|//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|`(?:\\.|[^`\\])*`|" + _STRINGS)
_GO = re.compile(r"//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|`[^`]*(?:`|\Z)|" + _STRINGS)


def _mask(match):
    token = match.group()
    if _LITERAL.fullmatch(token):
        return token
    return re.sub(r"[^\n]", " " if token.startswith(("#", "//", "/*")) else "?", token)


def _go_facts(source):
    # Receivers obtained from Group carry a prefix not expressed on the route.
    # Suppress those receiver names rather than treating relative paths as roots.
    groups = set(_GO_GROUP.findall(source))
    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.strip()
        if not line or len(line) > 1600:
            continue
        if match := _GO_HTTP.match(line):
            yield "route", f"{match[1]} {match[2]}", number
        elif (match := _GO_GIN.match(line)) and match[1] not in groups:
            yield "route", f"{match[2]} {match[3]}", number
        if match := _GO_REQUEST.search(line):
            yield "call", f"{(match[1] or match[2]).upper()} {match[3]}", number
        elif match := _GO_CLIENT.search(line):
            yield "call", f"{match[1].upper()} {match[2]}", number
        if match := _GO_EVENT.search(line):
            yield "publish" if match[1] in {"Publish", "Emit"} else "subscribe", match[2], number


def _complete(match, line):
    return match and line[match.end():].lstrip().startswith((")", ","))


def _facts(path, source, *, strict=False):
    """Literal declarations only. Results are candidates until a reviewer elects them."""
    if path.endswith(".go"):
        yield from _go_facts(_GO.sub(_mask, source))
        return
    spring = path.endswith((".java", ".kt"))
    if not path.endswith(".sql"):
        source = (_PYTHON if path.endswith(".py") else _OTHER).sub(_mask, source)
    prefix, handler, pending_prefix = "", None, False
    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", "//", "/*", "*", "--")):
            continue
        if spring and _CLASS.match(line):
            if not pending_prefix:
                prefix = ""
            pending_prefix = False
        if spring and line.startswith("@RequestMapping"):
            mapping = _REQUEST_MAPPING.match(line) if len(line) <= 1600 else None
            args = mapping[1].strip() if mapping else ""
            if base := re.fullmatch(_SPRING_PATH, args):
                prefix = base[1].rstrip("/")
                pending_prefix = True
            elif resolved := _PATH_FIRST.fullmatch(args):
                if prefix is not None:
                    yield "route", f"{resolved[2]} {prefix}{resolved[1]}", number
            elif resolved := _METHOD_FIRST.fullmatch(args):
                if prefix is not None:
                    yield "route", f"{resolved[1]} {prefix}{resolved[2]}", number
            elif strict:
                raise ValueError("unsupported Spring mapping")
            else:
                prefix = None
                pending_prefix = True
            continue
        if len(line) > 1600:
            continue
        if path.endswith(".py") and line.startswith(("def ", "class ")):
            verb = HANDLER.match(line)
            handler = verb[1] if verb else None
        if _complete(match := ROUTE.match(line), line):
            yield "route", f"{match[1].upper()} {match[2]}", number
        elif spring and prefix is not None and _complete(match := SPRING.match(line), line):
            yield "route", f"{match[1].upper()} {prefix}{match[2]}", number
        elif handler and (match := CONDITION.match(line)):
            yield "route", f"{handler} {match[1]}", number
        if _complete(match := CLIENT.search(line), line):
            yield "call", f"{match[1].upper()} {match[2]}", number
        if _complete(match := EVENT.search(line), line):
            kind = "publish" if match[1] in {"publish", "emit", "kafkaTemplate.send"} else "subscribe"
            yield kind, match[2], number
        if match := TABLE.match(line) or (path.endswith(".sql") and DDL.match(line)):
            yield "table", match[1], number


def _scan(repository, commit):
    if GitWorkspace.git(repository, "cat-file", "-t", commit, local_only=True).stdout.strip() != "commit":
        raise ValueError("missing commit")
    files, limited = tracked_knowledge._baseline_files(repository, commit, ("codeowners", "controller", "route", "api"))
    selected = []
    for entry in files:
        name = PurePosixPath(entry[0])
        if entry[0] in OWNERS or (name.suffix in SOURCE and not IGNORED.intersection(name.parts)
                                   and not name.name.endswith((".min.js", ".test.js", ".spec.ts", "_test.go"))):
            selected.append(entry)
    rows, hints, count = [], {}, 0
    for path, blob in tracked_knowledge.baseline_blobs(repository, selected):
        if b"\0" in blob:
            limited = True
            continue
        try:
            source = blob.decode("utf-8")
        except UnicodeError:
            limited = True
            continue
        count += 1
        if path in OWNERS:
            for number, line in enumerate(source.splitlines(), 1):
                if hint := re.fullmatch(r"\s*\*\s+(@[\w-]+(?:/[\w-]+)?)\s*(?:#.*)?", line):
                    hints[path] = {"path": path, "line": number, "value": hint[1]}
            continue
        limited |= any(len(line) > 1600 for line in source.splitlines())
        for kind, value, number in _facts(path, source):
            if len(rows) >= MAX_FINDINGS:
                limited = True
                break
            rows.append({"kind": kind, "value": value, "path": path, "line": number,
                         "id": _hash([commit, path, number, kind, value])[:24]})
        if len(rows) >= MAX_FINDINGS and count < len(selected):
            limited = True
            break
    return rows, count, limited, next((hints[p] for p in OWNERS if p in hints), None)


def profiles(state, project):
    saved = state.get("service_catalogs", {}).get(project["id"], {})
    return {r["name"]: saved[r["name"]] for r in (project.get("onboarding") or {}).get("repos", ())
            if r["name"] in saved and saved[r["name"]]["pin"] == _hash(r)}


def _links(profiles):
    sources, clients = defaultdict(set), set()
    for repo, profile in profiles.items():
        for row in profile["facts"]:
            kind, value = row["kind"], row["value"]
            if kind in {"route", "publish"}:
                sources[kind, value].add(repo)
            elif kind in {"call", "subscribe"}:
                clients.add((repo, "route" if kind == "call" else "publish", value))
    for downstream, kind, value in sorted(clients):
        providers = sources[kind, value]
        if len(providers) == 1 and downstream not in providers:
            yield {"upstream": next(iter(providers)), "downstream": downstream, "value": value, "kind": kind}


def preview(platform, state, actor, payload):
    if payload.keys() != {"project", "repo"}:
        raise PlatformError("请选择一个已接入的项目仓库", 400)
    key, repo = payload["project"], payload["repo"]
    access.require(state, actor, key)
    project = state["projects"][key]
    access.require(state, actor, key, repos=access.project_repositories(project))
    entries = (project.get("onboarding") or {}).get("repos", ())
    snapshot = next((r for r in entries if r["name"] == repo), None)
    if project.get("mode") != "existing" or not snapshot or repo not in access.project_repositories(project):
        raise PlatformError("该仓库没有已登记的接入快照", 404)
    reviewed = profiles(state, project)
    revision = state.get("service_catalogs", {}).get(key, {}).get(repo, {}).get("revision", 0)
    commit = snapshot.get("baseline")
    view = {"project": key, "name": project["name"], "repo": repo, "branch": snapshot["branch"],
            "repos": [r["name"] for r in entries], "reviewed": list(reviewed),
            "baseline": commit, "revision": revision, "review": None, "can_review": False,
            "proof": None, "candidates": [], "links": [], "owner_hint": None, "files": 0, "limited": False}
    if not commit or not GIT_OBJECT_ID.fullmatch(commit):
        return {**view, "gap": "接入时没有固定提交。请先在项目管理中核对仓库来源和同步状态。"}
    try:
        repository = tracked_knowledge._onboarding_repository(platform, state, snapshot)
        rows, count, limited, hint = _scan(repository, commit)
    except tracked_knowledge.READ_ERRORS:
        return {**view, "gap": "无法读取接入提交或 Git 来源已变化，请核对授权和本地绑定。"}
    proof = _hash([state["workspace"], key, snapshot, rows, count, limited, hint])
    return {**view, "proof": proof, "candidates": rows, "files": count, "limited": limited,
            "owner_hint": hint, "can_review": actor.role == "owner", "review": reviewed.get(repo),
            "links": list(_links(reviewed))}


def review(platform, state, actor, payload):
    if payload.keys() != FIELDS or type(payload["expected_revision"]) is not int:
        raise PlatformError("服务核对字段不完整或无效", 400)
    key, repo = payload["project"], payload["repo"]
    view = preview(platform, state, actor, {"project": key, "repo": repo})
    if (not view["can_review"] or not view["proof"] or payload["proof"] != view["proof"]
            or payload["expected_revision"] != view["revision"]):
        raise PlatformError("接入证据或核对版本已变化，请重新查看", 409)
    ids = payload["selected"]
    known = {r["id"] for r in view["candidates"]}
    if (not isinstance(ids, list) or not all(isinstance(v, str) and v in known for v in ids)
            or len(ids) != len(set(ids))):
        raise PlatformError("请选择此次扫描中不重复的证据", 400)
    fields = {field: text(payload, field, size) for field, size in (("owner", 80), ("environment", 100), ("data_scope", 300))}
    if any("\0" in value for value in fields.values()):
        raise PlatformError("服务信息含无效字符", 400)
    project = state["projects"][key]
    snapshot = next(r for r in project["onboarding"]["repos"] if r["name"] == repo)
    record = {**fields, "revision": view["revision"] + 1, "reviewer": actor.identity, "at": now(),
              "baseline": view["baseline"], "proof": view["proof"], "pin": _hash(snapshot),
              "facts": [r for r in view["candidates"] if r["id"] in ids]}
    state.setdefault("service_catalogs", {}).setdefault(key, {})[repo] = record
    activity(state, "已核对服务基线", f"{repo} · {len(ids)} 项证据 · 第 {record['revision']} 版", key, actor=actor)
    reviewed = profiles(state, project)
    return {**view, "revision": record["revision"], "review": record, "reviewed": list(reviewed),
            "links": list(_links(reviewed))}


def context(state, project, sheet):
    # Once review starts, keep the exact evidence shown for that requirement version.
    if sheet is not None:
        return sheet.get("service_context", {})
    reviewed = profiles(state, project)
    if not reviewed:
        return {}
    return {"sha256": _hash(reviewed), "profiles": reviewed, "links": list(_links(reviewed))}


def annotate(result, catalog):
    if not catalog:
        return
    index = defaultdict(list)
    for repo, profile in catalog["profiles"].items():
        for fact in profile["facts"]:
            token = fact["value"].split(" ", 1)[-1]
            if token != "/":
                index[token].append({**fact, "repo": repo, "owner": profile["owner"], "baseline": profile["baseline"]})
    adopted = set()
    for item in result["items"]:
        tokens = dict.fromkeys((verb.upper(), token.rstrip(".")) for verb, token in re.findall(
            r"(?:\b(GET|POST|DELETE|PUT|PATCH)\s+)?([A-Za-z0-9_./{}:-]+)", item["text"], re.I))
        refs = [ref for (verb, token) in tokens for ref in index.get(token, ())
                if not verb or not token.startswith("/") or ref["value"].startswith(verb + " ")]
        if refs:
            item["references"] = refs[:12]
            names = {r["repo"] for r in refs}
            item["proposed_repos"] = [repo for repo in result["repo_options"]
                                      if repo in names or repo in item["proposed_repos"]]
        if item["decision"] == "adopted":
            adopted.update(item["repos"])
    edges = sorted({f"{r['downstream']}:{r['upstream']}" for r in catalog["links"]
                    if {r["downstream"], r["upstream"]} <= adopted})
    result["catalog"] = {"sha256": catalog["sha256"], "links": catalog["links"], "dependencies": edges}
