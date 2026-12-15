"""Adopt a verified group of managed Git candidates after independent approval."""

import json
from hashlib import sha256
from uuid import uuid4

from . import access, deployments, maintenance, manual_completion, promotions, release_access
from .domain import PlatformError, activity, now, text
from .git_workspace import GitWorkspace


REQUEST = "request_managed_baseline"
APPROVE = "approve_managed_baseline"
REJECT = "reject_managed_baseline"
OPERATIONS = {REQUEST: ("test", "request"), APPROVE: ("test", "approve"), REJECT: ("test", "approve")}


def _subject_view(subject):
    return {"id": subject["id"], "name": subject["name"]}


def _record_view(record):
    result = {key: record[key] for key in ("id", "status", "deployment", "group", "generation", "repositories")}
    result.update(requested_at=record["requested"]["at"], requested_by=_subject_view(record["requested"]))
    if decision := record.get("decided"):
        result.update(decided_at=decision["at"], decided_by=_subject_view(decision))
    return result


def _records(state, project, run):
    ledger = state.get("managed_baselines", {}).get(project, {})
    return ledger.get("requests", {}).get(run["key"], ())


def _scope_allowed(db, state, project, subject, repos, permission):
    return (subject.get("registered") is True
            and access.execution_allowed(db, state, subject, project, repos=repos, environment="test")
            and access.execution_allowed(db, state, subject, project, repos=repos, environment="test",
                                         permission=permission, write_repos=repos if permission == "approve" else ()))


def _source(state, run, project, *, db=None, actor=None):
    if project["mode"] != "new" or not deployments.release_eligible(run):
        return None
    if run.get("managed_baseline_generation", 0) != project.get("baseline_generation", 0):
        return None
    repo_names = access.project_repositories(project)
    tasks = run["tasks"]
    if len(tasks) != len(repo_names) or set(access.repositories(run)) != set(repo_names):
        return None
    baselines = {repo["name"]: repo["baseline"] for repo in project["repos"]}
    if any(task.get("managed_repo") != GitWorkspace.managed_key(project["id"], task["repo"])
           or baselines[task["repo"]] != task["base"] for task in tasks):
        return None
    release = promotions.current_test_release(state, run)
    candidate_refs = {task["repo"]: task["change"].get("candidate_ref") for task in tasks}
    group = run["commit_group"]
    if not all(candidate_refs.values()) or not release_access.tracked_release_is_current(state, run, project["id"], group):
        return None
    integration = ((run.get("workflow") or {}).get("development") or {}).get("integration")
    if not integration or any(
        run[key].get("script_sha256") != integration["sha256"] for key in ("integration_review", "integration_validation")
    ):
        return None
    if release:
        if (release["group"] != group or release.get("candidate_refs") != candidate_refs
                or release["integration"] != integration):
            return None
        return release

    # Recovery archives still require actual installed artifacts. A failed or stale
    # local rollout must never turn into an externally confirmed baseline by fallback.
    if db is None or not run.get(manual_completion.RECORDS):
        return None
    env = state.get("test_environments", {}).get(project["id"], {})
    if any(r["run"] == run["key"] for r in env.get("releases", {}).values()):
        return None
    confirmation = manual_completion.view(db, state, run, actor)["current"]
    if (not confirmation or confirmation["group"] != group
            or manual_completion.blocker(db, state, run, actor, group)
            or not release_access.delivery_authorized(db, state, run)):
        return None
    proof = {key: confirmation[key] for key in ("version", "revision", "at", "actor", "group")}
    key = sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
    return {"id": "MC-" + key, "group": group, "integration": integration, "candidate_refs": candidate_refs,
            "external": proof, "review": run["integration_review"], "validation": run["integration_validation"]}


