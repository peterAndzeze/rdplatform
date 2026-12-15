"""Conservative comparison of inline JSON shapes on reviewed OpenAPI 3.0 routes."""

import json
import re
from typing import NamedTuple

from . import tracked_knowledge
from .git_workspace import GitWorkspace


PATH = "openapi.json"
MAX_NODES = 512
MAX_DEPTH = 12
MAX_ISSUES = 8


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON property")
    return result


def _reject_number(_):
    raise ValueError("non-JSON number")


def _read(repository, revision):
    # Only a proven absence on the baseline may select the historical static check.
    entry = GitWorkspace.git(repository, "--literal-pathspecs", "ls-tree", "-lz", "--full-tree", revision,
                             "--", PATH, binary=True, local_only=True, stdout_limit=512).stdout
    if not entry:
        return None
    header, path = entry.split(b"\t", 1)
    mode, kind, oid, size = header.split()
    if (path != PATH.encode() + b"\0" or mode not in {b"100644", b"100755"} or kind != b"blob"
            or not 0 < int(size) <= tracked_knowledge.MAX_FILE_BYTES):
        raise ValueError("unsupported contract file")
    (_, blob), = tracked_knowledge.baseline_blobs(repository, [(PATH, oid, int(size))])
    spec = json.loads(blob.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_number)
    if (not isinstance(spec, dict) or not re.fullmatch(r"3\.0\.[0-9]+", spec["openapi"])
            or not isinstance(spec["paths"], dict)):
        raise ValueError("expected OpenAPI 3.0")
    return spec["paths"]


class _Field(NamedTuple):
    kind: str
    format: str
    nullable: bool
    required: bool


def _only(value, keys):
    if not isinstance(value, dict) or value.keys() - keys:
        raise ValueError("unsupported schema feature")


def _collect(shape, path, fields, required=False, depth=0):
    """Include root and array nodes to catch structural changes such as [] → object."""
    if depth > MAX_DEPTH or len(fields) >= MAX_NODES:
        raise ValueError("schema bounds")
    kind = shape["type"]
    if kind not in ("object", "array", "integer", "number", "string", "boolean"):
        raise ValueError("unsupported type")
    keys = {"type", "nullable", "title", "description", "example"}
    keys.update({"object": {"properties", "required"}, "array": {"items"}}.get(kind, {"format"}))
    _only(shape, keys)
    fmt, nullable = shape.get("format", ""), shape.get("nullable", False)
    if not isinstance(fmt, str) or type(nullable) is not bool or type(required) is not bool:
        raise ValueError("malformed field")
    fields[path] = _Field(kind, fmt, nullable, required)
    if kind == "array":
        _collect(shape["items"], path + "[]", fields, depth=depth + 1)
    elif kind == "object":
        properties, mandatory = shape["properties"], shape.get("required", [])
        if (not isinstance(properties, dict) or not properties or not isinstance(mandatory, list)
                or len(set(mandatory)) != len(mandatory) or set(mandatory) - properties.keys()):
            raise ValueError("malformed object")
        for name, child in properties.items():
            if not re.fullmatch(r"[\w-]{1,80}", name):
                raise ValueError("unsupported field name")
            _collect(child, path + "." + name, fields, name in mandatory, depth + 1)


def _payload(body, direction):
    request = direction == "请求"
    _only(body, {"content", "description", "required"} if request else {"content", "description"})
    _only(body["content"], {"application/json"})
    media = body["content"]["application/json"]
    _only(media, {"schema", "example", "examples"})
    fields = {}
    _collect(media["schema"], direction, fields, body.get("required", False))
    return fields


def _operation(paths, route):
    method, path = route.split(" ", 1)
    item = paths[path]
    _only(item, {"get", "post", "put", "patch", "delete", "head", "options", "trace", "summary", "description"})
    operation = item[method.lower()]
    _only(operation, {"requestBody", "responses", "description", "summary", "operationId", "tags", "deprecated"})
    request = _payload(operation["requestBody"], "请求") if "requestBody" in operation else {}
    statuses = operation["responses"]
    if not isinstance(statuses, dict) or any(not re.fullmatch(r"default|[1-5](?:[0-9]{2}|XX)", k) for k in statuses):
        raise ValueError("unsupported response map")
    response = _payload(statuses["200"], "响应")
    return request, response


def _issues(old, new, request):
    for key, before in old.items():
        after = new.get(key)
        if not after:
            yield key + " 已删除"
        elif before[:2] != after[:2]:
            yield key + " 类型或格式变化"
        elif request and before.nullable and not after.nullable:
            yield key + " 不再接受空值"
        elif not request and not before.nullable and after.nullable:
            yield key + " 可能返回空值"
        elif not request and before.required and not after.required:
            yield key + " 不再保证返回"
    if request:
        for key, after in new.items():
            # A new optional object does not constrain old clients that omit it.
            if after.required and (key == "请求" or key.rpartition(".")[0] in old):
                if key not in old or not old[key].required:
                    yield key + " 新增必填限制"


def _result(issues, count=0):
    return {"path": PATH, "passed": not issues, "checked": count, "issues": issues[:MAX_ISSUES]}


def compare(repository, base, head, routes):
    """Read both files once. Never resolve links, references or unreviewed endpoints."""
    if not routes:
        return {}
    try:
        before = _read(repository, base)
        if before is None:
            return {}
        after = _read(repository, head)
        if after is None:
            raise ValueError("contract removed")
    except tracked_knowledge.READ_ERRORS + (KeyError, TypeError, RecursionError):
        return {route: _result(["基线或候选的 openapi.json 缺失、无效或超出支持范围"]) for route in routes}
    results = {}
    for route in routes:
        try:
            old_in, old_out = _operation(before, route)
            new_in, new_out = _operation(after, route)
        except (KeyError, TypeError, ValueError):
            results[route] = _result(["接口定义缺失或超出支持范围，请核对内联 JSON 请求和 200 响应"])
            continue
        count = sum("." in key and not key.endswith("[]") for fields in (old_in, old_out) for key in fields)
        issues = [*_issues(old_in, new_in, True), *_issues(old_out, new_out, False)]
        results[route] = _result(issues, count)
    return results
