"""Local paired replay of the first queued repair, using the native dispatcher."""

import json
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import monotonic_ns

from . import access, development, maintenance, models, remote_git, repair_evaluation, repair_skills, workflow
from .coordination import commit_group
from .domain import PlatformError, seed
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, atomic_text, segment
from .platform import Platform


ARMS = repair_evaluation.BASELINE_PAIR
MEMBER_COLUMNS = "workspace, principal, name, role, enabled, available, configured_role, override_role, auth_revision"


def _restore_first_failure(workspace, source_run):
    run = deepcopy(source_run)
    flow = run.get("workflow", {})
    first = next(iter(flow.get("repairs", ())), {})
    group, failure = first.get("prior_group"), first.get("failure")
    stage = first.get("stage")
    if not group or not failure or first.get("number") != 1 or stage not in {"test", "review"}:
        raise PlatformError("归档交付缺少原始失败检查点", 409)
    history = next((item for item in flow.get("history", ()) if any(
        step["id"] == stage and step["status"] == "failed" and (stage == "test" or step.get("receipt") == failure)
        for step in item["stages"])), {})
    stages = history.get("stages", [])
    if not stages or stages[0]["status"] != "completed":
        raise PlatformError("归档交付缺少原始失败检查点", 409)
    commits = {row["repo"]: row for row in group["commits"]}
    if set(commits) != set(access.repositories(run)) or any(task["base"] != commits[task["repo"]]["base"]
                                                          for task in run["tasks"]):
        raise PlatformError("归档交付的首份失败提交与原始仓库基线不一致", 409)
    for task in run["tasks"]:
        change = commits[task["repo"]]
        task.update(status="ready_for_tests", change={**change,
                    "candidate_ref": f"refs/ai-rd/{workspace}/{run['key']}/{change['commit']}"})
    if stage == "test":
        if failure not in run.get("integration_history", []):
            raise PlatformError("归档交付缺少对应的首次测试联调回执", 409)
        run["integration_history"] = [failure]
    pending = {key: first[key] for key in ("number", "stage", "prior_group", "failure", "authorization", "created_at", "skill")}
    flow.update(status="active", repairs=[{**pending, "status": "queued"}], history=[history],
                round=history["round"] + 1, stages=workflow._stages(flow["definition"]), code_revision=run["code_revision"])
    flow["stages"][0] = stages[0]
    run.update(status="tracked_ready", commit_group=group, validation=None)
    for key in ("integration_review", "integration_validation", "validation_error"):
        run.pop(key, None)
    return run


