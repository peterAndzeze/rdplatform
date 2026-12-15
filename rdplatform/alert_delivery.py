"""Test canary incidents, scoped human acknowledgement and a durable signed outbox."""

import logging
from datetime import UTC, datetime
from time import time
from uuid import uuid4

from . import access, alert_transport, canary, maintenance, release_evidence
from .domain import PlatformError, activity, now


ACK = "acknowledge_canary_alert"
INVALID_CONFIG = object()
_RETRY = (5, 15, 60, 300)
_TERMINAL = {"delivered", "blocked", "failed"}
_LOG = logging.getLogger(__name__)


def _record(state, project, release):
    return {"project": project, "run": release["run"], "group": release["group"]["id"],
            "workspace": state["workspace"], "messages": []}


def bind(db, state, project, release, channels):
    """Freeze the configured authority at queue time. A later channel cannot inherit this release."""
    if channels is INVALID_CONFIG:
        raise PlatformError("灰度通知配置不可用，请先核对通道", 409)
    channel = channels.get((state["workspace"], project))
    if not channel:
        return
    actor = maintenance._actor(state["workspace"], maintenance._member(db, state["workspace"], channel.owner))
    if not actor or actor.role != "owner":
        raise PlatformError("请核对灰度通知通道的空间管理员授权", 403)
    incident = _record(state, project, release)
    incident.update(fingerprint=channel.fingerprint, authority=access.subject(db, state, actor, project))
    state.setdefault("canary_incidents", {})[release["id"]] = incident


def _matches(state, project, release, incident):
    return (incident["workspace"] == state["workspace"] and incident["project"] == project
            and incident["run"] == release["run"] and incident["group"] == release["group"]["id"])


def _identifier(incident, rid, kind):
    return release_evidence._digest([incident["workspace"], incident["project"], rid, incident["group"], kind])


def _append(incident, rid, kind, at):
    if not incident.get("fingerprint") or any(item["kind"] == kind for item in incident["messages"]):
        return
    status = "blocked" if incident.get("blocked") else "pending"
    incident["messages"].append({"id": _identifier(incident, rid, kind), "kind": kind, "at": at,
                                 "attempts": 0, "status": status})


def record(state, project, release):
    """Called in the same transaction as the route change, including the standalone gateway."""
    rows = state.get("canary_incidents", {})
    if release["status"] == "passed":
        for rid, incident in rows.items():
            if (_matches(state, project, release, incident) and incident.get("opened")
                    and not incident.get("resolved") and rid != release["id"]):
                incident["resolved"] = release["id"]
                _append(incident, rid, "resolved", release["finished_at"])
        return
    monitor = release.get("rollout", {}).get("canary", {})
    if monitor.get("state") != "stopped":
        return
    rid = release["id"]
    row = state.setdefault("canary_incidents", {}).setdefault(rid, _record(state, project, release))
    row["opened"] = monitor["alert"]["at"]
    _append(row, rid, "stopped", row["opened"])
    if release["status"] in ("rolled_back", "rollback_failed"):
        _append(row, rid, release["status"], release.get("finished_at") or now())


def _may_claim(state, actor, project, row):
    run = state["runs"][row["run"]]
    return (actor.role in {"editor", "owner"} and not row.get("resolved")
            and run.get("commit_group", {}).get("id") == row["group"]
            and state["requirements"][run["requirement"]]["active"] == run["version"]
            and all(access.allowed(state, actor, project, repos=access.repositories(run),
                                    environment="test", permission=permission) for permission in ("read", "recover")))


def _timestamp(t):
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="microseconds")


def public(db, state, actor, project, release):
    entry = state.get("canary_incidents", {}).get(release["id"])
    if not entry or not entry.get("opened") or not _matches(state, project, release, entry):
        return None
    rows = []
    for msg in entry["messages"]:
        row = {k: msg[k] for k in ("id", "kind", "at", "attempts", "status", "receipt_sha256", "delivered_at")
               if k in msg}
        if msg["status"] == "retrying":
            row["retry_at"] = _timestamp(msg["due"])
        rows.append(row)
    ack = entry.get("ack")
    can_ack = (not ack and _may_claim(state, actor, project, entry)
               and maintenance.authorization_revision(db, actor.workspace, actor.identity) is not None)
    return {"channel": bool(entry.get("fingerprint")), "can_ack": can_ack,
            "ack": {k: ack[k] for k in ("name", "at")} if ack else None, "notifications": rows}


