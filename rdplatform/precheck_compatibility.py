"""Freeze and verify a protected compatibility check on exact local Git archives."""

import re
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory

from .development import PATH, _check_command_digest
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, segment
from .tracked import TrackedDelivery


MAX_SCRIPT_BYTES = 64 * 1024
HASH = re.compile(r"[0-9a-f]{64}\Z")
PROOF_FIELDS = {"plan_sha256", "checkpoint_digest", "base", "candidate"}
ROW_FIELDS = {"commit", "returncode", "output_sha256"}


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def plan(tracked, binding, checkpoint):
    """Read the permitted script from the checkpoint's immutable baseline blob."""
    config = binding.precheck_compatibility
    if config == ():
        return None
    if (binding.remote or not isinstance(config, tuple) or len(config) != 2
            or not all(isinstance(value, str) for value in config)):
        raise PlatformError("兼容检查需要单个本地仓库和固定脚本配置", 409)
    executable, script = config
    if (not Path(executable).is_absolute() or not executable.isprintable()
            or not script.endswith(".py") or len(script) > 240 or not PATH.fullmatch(script)
            or not any(script == rule or (rule.endswith("/") and script.startswith(rule))
                       for rule in binding.protected_paths)):
        raise PlatformError("兼容检查需要绝对解释器路径和受保护的仓库 Python 脚本", 409)
    base = checkpoint.get("base") if isinstance(checkpoint, dict) else None
    if not _matches(GIT_OBJECT_ID, base):
        raise PlatformError("兼容检查缺少固定 Git 基线", 409)
    try:
        _, script_bytes = tracked.original_file(binding, base, script, maximum=MAX_SCRIPT_BYTES, local_only=True)
        source = script_bytes.decode("utf-8")
    except (OSError, SubprocessError, UnicodeDecodeError) as error:
        raise PlatformError("无法从固定 Git 基线读取兼容检查脚本", 409) from error
    if "\0" in source:
        raise PlatformError("兼容检查脚本包含无效文本", 409)
    command = (executable, "-B", "-c", source)
    return {"command": command, "sha256": _check_command_digest(command)}


def _registered(point, verification):
    if (not isinstance(point, dict) or not isinstance(verification, dict)
            or not _matches(HASH, point.get("digest")) or not _matches(GIT_OBJECT_ID, point.get("base"))
            or any(key not in point or point[key] != verification.get(key)
                   for key in ("repo", "base", "draft", "command_sha256"))
            or verification.get("gate") != "registered" or verification.get("input") != "git_archive"
            or type(verification.get("returncode")) is not int or verification["returncode"] != 0):
        raise PlatformError("兼容检查需要同一固定输入的已登记 Git 验收", 409)
    commit = verification.get("commit")
    if (not _matches(GIT_OBJECT_ID, commit) or len(commit) != len(point["base"])
            or commit in (point["base"], point["draft"])):
        raise PlatformError("兼容检查的候选提交与固定 Git 输入不一致", 409)
    return commit


def _ensure_clone(binding, clone, point, commit):
    live = binding.path.resolve()
    git_dir = clone / ".git"
    if clone.is_relative_to(live) or not git_dir.is_dir() or git_dir.is_symlink() or binding.remote:
        raise PlatformError("兼容检查只能使用独立的本地候选克隆", 409)
    try:
        ref = f"refs/ai-rd/{segment(point.get('workspace'))}/{segment(point.get('run'))}/{commit}"
        pinned = GitWorkspace.git(clone, "rev-parse", "--verify", ref, local_only=True).stdout.strip()
        lineage = GitWorkspace.git(clone, "rev-list", "--parents", "-n", "1", commit, local_only=True).stdout.split()
    except (OSError, SubprocessError, ValueError) as error:
        raise PlatformError("兼容检查无法核对候选 Git 登记", 409) from error
    if pinned != commit or lineage != [commit, point["base"]]:
        raise PlatformError("兼容检查的 Git 登记或候选提交基线已变化", 409)


def run(binding, candidate_clone_path, checkpoint, verification, frozen_plan, current, lock_fds):
    """Run the same protected code against both independent, read-only archives."""
    if frozen_plan is None and binding.precheck_compatibility == ():
        return None
    if not callable(current):
        raise PlatformError("兼容检查需要校验当前执行授权", 409)
    commit = _registered(checkpoint, verification)
    clone = Path(candidate_clone_path).resolve()
    _ensure_clone(binding, clone, checkpoint, commit)
    with TemporaryDirectory(prefix="rd-precheck-compatibility-") as temporary:
        root = Path(temporary).resolve()
        tracked = TrackedDelivery({}, root / "locks")
        check_binding = replace(binding, path=clone)
        exact = plan(tracked, check_binding, checkpoint)
        if exact is None or exact != frozen_plan:
            raise PlatformError("固定的兼容检查脚本或解释器已变化", 409)
        check_binding = replace(check_binding, test_command=exact["command"])
        proof = {"plan_sha256": exact["sha256"], "checkpoint_digest": checkpoint["digest"]}
        for side, sha in (("base", checkpoint["base"]), ("candidate", commit)):
            tracked._require_current(current)
            try:
                archive, target = root / f"{side}.zip", root / side
                GitWorkspace.git(clone, "archive", "--format=zip", f"--output={archive}", sha, local_only=True)
                tracked.unpack(archive, target)
                code, output, _ = tracked.check_snapshot(check_binding, target, lock_fds,
                                                         isolated=True, scratch=root / f"{side}-scratch")
            except (OSError, SubprocessError) as error:
                raise PlatformError("无法执行独立的 Git 兼容检查", 409) from error
            finally:
                tracked._require_current(current)
            proof[side] = {"commit": sha, "returncode": code, "output_sha256": sha256(output.encode()).hexdigest()}
    return proof


def _result(row, commit):
    return (isinstance(row, dict) and row.keys() == ROW_FIELDS and row["commit"] == commit
            and type(row["returncode"]) is int and _matches(HASH, row["output_sha256"]))


def validated(source, proof, verification):
    """Check recorded compatibility evidence against its source and candidate."""
    if not isinstance(source, dict):
        raise PlatformError("兼容检查缺少固定评测来源", 409)
    expected = source.get("compatibility_sha256")
    if expected is None and proof is None:
        return None
    point = source.get("checkpoint")
    commit = _registered(point, verification)
    if (not _matches(HASH, expected) or not isinstance(proof, dict) or proof.keys() != PROOF_FIELDS
            or proof["plan_sha256"] != expected or proof["checkpoint_digest"] != point["digest"]
            or not _result(proof["base"], point["base"]) or not _result(proof["candidate"], commit)):
        raise PlatformError("兼容检查回执与固定计划、基线或候选提交不一致", 409)
    return {**proof, "base": dict(proof["base"]), "candidate": dict(proof["candidate"])}


def passed(proof):
    return isinstance(proof, dict) and all(
        isinstance(row := proof.get(side), dict) and type(row.get("returncode")) is int and row["returncode"] == 0
        for side in ("base", "candidate")
    )