def _source_digest(release):
    proof = {key: release.get(key) for key in ("group", "integration", "candidate_refs", "managed_repos",
                                             "acceptance", "installed", "smoke_sha256")}
    if "external" in release:
        proof.update({key: release[key] for key in ("external", "review", "validation")})
    if "rollout" in release:
        proof["rollout"] = release["rollout"]
    return sha256(json.dumps(proof, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _current_record(record, project, release):
    return (release is not None and record["generation"] == project.get("baseline_generation", 0)
            and record["deployment"] == release["id"] and record["source_sha256"] == _source_digest(release))


class ManagedBaselines:
    def __init__(self, tracked, test_environment):
        self.tracked = tracked
        self.test_environment = test_environment

    def _verified_candidates(self, state, run, project, release):
        workspace = state["workspace"]
        if "external" not in release:
            try:
                self.test_environment._check_installed(workspace, project["id"], release)
            except (OSError, ValueError, PlatformError) as error:
                raise PlatformError("当前测试环境的制品已变化或无法核对", 409) from error
        return [self.tracked.managed_baseline_candidate(workspace, run["key"], task) for task in run["tasks"]]

    def apply(self, db, state, run, actor, action, payload):
        project_id = access.project_for_run(state, run)
        project = state["projects"][project_id]
        repos = access.project_repositories(project)
        actor = maintenance.check_actor(db, actor, registered=True)
        subject = release_access.subject(db, state, actor, project_id)
        requesting = action == REQUEST
        if not _scope_allowed(db, state, project_id, subject, repos, "request" if requesting else "approve"):
            raise PlatformError("当前人员缺少所有项目仓库或测试环境的基线审批权限", 403)
        records = _records(state, project_id, run)
        if requesting:
            deployment = text(payload, "deployment", 80)
            release = _source(state, run, project, db=db, actor=actor)
            if not release or release["id"] != deployment:
                raise PlatformError("仅当前健康且覆盖所有项目仓库的托管测试部署或已联调并确认上线的提交组可以申请为基线", 409)
            generation = project.get("baseline_generation", 0)
            self._verified_candidates(state, run, project, release)
            previous = next((record for record in records if record["deployment"] == deployment
                             and record["generation"] == generation), None)
            if previous is not None:
                if (previous["status"] == "pending" and previous["requested"]["id"] == actor.identity
                        and _current_record(previous, project, release)
                        and _scope_allowed(db, state, project_id, previous["requested"], repos, "request")):
                    return _record_view(previous)
                raise PlatformError("当前提交组已有基线申请", 409)
            record = {"id": "MB-" + uuid4().hex, "status": "pending", "deployment": deployment,
                      "group": release["group"]["id"], "generation": generation, "requested": subject,
                      "repositories": release["group"]["commits"], "source_sha256": _source_digest(release)}
            ledger = state.setdefault("managed_baselines", {}).setdefault(project_id, {})
            ledger.setdefault("requests", {}).setdefault(run["key"], []).append(record)
            activity(state, "已申请采用托管 Git 基线", record["id"], run["key"], actor=actor)
            return _record_view(record)

        identifier = text(payload, "baseline_request", 80)
        record = next((record for record in records if record["id"] == identifier), None)
        if record is None:
            raise PlatformError("未找到此交付的托管基线申请", 404)
        if record["requested"]["id"] == actor.identity:
            raise PlatformError("申请人不能审批或驳回自己的托管基线申请", 403)
        decision = "approved" if action == APPROVE else "rejected"
        if record["status"] == decision and record["decided"]["id"] == actor.identity:
            return _record_view(record)
        if record["status"] != "pending":
            raise PlatformError("托管基线申请已经处理", 409)
        if not _scope_allowed(db, state, project_id, record["requested"], repos, "request"):
            raise PlatformError("托管基线申请人的授权已变化", 403)
        release = _source(state, run, project, db=db, actor=actor)
        if not _current_record(record, project, release):
            raise PlatformError("测试部署、验收证据或项目基线已变化", 409)
        if action == APPROVE:
            candidates = self._verified_candidates(state, run, project, release)
            # Retain immutable objects first. A pin alone cannot change the project's baseline.
            for binding, commit in candidates:
                self.tracked.pin_managed_baseline(binding, commit)
            commits = {row["repo"]: row["commit"] for row in record["repositories"]}
            for repo in project["repos"]:
                repo["baseline"] = commits[repo["name"]]
            generation = project["baseline_generation"] = record["generation"] + 1
            origins = state["managed_baselines"][project_id].setdefault("origins", {})
            origins[str(generation)] = {"source_run": run["key"], "source_request": record["id"]}
        record.update(status=decision, decided=subject)
        activity(state, "托管 Git 基线已生效" if action == APPROVE else "托管 Git 基线申请已驳回",
                 record["id"], run["key"], actor=actor)
        return _record_view(record)

    @staticmethod
    def view(db, state, run, actor):
        project_id = access.project_for_run(state, run)
        project = state["projects"][project_id]
        repos = access.project_repositories(project)
        if (project["mode"] != "new" or not any(task.get("managed_repo") for task in run["tasks"])
                or not access.allowed(state, actor, project_id, repos=repos, environment="test")):
            return None
        subject = access.subject(db, state, actor, project_id)
        generation = project.get("baseline_generation", 0)
        frozen_generation = run.get("managed_baseline_generation", 0)
        release = _source(state, run, project, db=db, actor=actor)
        deployment = release["id"] if release else None
        records = _records(state, project_id, run)
        record = records[-1] if records else None
        result = {"eligible": release is not None, "can_request": False, "can_decide": False,
                  "generation": generation, "frozen_generation": frozen_generation, "deployment": deployment,
                  "request": _record_view(record) if record else None}
        if release and not any(row["deployment"] == deployment and row["generation"] == generation for row in records):
            result["can_request"] = _scope_allowed(db, state, project_id, subject, repos, "request")
        if record and record["status"] == "pending":
            if not _current_record(record, project, release):
                result["reason"] = "测试部署、验收证据或项目基线已变化"
            elif not _scope_allowed(db, state, project_id, record["requested"], repos, "request"):
                result["reason"] = "托管基线申请人的授权已变化"
            elif record["requested"]["id"] != actor.identity:
                result["can_decide"] = _scope_allowed(db, state, project_id, subject, repos, "approve")
        ledger = state.get("managed_baselines", {}).get(project_id, {})
        origin = ledger.get("origins", {}).get(str(frozen_generation))
        if origin and (source := state["runs"].get(origin["source_run"])) and access.allowed(
            state, actor, access.project_for_run(state, source), repos=access.repositories(source), environment="test",
        ):
            result.update(origin)
        return result