def project_view(db, state, actor, workspace):
    # The platform has already scoped both the run and the environment. Keep the outbox private.
    for key, run in workspace["runs"].items():
        for row in run.get("release_evidence", {}).get("releases", []):
            project = access.project_for_run(state, run)
            release = state["test_environments"][project]["releases"][row["id"]]
            if release["run"] == key and (info := public(db, state, actor, project, release)):
                row["incident"] = info
    for project, env in list(workspace["test_environments"].items()):
        releases = dict(env["releases"])
        for rid, release in releases.items():
            if release["run"] in workspace["runs"] and (info := public(db, state, actor, project, release)):
                releases[rid] = {**release, "incident": info}
        workspace["test_environments"][project] = {**env, "releases": releases}


def acknowledge(db, state, actor, payload):
    actor = maintenance.check_actor(db, actor, registered=True)
    if set(payload) != {"run", "release"} or not isinstance(payload["release"], str):
        raise PlatformError("请指定要认领的交付和告警", 400)
    run = state["runs"][payload["run"]]
    project = access.project_for_run(state, run)
    rid = payload["release"]
    entry = state.get("canary_incidents", {}).get(rid)
    release = state.get("test_environments", {}).get(project, {}).get("releases", {}).get(rid)
    if (not entry or not entry.get("opened") or not release or release["run"] != run["key"]
            or not _matches(state, project, release, entry)):
        raise PlatformError("当前交付没有这条告警", 404)
    if not _may_claim(state, actor, project, entry):
        raise PlatformError("告警已关闭、版本已变化或缺少测试环境恢复权限", 409)
    if "ack" not in entry:
        entry["ack"] = {"by": actor.identity, "name": actor.name, "at": now()}
        activity(state, "已认领灰度告警", rid, run["key"], actor=actor)
    elif entry["ack"]["by"] != actor.identity:
        raise PlatformError("告警已由其他人认领，请刷新查看", 409)
    return public(db, state, actor, project, release)["ack"]


def _payload(db, state, channels, rid, entry, message):
    """Reconstruct a small allowlisted message instead of forwarding release or exception text."""
    project = entry["project"]
    channel = channels.get((state["workspace"], project))
    authority = entry["authority"]
    run = state["runs"][entry["run"]]
    releases = state["test_environments"][project]["releases"]
    release = releases[rid]
    if (not channel or channel.fingerprint != entry["fingerprint"] or channel.owner != authority["id"]
            or not authority.get("registered") or access.project_for_run(state, run) != project
            or release["id"] != rid or not _matches(state, project, release, entry)
            or not access.execution_allowed(db, state, authority, project, repos=access.repositories(run),
                                            environment="test", permission="read")):
        return None
    data = release["rollout"]["canary"]
    if (not canary.valid(data) or data["state"] != "stopped"
            or release["canary_sha256"] != release_evidence.canary_digest(release)):
        return None
    kind = message["kind"]
    if message["id"] != _identifier(entry, rid, kind):
        return None
    at = data["alert"]["at"]
    if kind in ("rolled_back", "rollback_failed"):
        at = release["finished_at"]
        if release["status"] != kind or release["rollback"]["passed"] is not (kind == "rolled_back"):
            return None
    elif kind == "resolved":
        success = releases[entry["resolved"]]
        at = success["finished_at"]
        if (not _matches(state, project, success, entry) or success["status"] != "passed"
                or not release_evidence.accepted(success)):
            return None
    elif kind != "stopped":
        return None
    if not isinstance(at, str) or message["at"] != at:
        return None
    window = data["windows"][-1]
    return channel, {"id": message["id"], "workspace": state["workspace"], "project": project,
                     "kind": kind, "at": message["at"], "release": rid, "group": entry["group"],
                     "weight": window["weight"], "errors": window["errors"], "max_ms": window["max_ms"]}


