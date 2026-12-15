"""Portable, project-scoped recovery of approved managed Git baselines.

Only detached evidence and approved commits cross the boundary. The recipient
initialises a new database and new workspace, never a copy of a live queue.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import access, maintenance
from .domain import PlatformError, activity, now, project, seed
from .git_workspace import GitWorkspace, segment
from .recovery_evidence import export_evidence, verify_evidence
from .recovery_git import export_repository, restore_repository
from .store import Store
from .tracked import TrackedDelivery


FORMAT = "rdplatform.managed-project/1"
MAX_BYTES = 128 * 1024 * 1024
_EXPORT = threading.BoundedSemaphore(1)
_PUBLIC = ("source_workspace", "project", "generation", "run", "deployment", "group",
           "approval", "approved_at", "repositories", "accepted_at", "acceptance_sha256", "source_sha256")


def _valid_name(name):
    return isinstance(name, str) and bool(name.strip()) and len(name) <= 100 and name.isprintable()


def _snapshot(store, db, actor, identifier):
    current = maintenance.check_actor(db, actor, owner=True, registered=True)
    state = store.load(db, actor.workspace)
    row = state and state["projects"].get(identifier)
    if not row:
        raise PlatformError("找不到托管项目", 404)
    if (state["workspace"] != actor.workspace or row["id"] != identifier or not _valid_name(row["name"])):
        raise PlatformError("项目与当前空间不一致或名称无效", 409)
    if row["mode"] != "new" or not row.get("baseline_generation"):
        raise PlatformError("请先审批采用完整的托管 Git 基线", 409)
    return state, access.subject(db, state, current, identifier)


def _fingerprint(state, identifier, key):
    # Include approval history, deployment/traffic changes and candidate registration.
    run = state["runs"].get(key)
    req = state["requirements"].get(run["requirement"]) if run else None
    return (state["projects"][identifier], state.get("managed_baselines", {}).get(identifier),
            state.get("test_environments", {}).get(identifier),
            state.get("preproduction_environments", {}).get(identifier), run, req)


def _restore_repo(row, root, workspace, proof, target):
    repository = segment(row["repo"])
    managed = GitWorkspace.managed_key(proof["project"], repository)
    destination = target.managed_git.directory(workspace, managed)
    restore_repository(root / "git" / (repository + ".bundle"), destination, row["commit"])
    binding = target.binding_for_task(workspace, {
        "repo": repository, "managed_repo": managed, "base": row["commit"]})
    if not binding.test_command:
        raise ValueError("缺少托管模板的可信检查")
    # The ZIP receipt, extracted tree and committed Git blobs must describe the
    # same files. Do not execute the recovered source or rely on ZIP timestamps.
    tree = GitWorkspace.git(destination, "ls-tree", "-r", "-z", row["commit"], local_only=True).stdout
    files = root / "evidence" / "source" / repository
    expected = {}
    for path in files.iterdir():
        data = path.read_bytes()
        algorithm = "sha1" if len(row["commit"]) == 40 else "sha256"
        expected[path.name] = hashlib.new(algorithm, f"blob {len(data)}\0".encode() + data).hexdigest()
    actual = {}
    for entry in tree.rstrip("\0").split("\0"):
        meta, name = entry.split("\t", 1)
        mode, kind, digest = meta.split()
        if mode not in {"100644", "100755"} or kind != "blob" or name in actual:
            raise ValueError("恢复的仓库含非模板文件")
        actual[name] = digest
    parents = GitWorkspace.git(destination, "rev-list", "--parents", "-n", "1", row["commit"],
                               local_only=True).stdout.split()
    count = GitWorkspace.git(destination, "rev-list", "--count", row["commit"], local_only=True).stdout
    if (actual != expected or parents != [row["commit"], row["base"]]
            or int(count) != proof["generation"] + 1):
        raise ValueError("恢复的 Git 提交与部署制品或父提交不一致")


def _build(platform, state, identifier):
    source = state["projects"][identifier]
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        proof = export_evidence(platform.git.root, state, identifier, root / "evidence")
        if (proof["source_workspace"] != state["workspace"] or proof["project"] != identifier
                or proof["generation"] != source["baseline_generation"]
                or {r["repo"]: r["commit"] for r in proof["repositories"]} !=
                   {r["name"]: r["baseline"] for r in source["repos"]}):
            raise ValueError("项目与部署回执不一致")
        for row in proof["repositories"]:
            name = segment(row["repo"])
            directory = platform.git.directory(state["workspace"], GitWorkspace.managed_key(identifier, name))
            export_repository(directory, root / "git" / (name + ".bundle"), row["commit"])
        envelope = {"format": FORMAT, "name": source["name"], "created_at": now(), "evidence": proof}
        result = io.BytesIO()
        with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("manifest.json", json.dumps(envelope, ensure_ascii=False).encode())
            for path in sorted(root.rglob("*")):
                if path.is_symlink():
                    raise ValueError("恢复包不能包含链接")
                if path.is_dir():
                    continue
                if not path.is_file() or result.tell() + path.stat().st_size > MAX_BYTES:
                    raise ValueError("超出单项目恢复范围")
                archive.write(path, path.relative_to(root).as_posix())
        if result.tell() > MAX_BYTES:
            raise ValueError("恢复包过大")
        return result.getvalue(), proof


def download(platform, actor, payload, *, current_actor):
    """Prepare outside the write lock, then revalidate immediately before release."""
    if set(payload) != {"project"} or not isinstance(payload["project"], str):
        raise PlatformError("请指定一个托管项目", 400)
    identifier = payload["project"]
    store = platform.store
    with store.transaction(write=False) as db:
        frozen, subject = _snapshot(store, db, actor, identifier)
    if not _EXPORT.acquire(blocking=False):
        raise PlatformError("正在生成另一个恢复包，请稍后重试", 409)
    try:
        try:
            content, proof = _build(platform, frozen, identifier)
        except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
            raise PlatformError("无法核对已审批基线、健康部署或托管制品，请检查源项目", 409) from error
        digest = hashlib.sha256(content).hexdigest()
        with store.transaction() as db:
            if current_actor() != actor:
                raise PlatformError("下载会话已变化", 401)
            current, authorization = _snapshot(store, db, actor, identifier)
            if authorization != subject:
                raise PlatformError("导出期间管理员授权已变化", 403)
            if _fingerprint(current, identifier, proof["run"]) != _fingerprint(frozen, identifier, proof["run"]):
                raise PlatformError("打包期间部署或审批已变化，请重新生成", 409)
            maintenance._audit(current, actor, "生成托管项目恢复包",
                               f"{proof['deployment']} · SHA-256 {digest}", identifier)
            store.save(db, actor.workspace, current)
        return content, digest
    finally:
        _EXPORT.release()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("恢复清单含重复字段")
    return result


def _unpack(data, root):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        items = archive.infolist()
        if not 1 <= len(items) <= 128 or sum(i.file_size for i in items) > MAX_BYTES:
            raise ValueError("恢复文件数量或体积超出限制")
        for info in items:
            parts = info.filename.split("/")
            if (info.orig_filename != info.filename or not all(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", p)
                                                               for p in parts)
                    or (parts != ["manifest.json"] and parts[0] not in {"evidence", "git"})
                    or len(parts) > 5 or info.compress_type != zipfile.ZIP_STORED
                    or info.compress_size != info.file_size or info.flag_bits & 1
                    or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG}):
                raise ValueError("恢复包路径或文件类型无效")
            path = root.joinpath(*parts)
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with path.open("xb") as output:
                output.write(archive.read(info))
    manifest = root / "manifest.json"
    if manifest.stat().st_size > 256 * 1024:
        raise ValueError("恢复清单超出长度限制")
    envelope = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if (set(envelope) != {"format", "created_at", "name", "evidence"} or envelope["format"] != FORMAT
            or not _valid_name(envelope["name"])
            or not datetime.fromisoformat(envelope["created_at"]).tzinfo):
        raise ValueError("无效的托管项目清单")
    proof = envelope["evidence"]
    verify_evidence(proof, root / "evidence")
    repositories = [segment(row["repo"]) for row in proof["repositories"]]
    if (not 2 <= len(set(repositories)) == len(repositories) <= 8
            or {path.name for path in (root / "git").iterdir()} != {r + ".bundle" for r in repositories}):
        raise ValueError("恢复包仓库与部署回执不一致")
    return envelope


def _install(envelope, digest, root, target, workspace):
    proof = envelope["evidence"]
    if workspace in {"store-demo", proof["source_workspace"]}:
        raise ValueError("请为恢复项目指定新的非演示空间")
    tracked = TrackedDelivery({}, target / "test-locks", managed_git=GitWorkspace(target))
    repos = proof["repositories"]
    for row in repos:
        _restore_repo(row, root, workspace, proof, tracked)
    # Preserve the frozen evidence separately, with no serving path or active release.
    (root / "evidence").rename(target / "recovery-evidence")
    (root / "manifest.json").rename(target / "recovery.json")
    state = seed(workspace)
    row = project(envelope["name"], "new", [r["repo"] for r in repos], proof["project"])
    row["baseline_generation"] = proof["generation"]
    for entry, repo in zip(row["repos"], repos, strict=True):
        entry["baseline"] = repo["commit"]
    state["projects"][row["id"]] = row
    access.matrix(state)["approval"][row["id"]] = {"test": True}
    receipt = state["recovery"] = {key: proof[key] for key in _PUBLIC}
    receipt.update(package_sha256=digest, created_at=envelope["created_at"], restored_at=now())
    activity(state, "已恢复托管项目基线", f"{row['name']} · 需重新授权人员和 AI 员工", row["id"])
    store = Store(target / "platform.sqlite3")
    maintenance.initialize(store)
    with store.transaction() as db:
        store.save(db, workspace, state)
    with store.transaction(write=False) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or store.load(db, workspace) != state:
            raise ValueError("无法核对恢复后的工作空间")
    return receipt


def restore(data, expected_sha256, target, workspace):
    """Restore to a brand-new directory only, publishing after all checks pass."""
    segment(workspace)
    if (not isinstance(expected_sha256, str) or not re.fullmatch("[0-9a-f]{64}", expected_sha256)
            or len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != expected_sha256):
        raise ValueError("恢复包摘要不符或超出 128 MiB 限制")
    if not target.name or os.path.lexists(target) or not target.parent.is_dir():
        raise ValueError("需要一个尚不存在的目标目录及已存在的父目录")
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        root = Path(scratch).resolve()
        staging = root / "new"
        staging.mkdir(mode=0o700)
        try:
            envelope = _unpack(data, root)
            receipt = _install(envelope, expected_sha256, root, staging, workspace)
            if os.path.lexists(target):
                raise ValueError("目标目录已存在")
            staging.rename(target)
        except (OSError, KeyError, IndexError, AttributeError, TypeError, RecursionError, RuntimeError,
                sqlite3.Error, PlatformError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
            raise ValueError("恢复包损坏、缺少文件或与当前托管模板不兼容") from error
    return receipt


def main():
    parser = argparse.ArgumentParser(description="在全新工作空间离线核验或恢复已批准的托管项目")
    parser.add_argument("command", choices=("verify", "restore"))
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--sha256", required=True, help="从可信的独立渠道取得的恢复包摘要")
    parser.add_argument("--workspace", required=True, help="接收项目的新工作空间")
    parser.add_argument("--data-dir", type=Path, help="恢复目标，不得已存在")
    args = parser.parse_args()
    if (args.command == "restore") != (args.data_dir is not None):
        parser.error("仅 restore 需要指定 --data-dir")
    started = time.monotonic()
    try:
        if not args.package.is_file() or args.package.is_symlink():
            raise ValueError("请选择普通恢复包文件")
        with args.package.open("rb") as source:
            data = source.read(MAX_BYTES + 1)
        if args.command == "verify":
            with tempfile.TemporaryDirectory() as tmp:
                receipt = restore(data, args.sha256, Path(tmp) / "verified", args.workspace)
        else:
            receipt = restore(data, args.sha256, args.data_dir, args.workspace)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps({"command": args.command, "workspace": args.workspace, "receipt": receipt,
                      "seconds": round(time.monotonic() - started, 3)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
