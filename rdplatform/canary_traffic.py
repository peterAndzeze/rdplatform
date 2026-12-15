"""Route one local test request under the same project lock as the deployment worker."""

from time import monotonic_ns

from . import alert_delivery, canary, release_evidence, remote_pr, service_rollout
from .domain import PlatformError, activity


def require_previous(env):
    previous = env["releases"].get(env.get("healthy"))
    if (not previous or previous["id"] != env["active"] or previous["status"] != "passed"
            or not release_evidence.accepted(previous)):
        raise PlatformError("灰度发布需要已验收的上一组健康版本", 409)


def problem(release):
    """The row is in accepting until the final remote and local recheck."""
    rollout = release["rollout"]
    data = rollout.get("canary")
    if ("canary" not in rollout and release.get("acceptance") is None
            and not release.get("canary_sha256") and not release.get("canary_pending")):
        return None
    if (not canary.valid(data) or data["state"] not in {"observing", "passed"}
            or release.get("canary_sha256") != release_evidence.canary_digest(release)
            or not (release.get("acceptance") or {}).get("passed")):
        return "灰度监控回执与验收组不一致"
    remote_pr.deployment_verification(release, release.get("remote_evidence"))
    if data["state"] == "observing" and canary.expired(data):
        return "灰度观察超时，样本不足"
    return None


def _abort(state, project, release, reason):
    fields, _, title = service_rollout.withdraw(release, reason)
    release.update(fields)
    alert_delivery.record(state, project, release)
    activity(state, title, release["group"]["id"], release["run"])


def _candidate(env):
    return next((item for item in env.get("releases", {}).values()
                 if item["status"] == "accepting" and "canary" in (item.get("release_gate") or {})
                 and item.get("acceptance") is not None), None)


def _reserve(worker, workspace, project):
    # A persisted reservation makes an interrupted observation fail closed on restart.
    with worker.store.transaction() as db:
        state = worker.store.load(db, workspace)
        env = state[worker.state_key][project]
        release = _candidate(env)
        if not release:
            return None
        reason = worker._authorization_error(db, state, project, release)
        if reason or release.get("canary_pending"):
            _abort(state, project, release, reason or "上一条灰度请求中断，未收到完整回执")
        else:
            data = release["rollout"]["canary"]
            if data["state"] == "passed":
                return None
            release["canary_pending"] = True
        worker.store.save(db, workspace, state)
        return release if release.get("canary_pending") else None


def _complete(worker, workspace, project, original, status, elapsed_ms, error):
    with worker.store.transaction() as db:
        state = worker.store.load(db, workspace)
        env = state[worker.state_key][project]
        release = _candidate(env)
        if not release or release["id"] != original["id"]:
            raise PlatformError("灰度请求所属的发布轮次已变化", 503)
        reason = error or worker._authorization_error(db, state, project, release)
        if release.pop("canary_pending", False) is not True or release.get("canary_sha256") != original["canary_sha256"]:
            reason = "灰度请求与当前监控窗口不一致"
        if not reason:
            rollout = release["rollout"]
            prior = rollout["canary"]
            current = rollout["canary"] = canary.observe(prior, status, elapsed_ms)
            if current["state"] == "stopped":
                reason = current["alert"]["reason"]
            elif current["weight"] != prior["weight"]:
                title = "灰度观察通过，等待整组复核" if current["state"] == "passed" else "灰度扩量至 50%"
                activity(state, title, release["group"]["id"], release["run"])
            release["canary_sha256"] = release_evidence.canary_digest(release)
        if reason:
            _abort(state, project, release, reason)
        worker.store.save(db, workspace, state)


def _handoff_error(worker, workspace, project, reserved):
    # Slot verification can be slow. Re-read the grant immediately before using the route.
    with worker.store.transaction(write=False) as db:
        state = worker.store.load(db, workspace)
        current = _candidate(state[worker.state_key][project])
        if current != reserved:
            return "灰度发布在制品复核期间发生变化"
        return worker._authorization_error(db, state, project, current)


def route(worker, workspace, project, forward):
    # Busy/parallel requests fall back to healthy without diluting the observation sample.
    with worker.tracked.validation_slot(workspace, f"test-env-{project.lower()}") as slot:
        if slot is not None:
            with worker.store.transaction(write=False) as db:
                state = worker.store.load(db, workspace) or {}
                env = state.get(worker.state_key, {}).get(project, {})
                watching = _candidate(env)
            if watching and (release := _reserve(worker, workspace, project)):
                try:
                    snapshot = worker.serving_group(workspace, project)
                    if canary.choose(release["rollout"]["canary"]):
                        paths = service_rollout.verify_ready(worker, workspace, project, release)
                        snapshot = {"release": release["id"], "group": release["group"]["id"], "repositories": paths}
                except (PlatformError, OSError, ValueError):
                    _complete(worker, workspace, project, release, 503, 0, "灰度入口制品复核失败")
                else:
                    if reason := _handoff_error(worker, workspace, project, release):
                        _complete(worker, workspace, project, release, 503, 0, reason)
                        return forward(worker.serving_group(workspace, project))
                    started = monotonic_ns()
                    try:
                        status, body = forward(snapshot)
                        if type(status) is not int or not 100 <= status <= 599 or not isinstance(body, bytes):
                            raise ValueError("invalid upstream response")
                    except (OSError, PlatformError, TypeError, ValueError):
                        status, body = 502, b""
                    elapsed = (monotonic_ns() - started + 999999) // 1000000
                    _complete(worker, workspace, project, release, status, elapsed, None)
                    return status, body
    return forward(worker.serving_group(workspace, project))
