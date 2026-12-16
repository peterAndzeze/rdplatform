"""Conservative comparison of local JSON shapes on reviewed OpenAPI 3.0 routes."""

import json
import re
from typing import NamedTuple

from . import tracked_knowledge
from .git_workspace import GitWorkspace


PATH = "openapi.json"
MAX_NODES = 512
MAX_DEPTH = 12
MAX_ISSUES = 8
_LOCAL_SCHEMA = re.compile(r"#/components/schemas/([A-Za-z0-9_.-]{1,128})")
_INVALID = (KeyError, TypeError, ValueError)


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
    return spec


class _Field(NamedTuple):
    kind: str
    format: str
    nullable: bool
    required: bool


def _only(value, keys):
    if not isinstance(value, dict) or value.keys() - keys:
        raise ValueError("unsupported schema feature")


class _InvalidPayload(ValueError):
    """Only carry a verified request / HTTP status label into the receipt."""


class _Reader:
    """Read one reviewed operation with a shared expansion budget for all bodies."""

    def __init__(self, spec, references):
        self.spec = spec
        self.references = references
        self.remaining = 2 * MAX_NODES

    def _collect(self, shape, path, fields, required=False, depth=0, active=frozenset()):
        # Include roots and array nodes to catch structural changes such as [] → object.
        self.remaining -= 1
        if self.remaining < 0 or depth > MAX_DEPTH or len(fields) >= MAX_NODES or not isinstance(shape, dict):
            raise ValueError("schema bounds")
        if "$ref" in shape:
            _only(shape, {"$ref"})
            match = _LOCAL_SCHEMA.fullmatch(shape["$ref"])
            if not match or match[1] in active:
                raise ValueError("unsupported or recursive reference")
            name = match[1]
            target = self.spec["components"]["schemas"][name]
            self.references.add(name)
            self._collect(target, path, fields, required, depth + 1, active | {name})
            return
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
            self._collect(shape["items"], path + "[]", fields, depth=depth + 1, active=active)
        elif kind == "object":
            properties, mandatory = shape["properties"], shape.get("required", [])
            if (not isinstance(properties, dict) or not 0 < len(properties) <= MAX_NODES
                    or not isinstance(mandatory, list) or len(mandatory) > len(properties)
                    or len(set(mandatory)) != len(mandatory) or set(mandatory) - properties.keys()):
                raise ValueError("malformed object")
            for name, child in properties.items():
                if not re.fullmatch(r"[\w-]{1,80}", name):
                    raise ValueError("unsupported field name")
                self._collect(child, path + "." + name, fields, name in mandatory, depth + 1, active)

    def _payload(self, body, status=None):
        direction = "请求" if status is None else "响应" if status == "200" else f"HTTP {status} 响应"
        try:
            _only(body, {"content", "description", "required"} if status is None else {"content", "description"})
            if "description" in body and not isinstance(body["description"], str):
                raise ValueError("invalid description")
            if status is not None and status != "200" and "content" not in body:
                if not body["description"].strip():
                    raise ValueError("missing response description")
                return {}
            if status in ("204", "205"):
                raise ValueError("unexpected response content")
            _only(body["content"], {"application/json"})
            media = body["content"]["application/json"]
            _only(media, {"schema", "example", "examples"})
            fields = {}
            self._collect(media["schema"], direction, fields, body.get("required", False))
            return fields
        except _INVALID:
            raise _InvalidPayload("HTTP 200 响应" if status == "200" else direction) from None

    def operation(self, route):
        method, path = route.split(" ", 1)
        item = self.spec["paths"][path]
        _only(item, {"get", "post", "put", "patch", "delete", "head", "options", "trace", "summary", "description"})
        operation = item[method.lower()]
        _only(operation, {"requestBody", "responses", "description", "summary", "operationId", "tags", "deprecated"})
        request = self._payload(operation["requestBody"]) if "requestBody" in operation else {}
        statuses = operation["responses"]
        if not isinstance(statuses, dict) or not statuses or any(
                not re.fullmatch(r"default|[1-5](?:[0-9]{2}|XX)", k) for k in statuses):
            raise ValueError("unsupported response map")
        return request, {k: self._payload(statuses[k], k) for k in sorted(statuses)}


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


def _compare_route(before, after, route):
    references = set()
    old_in, old_out = _Reader(before, references).operation(route)
    new_in, new_out = _Reader(after, references).operation(route)
    issues = list(_issues(old_in, new_in, True))
    # New explicit codes can override an existing range or default response.
    # An old client is not known to handle a changed status set.
    for status in sorted(old_out.keys() ^ new_out.keys()):
        action = "已删除" if status in old_out else "新增，需复核客户端处理"
        issues.append(f"HTTP {status} 响应{action}")
    for status, fields in old_out.items():
        if status not in new_out:
            continue
        if bool(fields) != bool(new_out[status]):
            action = "移除" if fields else "新增"
            issues.append(f"HTTP {status} {action}响应正文")
        else:
            issues.extend(_issues(fields, new_out[status], False))
    count = sum("." in key and not key.endswith("[]") for fields in (old_in, *old_out.values()) for key in fields)
    result = _result(issues, count)
    # Retain the original receipt for inline-only HTTP 200 so a historical
    # review and a new test of the same commits still compare equal.
    if references or list(old_out) != ["200"] or list(new_out) != ["200"]:
        result.update(statuses=list(old_out), candidate_statuses=list(new_out), references=len(references))
    return result


def compare(repository, base, head, routes):
    """Read both files once. Only follow in-document schema references on reviewed endpoints."""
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
            results[route] = _compare_route(before, after, route)
        except _InvalidPayload as error:
            results[route] = _result([f"{error} 定义无效或超出支持范围，请核对正文和文档内的组件引用"])
        except _INVALID:
            results[route] = _result(["接口定义缺失或超出支持范围，请核对请求和响应状态声明"])
    return results
