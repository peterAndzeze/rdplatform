"""Check reviewed literal API and event declarations in two local Git snapshots."""

import re
from collections import defaultdict
from pathlib import PurePosixPath

from . import openapi_compatibility, service_catalog, tracked_knowledge
from .git_workspace import GIT_OBJECT_ID, GitWorkspace


KINDS = frozenset({"route", "call", "publish", "subscribe"})
_LITERAL = re.compile(service_catalog.PATH + "|" + service_catalog.TOPIC)
_STRINGS = r'"(?:\\.|[^"\\\n])*"' + "|" + r"'(?:\\.|[^'\\\n])*'"
_TEXT_BLOCK = r'"""[\s\S]*?(?:"""|\Z)'
_PYTHON = re.compile(_TEXT_BLOCK + r"|'''[\s\S]*?(?:'''|\Z)|#[^\n]*|" + _STRINGS)
_OTHER = re.compile(_TEXT_BLOCK + r"|//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|`(?:\\.|[^`\\])*`|" + _STRINGS)


def _mask(match):
    # A commented prefix or an example string must not stand in for a declaration.
    # Preserve line numbers, line lengths, and simple path/topic literals only.
    token = match.group()
    if _LITERAL.fullmatch(token):
        return token
    return re.sub(r"[^\n]", " " if token.startswith(("#", "//", "/*")) else "?", token)


def _declarations(path, source):
    """Use the same literal identities as the service catalog, without evaluating source."""
    lexer = _PYTHON if path.endswith(".py") else _OTHER
    source = lexer.sub(_mask, source)
    lines = source.split("\n")
    if path.endswith((".java", ".kt")):
        for raw in lines:
            line = raw.strip()
            if line.startswith("@RequestMapping("):
                prefix = service_catalog.PREFIX.match(line)
                if not prefix or not line[prefix.end():].lstrip().startswith((")", ",")):
                    raise ValueError("unsupported Spring prefix")
    matches = defaultdict(list)
    for kind, value, number in service_catalog._facts(path, source):
        if kind not in KINDS:
            continue
        stripped = lines[number - 1].strip()
        if kind == "route":
            match = (service_catalog.ROUTE.match(stripped) or service_catalog.SPRING.match(stripped)
                     or service_catalog.CONDITION.match(stripped))
        elif kind == "call":
            match = service_catalog.CLIENT.search(stripped)
        else:
            match = service_catalog.EVENT.search(stripped)
        if not match:
            continue
        if match.re is not service_catalog.CONDITION and not stripped[match.end():].lstrip().startswith((")", ",")):
            continue  # concatenation or an incomplete literal is not a confirmed static endpoint
        matches[kind, value].append(number)
    return matches


def _read(repository, revision, paths):
    """Only regular files from reviewed paths, never the working tree or a checkout."""
    limit = tracked_knowledge.BASELINE_MAX_TREE_BYTES
    raw = GitWorkspace.git(repository, "--literal-pathspecs", "ls-tree", "-lz", "--full-tree", revision,
                           "--", *sorted(paths), binary=True, local_only=True, stdout_limit=limit).stdout
    if len(raw) > limit or (raw and not raw.endswith(b"\0")):
        raise ValueError("incomplete tree")
    files, total = [], 0
    for entry in raw.split(b"\0")[:-1]:
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        path = name.decode("utf-8")
        if path not in paths or mode not in {b"100644", b"100755"} or kind != b"blob":
            continue
        size = int(size)
        total += size
        if not 0 <= size <= tracked_knowledge.MAX_FILE_BYTES or total > tracked_knowledge.BASELINE_MAX_BYTES:
            raise ValueError("snapshot too large")
        files.append((path, oid, size))
    result = {}
    for path, blob in tracked_knowledge.baseline_blobs(repository, files):
        if b"\0" in blob:
            raise ValueError("binary file")
        source = blob.decode("utf-8").replace("\r\n", "\n")
        if any(char in source for char in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
            raise ValueError("unsupported line breaks")
        result[path] = _declarations(path, source)
    return result


def _validated(facts, base):
    if not isinstance(facts, (list, tuple)) or not 1 <= len(facts) <= service_catalog.MAX_FINDINGS:
        raise ValueError("no reviewed static declarations")
    seen = set()
    for row in facts:
        path, line, kind, value = row["path"], row["line"], row["kind"], row["value"]
        name = PurePosixPath(path)
        if (not isinstance(path, str) or len(path) > 512 or not path.isprintable() or name.is_absolute()
                or str(name) != path or ".." in name.parts or service_catalog.IGNORED.intersection(name.parts)
                or name.suffix not in service_catalog.SOURCE or path.endswith((".sql", ".min.js", ".test.js", ".spec.ts"))
                or kind not in KINDS or type(line) is not int or line < 1
                or not isinstance(value, str) or len(value) > 340
                or row["id"] != service_catalog._hash([base, path, line, kind, value])[:24] or row["id"] in seen):
            raise ValueError("invalid contract evidence")
        seen.add(row["id"])
        yield {field: row[field] for field in ("id", "value", "kind", "path", "line")}


def check(tracked, workspace, task, facts):
    """Compare only reviewed contracts. Missing evidence can never authorize a pass."""
    try:
        base, head = task["base"], task["change"]["commit"]
        if (not GIT_OBJECT_ID.fullmatch(base) or not GIT_OBJECT_ID.fullmatch(head)
                or len(base) != len(head) or base == head):
            raise ValueError("invalid Git pair")
        checks = list(_validated(facts, base))
        binding = tracked.binding_for_task(workspace, task)
        tracked.require_source(binding, task)
        for revision in (base, head):
            resolved = GitWorkspace.git(binding.path, "rev-parse", "--verify", revision + "^{commit}",
                                        local_only=True).stdout.strip()
            if resolved != revision:
                raise ValueError("unexpected Git object")
        GitWorkspace.git(binding.path, "merge-base", "--is-ancestor", base, head, local_only=True)
        paths = {row["path"] for row in checks}
        previous, candidate = (_read(binding.path, rev, paths) for rev in (base, head))
    except tracked_knowledge.READ_ERRORS + (KeyError, TypeError):
        return {"passed": False, "checks": [], "error": "无法核验已确认的契约、Git 来源或固定提交，请复核服务证据。"}

    routes = {row["value"] for row in checks if row["kind"] == "route"}
    schemas = openapi_compatibility.compare(binding.path, base, head, routes)
    for row in checks:
        path, identity = row["path"], (row["kind"], row["value"])
        old = previous.get(path, {}).get(identity, [])
        new = candidate.get(path, {}).get(identity, [])
        if row["line"] not in old:
            reason = "基线声明与核实记录不一致"
        elif path not in candidate:
            reason = "候选提交缺少原有声明文件或文件不再是普通文件"
        elif len(new) < len(old):
            reason = "原文件中的静态声明减少，请核对方法、路径、主题及方向"
        else:
            reason = ""
        success = "候选提交保留了已核实的静态声明"
        if row["kind"] == "route":
            if schema := schemas.get(row["value"]):
                row["schema"] = schema
                if not schema["passed"]:
                    reason = reason or schema["issues"][0]
                success = "静态声明及 OpenAPI 请求与响应结构兼容"
            else:
                success += "，基线没有 openapi.json，未核对字段"
        row.update(passed=not reason, reason=reason or success)
    passed = all(row["passed"] for row in checks)
    return {"passed": passed, "checks": checks, "error": "" if passed else "未能确认全部原有接口与事件声明兼容。"}
