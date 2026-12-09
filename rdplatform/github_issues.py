"""Read configured GitHub Issues and maintain a single owned delivery-status comment."""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .domain import PlatformError
from .git_workspace import segment
from .integrations import NoRedirect
from .remote_pr import ENV_NAME, REPOSITORY


API = "https://api.github.com"
WEB = "https://github.com"
SETTING = "AI_RD_GITHUB_ISSUE_SOURCES_JSON"
SOURCE_FIELDS = {"workspace", "project", "repository", "token_env"}
PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}\Z")
MARKER = re.compile(r"[A-Za-z0-9][A-Za-z0-9:-]{0,239}\Z")
MAX_RESPONSE_BYTES = 1_048_576
MAX_BODY_BYTES = 131_072
MAX_COMMENT_PAGES = 10
COMMENTS_PER_PAGE = 100


@dataclass(frozen=True)
class PreparedStatus:
    scope: str
    credential_sha256: bytes = field(repr=False)
    issue_path: str
    author: int
    content: str
    method: str | None
    comment: int | None = None
    updated_at: str | None = None


def configured_sources():
    config = json.loads(os.environ.get(SETTING, "{}"))
    if not isinstance(config, dict):
        raise ValueError("GitHub Issue 来源必须为具名配置")
    sources = {}
    for alias, source in config.items():
        segment(alias)
        if (not isinstance(source, dict) or set(source) != SOURCE_FIELDS
                or not all(isinstance(value, str) for value in source.values())
                or not PROJECT.fullmatch(source["project"])
                or not REPOSITORY.fullmatch(source["repository"])
                or not ENV_NAME.fullmatch(source["token_env"])):
            raise ValueError("GitHub Issue 来源配置无效")
        segment(source["workspace"])
        sources[alias] = {**source, "repository": source["repository"].lower()}
    return sources


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def source_fingerprint(source):
    identity = {key: source[key] for key in SOURCE_FIELDS}
    identity["repository"] = identity["repository"].lower()
    return _digest({"api": API, **identity})


def _credential(source):
    token = os.environ.get(source["token_env"], "")
    if not re.fullmatch(r"[!-~]{1,8192}", token):
        raise PlatformError("GitHub Issue 凭据未配置或格式无效", 409)
    return token


def _request(source, path, *, method="GET", query=None, payload=None, credential=None):
    token = _credential(source) if credential is None else credential
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
               "Authorization": f"Bearer {token}"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    url = API + path
    if query:
        url += "?" + urlencode(query)
    try:
        request = Request(url, headers=headers, method=method, data=data)
        with build_opener(NoRedirect).open(request, timeout=8) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            advertised = response.headers.get("Content-Length")
        if len(raw) > MAX_RESPONSE_BYTES or (advertised and int(advertised) != len(raw)):
            raise ValueError("incomplete or oversized response")
        return json.loads(raw)
    except HTTPError as error:
        code = error.code
        error.close()
        if code == 404:
            raise PlatformError("GitHub Issue 或回执不存在或当前凭据不可访问", 404) from None
        if code == 429:
            raise PlatformError("GitHub Issue API 暂受限流，请稍后重试", 429) from None
        raise PlatformError("GitHub Issue API 未返回可验证回执", 502) from None
    except (OSError, ValueError, HTTPException):
        raise PlatformError("GitHub Issue API 未返回可验证回执", 502) from None


def _number(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def _path(source, number):
    repository = source.get("repository")
    if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository) or not _number(number):
        raise PlatformError("请选择有效的 GitHub Issue 编号与来源", 400)
    return f"/repos/{repository.lower()}/issues/{number}"


def _at(value):
    if not isinstance(value, str) or len(value) > 40 or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _matches(actual, expected):
    return isinstance(actual, str) and actual.lower() == expected.lower()


def _bounded_text(value, maximum):
    if not isinstance(value, str):
        return False
    try:
        return len(value.encode()) <= maximum
    except UnicodeError:
        return False


def fetch(source, number):
    return _fetch(source, number)


def _fetch(source, number, *, credential=None):
    path = _path(source, number)
    repository = source["repository"].lower()
    row = _request(source, path, credential=credential)
    web_url = f"{WEB}/{repository}/issues/{number}"
    if (not isinstance(row, dict) or "body" not in row or "pull_request" in row or not _number(row.get("id"))
            or type(row.get("number")) is not int or row["number"] != number
            or not _matches(row.get("url"), API + path)
            or not _matches(row.get("repository_url"), f"{API}/repos/{repository}")
            or not _matches(row.get("html_url"), web_url)
            or not _at(row.get("updated_at"))):
        raise PlatformError("GitHub 回执不属于当前配置的 Issue", 502)
    raw_body = row.get("body")
    body = "" if raw_body is None else raw_body
    title, state = row.get("title"), row.get("state")
    if (not _bounded_text(title, 1024) or not title.strip() or not _bounded_text(body, MAX_BODY_BYTES)
            or state not in ("open", "closed")):
        raise PlatformError("GitHub Issue 的内容或状态无效", 502)
    canonical = {"repository": repository, "number": number, "id": row["id"],
                 "title": title, "body": body, "state": state}
    # A comment may touch the Issue timestamp without changing the imported requirement.
    return {**canonical, "revision": _digest(canonical), "url": web_url, "updated_at": row["updated_at"]}


