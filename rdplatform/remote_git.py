"""Synchronize a registered Git branch into a private, read-only delivery mirror."""

import json
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from . import remote_pr
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, segment


TIP = "refs/ai-rd-upstream/current"
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_-]{0,127}\Z")
TOKEN_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")


@dataclass(frozen=True)
class Remote:
    url: str
    branch: str
    authorization_env: str | None = None
    publication: remote_pr.Publication | None = None
    object_format: str = "sha1"

    @property
    def identity(self):
        identity = [self.url, self.branch]
        if self.object_format != "sha1":
            identity.append(self.object_format)
        return sha256(json.dumps(identity).encode()).hexdigest()

    def source(self):
        return {"kind": "remote", "id": self.identity, "branch": self.branch}

    def config(self, *, write=False):
        config = {"http.followRedirects": "false", "http.sslVerify": "true", "protocol.allow": "never",
                  f"protocol.{urlsplit(self.url).scheme}.allow": "always",
                  "fetch.fsckObjects": "true", "fetch.writeCommitGraph": "false"}
        authorization = self.publication.git_authorization_env if write else self.authorization_env
        if authorization:
            credential = os.environ.get(authorization, "")
            if not re.fullmatch(r"(?:Basic|Bearer) [!-~]{1,8192}", credential):
                raise PlatformError("远程 Git 凭据未配置或格式不正确", 409)
            config["http.extraHeader"] = "Authorization: " + credential
        return config


def _remote(row):
    url, branch, auth = row.get("url"), row.get("branch"), row.get("authorization_env")
    if not isinstance(url, str) or len(url) > 2000 or any(char.isspace() or ord(char) < 32 for char in url):
        raise ValueError("远程 Git 地址不合法")
    address = urlsplit(url)
    port = address.port
    loopback = address.scheme == "http" and address.hostname in {"127.0.0.1", "::1", "localhost"}
    if (not address.hostname or not address.path or not (address.scheme == "https" or loopback)
            or address.username is not None or address.query or address.fragment or port == 0):
        raise ValueError("Git 地址须为无凭据的 HTTPS 地址，或本机回环测试地址")
    if (not isinstance(branch, str) or not BRANCH.fullmatch(branch) or ".." in branch or branch.endswith(".")
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))):
        raise ValueError("远程 Git 分支不合法")
    if auth is not None and (not isinstance(auth, str) or not TOKEN_ENV.fullmatch(auth) or address.scheme != "https"):
        raise ValueError("远程 Git 凭据必须引用 HTTPS 的环境变量")
    object_format = row.get("object_format", "sha1")
    if object_format not in ("sha1", "sha256"):
        raise ValueError("远程 Git 对象格式须为 sha1 或 sha256")
    return Remote(url, branch, auth, remote_pr.configure(row.get("publication"), url, branch), object_format)


def configured(root):
    rows = json.loads(os.environ.get("AI_RD_GIT_REMOTES_JSON", "[]"))
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("AI_RD_GIT_REMOTES_JSON 须为最多 100 项的数组")
    connections = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) - {
                "workspace", "repo", "url", "branch", "authorization_env", "test_command", "suite", "protected_paths",
                "publication", "object_format"}:
            raise ValueError("远程 Git 仓库配置字段不合法")
        scope = segment(row.get("workspace")), segment(row.get("repo"))
        if scope in connections:
            raise ValueError("远程 Git 仓库别名在同一空间内重复")
        remote = _remote(row)
        path = root / "remote-repos" / scope[0] / scope[1] / remote.identity
        command = row.get("test_command", [])
        protected = row.get("protected_paths", [])
        suite = row.get("suite", "远程 Git 快照验收")
        if (not isinstance(command, list) or not all(isinstance(item, str) and item and "\0" not in item for item in command)
                or not isinstance(protected, list) or not all(isinstance(item, str) and item for item in protected)
                or not isinstance(suite, str) or not suite.strip()):
            raise ValueError("远程 Git 的验收命令、名称或保护范围不合法")
        if command and not Path(command[0]).is_absolute():
            raise ValueError("远程 Git 验收命令必须配置绝对可执行路径")
        connections[scope] = (path, tuple(command), suite, tuple(protected), remote)
    return connections


def pin(commit):
    if not isinstance(commit, str) or not GIT_OBJECT_ID.fullmatch(commit):
        raise PlatformError("远程快照提交无效", 409)
    return f"refs/ai-rd-upstream/pinned/{commit}"


def current(path):
    if path.resolve() != path:
        raise PlatformError("远程 Git 镜像路径包含符号链接", 409)
    if not (path / "HEAD").is_file():
        return None
    tip = GitWorkspace.git(path, "rev-parse", "--verify", TIP, check=False)
    if tip.returncode:
        return None
    commit = tip.stdout.strip()
    saved = GitWorkspace.git(path, "rev-parse", "--verify", pin(commit), check=False)
    if saved.returncode or saved.stdout.strip() != commit:
        raise PlatformError("远程 Git 镜像的固定引用已变化", 409)
    return commit


@contextmanager
def fetch(path, remote):
    if path.resolve() != path:
        raise PlatformError("远程 Git 镜像路径包含符号链接", 409)
    stage = f"refs/ai-rd-upstream/incoming/{uuid4().hex}"
    try:
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not (path / "HEAD").exists():
                GitWorkspace.git(path, "init", "--bare", f"--object-format={remote.object_format}")
            if GitWorkspace.git(path, "rev-parse", "--is-bare-repository").stdout.strip() != "true":
                raise PlatformError("远程 Git 镜像必须使用独立裸仓", 409)
            if GitWorkspace.git(path, "rev-parse", "--show-object-format").stdout.strip() != remote.object_format:
                raise PlatformError("远程 Git 镜像的对象格式与登记不一致", 409)
            GitWorkspace.git(path, "fetch", "--no-tags", "--no-recurse-submodules", "--no-auto-gc",
                             "--no-write-fetch-head", "--", remote.url, f"refs/heads/{remote.branch}:{stage}",
                             config=remote.config(), timeout=60)
            commit = GitWorkspace.git(path, "rev-parse", "--verify", stage + "^{commit}").stdout.strip()
        except (OSError, subprocess.SubprocessError) as error:
            raise PlatformError("无法同步已登记的 Git 分支，请核对服务、分支和凭据", 502) from error
        length = 64 if remote.object_format == "sha256" else 40
        if len(commit) != length or not GIT_OBJECT_ID.fullmatch(commit):
            raise PlatformError("远程 Git 分支未返回登记格式的完整提交", 409)
        yield commit
    finally:
        if (path / "HEAD").is_file():
            GitWorkspace.git(path, "update-ref", "-d", stage, check=False)


def publish(path, commit):
    previous = current(path)
    # Both refs move in one Git transaction. Prior pinned tips remain reachable.
    if commit != previous:
        lines = f"update {pin(commit)} {commit}\nupdate {TIP} {commit} {previous or '0' * len(commit)}\n"
        GitWorkspace.git(path, "update-ref", "--stdin", data=lines.encode())
    return previous
