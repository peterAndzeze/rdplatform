"""Approval and installation of the exact artifacts accepted in test."""

import json
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from . import access, quality_gates, release_access, release_evidence, remote_pr
from .checks import isolation_available
from .deployments import IN_FLIGHT, TestDeployments, _digest, managed_bindings, release_gate_matches
from .domain import PlatformError, activity, now
from .git_workspace import segment


WAITING = release_access.WAITING


def current_test_release(state, run):
    return _test_source(state, run)[0]


def _transitioning(env):
    # Staging retains the previous healthy target until the entire group is ready.
    return (env.get("active") != env.get("healthy") or any(
        row.get("status") in IN_FLIGHT and ("rollout" in row or (row.get("release_gate") or {}).get("services"))
        for row in env.get("releases", {}).values()))


def _test_source(state, run):
    group = run.get("commit_group")
    if (run["status"] != "tracked_verified" or not group or not quality_gates.deployment_passed(run)
            or not release_evidence.eligible(run)):
        return None, {}
    project = state["requirements"][run["requirement"]]["project"]
    env = state.get("test_environments", {}).get(project)
    if not env or _transitioning(env):
        return None, {}
    source = env["releases"].get(env["active"])
    proof = source.get("acceptance") if source else None
    gate = release_evidence.gate(run)
    integration = run["workflow"]["development"]["integration"] if gate else None
    if (not source or source["run"] != run["key"] or source["status"] != "passed"
            or source["group"] != group or not proof or proof.get("passed") is not True
            or not release_gate_matches(source, gate, integration)
            or proof.get("group") != group["id"] or source.get("quality_gate") != quality_gates.deployment_receipt(run)):
        return None, {}
    try:
        evidence = remote_pr.deployment_evidence(run)
        verification = remote_pr.deployment_verification(source, evidence)
    except PlatformError:
        return None, {}
    managed = managed_bindings(run.get("tasks", ()))
    if managed != source.get("managed_repos", {}):
        return None, {}
    metadata = {"managed_repos": managed} if managed else {}
    if quality_gate := source.get("quality_gate"):
        metadata["quality_gate"] = quality_gate
    if gate:
        metadata["release_gate"] = gate
    if "rollout" in source:
        digest = release_evidence._digest(source["rollout"])
        if not (gate and gate.get("services") and proof.get("rollout_sha256") == digest):
            return None, {}
        metadata["test_rollout_sha256"] = digest
    if verification:
        sources = {task["repo"]: task["git_source"] for task in run["tasks"] if task.get("git_source")}
        if sources != source.get("git_sources"):
            return None, {}
        metadata.update(remote_evidence=evidence, git_sources=sources, test_remote_verification_sha256=verification)
    return source, metadata


def expire_requests(state, project):
    env = state.get("preproduction_environments", {}).get(project, {})
    test = state.get("test_environments", {}).get(project, {})
    for record in env.get("releases", {}).values():
        if record["status"] != WAITING:
            continue
        run = state["runs"][record["run"]]
        if run["status"] != "tracked_verified" or test.get("healthy") != record["test_release"]:
            _expire(state, run, record)


def _expire(state, run, record, actor=None, *, error="测试来源已变化，请从当前通过的测试版本重新申请"):
    record.update(status="obsolete", finished_at=now(), error=error)
    activity(state, "预发布晋级申请已过期", record["id"], run["key"], actor=actor)


def _versions(rows):
    return [{key: value for key, value in row.items() if key != "installed_at"} for row in rows]


def _matches_source(record, source, remote):
    return (source is not None and record["test_release"] == source["id"]
            and record["group"] == source["group"] and record["test_versions"] == _versions(source["installed"])
            and record["test_acceptance_at"] == source["acceptance"]["at"]
            and release_gate_matches(record, remote.get("release_gate"), source.get("integration"))
            and all(record.get(key) == remote.get(key)
                    for key in ("remote_evidence", "git_sources", "test_remote_verification_sha256",
                                "managed_repos", "quality_gate", "test_rollout_sha256")))


def public_release(record):
    evidence = record.get("remote_evidence")
    result = {key: value for key, value in record.items() if key not in {"git_sources", "rollout"}}
    if evidence:
        result["remote_evidence"] = {"sha256": evidence["sha256"]}
    if gate := record.get("release_gate"):
        result["release_gate"] = {key: value for key, value in gate.items() if key != "services"}
    return result


