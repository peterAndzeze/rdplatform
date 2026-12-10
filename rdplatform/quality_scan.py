"""Bounded, content-redacting checks on the exact Git group used for a delivery."""

import re
import stat
from contextlib import ExitStack
from hashlib import sha1, sha256
from pathlib import PurePosixPath
from subprocess import SubprocessError
from zipfile import BadZipFile, LargeZipFile

from .coordination import commit_group
from .domain import PlatformError, now
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, segment


POLICY = "issue-source-policy-v1"
MAX_FILE_BYTES = 1_048_576
MAX_GROUP_BYTES = 32 * 1024 * 1024
MAX_TREE_BYTES = 1_048_576
MAX_FILES = 3000
MAX_FINDINGS = 50
PRIVATE_KEY = re.compile(r"-{5}BEGIN (?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED) PRIVATE KEY|PGP PRIVATE KEY BLOCK|PRIVATE KEY)-{5}")
PLACEHOLDER = "rd_unreviewed_" + "delivery"
BINARY_FORMATS = {
    ".gif": (b"GIF87a", b"GIF89a"), ".ico": (b"\0\0\x01\0",),
    ".jpeg": (b"\xff\xd8\xff",), ".jpg": (b"\xff\xd8\xff",), ".pdf": (b"%PDF-",),
    ".png": (b"\x89PNG\r\n\x1a\n",), ".woff": (b"wOFF",), ".woff2": (b"wOF2",),
}
READ_ERRORS = (OSError, ValueError, SubprocessError, PlatformError, BadZipFile, LargeZipFile)


def _current(is_current):
    if is_current is not None and not is_current():
        raise PlatformError("安全扫描任务或授权已变化", 409)


def _scope(workspace, snapshot):
    try:
        tasks = tuple(snapshot["tasks"])
        group = commit_group(workspace, snapshot["key"], tasks)
        rows = group["commits"]
        if (group != snapshot["commit_group"] or not 1 <= len(rows) <= 8
                or len({segment(row["repo"]) for row in rows}) != len(rows)
                or not all(GIT_OBJECT_ID.fullmatch(row["base"]) and GIT_OBJECT_ID.fullmatch(row["commit"])
                           and len(row["base"]) == len(row["commit"]) for row in rows)):
            raise ValueError("invalid fixed group")
    except (TypeError, KeyError, ValueError) as error:
        raise PlatformError("安全扫描需要当前交付的完整固定 Git 提交组", 409) from error
    return tasks, group


def _coverage(repo, path, message):
    return {"repo": repo, "path": path, "line": 0, "rule": "scan-coverage", "message": message}


def _tree(tracked, workspace, task):
    binding = tracked.binding_for_task(workspace, task)
    tracked.require_source(binding, task)
    return GitWorkspace.git(binding.path, "ls-tree", "-r", "-l", "-z", "--full-tree", task["change"]["commit"],
                            binary=True, local_only=True, stdout_limit=MAX_TREE_BYTES).stdout


def _inventory(tracked, workspace, task):
    repo = task["repo"]
    try:
        tree = _tree(tracked, workspace, task)
        if len(tree) > MAX_TREE_BYTES or (tree and not tree.endswith(b"\0")):
            raise ValueError("invalid or incomplete tree")
    except READ_ERRORS:
        return [], _coverage(repo, ".", "无法核对提交中的文件清单，请重新检查固定 Git 提交。")
    rows = []
    for entry in tree.split(b"\0")[:-1]:
        try:
            metadata, path = entry.split(b"\t", 1)
            mode, kind, oid, size = metadata.split()
            source = path.decode("utf-8")
            relative = PurePosixPath(source)
            if (not source or len(source) > 512 or not source.isprintable() or "\\" in source
                    or relative.is_absolute() or any(part.casefold() in {"..", ".git"} for part in relative.parts)):
                raise ValueError("unsupported path")
            if kind != b"blob" or mode not in {b"100644", b"100755"}:
                return [], _coverage(repo, source, "此路径无法按普通文件检查，请移除链接或把内容纳入可扫描范围。")
            blob = oid.decode("ascii")
            if not GIT_OBJECT_ID.fullmatch(blob):
                raise ValueError("invalid Git blob")
            rows.append((source, blob, int(size)))
        except (UnicodeError, ValueError):
            return [], _coverage(repo, ".", "提交包含无法安全检查的文件路径或对象。")
    return rows, None