def _capture(platform, actor, run_key, frozen_run=None, revalidation=None, known_regression=None):
    with platform.store.transaction(write=False) as db:
        actor = maintenance.refresh_actor(db, actor, registered=True)
        if actor.role != "owner":
            raise PlatformError("只有已登记的空间管理员可以运行联调修复对照", 403)
        state = platform.store.load(db, actor.workspace)
        if not state:
            raise PlatformError("工作空间不存在", 404)
        run = platform.tracked.find(state, run_key, current=known_regression is None)
        if known_regression is not None:
            project = access.project_for_run(state, run)
            skills = repair_skills.known_regression_skills(state, project, known_regression)
            archive = state["repair_revalidation_evidence"][known_regression["revalidation"]]
            if archive["run"] != run_key:
                raise PlatformError("原退化证据与归档交付已不一致", 409)
            run = _restore_first_failure(actor.workspace, run)
        elif frozen_run is not None:
            live_flow, frozen_flow = run.get("workflow", {}), frozen_run["workflow"]
            live_first = next(iter(live_flow.get("repairs", ())), {})
            frozen_first = frozen_flow["repairs"][0]
            if (any(run[field] != frozen_run[field] for field in ("key", "requirement", "version"))
                    or any(live_flow.get(field) != frozen_flow.get(field)
                           for field in ("development", "repair_skill", "repair_authority"))
                    or any(live_first.get(field) != frozen_first.get(field)
                           for field in ("number", "stage", "prior_group", "failure", "authorization"))):
                raise PlatformError("原交付的首份失败检查点或授权已变化", 409)
            run = frozen_run
        project = access.project_for_run(state, run)
        repos = access.repositories(run)
        access.require(state, actor, project, repos=repos, write_repos=repos, environment="test", permission="test")
        requirement = state["requirements"][run["requirement"]]
        flow = run.get("workflow", {})
        attempts = flow.get("repairs", [])
        stages = flow.get("stages", [])
        if (len(repos) < 2 or flow.get("status") != "active" or len(attempts) != 1
                or [(step["id"], step["status"]) for step in stages] !=
                [("product", "completed"), ("development", "queued"), ("review", "queued"), ("test", "queued")]
                or any(step.get("lease") or step.get("publication") for step in stages)
                or any(task.get("change") is None for task in run["tasks"])
                or (known_regression is None and requirement["active"] != run["version"])):
            raise PlatformError("对照需从首次联调失败且尚未接手修复的交付启动", 409)
        repair = attempts[0]
        group = run.get("commit_group")
        failure = repair.get("failure")
        config = flow.get("development", {})
        if config.get("remote_pr"):
            raise PlatformError("联调修复对照需要不带远程发布动作的隔离交付", 409)
        integration = config.get("integration", {})
        if (repair.get("status") != "queued" or repair.get("number") != 1 or repair.get("fixed_group")
                or repair.get("previous_check") or repair.get("prior_group") != group
                or group != commit_group(actor.workspace, run_key, run["tasks"])
                or not repair_skills._receipt_matches(failure, group, integration, passed=False)
                or failure.get("failure_kind") != "contract"
                or not workflow._repair_authorized(db, state, run, repair)):
            raise PlatformError("首次失败的提交组、回执或冻结授权已变化", 409)
        if any(not GIT_OBJECT_ID.fullmatch(task["change"]["commit"]) or not GIT_OBJECT_ID.fullmatch(task["base"])
               or task["change"].get("candidate_ref") != f"refs/ai-rd/{actor.workspace}/{run_key}/{task['change']['commit']}"
               for task in run["tasks"]):
            raise PlatformError("对照要求保留每仓原始冻结候选引用", 409)
        if repair["stage"] == "review":
            prior = flow["history"][-1]["stages"]
            receipts = [step.get("receipt") for step in prior if step["id"] == "review" and step["status"] == "failed"]
        else:
            receipts = run.get("integration_history", [])[-1:] if repair["stage"] == "test" else []
        if receipts != [failure]:
            raise PlatformError("平台尚未记录可核对的首份失败回执", 409)
        approved = repair_skills.snapshot(state, project)
        ledger = state.get("repair_skills", {}).get(project, {})
        source_skill = flow.get("repair_skill") if known_regression is not None else approved
        if flow.get("repair_skill") != source_skill or repair.get("skill") != source_skill:
            raise PlatformError("交付使用的联调修复 Skill 已变化", 409)
        if known_regression is not None:
            requirement = {**requirement, "active": run["version"]}
        elif revalidation is not None:
            skills = repair_skills.revalidation_skills(state, project, run, revalidation)
        else:
            if (approved["version"] != "v1" or approved["strategy"] != repair_skills.LEARNED
                    or not any(item.get("event") == "批准并启用" and item.get("version") == "v1"
                               for item in ledger.get("history", []))):
                raise PlatformError("交付未使用当前已审批启用的联调修复 Skill v1", 409)
            skills = repair_skills.comparison_skills(state, project, approved)
        pinned_model = config.get("model", {})
        model = platform.models.get(pinned_model.get("id"), {})
        if (not models.is_local(model) or model.get("runtime") != "managed-qwen"
                or model.get("model") != models.QWEN_MODEL or actor.workspace not in model["workspaces"]
                or development.model_descriptor(model) != pinned_model):
            raise PlatformError("对照只支持冻结且已授权的本机受管 Qwen", 403)
        revision = next((row for row in requirement["revisions"] if row["number"] == run["version"]), None)
        if not revision or revision.get("status") != "confirmed":
            raise PlatformError("对照需要已确认的需求版本", 409)
        requirement_input = {"id": requirement["id"], "title": requirement["title"],
                             "version": run["version"], "source": revision["source"]}
        paths = {entry["repo"]: entry["paths"] for entry in config["repositories"]}
        checkpoint = {
            "group": group, "receipt_sha256": repair_skills._digest(failure),
            "requirement_sha256": repair_skills._digest(requirement_input),
            "contract_sha256": integration["sha256"], "model": pinned_model, "source_paths": paths,
        }
        members = db.execute(f"SELECT {MEMBER_COLUMNS} FROM workspace_members WHERE workspace = ? ORDER BY principal",
                             (actor.workspace,)).fetchall()
        metadata = db.execute("SELECT id, name FROM workspace_metadata WHERE id = ?", (actor.workspace,)).fetchone()
        access_matrix = access.matrix(state)
        project_access = {key: {project: access_matrix[key][project]} if project in access_matrix[key] else {}
                          for key in ("grants", "approval", "generations")}
        branch = seed(actor.workspace)
        branch.update(projects={project: state["projects"][project]}, requirements={requirement["id"]: requirement},
                      runs={run_key: run}, agents=state["agents"], access=project_access,
                      repair_skills={project: ledger})
        # Compare the exact queued run, including authorities and its prior history, when checking source drift.
        identity = repair_skills._digest([branch, members, metadata, model])
        return {"actor": actor, "project": project, "state": branch, "identity": identity, "members": members,
                "metadata": metadata, "checkpoint": checkpoint, "model": model,
                "skills": skills, "archived_checkpoint": archive["checkpoint"] if known_regression is not None else None}


