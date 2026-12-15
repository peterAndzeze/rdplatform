"""Isolated service installations, separate from both release archives and live routing."""

import json
import shutil
import tempfile
from functools import wraps
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError

from .domain import PlatformError
from .git_workspace import segment


def check_digest(binding):
    command = binding.test_command
    if (not isinstance(command, (tuple, list)) or not command or not all(isinstance(part, str) for part in command)
            or not command[0].strip() or not isinstance(binding.suite, str) or not binding.suite.strip()):
        raise PlatformError("分服务发布需要各仓预设检查命令与套件")
    return sha256(json.dumps([binding.suite, command], separators=(",", ":")).encode()).hexdigest()


def _slot_errors(operation):
    @wraps(operation)
    def run(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, SubprocessError) as error:
            raise PlatformError("服务候选目录、制品或固定检查不可用") from error
    return run


def _location(worker, workspace, project, release, service):
    folder = worker._environment_path(workspace, project) / "service-slots"
    path = folder / segment(release["id"].lower()) / segment(service["repo"])
    if path.resolve() != path:
        raise PlatformError("服务候选目录包含符号链接")
    return path


def _entry(release, service):
    name = segment(service["repo"])
    entry, = [row for row in release["installed"] if row["repo"] == name]
    if service["commit"] != entry["commit"]:
        raise PlatformError("服务提交与已核对的安装清单不一致")
    return entry


def _seal(release, service):
    entry = _entry(release, service)
    return json.dumps({"release": release["id"], "group": release["group"]["id"],
                       "artifact": entry["artifact_sha256"], "tree": entry["tree_sha256"],
                       **{key: service[key] for key in ("repo", "commit", "requires", "check_sha256")}},
                      sort_keys=True, separators=(",", ":")).encode()


def _check_tree(path, entry):
    from .deployments import _tree_digest
    if _tree_digest(path) != entry["tree_sha256"]:
        raise PlatformError("服务候选与已核对的制品内容不一致")


def _verify_copy(worker, workspace, project, release, service):
    from .deployments import _artifact_bytes
    folder = _location(worker, workspace, project, release, service)
    if _artifact_bytes(folder / "identity.json") != _seal(release, service):
        raise PlatformError("服务候选所属的版本、制品或检查已变化")
    source = folder / "source"
    _check_tree(source, _entry(release, service))
    return source


@_slot_errors
def verify(worker, workspace, project, release, service):
    """Validate a ready directory against its original sealed deployment, without requiring a checkout."""
    worker._check_bundle(workspace, project, release)
    return _verify_copy(worker, workspace, project, release, service)


def _copy(source, target, entry):
    shutil.copytree(source, target, symlinks=True)
    _check_tree(target, entry)


def _probe(worker, workspace, project, release, service, slot, binding, directory, candidate):
    # Mount only the approved upstream copies in this disposable sandbox, never the entire environment.
    root = directory / "check"
    root.mkdir()
    services = {row["repo"]: row for row in release["rollout"]["services"]}
    repos = {}
    for name in service["requires"]:
        upstream = services[name]
        if name == service["repo"] or upstream["status"] != "ready":
            raise PlatformError("服务依赖尚未就绪")
        path = _verify_copy(worker, workspace, project, release, upstream)
        _copy(path, root / segment(name), _entry(release, upstream))
        repos[name] = {"path": name, "commit": upstream["commit"]}
    name = service["repo"]
    repos[name] = {"path": name, "commit": service["commit"]}
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"environment": worker.environment, "deployment": release["id"],
                                    "group": release["group"]["id"], "repositories": repos}), encoding="utf-8")
    target = root / name
    _copy(candidate, target, _entry(release, service))
    code, _, elapsed = worker.tracked.check_snapshot(binding, target, slot, isolated=True, boundary=root,
                                                    manifest=manifest, scratch=directory / "scratch")
    if code != 0:
        raise PlatformError(f"服务预设检查未通过 · {name} · 退出码 {code}")
    for dependency in service["requires"]:
        _verify_copy(worker, workspace, project, release, services[dependency])
    return elapsed


@_slot_errors
def install(worker, workspace, project, release, service, slot):
    """Recheck even after a crash between directory publication and saving its receipt."""
    from .deployments import _release_task
    source = worker._check_bundle(workspace, project, release)
    entry = _entry(release, service)
    task = _release_task(release, entry)
    binding = worker.tracked.binding_for_task(workspace, task)
    if check_digest(binding) != service["check_sha256"]:
        raise PlatformError("服务检查命令或套件与冻结版本不一致")
    worker.tracked._require_test_input(binding, task)
    path = _location(worker, workspace, project, release, service)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    existing = path.exists()
    with tempfile.TemporaryDirectory(prefix="probe-", dir=path.parent) as temp:
        directory = Path(temp)
        staged = directory / "bundle"
        if existing:
            candidate = _verify_copy(worker, workspace, project, release, service)
        else:
            staged.mkdir()
            candidate = staged / "source"
            _copy(source / entry["repo"], candidate, entry)
            (staged / "identity.json").write_bytes(_seal(release, service))
        elapsed = _probe(worker, workspace, project, release, service, slot, binding, directory, candidate)
        worker.tracked._require_test_input(binding, task)
        worker._check_bundle(workspace, project, release)
        _check_tree(candidate, entry)
        if not existing:
            staged.rename(_location(worker, workspace, project, release, service))
        _verify_copy(worker, workspace, project, release, service)
        return elapsed


@_slot_errors
def remove(worker, workspace, project, release, service):
    """Withdraw only this release's unpublished candidate. An already removed slot is a no-op."""
    from .deployments import _artifact_bytes
    if release["status"] == "passed":
        raise PlatformError("不能撤除已通过验收的服务版本")
    folder = _location(worker, workspace, project, release, service)
    if not folder.exists():
        return
    if _artifact_bytes(folder / "identity.json") != _seal(release, service):
        raise PlatformError("服务候选归属不明，已停止自动撤除")
    shutil.rmtree(folder)