def _text(raw):
    if b"\0" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        return None


def _read(root, source, size, oid):
    path = root / source
    details = path.lstat()
    if not stat.S_ISREG(details.st_mode) or details.st_size != size:
        raise ValueError("archive coverage differs from Git tree")
    with path.open("rb") as handle:
        sample = handle.read(min(512, MAX_FILE_BYTES + 1))
        asset = sample.startswith(BINARY_FORMATS.get(path.suffix.lower(), ()))
        if size > MAX_FILE_BYTES:
            if asset and _text(sample) is None:
                return None, True
            raise ValueError("file exceeds text scan bounds")
        raw = sample + handle.read(MAX_FILE_BYTES + 1 - len(sample))
    digest = sha1(usedforsecurity=False) if len(oid) == 40 else sha256()
    digest.update(f"blob {len(raw)}\0".encode("ascii"))
    digest.update(raw)
    if len(raw) != size or digest.hexdigest() != oid:
        raise ValueError("archive does not match a checkable text blob")
    source = _text(raw)
    if source is not None:
        return source, False
    if asset:
        return raw.decode("latin-1"), True
    raise ValueError("repository text is not valid UTF-8")


def _findings(repo, path, source):
    for line, content in enumerate(source.splitlines(), start=1):
        if PRIVATE_KEY.search(content):
            yield {"repo": repo, "path": path, "line": line, "rule": "private-key-pem",
                   "message": "移除提交中的私钥材料，使用已授权的密钥管理，并按团队规则处理泄露。"}
        if PLACEHOLDER in content:
            yield {"repo": repo, "path": path, "line": line, "rule": "unreviewed-delivery-placeholder",
                   "message": "完成对应交付审查并清除未审查占位符。请保留原验收要求。"}


def scan(tracked, workspace, run_snapshot, is_current=None):
    tasks, group = _scope(workspace, run_snapshot)
    checks = {row["repo"]: {"repo": row["repo"], "passed": False, "scanned_files": 0, "binary_files": 0,
                           "scanned_bytes": 0} for row in group["commits"]}
    inventories, findings = {}, []
    truncated = False

    def record(finding):
        nonlocal truncated
        checks[finding["repo"]]["passed"] = False
        if len(findings) < MAX_FINDINGS:
            findings.append(finding)
        else:
            truncated = True

    _current(is_current)
    total_files = total_bytes = 0
    for task in tasks:
        repo = task["repo"]
        rows, missing = _inventory(tracked, workspace, task)
        _current(is_current)
        if missing:
            record(missing)
        inventories[repo] = rows
        total_files += len(rows)
        total_bytes += sum(size for _, _, size in rows)
        if total_files > MAX_FILES or total_bytes > MAX_GROUP_BYTES:
            record(_coverage(repo, ".", "固定提交组超过安全扫描的文件数或体积上限，请拆分交付范围。"))
            break

    commits = {row["repo"]: row["commit"] for row in group["commits"]}
    if not findings:
        with ExitStack() as stack:
            try:
                root = stack.enter_context(tracked.group_snapshot(workspace, commits, group=group["id"], tasks=tasks))
            except READ_ERRORS:
                _current(is_current)
                for repo in checks:
                    record(_coverage(repo, ".", "无法完整验证固定 Git 归档，请检查提交快照。"))
            else:
                for repo, rows in inventories.items():
                    _current(is_current)
                    checks[repo]["passed"] = True
                    for position, (path, oid, size) in enumerate(rows, start=1):
                        if position % 32 == 0:
                            _current(is_current)
                        try:
                            source, binary = _read(root / repo, path, size, oid)
                        except (OSError, ValueError):
                            record(_coverage(repo, path, "文件缺失、格式无法识别或超过扫描上限，请核对提交内容。"))
                            continue
                        if binary:
                            checks[repo]["binary_files"] += 1
                        else:
                            checks[repo]["scanned_files"] += 1
                        if source is not None:
                            checks[repo]["scanned_bytes"] += size
                            for item in _findings(repo, path, source):
                                record(item)
    _current(is_current)
    return {"policy": POLICY, "group": group["id"], "commits": group["commits"],
            "input": "git_archive", "passed": all(row["passed"] for row in checks.values()),
            "checks": list(checks.values()), "findings": findings, "findings_truncated": truncated, "at": now()}