def _repo_copy(binding, task, target):
    ref = task["change"].get("candidate_ref")
    commit = task["change"]["commit"]
    if not isinstance(ref, str) or not ref.startswith("refs/ai-rd/") or not GIT_OBJECT_ID.fullmatch(commit):
        raise PlatformError("对照需要原失败候选的固定 Git 引用", 409)
    target.mkdir(parents=True, mode=0o700)
    object_format = GitWorkspace.git(binding.path, "rev-parse", "--show-object-format").stdout.strip()
    repository_kind = "--bare" if binding.remote else "--initial-branch=main"
    GitWorkspace.git(target, "init", "--quiet", repository_kind, f"--object-format={object_format}")
    GitWorkspace.git(target, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--", str(binding.path),
                     f"{ref}:{ref}")
    if (GitWorkspace.git(target, "rev-parse", "--verify", ref).stdout.strip() != commit
            or GitWorkspace.git(target, "rev-parse", f"{commit}^").stdout.strip() != task["base"]):
        raise PlatformError("隔离 Git 仓库与冻结的失败提交组不一致", 409)
    if binding.remote:
        remote_git.publish(target, task["base"])
    else:
        GitWorkspace.git(target, "update-ref", "refs/heads/main", task["base"])
    return replace(binding, path=target)