def _author(row):
    user = row.get("user")
    return user.get("id") if isinstance(user, dict) else None


def _valid_comment(row, issue_path):
    return (isinstance(row, dict) and _number(row.get("id"))
            and _matches(row.get("issue_url"), API + issue_path) and isinstance(row.get("body"), str))


def _find_comment(source, issue_path, tag, author, credential):
    matched = None
    for page in range(1, MAX_COMMENT_PAGES + 1):
        rows = _request(source, issue_path + "/comments", query={"per_page": COMMENTS_PER_PAGE, "page": page},
                        credential=credential)
        if not isinstance(rows, list) or len(rows) > COMMENTS_PER_PAGE:
            raise PlatformError("GitHub 未返回可验证的 Issue 评论列表", 502)
        for row in rows:
            if not _valid_comment(row, issue_path):
                raise PlatformError("GitHub 评论回执不属于当前 Issue", 502)
            count = row["body"].count(tag)
            if count:
                if (count != 1 or matched or not row["body"].endswith(f"\n\n{tag}")
                        or not _number(_author(row)) or _author(row) != author):
                    raise PlatformError("GitHub Issue 状态标记与现有评论冲突", 409)
                matched = row
        if len(rows) < COMMENTS_PER_PAGE:
            return matched
    raise PlatformError("Issue 评论过多，无法完整核对状态标记", 409)


def _comment_result(row, issue_path, author, content, *, changed, identifier=None):
    if (not _valid_comment(row, issue_path) or not _number(_author(row)) or _author(row) != author
            or row["body"] != content or not _at(row.get("updated_at"))
            or (identifier is not None and row["id"] != identifier)):
        raise PlatformError("GitHub 未返回可验证的状态评论回执", 502)
    return {"id": row["id"], "author": author, "updated_at": row["updated_at"], "changed": changed}


def prepare_status(source, issue, marker, body):
    """Read and verify a status write without changing GitHub."""
    if (not isinstance(marker, str) or not MARKER.fullmatch(marker) or not _bounded_text(body, 2048)
            or not body.strip() or "<!--" in body):
        raise PlatformError("Issue 状态标记或文本无效", 400)
    if (not isinstance(issue, dict) or issue.get("repository") != source["repository"].lower()
            or not _number(issue.get("id"))):
        raise PlatformError("状态回执超出绑定的 GitHub Issue", 409)
    path = _path(source, issue.get("number"))
    tag = f"<!-- rdplatform-github-issue:{marker} -->"
    content = f"{body.strip()}\n\n{tag}"
    credential = _credential(source)
    credential_sha256 = sha256(credential.encode()).digest()
    scope = source_fingerprint(source)
    identity = _request(source, "/user", credential=credential)
    if not isinstance(identity, dict) or not _number(identity.get("id")):
        raise PlatformError("无法核对 GitHub 状态评论的凭据身份", 502)
    author = identity["id"]
    comment = _find_comment(source, path, tag, author, credential)
    current = _fetch(source, issue["number"], credential=credential)
    if (current["id"], current["revision"]) != (issue["id"], issue.get("revision")):
        raise PlatformError("GitHub Issue 的内容或身份已变化，请重新核对", 409)
    if comment is None:
        return PreparedStatus(scope, credential_sha256, path, author, content, "POST")
    if comment["body"] == content:
        seen = _comment_result(comment, path, author, content, changed=False)
        return PreparedStatus(scope, credential_sha256, path, author, content, None, seen["id"], seen["updated_at"])
    return PreparedStatus(scope, credential_sha256, path, author, content, "PATCH", comment["id"])


def send_status(source, prepared):
    """Apply a prepared status after the caller's current authorization check."""
    if not isinstance(prepared, PreparedStatus) or source_fingerprint(source) != prepared.scope:
        raise PlatformError("GitHub Issue 来源已变化，请重新核对", 409)
    credential = _credential(source)
    if sha256(credential.encode()).digest() != prepared.credential_sha256:
        raise PlatformError("GitHub Issue 凭据已变化，请重新核对", 409)
    if prepared.method is None:
        return {"id": prepared.comment, "author": prepared.author, "updated_at": prepared.updated_at, "changed": False}
    endpoint = (f"/repos/{source['repository'].lower()}/issues/comments/{prepared.comment}"
                if prepared.method == "PATCH" else prepared.issue_path + "/comments")
    receipt = _request(source, endpoint, method=prepared.method, payload={"body": prepared.content},
                       credential=credential)
    return _comment_result(receipt, prepared.issue_path, prepared.author, prepared.content,
                           changed=True, identifier=prepared.comment)


def upsert_status(source, issue, marker, body):
    return send_status(source, prepare_status(source, issue, marker, body))