def _block(entry):
    entry["blocked"] = True
    for message in entry["messages"]:
        if message["status"] not in _TERMINAL:
            message.pop("lease", None)
            message.pop("due", None)
            message["status"] = "blocked"


def _due(state, clock, channels):
    for rid, entry in state.get("canary_incidents", {}).items():
        if entry.get("blocked"):
            continue
        channel = channels.get((state["workspace"], entry["project"]))
        if entry.get("fingerprint") and (not channel or channel.fingerprint != entry["fingerprint"]):
            return rid, entry, None
        for msg in entry["messages"]:
            if msg["status"] in _TERMINAL:
                continue
            if msg.get("due", 0) <= clock:
                return rid, entry, msg
            break
    return None


class Worker:
    """At-least-once delivery with ordered incident messages and a stable receiver key."""

    def __init__(self, store, channels, *, clock=time):
        self.store = store
        self.channels = {} if channels is INVALID_CONFIG else channels
        self.binding = channels
        self.clock = clock

    @classmethod
    def configured(cls, store):
        try:
            return cls(store, alert_transport.configured())
        except ValueError:
            _LOG.error("灰度通知配置无效，已关闭通知外发并暂停新的灰度部署，已有回滚继续执行")
            return cls(store, INVALID_CONFIG)

    def tick(self):
        with self.store.transaction(write=False) as db:
            workspace = next((w for w in self.store.workspaces(db)
                              if _due(self.store.load(db, w), self.clock(), self.channels)), None)
        if workspace is None:
            return False
        with self.store.transaction() as db:
            state = self.store.load(db, workspace)
            due = _due(state, self.clock(), self.channels)
            if not due:
                return False
            rid, entry, msg = due
            try:
                outbound = _payload(db, state, self.channels, rid, entry, msg) if msg else None
            except (KeyError, ValueError, TypeError, AttributeError):
                outbound = None
            if not outbound or msg["attempts"] > len(_RETRY):
                if not outbound:
                    _block(entry)
                else:
                    msg.pop("lease", None)
                    msg.pop("due", None)
                    msg["status"] = "failed"
                self.store.save(db, workspace, state)
                return True
            lease = uuid4().hex
            msg.update(status="sending", lease=lease, due=self.clock() + 30, attempts=msg["attempts"] + 1)
            self.store.save(db, workspace, state)

        def authorized():
            # Re-check even if the channel took time to connect, without holding a write transaction.
            with self.store.transaction(write=False) as db:
                current = self.store.load(db, workspace)
                incident = current.get("canary_incidents", {}).get(rid)
                if not incident:
                    return False
                item = next((m for m in incident["messages"] if m["status"] == "sending" and m.get("lease") == lease), None)
                return bool(item and item["due"] > self.clock()
                            and _payload(db, current, self.channels, rid, incident, item) == outbound)

        revoked = False
        try:
            receipt = alert_transport.send(*outbound, authorized=authorized)
        except alert_transport.AuthorityChanged:
            receipt, revoked = None, True
        except alert_transport.DeliveryError:
            receipt = None
        with self.store.transaction() as db:
            state = self.store.load(db, workspace)
            row = state["canary_incidents"][rid]
            item = next((m for m in row["messages"] if m["status"] == "sending" and m.get("lease") == lease), None)
            if not item or item["due"] <= self.clock():
                return True
            del item["lease"], item["due"]
            if revoked:
                _block(row)
            elif receipt:
                item.update(status="delivered", receipt_sha256=receipt, delivered_at=now())
            elif item["attempts"] > len(_RETRY):
                item.update(status="failed")
            else:
                item.update(status="retrying", due=self.clock() + _RETRY[item["attempts"] - 1])
            self.store.save(db, workspace, state)
        return True

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick()
            except Exception:
                _LOG.exception("灰度通知投递未完成")
                worked = False
            if not self.channels and not worked:
                return
            stopped.wait(0.05 if worked else 1)
