"""Project-scoped test deployments of verified Git commit groups."""

import json
import logging
import os
import stat
import sys
import tempfile
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError
from uuid import uuid4
from zipfile import BadZipFile, LargeZipFile

from . import alert_delivery, canary, canary_traffic
from . import access, quality_gates, release_access, release_evidence, remote_pr, service_rollout
from .checks import isolation_available
from .coordination import commit_group
from .domain import PlatformError, activity, now
from .git_workspace import GIT_OBJECT_ID, segment
from .tracked import RepoBinding


LOGGER = logging.getLogger(__name__)
IN_FLIGHT = {"queued", "installing", "accepting", "rolling_back"}


def managed_bindings(tasks):
    return {task["repo"]: task["managed_repo"] for task in tasks if task.get("managed_repo")}


def release_gate_matches(release, expected, integration):
    if expected is None:
        return "release_gate" not in release
    return (release.get("release_gate") == expected and release.get("integration") == integration
            and (release["status"] != "passed" or release_evidence.accepted(release)))


def _release_task(release, entry):
    repo = entry["repo"]
    task = {**entry, "change": {**entry, "candidate_ref": release.get("candidate_refs", {}).get(repo)},
            "git_source": release.get("git_sources", {}).get(repo)}
    if managed := release.get("managed_repos", {}).get(repo):
        task["managed_repo"] = managed
    return task


def release_eligible(run):
    group = run.get("commit_group")
    if run["status"] != "tracked_verified" or not group or len(group["commits"]) < 2:
        return False
    if not quality_gates.deployment_passed(run) or not release_evidence.eligible(run):
        return False
    for key in ("integration_review", "integration_validation"):
        proof = run.get(key) or {}
        if (proof.get("passed") is not True or proof.get("returncode") != 0
                or proof.get("group") != group["id"] or proof.get("commits") != group["commits"]):
            return False
    rows = run.get("validation") or []
    expected = {(row["repo"], row["commit"]) for row in group["commits"]}
    try:
        remote_pr.deployment_evidence(run)
    except PlatformError:
        return False
    return (len(rows) == len(expected)
            and {(row["repo"], row["commit"]) for row in rows
                 if row.get("passed") is True and row.get("returncode") == 0} == expected)


def _digest(data):
    return sha256(data).hexdigest()


def _reuse_receipts(state, env, run, release):
    """Only the immediately preceding healthy deployment can supply unchanged bytes."""
    plan = run.get("iteration_plan")
    if plan is None or isinstance(plan, dict) and not plan.get("reuse"):
        return {}
    try:
        receipts = _matching_artifacts(state, env, run, release, plan)
    except (KeyError, TypeError, AttributeError) as error:
        raise PlatformError("跨版本制品缺少原始记录，请重新核对来源", 409) from error
    if not receipts:
        raise PlatformError("跨版本复用计划或原健康制品的证据已变化，请重新发起部署", 409)
    return receipts


def _matching_artifacts(state, env, run, release, plan):
    reuse = plan["reuse"]
    if (not isinstance(reuse, dict) or not release.get("release_gate")
            or not run["release_policy"].get("iteration_sha256")):
        return {}
    previous = env["releases"].get(env["healthy"])
    target = release["id"] if release["status"] == "accepting" and "rollout" not in release else env["healthy"]
    if (not previous or previous["id"] != env["healthy"] or env["active"] != target
            or previous["status"] != "passed" or previous["run"] != plan.get("previous_run")
            or previous["id"] != plan["previous_release"] or previous["group"]["id"] != plan["previous_group"]
            or release["status"] != "queued" and release["previous"] != previous["id"]):
        return {}
    older = state["runs"].get(previous["run"])
    if (not older or older["key"] != previous["run"] or older["requirement"] != run["requirement"]
            or older["status"] != "superseded" or older.get("previous_status") != "tracked_verified"
            or older["workflow"].get("status") != "superseded"
            or older["version"] + 1 != run["version"] or older.get("commit_group") != previous["group"]
            or commit_group(state["workspace"], older["key"], older["tasks"]) != previous["group"]):
        return {}
    gate = release_evidence.gate(older)
    if not gate or not release_gate_matches(previous, gate, older["workflow"]["development"]["integration"]):
        return {}
    remote_pr.archived_verification(older, previous)
    old_tasks = {task["repo"]: task for task in older["tasks"]}
    artifacts = {item["repo"]: item for item in previous["installed"]}
    receipts = {}
    for entry in release["group"]["commits"]:
        repo, commit = entry["repo"], entry["commit"]
        if repo not in reuse:
            continue
        item, task = artifacts.get(repo), old_tasks.get(repo)
        if (not item or not task or reuse[repo] != commit or not GIT_OBJECT_ID.fullmatch(commit)
                or len(item["artifact_sha256"]) != 64 or not GIT_OBJECT_ID.fullmatch(item["artifact_sha256"])
                or any(item.get(k) != v for k, v in entry.items())
                or any(previous.get(source, {}).get(repo) != release.get(source, {}).get(repo)
                       or previous.get(source, {}).get(repo) != task.get(key)
                       for source, key in (("git_sources", "git_source"), ("managed_repos", "managed_repo")))):
            return {}
        receipts[repo] = {"release": previous["id"], "group": previous["group"]["id"],
                          "commit": commit, "sha256": item["artifact_sha256"]}
    return receipts if receipts.keys() == reuse.keys() else {}