class PreproductionDeployments(TestDeployments):
    environment = "preproduction"
    state_key = "preproduction_environments"
    label = "预发布环境"

    def __init__(self, store, tracked, root, test_environment, smoke=None):
        super().__init__(store, tracked, root, smoke)
        self.test_environment = test_environment

    def request(self, state, run, actor, *, db):
        project = access.project_for_run(state, run)
        repos = access.repositories(run)
        access.require(state, actor, project, repos=repos, environment="test", permission="read")
        access.require(state, actor, project, repos=repos, environment=self.environment, permission="request")
        source, remote = _test_source(state, run)
        if source is None:
            raise PlatformError("晋级要求当前整组测试部署已通过验收")
        if not release_access.test_source_authorized(db, state, run, source):
            raise PlatformError("交付或测试部署授权已变化，无法晋级", 403)
        if not isolation_available():
            raise PlatformError("当前服务器没有配置预发布沙箱")
        env = state.setdefault(self.state_key, {}).setdefault(project, {"active": None, "healthy": None, "releases": {}})
        for previous in env["releases"].values():
            if previous["test_release"] != source["id"]:
                continue
            current = previous["id"] in (env["active"], env["healthy"])
            if previous["status"] in IN_FLIGHT or (current and previous["status"] == "passed"):
                if previous.get("managed_repos") != remote.get("managed_repos"):
                    raise PlatformError("已晋级版本绑定的受管仓库已变化，请核对测试部署证据", 409)
                if not release_gate_matches(previous, remote.get("release_gate"), source["integration"]):
                    raise PlatformError("已晋级版本的契约或验收场景回执已变化", 409)
                if previous.get("test_rollout_sha256") != remote.get("test_rollout_sha256"):
                    raise PlatformError("分服务测试部署回执已变化，请重新核对晋级来源", 409)
                return previous
            if previous["status"] == WAITING:
                if not _matches_source(previous, source, remote):
                    _expire(state, run, previous, actor)
                    continue
                if self._request_authorized(db, state, project, repos, previous["requested"]):
                    return previous
                _expire(state, run, previous, actor, error="原申请权限已失效，已重新发起申请")
        rid = "PP-" + uuid4().hex
        record = {"id": rid, "run": run["key"], "status": WAITING, "group": deepcopy(source["group"]),
                  "created_at": now(), "previous": None, "installed": [], "acceptance": None,
                  "integration": deepcopy(source["integration"]), "smoke_sha256": None,
                  "test_release": source["id"], "test_acceptance_at": source["acceptance"]["at"],
                  "test_versions": _versions(source["installed"]),
                  "requested": release_access.subject(db, state, actor, project), **deepcopy(remote)}
        env["releases"][rid] = record
        activity(state, "已申请预发布晋级", rid, run["key"], actor=actor)
        return record

    def decide(self, state, run, payload, actor, *, db, approve):
        project = access.project_for_run(state, run)
        repos = access.repositories(run)
        access.require(state, actor, project, repos=repos, environment=self.environment, permission="approve")
        env = state.get(self.state_key, {}).get(project, {})
        identifier = payload.get("release")
        record = env.get("releases", {}).get(identifier) if isinstance(identifier, str) else None
        if not record or record["run"] != run["key"]:
            raise PlatformError("找不到该交付的预发布申请", 404)
        release_access.require_distinct(actor, record["requested"])
        decision = "approved" if approve else "rejected"
        if record.get("decision", {}).get("decision") == decision:
            return record
        if record["status"] != WAITING:
            raise PlatformError("该申请已经处理")

        note = release_access.decision_details(payload)
        if approve:
            if not self._request_authorized(db, state, project, repos, record["requested"]):
                raise PlatformError("预发布申请人的权限已失效，请重新申请", 403)
            test = state.get("test_environments", {}).get(project, {})
            if test.get("healthy") == record["test_release"] and _transitioning(test):
                raise PlatformError("测试环境正在验收或恢复，请待当前版本稳定后再审批")
            source, remote = _test_source(state, run)
            if not _matches_source(record, source, remote):
                _expire(state, run, record, actor)
                return record
            if not release_access.test_source_authorized(db, state, run, source):
                raise PlatformError("交付或测试部署授权已变化，无法晋级", 403)
            record.update(status="queued", smoke_sha256=_digest(self.smoke) if self.smoke else None)
        else:
            record.update(status="rejected", finished_at=now())
        record["decision"] = {**release_access.subject(db, state, actor, project), "decision": decision, "note": note}
        activity(state, "预发布审批通过" if approve else "预发布审批驳回", record["id"], run["key"], actor=actor)
        return record

    def _request_authorized(self, db, state, project, repos, requested):
        return requested.get("kind", "member") == "member" and access.execution_allowed(
            db, state, requested, project, repos=repos, environment="test", permission="read"
        ) and access.execution_allowed(
            db, state, requested, project, repos=repos, environment=self.environment, permission="request")

    def workspace_environment(self, db, state, project, environment):
        releases = {}
        for key, record in environment["releases"].items():
            view = public_release(record)
            if record["status"] == WAITING:
                run = state["runs"].get(record["run"])
                usable = False
                if run and release_access.tracked_release_is_current(state, run, project, record["group"]):
                    source, remote = _test_source(state, run)
                    usable = (_matches_source(record, source, remote)
                              and release_access.test_source_authorized(db, state, run, source)
                              and self._request_authorized(db, state, project, access.repositories(run), record["requested"]))
                view = {**view, "usable": usable}
            releases[key] = view
        return {**environment, "releases": releases}

    def _authorization_error(self, db, state, project, release):
        run = state["runs"].get(release["run"])
        if not run or not release_access.tracked_release_is_current(state, run, project, release["group"]):
            return "当前交付与预发布审批提交组不一致"
        requested, decision = release.get("requested", {}), release.get("decision", {})
        repos = access.repositories(run)
        if (decision.get("decision") != "approved" or decision.get("kind", "member") != "member"
                or requested.get("id") == decision.get("id")
                or not self._request_authorized(db, state, project, repos, requested)
                or not access.execution_allowed(db, state, decision, project, repos=repos,
                                                environment=self.environment, permission="approve")):
            return "预发布的申请或审批权限已失效，请重新发起晋级"
        source, remote = _test_source(state, run)
        if not _matches_source(release, source, remote):
            return "预发布审批对应的测试制品或远程回执已变化"
        if not release_access.test_source_authorized(db, state, run, source):
            return "交付或测试部署授权已变化，无法晋级"
        return None

    def _manifest(self, release):
        manifest = super()._manifest(release)
        if rollout := release.get("test_rollout_sha256"):
            manifest.update(test_release=release["test_release"], test_rollout_sha256=rollout)
        if verification := release.get("test_remote_verification_sha256"):
            manifest.update(test_release=release["test_release"], test_remote_verification_sha256=verification)
        return manifest

    def _install(self, workspace, project, release):
        if release.get("decision", {}).get("decision") != "approved":
            raise PlatformError("预发布安装缺少审批记录")
        destination = self._release_path(workspace, project, release)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        expected = release["test_versions"]
        if destination.exists():
            if self._integrity(destination, release) != expected:
                raise PlatformError("预发布制品与批准的测试制品不一致")
            return [{**row, "installed_at": now()} for row in expected]

        if (_digest(self.smoke) if self.smoke else None) != release["smoke_sha256"]:
            raise PlatformError("预发布附加验收配置已变化")
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, workspace)
            source, remote = _test_source(state, state["runs"][release["run"]])
        if not _matches_source(release, source, remote):
            raise PlatformError("预发布的来源测试证据不一致")
        original = self.test_environment._check_installed(workspace, project, source)
        with tempfile.TemporaryDirectory(prefix="promote-", dir=destination.parent) as directory:
            staged = Path(directory) / "bundle"
            target = staged / "source"
            target.mkdir(parents=True)
            archives = staged / "archives"
            archives.mkdir()
            for row in expected:
                name = segment(row["repo"])
                archive = original.parent / "archives" / f"{name}.zip"
                if archive.is_symlink() or not archive.is_file():
                    raise PlatformError("测试归档路径不可用")
                copied = archives / archive.name
                shutil.copy2(archive, copied)
                if _digest(copied.read_bytes()) != row["artifact_sha256"]:
                    raise PlatformError("晋级复制后的归档摘要和测试环境不一致")
                self.tracked.unpack(copied, target / name)
            (target / "_acceptance.py").write_bytes((original / "_acceptance.py").read_bytes())
            (target / "manifest.json").write_text(json.dumps(self._manifest(release)), encoding="utf-8")
            if self.smoke:
                (target / "_smoke.py").write_bytes(self.smoke)
            if self._integrity(staged, release) != expected:
                raise PlatformError("晋级复制后的制品摘要和测试环境不一致")
            self._publish_bundle(workspace, project, release, staged, destination)
        return [{**row, "installed_at": now()} for row in expected]
