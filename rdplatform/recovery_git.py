"""Offline Git bundles for an approved, linear managed-template baseline."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .git_workspace import GIT_OBJECT_ID, GitWorkspace
from .tracked import TrackedDelivery


def _git(path, *args):
    return GitWorkspace.git(path, *args, local_only=True, timeout=60).stdout


def _pin(commit):
    if not isinstance(commit, str) or not GIT_OBJECT_ID.fullmatch(commit):
        raise ValueError("恢复需要完整的托管 Git 提交标识")
    return TrackedDelivery._managed_baseline_ref(commit)


def _init(directory, commit, *, bare=False):
    algorithm = "sha1" if len(commit) == 40 else "sha256"
    _git(directory, "init", "--template=", "--initial-branch=main", "--object-format=" + algorithm,
         *(["--bare"] if bare else []))


def _source_view(source, view, commit):
    """Use only the source object store and refs. Never load its config, hooks or worktree."""
    if source.is_symlink():
        raise ValueError("托管仓库不能是符号链接")
    metadata = source.resolve(strict=True) / ".git"
    objects = metadata / "objects"
    if (objects.resolve(strict=True) != objects or not objects.is_dir() or "\n" in str(objects)
            or (objects / "info/alternates").exists() or (objects / "info/http-alternates").exists()):
        raise ValueError("托管仓库必须有独立的 Git 对象库")
    pin = _pin(commit)
    _init(view, commit, bare=True)
    (view / "objects/info/alternates").write_text(str(objects) + "\n", encoding="utf-8")
    for ref in ("packed-refs", "refs/heads/main", pin):
        entry = metadata / ref
        if entry.resolve() != entry or entry.is_symlink():
            raise ValueError("托管 Git 引用不能经过符号链接")
        if entry.exists():
            if not entry.is_file():
                raise ValueError("托管 Git 引用必须是普通文件")
            (view / ref).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(entry, view / ref)
    refs = _git(view, "for-each-ref", "--format=%(objectname) %(objecttype) %(refname) %(symref)",
                "refs/heads/main", pin).splitlines()
    main = _git(view, "rev-parse", "--verify", "refs/heads/main").strip()
    if set(refs) != {f"{commit} commit {pin} ", f"{main} commit refs/heads/main "}:
        raise ValueError("托管 Git 基线未固定或引用已变化")
    return main


def _unpack(bundle, target, commit):
    """Validate the actual pack in an independent, initially empty object database."""
    pin = _pin(commit)
    # Git can truncate a reference at a NUL when printing its name. Check the
    # exact single-ref header in bytes before relying on Git to verify the pack.
    version = b"# v2 git bundle\n" if len(commit) == 40 else b"# v3 git bundle\n@object-format=sha256\n"
    header = version + f"{commit} {pin}\n\n".encode("ascii")
    with bundle.open("rb") as stream:
        if stream.read(len(header)) != header:
            raise ValueError("恢复包的托管 Git 引用或格式与约定不一致")
    _init(target, commit)
    _git(target, "bundle", "verify", str(bundle))
    heads = _git(target, "bundle", "unbundle", str(bundle))
    if heads != f"{commit} {pin}\n":
        raise ValueError("恢复包只能包含指定的托管 Git 基线引用")
    # Managed baseline approval requires one direct parent at every iteration.
    # Keep main at the original template, even after several approved iterations.
    chain = _git(target, "rev-list", "--parents", commit).splitlines()
    if (len(chain) < 2 or chain[0].split()[0] != commit or len(chain[-1].split()) != 1
            or any(len(row.split()) != 2 for row in chain[:-1])):
        raise ValueError("托管 Git 基线必须是无合并的提交链")
    original = chain[-1]
    _git(target, "update-ref", pin, commit)
    _git(target, "update-ref", "refs/heads/main", original)
    if _git(target, "fsck", "--strict", "--full", "--no-reflogs", "--unreachable", "--no-progress"):
        raise ValueError("恢复包包含托管 Git 基线之外的对象")
    return original


def export_repository(source: Path, bundle: Path, commit: str):
    """Create a self-contained bundle without exporting other changes, refs or credentials."""
    pin = _pin(commit)
    try:
        bundle.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=bundle.parent) as directory:
            root = Path(directory).resolve()
            view, verify, pack = root / "source", root / "verify", root / "approved.bundle"
            view.mkdir()
            verify.mkdir()
            original = _source_view(source, view, commit)
            version = "--version=2" if len(commit) == 40 else "--version=3"
            _git(view, "bundle", "create", version, str(pack), pin)
            if _unpack(pack, verify, commit) != original:
                raise ValueError("托管仓库的 main 分支已偏离初始模板")
            pack.chmod(0o600)
            os.link(pack, bundle)  # Atomic publication with no overwrite.
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise ValueError("无法导出并核验托管 Git 基线，请检查源仓库和目标文件") from error


def restore_repository(bundle: Path, target: Path, commit: str):
    """Restore the original working tree and approved pin inside a new staging directory."""
    _pin(commit)
    try:
        if bundle.is_symlink() or not bundle.is_file():
            raise ValueError("托管 Git 恢复包必须是普通文件")
        target.mkdir(mode=0o700, parents=True, exist_ok=False)
        try:
            _unpack(bundle.resolve(strict=True), target, commit)
            entries = _git(target, "ls-tree", "-rz", "HEAD").split("\0")
            if any(row and not row.startswith(("100644 blob ", "100755 blob ")) for row in entries):
                raise ValueError("托管模板仅可还原普通文件")
            _git(target, "read-tree", "HEAD")
            _git(target, "checkout-index", "--all")
        except BaseException:
            shutil.rmtree(target)
            raise
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise ValueError("托管 Git 恢复包校验失败或目标目录已存在") from error