def _artifact_bytes(path):
    if path.is_symlink() or not path.is_file():
        raise PlatformError("部署制品必须是普通文件")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PlatformError("部署制品不能使用共享硬链接或特殊文件")
        return stream.read()


def _tree_digest(root):
    if not root.is_dir() or root.is_symlink():
        raise PlatformError("部署制品目录缺失")
    files = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise PlatformError("部署制品包含不支持的路径")
        if path.is_file():
            executable = bool(path.stat().st_mode & 0o111)
            files.append([path.relative_to(root).as_posix(), executable, _digest(_artifact_bytes(path))])
    return _digest(json.dumps(files, separators=(",", ":")).encode())


def configured_smoke(setting="AI_RD_TEST_SMOKE_SCRIPT"):
    configured = os.environ.get(setting)
    if not configured:
        return None
    path = Path(configured)
    if not path.is_absolute():
        raise ValueError("测试环境附加验收脚本须配置绝对路径")
    with path.open("rb") as stream:
        source = stream.read(64_001)
    if not source or len(source) > 64_000:
        raise ValueError("测试环境附加验收脚本大小无效")
    return source


class TestDeployments:
    environment = "test"
    state_key = "test_environments"
    label = "测试环境"

    def __init__(self, store, tracked, root, smoke=None, *, on_healthy_change=None, alert_channels=None):
        self.store = store
        self.tracked = tracked
        self.root = root
        self.smoke = smoke
        self.on_healthy_change = on_healthy_change
        self.alert_channels = alert_channels or {}

    def queue(self, state, run, actor, *, db, approval_id=None, kind="member"):
        if not isolation_available():
            raise PlatformError("当前服务器没有配置测试环境沙箱")
        evidence = remote_pr.deployment_evidence(run)
        if not quality_gates.deployment_passed(run):
            raise PlatformError("当前固定提交组尚未通过安全与质量门禁", 409)
        if not release_eligible(run):
            raise PlatformError("测试环境只接收同一组联调与各仓测试均通过的提交")
        workspace = state["workspace"]
        group = commit_group(workspace, run["key"], run["tasks"])
        if group != run["commit_group"]:
            raise PlatformError("当前 Git 版本和已验收提交组不一致")
        integration = run["workflow"]["development"]["integration"]
        if any(run[key].get("script_sha256") != integration["sha256"]
               for key in ("integration_review", "integration_validation")):
            raise PlatformError("仓库组缺少固定联调脚本的验收证据")
        project = access.project_for_run(state, run)
        repos = access.repositories(run)
        if kind == "employee" and access.test_approval_required(state, project):
            raise PlatformError("该项目需要一位人员申请测试发布，并由另一位人员审批")
        executor = release_access.subject(db, state, actor, project, kind=kind)
        if kind == "member":
            access.require(state, actor, project, repos=repos, environment="test", permission="deploy")
        elif not all(access.execution_allowed(db, state, executor, project, repos=repos,
                                              environment="test", permission=permission)
                     for permission in ("test", "deploy")):
            raise PlatformError("当前 AI 员工无测试环境部署权限", 403)
        approval = release_access.require_test(db, state, run, approval_id)
        environments = state.setdefault(self.state_key, {})
        env = environments.setdefault(project, {"active": None, "healthy": None, "releases": {}})
        managed = managed_bindings(run["tasks"])
        gate = quality_gates.deployment_receipt(run)
        release_gate = release_evidence.gate(run)
        for release in env["releases"].values():
            if release["group"]["id"] != group["id"]:
                continue
            active = env["active"] == release["id"] or env["healthy"] == release["id"]
            if release["status"] in IN_FLIGHT or (active and release["status"] == "passed"):
                if managed != release.get("managed_repos", {}):
                    raise PlatformError("已有部署绑定的受管仓库已变化，请核对交付证据", 409)
                if gate != release.get("quality_gate"):
                    raise PlatformError("已有部署固定的质量门禁回执已变化", 409)
                if not release_gate_matches(release, release_gate, integration):
                    raise PlatformError("已有部署的契约或验收场景回执已变化", 409)
                return release

        rid = "TD-" + uuid4().hex
        staged = "services" in (release_gate or {})
        if any(r["status"] in IN_FLIGHT and (staged or "rollout" in r) for r in env["releases"].values()):
            raise PlatformError("分服务发布期间测试环境只允许一组候选，请等待当前版本稳定", 409)
        if "canary" in (release_gate or {}):
            canary_traffic.require_previous(env)
        if staged and env["active"] != env["healthy"]:
            raise PlatformError("测试环境尚未恢复到健康版本", 409)
        release = {"id": rid, "run": run["key"], "status": "queued", "group": group,
                   "created_at": now(), "previous": None, "installed": [], "acceptance": None,
                   "integration": deepcopy(integration), "executor": executor,
                   "candidate_refs": {task["repo"]: task["change"].get("candidate_ref") for task in run["tasks"]},
                   "smoke_sha256": _digest(self.smoke) if self.smoke else None}
        if gate:
            release["quality_gate"] = gate
        if release_gate:
            release["release_gate"] = deepcopy(release_gate)
        if staged:
            release["rollout"] = service_rollout.initial(release, env["healthy"])
        sources = {task["repo"]: task["git_source"] for task in run["tasks"] if task.get("git_source")}
        if sources:
            release["git_sources"] = deepcopy(sources)
        if managed:
            release["managed_repos"] = deepcopy(managed)
        if evidence:
            release["remote_evidence"] = deepcopy(evidence)
        if approval is not None:
            release["approval"] = approval["id"]
        if reused := _reuse_receipts(state, env, run, release):
            release["artifact_reuse"] = reused
        if "canary" in (release_gate or {}):
            alert_delivery.bind(db, state, project, release, self.alert_channels)
        env["releases"][rid] = release
        activity(state, "测试环境部署已排队", group["id"], run["key"], actor=actor)
        return release

    def has_pending(self, state, runs):
        keys = {run["key"] for run in runs}
        return any(row["run"] in keys and row["status"] in IN_FLIGHT
                   for env in state.get(self.state_key, {}).values() for row in env["releases"].values())

    def _environment_path(self, workspace, project):
        path = self.root / segment(workspace) / segment(project.lower())
        if path.resolve() != path:
            raise PlatformError("测试环境目录包含符号链接")
        return path

    def _release_path(self, workspace, project, release):
        env = self._environment_path(workspace, project)
        path = env / "versions" / segment(release["id"].lower())
        if path.resolve() != path:
            raise PlatformError("部署版本目录包含符号链接")
        return path

    def _manifest(self, release):
        manifest = {"environment": self.environment, "deployment": release["id"], "group": release["group"]["id"],
                "repositories": {row["repo"]: {"path": row["repo"], "commit": row["commit"], "base": row["base"]}
                                 for row in release["group"]["commits"]}}
        if evidence := release.get("remote_evidence"):
            manifest["remote_evidence_sha256"] = evidence["sha256"]
        if managed := release.get("managed_repos"):
            manifest["managed_repos"] = managed
        if gate := release.get("quality_gate"):
            manifest["quality_gate"] = gate
        if release_gate := release.get("release_gate"):
            manifest["release_gate"] = release_gate
        if reuse := release.get("artifact_reuse"):
            manifest["artifact_reuse"] = reuse
        return manifest

    def _version_rows(self, destination, release):
        rows = []
        for entry in release["group"]["commits"]:
            name = segment(entry["repo"])
            archive = destination / "archives" / f"{name}.zip"
            if archive.is_symlink():
                raise PlatformError("部署归档不能是符号链接")
            rows.append({**entry, "artifact_sha256": _digest(_artifact_bytes(archive)),
                         "tree_sha256": _tree_digest(destination / "source" / name)})
        return rows

    def _integrity(self, destination, release):
        source = destination / "source"
        archives = destination / "archives"
        if source.is_symlink() or archives.is_symlink():
            raise PlatformError("已安装的测试环境包含符号链接")
        for name, digest in (("_acceptance.py", release["integration"]["sha256"]),
                             ("_smoke.py", release["smoke_sha256"])):
            file = source / name
            if file.is_symlink() or (digest and _digest(_artifact_bytes(file)) != digest):
                raise PlatformError("已安装的验收脚本与冻结摘要不一致")
        manifest = source / "manifest.json"
        if manifest.is_symlink() or json.loads(_artifact_bytes(manifest)) != self._manifest(release):
            raise PlatformError("测试环境版本清单与待验收提交组不一致")
        return self._version_rows(destination, release)

    def _publish_bundle(self, workspace, project, release, staging, destination):
        with self.store.transaction() as db:
            state = self.store.load(db, workspace)
            env = state[self.state_key][project]
            current = env["releases"][release["id"]]
            if current["status"] != "installing":
                raise PlatformError("环境安装阶段已变化")
            reason = self._authorization_error(db, state, project, current)
            if reason:
                raise PlatformError(reason, 403)
            staging.rename(destination)

    def _install(self, workspace, project, release):
        destination = self._release_path(workspace, project, release)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        expected_smoke = _digest(self.smoke) if self.smoke else None
        if expected_smoke != release["smoke_sha256"]:
            raise PlatformError("测试环境附加验收配置已变化，请重新发起部署")
        reuse = release.get("artifact_reuse")
        if reuse:
            with self.store.transaction(write=False) as db:
                state = self.store.load(db, workspace)
                env = state[self.state_key][project]
                if _reuse_receipts(state, env, state["runs"][release["run"]], release) != reuse:
                    raise PlatformError("跨版本制品的复用来源已变化", 409)
                previous = env["releases"][release["previous"]]
            prior_archives = self._check_installed(workspace, project, previous).parent / "archives"
        with tempfile.TemporaryDirectory(prefix="install-", dir=destination.parent) as directory:
            staging = Path(directory) / "bundle"
            source = staging / "source"
            archives = staging / "archives"
            source.mkdir(parents=True)
            archives.mkdir()
            tasks = {entry["repo"]: _release_task(release, entry) for entry in release["group"]["commits"]}
            for entry in release["group"]["commits"]:
                name = segment(entry["repo"])
                task = tasks[name]
                binding = self.tracked.binding_for_task(workspace, task)
                self.tracked._require_test_input(binding, task)
                archive = archives / f"{name}.zip"
                if reuse and name in reuse:
                    original = prior_archives / archive.name
                    if original.resolve() != original:
                        raise PlatformError("复用制品目录包含符号链接")
                    data = _artifact_bytes(original)
                    if _digest(data) != reuse[name]["sha256"]:
                        raise PlatformError("复用归档与原部署摘要不一致")
                    archive.write_bytes(data)
                    self.tracked.unpack(archive, source / name)
                else:
                    self.tracked._extract(binding, entry["commit"], archive, source / name)
                self.tracked._require_test_input(binding, task)
            integration = release["integration"]
            binding = self.tracked.binding_for_task(workspace, tasks[integration["repo"]])
            _, script = self.tracked.original_file(binding, integration["base"], integration["script"])
            (source / "_acceptance.py").write_bytes(script)
            if self.smoke:
                (source / "_smoke.py").write_bytes(self.smoke)
            (source / "manifest.json").write_text(json.dumps(self._manifest(release)), encoding="utf-8")
            rows = self._integrity(staging, release)
            if reuse:
                original_rows = {item["repo"]: item for item in previous["installed"]}
                for row in rows:
                    if row["repo"] in reuse and any(original_rows[row["repo"]][key] != value for key, value in row.items()):
                        raise PlatformError("复用制品与原部署的归档或源码树不一致")
            if destination.exists():
                if self._integrity(destination, release) != rows:
                    raise PlatformError("恢复时发现已写入的制品与 Git 快照不一致")
            else:
                self._publish_bundle(workspace, project, release, staging, destination)
        return [{**row, "installed_at": now()} for row in rows]

    def _check_bundle(self, workspace, project, release):
        destination = self._release_path(workspace, project, release)
        actual = self._integrity(destination, release)
        expected = [{key: value for key, value in row.items() if key != "installed_at"} for row in release["installed"]]
        if actual != expected:
            raise PlatformError("已安装的仓库制品和部署回执不一致")
        return destination / "source"

    def _check_installed(self, workspace, project, release):
        source = self._check_bundle(workspace, project, release)
        if release.get("rollout") and release["status"] in {"accepting", "passed"}:
            service_rollout.verify_ready(self, workspace, project, release)
        return source

    def route_request(self, workspace, project, forward):
        """The caller supplies a bounded, trusted local HTTP transport, never client telemetry."""
        if self.environment != "test":
            raise PlatformError("仅测试环境可使用灰度入口", 403)
        return canary_traffic.route(self, workspace, project, forward)

    def serving_group(self, workspace, project):
        """Resolve all routes for one request from one healthy, sealed local snapshot."""
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, workspace)
            env = state.get(self.state_key, {}).get(project, {})
            active = env.get("active")
            release = env.get("releases", {}).get(active)
        if (not active or active != env.get("healthy") or not release or release["id"] != active
                or release["status"] != "passed" or not release_evidence.accepted(release)):
            raise PlatformError("测试入口尚无整组健康版本", 503)
        if "rollout" in release:
            paths = service_rollout.verify_ready(self, workspace, project, release)
        else:
            source = self._check_installed(workspace, project, release)
            paths = {row["repo"]: source / segment(row["repo"]) for row in release["installed"]}
        return {"release": active, "group": release["group"]["id"], "repositories": paths}

    def _accept(self, workspace, project, release, slot):
        checks = []
        receipt = {"group": release["group"]["id"], "checks": checks, "passed": False}
        try:
            source = self._check_installed(workspace, project, release)
            entries = [(release["integration"]["suite"], "_acceptance.py")]
            if release["smoke_sha256"]:
                entries.append((f"{self.label}运行检查", "_smoke.py"))
            for suite, filename in entries:
                command = (sys.executable, "-B", str(source / filename), str(source / "manifest.json"))
                binding = RepoBinding(source, command, suite)
                with tempfile.TemporaryDirectory(prefix="runtime-check-", dir=source.parent,
                                                 ignore_cleanup_errors=True) as directory:
                    code, output, elapsed = self.tracked.check_snapshot(
                        binding, source, slot, isolated=True, scratch=Path(directory))
                checks.append({"suite": suite, "returncode": code, "output": output, "elapsed_ms": elapsed})
                if filename == "_acceptance.py" and (gate := release.get("release_gate")):
                    rows, error = release_evidence.parse(output, receipt["group"], gate["scenarios"])
                    receipt["scenarios"] = rows
                    if error:
                        receipt["error"] = error
                        break
                if code != 0:
                    break
            self._check_installed(workspace, project, release)
            receipt["passed"] = "error" not in receipt and all(check["returncode"] == 0 for check in checks)
        except (PlatformError, OSError, ValueError, SubprocessError) as error:
            receipt["error"] = str(error) if isinstance(error, PlatformError) else "测试环境制品或验收进程无法读取"
        return {**receipt, "at": now()}

    def _authorization_error(self, db, state, project, release):
        run = state["runs"].get(release["run"])
        if (not run or not release_eligible(run)
                or not release_access.tracked_release_is_current(state, run, project, release["group"])
                or not release_gate_matches(release, release_evidence.gate(run),
                                            run["workflow"]["development"]["integration"])
                or quality_gates.deployment_receipt(run) != release.get("quality_gate")):
            return "当前交付与已排队的验收提交组不一致"
        sources = {task["repo"]: task["git_source"] for task in run["tasks"] if task.get("git_source")}
        if (sources != release.get("git_sources", {})
                or managed_bindings(run["tasks"]) != release.get("managed_repos", {})
                or remote_pr.deployment_evidence(run) != release.get("remote_evidence")):
            return "排队后的 Git 来源或远程 CI 证据已变化，请重新发起部署"
        executor = release.get("executor", {})
        permissions = ("test", "deploy") if executor.get("kind") == "employee" else ("deploy",)
        if not all(access.execution_allowed(db, state, executor, project, repos=access.repositories(run),
                                            environment=self.environment, permission=permission)
                   for permission in permissions):
            return "测试环境部署执行权限已失效，请重新发起部署"
        try:
            release_access.require_test(db, state, run, release.get("approval"))
            env = state.get(self.state_key, {}).get(project)
            if ("services" in (release.get("release_gate") or {}) or "rollout" in release):
                if not service_rollout.matches_environment(env, release):
                    return "服务发布顺序、检查回执或健康版本已变化"
                if "canary" in release["release_gate"]:
                    canary_traffic.require_previous(env)
                    if reason := canary_traffic.problem(release):
                        return reason
                elif "canary" in release["rollout"]:
                    return "灰度策略未在启动时冻结"
            if _reuse_receipts(state, env, run, release) != release.get("artifact_reuse", {}):
                return "排队后的跨版本制品摘要已变化，请重新发起部署"
        except PlatformError as error:
            return str(error)
        return None

    def _remote_check(self, workspace, project, release):
        evidence = release.get("remote_evidence")
        if not evidence:
            return None

        def current():
            with self.store.transaction(write=False) as db:
                state = self.store.load(db, workspace)
                active = state[self.state_key][project]["releases"][release["id"]]
                if active["status"] != release["status"]:
                    raise PlatformError("远程检查期间部署阶段已变化", 409)
                if reason := self._authorization_error(db, state, project, active):
                    raise PlatformError(reason, 403)

        tasks = [_release_task(release, row) for row in release["group"]["commits"]]
        checks = dict(evidence["checks"])
        if release.get("remote_preflight"):
            checks["preflight"] = release["remote_preflight"]
        if release.get("remote_acceptance"):
            checks["observed"] = release["remote_acceptance"]
        return remote_pr.verify_bundle(self.tracked, workspace, release["run"], tasks, evidence["policy"],
                                       evidence["delivery"], current, known=remote_pr.ci_floor(checks))

    def _blocked_phase(self, release, reason, completed=None):
        if "rollout" in release and (release["status"] == "accepting" or release.get("installed")):
            return service_rollout.withdraw(release, reason, completed)
        fields = {"status": "failed", "error": reason, "finished_at": now()}
        pointer = {}
        if release["status"] == "accepting":
            pointer["active"] = None
            if completed and "acceptance" in completed:
                fields["acceptance"] = completed["acceptance"]
            if release["previous"]:
                fields["status"] = "rolling_back"
                fields.pop("finished_at")
        return fields, pointer, f"{self.label}部署授权中止"

    def _phase(self, workspace, project, env, release, slot):
        current = release["id"]
        status = release["status"]
        staged = "rollout" in release
        if staged and status == "rolling_back":
            return service_rollout.compensate(self, workspace, project, env, release, slot)
        if status == "queued":
            return {"status": "installing", "previous": env["healthy"], "started_at": now()}, {}, None
        if status == "installing":
            if staged and release["installed"]:
                return service_rollout.advance(self, workspace, project, release, slot)
            preflight = {}
            try:
                if remote := self._remote_check(workspace, project, release):
                    preflight["remote_preflight"] = remote
                rows = self._install(workspace, project, release)
            except (PlatformError, OSError, ValueError, SubprocessError, BadZipFile, LargeZipFile) as error:
                reason = str(error) if isinstance(error, PlatformError) else "无法安装或核对 Git 制品"
                return {"status": "failed", "error": reason, "finished_at": now(), **preflight}, {}, f"{self.label}安装失败"
            if staged:
                return {"installed": rows, **preflight}, {}, "整组制品已核对，等待按依赖安装"
            return {"status": "accepting", "installed": rows, **preflight}, {"active": current}, f"{self.label}已安装整组制品"
        if status == "accepting":
            receipt = self._accept(workspace, project, release, slot)
            remote = None
            if receipt["passed"]:
                try:
                    remote = self._remote_check(workspace, project, release)
                    if staged:
                        service_rollout.verify_ready(self, workspace, project, release)
                except (PlatformError, OSError, ValueError, SubprocessError) as error:
                    reason = str(error) if isinstance(error, PlatformError) else "无法复核安装后的远程 CI 证据"
                    receipt.update(passed=False, error=reason)
            if receipt["passed"]:
                fields = {"status": "passed", "acceptance": receipt, "finished_at": now()}
                if remote:
                    fields["remote_acceptance"] = remote
                if staged:
                    if "canary" in release["release_gate"] and "canary" not in release["rollout"]:
                        fields.update(status="accepting", rollout={**release["rollout"], "canary": canary.begin()})
                        fields.pop("finished_at")
                        fields["canary_sha256"] = release_evidence.canary_digest({**release, **fields})
                        return fields, {}, "验收通过，开始 10% 灰度观察"
                    rollout = {**release["rollout"], "traffic": "switched"}
                    fields["rollout"] = rollout
                    receipt["rollout_sha256"] = release_evidence._digest(rollout)
                    if "canary" in rollout:
                        fields["canary_sha256"] = release_evidence.canary_digest({**release, **fields})
                    return fields, {"active": current, "healthy": current}, "验收通过，测试入口已整组切换"
                return fields, {"healthy": current}, f"{self.label}部署验收通过"
            if staged:
                return service_rollout.withdraw(release, receipt.get("error") or "整组场景验收失败",
                                                {"acceptance": receipt})
            if not release["previous"]:
                fields = {"status": "failed", "acceptance": receipt, "finished_at": now(),
                          "error": f"首次部署验收失败，{self.label}无可回滚版本"}
                return fields, {"active": None}, f"{self.label}首次部署验收失败"
            return {"status": "rolling_back", "acceptance": receipt}, {"active": None}, f"{self.label}部署验收失败，开始回滚"

        previous = env["releases"].get(release["previous"])
        rollback = {"target": release["previous"], "group": previous["group"]["id"] if previous else None, "at": now()}
        restorable = previous and previous["status"] == "passed" and release_evidence.accepted(previous)
        receipt = self._accept(workspace, project, previous, slot) if restorable else None
        if receipt and receipt["passed"]:
            return {"status": "rolled_back", "rollback": {**rollback, "receipt": receipt, "passed": True},
                    "finished_at": now()}, {"active": previous["id"]}, f"{self.label}已恢复上一组通过验收的版本"
        rollback.update(receipt=receipt, passed=False, error="上一组版本未通过恢复检查")
        return {"status": "rollback_failed", "rollback": rollback, "finished_at": now()}, {
            "active": None, "healthy": None}, f"{self.label}无法恢复已通过验收的版本"

    def tick(self):
        with self.store.transaction(write=False) as db:
            candidates = [(workspace, project) for workspace in self.store.workspaces(db)
                          for project, env in self.store.load(db, workspace).get(self.state_key, {}).items()
                          if any(row["status"] in IN_FLIGHT for row in env["releases"].values())]

        for workspace, project in candidates:
            with self.tracked.validation_slot(workspace, f"{self.environment}-env-{project.lower()}") as slot:
                if slot is None:
                    continue
                with self.store.transaction(write=False) as db:
                    state = self.store.load(db, workspace)
                    env = state[self.state_key][project]
                    release = next((row for row in env["releases"].values() if row["status"] in IN_FLIGHT), None)
                    if release is None:
                        continue
                    checking = release["status"] != "rolling_back"
                    reason = self._authorization_error(db, state, project, release) if checking else None
                    if not reason and checking and release.get("canary_pending"):
                        reason = "上一条灰度请求中断，未收到完整回执"
                    if (not reason and checking and release.get("rollout", {}).get("canary", {}).get("state")
                            == "observing"):
                        continue
                fields, pointer, title = (self._blocked_phase(release, reason) if reason else
                                          self._phase(workspace, project, env, release, slot))
                with self.store.transaction() as db:
                    state = self.store.load(db, workspace)
                    env = state[self.state_key][project]
                    if checking and not reason:
                        reason = self._authorization_error(db, state, project, release)
                        if reason:
                            fields, pointer, title = self._blocked_phase(release, reason, completed=fields)
                    env["releases"][release["id"]].update(fields)
                    env.update(pointer)
                    if self.environment == "test" and "rollout" in release:
                        alert_delivery.record(state, project, env["releases"][release["id"]])
                    if "healthy" in pointer and self.on_healthy_change:
                        self.on_healthy_change(state, project)
                    if title:
                        activity(state, title, release["group"]["id"], release["run"])
                    self.store.save(db, workspace, state)
                return True
        return False

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick()
            except Exception:
                LOGGER.exception("%s部署处理失败", self.label)
                worked = False
            stopped.wait(0.05 if worked else 0.4)
