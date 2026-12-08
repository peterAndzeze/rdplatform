"""Run native precheck comparisons in disposable local Git and SQLite copies."""

import json
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from time import monotonic_ns

from . import (access, delivery_trace, development, maintenance, model_transport, precheck_compatibility,
               precheck_contract_runtime, precheck_evaluation, precheck_skills, repair_evaluation, workflow)
from .domain import PlatformError, seed
from .git_workspace import GitWorkspace, segment
from .store import Store
from .tracked import TrackedDelivery


def _failed_stage(run):
    return next(step for step in run["workflow"]["stages"] if step["id"] == "development")


def binding_fingerprint(binding):
    """Fingerprint exact local Git/storage identity and check recipe without exporting paths."""
    if binding.remote:
        raise PlatformError("预检对照只使用已绑定的本地 Git 仓库", 409)
    root = binding.path.resolve(strict=True)
    common_dir = GitWorkspace.git(root, "rev-parse", "--path-format=absolute", "--git-common-dir", local_only=True).stdout.strip()
    common = (root / common_dir).resolve(strict=True)
    identities = []
    for path in (root, common):
        stat = path.stat()
        identities.append([str(path), stat.st_dev, stat.st_ino])
    payload = [identities, binding.test_command, binding.suite, binding.protected_paths]
    if binding.precheck_compatibility:
        payload.append(binding.precheck_compatibility)
    return sha256(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def supports_evaluation(adapter):
    if not callable(adapter):
        return False
    try:
        signature(adapter).bind(None, None, None, None, authorize=None, max_tokens=1, verify=None)
    except (TypeError, ValueError):
        return False
    return True


def check_source(platform, db, actor, source, authorize=None):
    """Revalidate a live frozen failure, Git pin, recipe, and registered owner."""
    point = source["checkpoint"]
    if actor.workspace != point["workspace"]:
        raise PlatformError("预检对照的工作空间已变化", 403)
    state = platform.store.load(db, actor.workspace)
    if not state:
        raise PlatformError("预检对照的工作空间不存在", 404)
    if authorize is not None and authorize(db, state) is False:
        raise PlatformError("预检对照任务已失去运行授权", 403)
    actor = precheck_skills._owner(db, state, actor, point["project"])
    precheck_skills._require_source(db, state, source, platform.development.precheck_manifest)
    run = state["runs"][point["run"]]
    task = run["tasks"][0]
    feedback = _failed_stage(run)["precheck_failure"]
    bound = platform.tracked.repos.get((actor.workspace, point["repo"]))
    if not bound or bound.remote:
        raise PlatformError("预检对照只使用已绑定的本地 Git 仓库", 409)
    binding = platform.development._check_scope(actor.workspace, point["repo"], point["paths"])
    platform.tracked.require_source(binding, task)
    if "binding_sha256" in source:
        if binding_fingerprint(binding) != source["binding_sha256"]:
            raise PlatformError("预检对照的本地仓库绑定已变化", 409)
        compatibility = precheck_compatibility.plan(platform.tracked, binding, point)
        if source.get("compatibility_sha256") != (compatibility or {}).get("sha256"):
            raise PlatformError("预检对照的历史兼容检查已变化", 409)
    model = platform.models.get(point["model"]["id"])
    if (development._check_command_digest(binding.test_command) != point["command_sha256"] or binding.suite != feedback["suite"]
            or not model or actor.workspace not in model["workspaces"] or development.model_descriptor(model) != point["model"]):
        raise PlatformError("预检对照的模型或原仓库检查配置已变化", 409)
    platform.tracked.precheck_draft(binding, actor.workspace, point["run"], task, point["draft"], point["paths"])
    return state, actor, binding, model


def _git_copy(binding, point, target):
    target.mkdir(mode=0o700)
    git = GitWorkspace.git
    object_format = git(binding.path, "rev-parse", "--show-object-format").stdout.strip()
    if object_format not in {"sha1", "sha256"}:
        raise PlatformError("不支持预检对照的 Git 对象格式", 409)
    workspace, run, draft = point["workspace"], point["run"], point["draft"]
    ref = f"refs/ai-rd-precheck/{segment(workspace)}/{segment(run)}/{draft}"
    git(target, "init", "--quiet", "--initial-branch=main", f"--object-format={object_format}", local_only=True)
    git(target, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--", str(binding.path.resolve()), f"{ref}:{ref}",
        config={"protocol.allow": "never", "protocol.file.allow": "always"})
    if (git(target, "rev-parse", "--verify", ref, local_only=True).stdout.strip() != draft
            or git(target, "rev-list", "--parents", "-n", "1", draft, local_only=True).stdout.split() != [draft, point["base"]]):
        raise PlatformError("隔离仓库与原预检草稿已不一致", 409)
    git(target, "update-ref", "refs/heads/main", point["base"], local_only=True)
    return replace(binding, path=target)


def _isolated_state(state, actor, point):
    project, requirement, key = (point[field] for field in ("project", "requirement", "run"))
    isolated = seed(actor.workspace)
    run = deepcopy(state["runs"][key])
    run["workflow"].pop("deploy_to_test", None)
    isolated.update(projects={project: deepcopy(state["projects"][project])}, runs={key: run},
                    requirements={requirement: deepcopy(state["requirements"][requirement])}, agents=deepcopy(state["agents"]))
    matrix = state.get("access", {})
    isolated["access"] = {name: {project: deepcopy(rows[project])} if project in rows else {}
                          for name, rows in matrix.items()}
    for name in ("delivery_improvements", "delivery_interactions"):
        if key in state.get(name, {}):
            isolated[name] = {key: deepcopy(state[name][key])}
    return isolated


def _response_metadata(response):
    request = delivery_trace.request_id(response.get("id"))
    usage, choices = response.get("usage"), response.get("choices")
    output = usage.get("completion_tokens") if isinstance(usage, dict) else None
    finish = choices[0].get("finish_reason") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    if request and isinstance(finish, str) and type(output) is int:
        return {"request": request, "finish_reason": finish, "output_tokens": output}
    return {}


def _requests(observed, receipt):
    declarations = (receipt or {}).get("precheck_attempts") or [receipt or {}]
    requests, matched = [], []
    for row in observed:
        if not row.get("authorized") or not row.get("request"):
            continue
        matching = [call for call in declarations if isinstance(call, dict) and call.get("request") == row["request"]
                    and call.get("ordinal", row["ordinal"]) == row["ordinal"]
                    and all(call.get(key, row[key]) == row[key] for key in ("output_tokens", "finish_reason", "max_output_tokens"))]
        if len(matching) != 1:
            continue
        call = matching[0]
        status = call.get("status")
        purpose = call.get("purpose") or ("selection" if status == "selected" else
                                          "review" if status in {"reviewed", "review_unconfirmed"} else "proposal")
        if row.get("purpose") and row["purpose"] != purpose:
            continue
        requests.append({key: row[key] for key in ("request", "finish_reason", "output_tokens", "max_output_tokens")} | {"purpose": purpose})
        matched.append((row["ordinal"], call))
    return requests, matched


def _check_evidence(binding, point, request, commit, check, gate, diagnostic=None):
    if (not check or type(check.get("returncode")) is not int or check.get("suite") != binding.suite
            or not isinstance(check.get("output"), str) or check.get("repo", point["repo"]) != point["repo"]):
        return None
    if GitWorkspace.git(binding.path, "rev-list", "--parents", "-n", "1", commit, local_only=True).stdout.split() != [commit, point["base"]]:
        raise PlatformError("预检对照结果超出原 Git 基线", 409)
    changed = GitWorkspace.git(binding.path, "diff", "--no-renames", "--name-only", "-z", point["base"], commit, "--", local_only=True).stdout.split("\0")[:-1]
    code, output = check["returncode"], check["output"]
    if diagnostic is None:
        diagnostic = development._check_location(output, point["repo"], {point["repo"]: point["paths"]}, grouped=False)
    attributable = code == 1 and repair_evaluation.attributable_patch_failure({"error": "precheck failed", "output": output,
                                                                              "diagnostic": diagnostic})
    return {**{key: point[key] for key in ("repo", "base", "draft", "command_sha256")}, "request": request,
            "commit": commit, "paths": changed, "gate": gate, "input": "git_archive", "returncode": code,
            "failure_kind": "contract" if attributable else "execution" if code else None,
            "check_sha256": sha256(output.encode()).hexdigest()}


def _verification(tracked, binding, run, point, requests):
    step = _failed_stage(run)
    development_receipt = step.get("receipt") or {}
    request = delivery_trace.request_id(development_receipt.get("request"))
    if not any(row["request"] == request and row["purpose"] == "proposal" and row["finish_reason"] == "stop" for row in requests):
        return None
    task = run["tasks"][0]
    change, passed = task.get("change"), run.get("validation") or []
    if change and change.get("candidate_ref") and len(passed) == 1 and passed[0].get("input") == "git_archive":
        commit, check = change["commit"], passed[0]
        tracked._require_test_input(binding, task)
        if check.get("commit") != commit:
            return None
        if check.get("returncode") == 0 and (check.get("passed") is not True or run.get("status") != "tracked_verified"
                                            or run["workflow"]["status"] != "completed"):
            return None
        return _check_evidence(binding, point, request, commit, check, "registered")
    if retained := step.get("precheck_failure"):
        commit, check = retained["draft_commit"], development_receipt.get("check")
        tracked.precheck_draft(binding, point["workspace"], point["run"], task, commit, point["paths"])
        return _check_evidence(binding, point, request, commit, check, "preview", retained.get("diagnostic"))


class _TrialDelivery(TrackedDelivery):
    def __init__(self, repos, locks, parent_locks):
        super().__init__(repos, locks)
        self.parent_locks = parent_locks

    def check_candidate(self, workspace, repo, commit, dependencies, lock_fds, *, isolated=True):
        check_locks = tuple(dict.fromkeys((*lock_fds, *self.parent_locks)))
        return super().check_candidate(workspace, repo, commit, dependencies, check_locks, isolated=isolated)


def _run_arm(state, actor, point, live_binding, model, adapter, protocol, root, current, send, lock_fds):
    root.mkdir(mode=0o700)
    binding = _git_copy(live_binding, point, root / "repo")
    tracked = _TrialDelivery({(point["workspace"], point["repo"]): binding}, root / "locks", lock_fds)
    store = Store(root / "workspace.sqlite3")
    maintenance.initialize(store)
    maintenance.register_bootstrap(store, [actor])
    isolated = _isolated_state(state, actor, point)
    run = isolated["runs"][point["run"]]
    task = run["tasks"][0]
    receipt, diagnostic = None, None
    observed, previews = [], {}
    violation = None

    def observe(selected, payload, response):
        nonlocal violation
        if response is None:
            current()
            if (selected != model or payload.get("model") != model["model"] or type(payload.get("max_tokens")) is not int
                    or payload["max_tokens"] != point["max_output_tokens"] or len(observed) >= point["max_calls"]):
                violation = PlatformError("预检对照的实际模型发送超出固定模型或调用预算", 409)
                raise violation
            schema = (payload.get("response_format") or {}).get("json_schema") or {}
            purpose = {"precheck_region_selection": "selection", "precheck_review": "review"}.get(schema.get("name"))
            observed.append({"ordinal": len(observed) + 1, "max_output_tokens": payload["max_tokens"], "purpose": purpose})
        else:
            observed[-1].update(_response_metadata(response))

    def propose(selected, requirement, base, files, *, authorize=None):
        nonlocal receipt, diagnostic
        current()

        @contextmanager
        def guarded_write():
            with authorize() if authorize else nullcontext():
                with send():
                    yield

        @contextmanager
        def guard():
            with guarded_write():
                if not observed or observed[-1].get("authorized"):
                    raise PlatformError("预检对照缺少实际的模型发送边界", 409)
                observed[-1]["authorized"] = True
                yield

        def preview(patch):
            commit, result = development.preview_precheck_patch(tracked, binding, point["workspace"], point["run"], task,
                                                               point["draft"], point["paths"], patch, lock_fds, current,
                                                               guarded_write)
            if observed and observed[-1].get("authorized") and observed[-1].get("request"):
                previews.setdefault(observed[-1]["ordinal"], []).append((commit, result))
            return result

        try:
            with model_transport.observe_chat(observe, require_authorization=True):
                proposal, receipt = adapter(selected, requirement, base, files, authorize=guard,
                                            max_tokens=point["max_output_tokens"], verify=preview)
            current()
            return proposal, receipt
        except (PlatformError, OSError) as error:
            receipt = getattr(error, "model_receipt", None)
            diagnostic = getattr(error, "diagnostic", None)
            raise

    dispatcher = workflow.Dispatcher(store, tracked, development.Development(tracked, {model["id"]: deepcopy(model)},
                                                                           precheck_proposal=propose))
    with store.transaction() as db:
        workflow.retry(run, isolated, actor, use_precheck_feedback=True, precheck_request=_failed_stage(run)["precheck_failure"]["request"],
                       precheck_authority=access.subject(db, isolated, actor, point["project"]))
        store.save(db, actor.workspace, isolated)
    started = monotonic_ns()
    for _ in range(8):
        current()
        worked = dispatcher.tick()
        with store.transaction(write=False) as db:
            run = store.load(db, actor.workspace)["runs"][point["run"]]
        if run["workflow"]["status"] != "active" or not worked:
            break
    current()
    if violation:
        raise violation
    requests, matched = _requests(observed, receipt)
    result = {"checkpoint_digest": point["digest"], "protocol_sha256": protocol, "requests": requests,
              "verification": _verification(tracked, binding, run, point, requests),
              "elapsed_ms": round((monotonic_ns() - started) / 1_000_000)}
    for preceding, (request, (ordinal, _)) in enumerate(zip(requests, matched, strict=True), 1):
        if preceding != ordinal:
            break
        if request["purpose"] == "proposal":
            first_previews = previews.get(ordinal, ())
            delivery_proof = result["verification"]
            if not first_previews:
                result["first_proposal_verification"] = (
                    delivery_proof if delivery_proof and delivery_proof["request"] == request["request"] else None
                )
            elif len(first_previews) == 1 and request["finish_reason"] == "stop":
                commit, check = first_previews[0]
                proof = _check_evidence(binding, point, request["request"], commit, check, "preview")
                if proof:
                    result["first_proposal_verification"] = proof
            break
    if (result["verification"] or not matched or not isinstance(diagnostic, dict)
            or matched[-1][0] != len(observed) or receipt.get("request") != requests[-1]["request"]):
        return result
    ordinal, terminal = matched[-1]
    terminal_previews = previews.get(ordinal, ())
    status = terminal.get("status")
    protected_rejection = status == "check_failed" or (status == "rejected" and diagnostic.get("kind") == "protected_precheck")
    if (protected_rejection and terminal.get("ordinal") == ordinal
            and requests[-1]["purpose"] == "proposal" and requests[-1]["finish_reason"] == "stop" and len(terminal_previews) == 1):
        commit, check = terminal_previews[0]
        if check["returncode"] != 0:
            result["verification"] = _check_evidence(binding, point, requests[-1]["request"], commit, check, "preview")
    elif isinstance(diagnostic.get("kind"), str) and diagnostic["kind"] in precheck_evaluation.REJECTION_KINDS:
        digest = sha256(json.dumps(diagnostic, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result["rejection"] = precheck_evaluation.rejection_proof(point["digest"], protocol, receipt["request"], diagnostic["kind"], digest)
    return result


def run_pair(platform, actor, source, strategy, *, authorize=None, arm_order=("control", "candidate"), lock_fds=()):
    """Execute both registered adapters against the same trusted frozen source."""
    order = tuple(arm_order)
    if order not in (("control", "candidate"), ("candidate", "control")):
        raise ValueError("precheck arm_order must contain control and candidate exactly once")
    point = source["checkpoint"]
    manifest = platform.development.precheck_manifest
    control = source["active"]
    candidate = {"strategy": strategy, "protocol_sha256": precheck_skills._protocol(manifest, strategy)}
    protocols = {"control": control["protocol_sha256"], "candidate": candidate["protocol_sha256"]}
    adapters = {"control": platform.development.precheck_evaluation_adapter(control),
                "candidate": platform.development.precheck_evaluation_adapter(candidate)}
    if not all(supports_evaluation(adapter) for adapter in adapters.values()) or protocols["control"] == protocols["candidate"]:
        raise PlatformError("预检对照需要两种已安装的不同固定协议", 409)

    def current():
        with platform.store.transaction(write=False) as db:
            return check_source(platform, db, actor, source, authorize)

    @contextmanager
    def send():
        with platform.store.transaction() as db:
            check_source(platform, db, actor, source, authorize)
            yield

    state, actor, binding, model = current()
    precheck_contract_runtime.require_frozen_scope(platform, binding, point, control["strategy"], strategy, state=state)
    compatibility = precheck_compatibility.plan(platform.tracked, binding, point)
    if source.get("compatibility_sha256") != (compatibility or {}).get("sha256"):
        raise PlatformError("预检对照缺少固定的历史兼容检查", 409)
    scratch = Path(gettempdir()).resolve()
    if any(scratch.is_relative_to(path.resolve()) for path in (binding.path, platform.store.path.parent)):
        raise PlatformError("预检对照目录必须独立于原仓库和数据", 409)
    with TemporaryDirectory(prefix="rd-precheck-comparison-", dir=scratch) as target:
        root = Path(target)
        arms = {arm: _run_arm(state, actor, point, binding, model, adapters[arm], protocols[arm], root / arm,
                              current, send, lock_fds) for arm in order}
        report = {"checkpoint": point, "arms": arms, "order": list(order)}
        comparison = precheck_evaluation.compare(report)
        if compatibility and comparison["eligible"]:
            report["compatibility"] = precheck_compatibility.run(binding, root / "candidate" / "repo", point,
                comparison["arms"]["candidate"]["verification"], compatibility, current, lock_fds)
    current()
    return report