def _arm(capture, arm, root, bindings, integration, authorize_source):
    actor = capture["actor"]
    model = capture["model"]
    skill = capture["skills"][arm]
    model_calls = []

    def proposal(selected, requirement, base, files, *, authorize=None):
        if selected != model or (authorize is not None and not requirement["repair"].get("truncated_request")):
            raise PlatformError("对照执行只允许已固定的本机模型和本机源码", 403)

        @contextmanager
        def authorize_call():
            with authorize() if authorize is not None else nullcontext():
                with authorize_source():
                    yield

        started = monotonic_ns()
        evidence = {"repository": requirement["repository"], "base": base, "files": sorted(files),
                    "skill": skill["version"], "repair_attempt": requirement["repair"]["attempt"]}
        model_calls.append(evidence)
        try:
            edits, receipt = development.propose(selected, requirement, base, files, authorize=authorize_call)
            evidence.update(receipt)
            return edits, receipt
        except PlatformError as error:
            evidence["error"] = str(error)
            if receipt := getattr(error, "model_receipt", None):
                evidence.update(receipt)
            if diagnostic := getattr(error, "diagnostic", None):
                evidence["diagnostic"] = diagnostic
            raise
        finally:
            evidence["elapsed_ms"] = round((monotonic_ns() - started) / 1_000_000)

    clone = Platform(root / "state", tracked_repos=bindings, integration_bindings=integration, development_proposal=proposal)
    clone.models.clear()
    clone.models[model["id"]] = deepcopy(model)
    state = deepcopy(capture["state"])
    run = next(iter(state["runs"].values()))
    flow = run["workflow"]
    flow["repair_skill"] = deepcopy(skill)
    flow["repairs"][0]["skill"] = deepcopy(skill)
    flow.pop("deploy_to_test", None)
    with clone.store.transaction() as db:
        if capture["metadata"]:
            db.execute("INSERT INTO workspace_metadata(id, name) VALUES (?, ?)", capture["metadata"])
        db.executemany(f"INSERT INTO workspace_members({MEMBER_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       capture["members"])
        clone.store.save(db, actor.workspace, state)
    return clone, model_calls


def terminal_failure(run):
    flow = run["workflow"]
    repairs = flow["repairs"]
    if flow["status"] != "blocked" or len(repairs) != flow["repair_skill"]["max_attempts"]:
        return None
    group = run.get("commit_group", {})
    integration = flow.get("development", {}).get("integration", {})
    for receipt in (run.get("integration_review"), run.get("integration_validation")):
        if (receipt and receipt.get("failure_kind") == "contract"
                and repair_skills._receipt_matches(receipt, group, integration, passed=False)):
            return {"kind": "contract", "receipt": receipt}
    for step in flow["stages"]:
        check = (step.get("receipt") or {}).get("patch_retry")
        if step["id"] == "development" and step["status"] == "failed" and repair_evaluation.attributable_patch_failure(check):
            return {"kind": "patch", "check": check}
    return None


def _outcome(state, run):
    if run["workflow"]["status"] == "completed":
        return "passed" if repair_skills._proof(state, run, current=True) else "inconclusive"
    return "failed" if terminal_failure(run) else "inconclusive"


def _drive(clone, workspace, run_key, checkpoint_digest, model_calls, source_current):
    # Inclusive elapsed time covers dispatch and its drift checks, excluding preparation and report validation.
    started = monotonic_ns()
    for _ in range(24):
        source_current()
        worked = clone.dispatch.tick()
        with clone.store.transaction(write=False) as db:
            state = clone.store.load(db, workspace)
            run = state["runs"][run_key]
        if run["workflow"]["status"] != "active" or not worked:
            break
    elapsed_ms = round((monotonic_ns() - started) / 1_000_000)
    source_current()
    flow = run["workflow"]
    repairs = workflow.public(flow)["repairs"]
    outcome = _outcome(state, run)
    committed = {}
    if outcome == "passed":
        paths = {entry["repo"]: set(entry["paths"]) for entry in flow["development"]["repositories"]}
        for task in run["tasks"]:
            repo = task["repo"]
            binding = clone.tracked.binding_for_task(workspace, task)
            clone.tracked._require_test_input(binding, task)
            commit = task["change"]["commit"]
            git = GitWorkspace.git
            changed = git(binding.path, "diff", "--name-only", "-z", task["base"], commit).stdout.split("\0")[:-1]
            if (not changed or set(changed) - paths[repo]
                    or git(binding.path, "rev-parse", f"{commit}^").stdout.strip() != task["base"]):
                raise PlatformError("对照修复提交超出原始文件或 Git 基线范围", 409)
            committed[repo] = {"commit": commit, "changed_paths": changed,
                               "tree": git(binding.path, "rev-parse", f"{commit}^{{tree}}").stdout.strip()}
    final_stage = next((step for step in flow["stages"] if step["status"] == "failed"), None)
    return {
        "checkpoint_digest": checkpoint_digest, "skill": flow["repair_skill"], "passed": outcome == "passed",
        "outcome": outcome, "attempts": sum(row["status"] != "queued" for row in repairs), "elapsed_ms": elapsed_ms,
        "group": run["commit_group"], "review": run.get("integration_review"), "test": run.get("integration_validation"),
        "repairs": repairs, "model_receipts": model_calls, "status": flow["status"], "committed": committed,
        "verification": run.get("validation"), "failure": terminal_failure(run),
        "detail": final_stage.get("detail") if final_stage else None,
    }


def run_pair(platform, actor, run_key, target_dir, *, arm_order=ARMS, frozen_run=None, authorize_experiment=None,
             revalidation=None, known_regression=None):
    """Compare approved v1 and a reference in separate local Git and SQLite copies.

    Direct callers use the first pending repair. The background worker provides the
    checkpoint saved during that event and separately authorizes every model write.
    """
    order = tuple(arm_order)
    try:
        pair = repair_evaluation.comparison_pair(order)
    except PlatformError as error:
        raise ValueError("arm_order must contain a supported control and variant") from error
    segment(actor.workspace)
    segment(run_key)
    target = Path(target_dir).resolve()
    if (frozen_run is not None or known_regression is not None) and authorize_experiment is None:
        raise PlatformError("自主评测缺少执行授权", 403)
    if (revalidation is not None) != (pair == repair_evaluation.REVALIDATION_PAIR):
        raise PlatformError("复验需要固定的当前版本和上一版本", 409)
    if (known_regression is not None) != (pair == repair_evaluation.KNOWN_REGRESSION_PAIR) or (
            known_regression is not None and frozen_run is not None):
        raise PlatformError("已知退化复测需要固定的候选和原失败检查点", 409)
    guard = (nullcontext(True) if frozen_run is not None or known_regression is not None
             else platform.tracked.validation_slot(actor.workspace, run_key))
    with guard as slot:
        if slot is None:
            raise PlatformError("联调执行仍在使用该交付，请在检查点暂停", 409)
        if authorize_experiment is not None:
            authorize_experiment()
        capture = _capture(platform, actor, run_key, frozen_run, revalidation, known_regression)
        if any(arm not in capture["skills"] for arm in order):
            raise PlatformError("期望值修复对照需要保留已验证的诊断修复版本 v2", 409)
        workspace, project = actor.workspace, capture["project"]
        source_run = capture["state"]["runs"][run_key]
        existing = {(workspace, task["repo"]): platform.tracked.binding_for_task(workspace, task)
                    for task in source_run["tasks"]}
        originals = [binding.path.resolve() for binding in existing.values()]
        if any(target.is_relative_to(root) for root in [platform.store.path.parent.resolve(), *originals]):
            raise PlatformError("对照目录必须位于原数据和仓库之外", 400)

        def current():
            if authorize_experiment is not None:
                authorize_experiment()
            if _capture(platform, actor, run_key, frozen_run, revalidation, known_regression)["identity"] != capture["identity"]:
                raise PlatformError("对照停止：原交付或授权已变化", 409)

        @contextmanager
        def authorize_source():
            with platform.store.transaction():
                current()
                yield

        platform.development.check_current_scope(workspace, source_run["tasks"], source_run["workflow"]["development"],
                                                 repair=True)
        integration_key = workspace, frozenset(access.repositories(source_run))
        integration = {}
        if not any(task.get("managed_repo") for task in source_run["tasks"]):
            integration[integration_key] = platform.tracked.integrations[integration_key]
        checkpoint = capture["checkpoint"]
        checkpoint["checks_sha256"] = repair_skills._digest({
            name: [binding.test_command, binding.suite, binding.protected_paths]
            for (_, name), binding in existing.items()
        })
        checkpoint["digest"] = repair_skills._digest(checkpoint)
        if known_regression is not None:
            if checkpoint != capture["archived_checkpoint"]:
                raise PlatformError("当前仓库、回执或检查配置与已知退化的原始检查点不一致", 409)
            for task in source_run["tasks"]:
                binding = existing[(workspace, task["repo"])]
                change = task["change"]
                files = GitWorkspace.git(binding.path, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
                                         task["base"], change["commit"], "--").stdout.split("\0")[:-1]
                change.update(files=files, file_count=len(files))
        target.mkdir(parents=True, mode=0o700)
        runners = {}
        for arm in order:
            root = target / arm
            bindings = {}
            managed_git = GitWorkspace(root / "state")
            for task in source_run["tasks"]:
                key = workspace, task["repo"]
                if managed := task.get("managed_repo"):
                    _repo_copy(existing[key], task, managed_git.directory(workspace, managed))
                else:
                    bindings[key] = _repo_copy(existing[key], task, root / "repos" / segment(task["repo"]))
            runners[arm] = _arm(capture, arm, root, bindings, integration, authorize_source)
        report = {"schema": 1, "workspace": workspace, "project": project, "run": run_key,
                  "checkpoint": checkpoint, "execution_policy": development.REPAIR_EXECUTION_POLICY,
                  "order": list(order), "arms": {}}
        if revalidation is not None:
            report["revalidation"] = revalidation
        if known_regression is not None:
            report["known_regression"] = known_regression
        for arm in order:
            clone, model_calls = runners[arm]
            report["arms"][arm] = _drive(clone, workspace, run_key, checkpoint["digest"], model_calls, current)
        platform.development.check_current_scope(workspace, source_run["tasks"], source_run["workflow"]["development"],
                                                 repair=True)
        current()
        atomic_text(target / "report.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        return report
