"""Durable, read-only GitHub collection for a registered delivery group."""

import logging
import os
from dataclasses import replace
from hashlib import sha256
from threading import Lock
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

from . import access, improvement_events, maintenance, remote_pr
from .coordination import commit_group
from .domain import PlatformError, activity


SET = "set_github_subscription"
PUBLIC_INTERVAL = 300
AUTHENTICATED_INTERVAL = 60
RETRY_DELAYS = (15, 30, 60, 120, 300)
LOGGER = logging.getLogger(__name__)
PUBLIC_FIELDS = ("status", "failures", "last_checked", "last_success", "next_poll", "repositories", "public")
HISTORY_LIMIT = 8


def _empty_recovery():
    return {"polls": 0, "failures": 0, "recoveries": 0, "last_failure": None,
            "last_recovery": None, "last_gap_seconds": None, "history": []}


def recovery(state, key):
    """Project only committed read statistics, without guessing totals for older subscriptions."""
    row = state.get("github_subscriptions", {}).get(key)
    if row is None:
        return None
    stats = row.get("recovery", {})
    result = {field: stats.get(field, default) for field, default in _empty_recovery().items()}
    result["history"] = [{field: item[field] for field in ("at", "status", "repositories")}
                         for item in result["history"][:HISTORY_LIMIT]]
    return result


def _record(row, clock, *, attempted=False, failed=False, repositories=0):
    """A CI conclusion of 'failure' is still a successful read. Only a full poll closes a gap."""
    stats = row.setdefault("recovery", _empty_recovery())
    status = row["status"]
    if attempted:
        stats["polls"] += 1
        if failed:
            stats["failures"] += 1
            stats["last_failure"] = clock
            row.setdefault("gap_since", clock)
        elif status == "active" and "gap_since" in row:
            stats["recoveries"] += 1
            stats["last_recovery"] = clock
            stats["last_gap_seconds"] = max(0, clock - row.pop("gap_since"))
    elif status == "retrying":
        status = "cooldown"
    elif status == "stopped":
        row.pop("gap_since", None)
    stats["history"].insert(0, {"at": clock, "status": status, "repositories": repositories})
    del stats["history"][HISTORY_LIMIT:]


class SubscriptionChanged(Exception):
    """The consent, delivery identity, or active process changed during collection."""


def _rate_limit_key(config):
    url = urlsplit(config.api_url)
    origin = url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80)
    credential = os.environ.get(config.api_token_env, "") if config.api_token_env else None
    # Repository aliases and environment variable names can reference the same credential.
    return sha256(repr((origin, credential)).encode()).hexdigest()


class GithubSubscriptions:
    def __init__(self, store, tracked):
        self.store, self.tracked = store, tracked
        self.lock = Lock()
        value = os.environ.get("AI_RD_GITHUB_POLL_SECONDS")
        self.interval = None if value is None else int(value)
        if self.interval is not None and not 10 <= self.interval <= 3600:
            raise ValueError("GitHub 补查间隔须为 10 至 3600 秒")
        with self.store.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS github_subscription_cooldowns "
                       "(credential_scope TEXT PRIMARY KEY, retry_at REAL NOT NULL)")

    @staticmethod
    def public(state, key):
        row = state.get("github_subscriptions", {}).get(key)
        return {field: row[field] for field in PUBLIC_FIELDS} if row else None

    def set(self, db, state, run, actor, payload):
        if (set(payload) - {"run", "enabled", "public"} or type(payload.get("enabled")) is not bool
                or type(payload.get("public", False)) is not bool or not payload["enabled"] and "public" in payload):
            raise PlatformError("请选择是否启用 GitHub 订阅及读取方式", 400)
        actor = maintenance.check_actor(db, actor, owner=True, registered=True)
        project = access.project_for_run(state, run)
        access.require(state, actor, project, repos=access.repositories(run), environment="test")
        rows = state.setdefault("github_subscriptions", {})
        key = run["key"]
        row = rows.get(key)
        if not payload["enabled"]:
            if row and row["status"] != "stopped":
                self._stop(row)
                activity(state, "GitHub 订阅已停止", "保留同组 PR 和 CI 已归档回执", key, actor=actor)
            return self.public(state, key)

        public = payload.get("public", False)
        group, policy, targets = self._scope(state, run)
        self._configs(state, targets, public)
        authority = access.subject(db, state, actor, project)
        if row and row["status"] != "stopped" and (row["group"], row["policy"], row["targets"], row["authority"], row["public"]) == (
                group, policy, targets, authority, public):
            return self.public(state, key)
        same_targets = row and row["project"] == project and row["group"] == group and row["targets"] == targets
        rows[key] = {"id": uuid4().hex, "project": project, "group": group, "policy": policy, "targets": targets,
                     "authority": authority, "public": public, "status": "active", "failures": 0, "last_checked": None,
                     "last_success": row["last_success"] if same_targets else None, "next_poll": time(),
                     "repositories": row["repositories"] if same_targets else [],
                     "recovery": recovery(state, key) if same_targets else _empty_recovery()}
        activity(state, "GitHub 订阅已启用", f"读取固定提交组的 PR 和 CI · {len(targets)} 个仓库", key, actor=actor)
        return self.public(state, key)

    def _scope(self, state, run):
        requirement = state["requirements"].get(run["requirement"], {})
        if requirement.get("active") != run["version"] or run["status"] == "superseded":
            raise PlatformError("只可订阅当前需求版本的固定 GitHub 交付", 409)
        policy = ((run.get("workflow") or {}).get("development") or {}).get("remote_pr")
        group = improvement_events.registered_group(state, run)
        if not group or not policy or group != commit_group(state["workspace"], run["key"], run["tasks"]):
            raise PlatformError("GitHub 订阅需要已登记的远程 PR 和固定提交组", 409)
        if policy != remote_pr.plan(self.tracked, state["workspace"], run["tasks"]):
            raise PlatformError("固定远程仓库绑定已变化", 409)
        targets = remote_pr._targets(group, policy, run["remote_delivery"])
        if any(row["branch"] != f"{policy[repo]['branch_prefix']}/{state['workspace']}/{run['key']}/{row['commit']}"
               for repo, row in targets.items()):
            raise PlatformError("固定远程候选分支已变化", 409)
        return group, policy, targets

    def _configs(self, state, targets, public):
        configs = {repo: self.tracked._repository(state["workspace"], repo).remote.publication for repo in targets}
        if not public:
            return configs
        if any(config.api_url != "https://api.github.com" for config in configs.values()):
            raise PlatformError("公开读取只支持 github.com 已授权的公开仓库", 409)
        return {repo: replace(config, api_token_env=None, git_authorization_env=None) for repo, config in configs.items()}

    def _current(self, db, state, key, snapshot):
        row = (state or {}).get("github_subscriptions", {}).get(key)
        run = (state or {}).get("runs", {}).get(key)
        if row is None or run is None or row["status"] == "stopped" or (
                row["id"], row["next_poll"]) != (snapshot["id"], snapshot["next_poll"]):
            raise SubscriptionChanged
        project = access.project_for_run(state, run)
        if row["project"] != project or not access.execution_allowed(
                db, state, row["authority"], project, repos=access.repositories(run), environment="test"):
            raise SubscriptionChanged
        try:
            if self._scope(state, run) != (row["group"], row["policy"], row["targets"]):
                raise SubscriptionChanged
        except PlatformError as error:
            raise SubscriptionChanged from error
        return row, run

    @staticmethod
    def _stop(row):
        row.update(status="stopped", next_poll=None)
        _record(row, time())

    def _due(self):
        due = None
        clock = time()
        with self.store.transaction(write=False) as db:
            for workspace in self.store.workspaces(db):
                state = self.store.load(db, workspace)
                for key, row in state.get("github_subscriptions", {}).items():
                    if row["status"] != "stopped" and row["next_poll"] <= clock:
                        if due is None or row["next_poll"] < due[2]["next_poll"]:
                            due = workspace, key, row
        return due

    def _cooldown(self, credential_scope):
        with self.store.transaction(write=False) as db:
            row = db.execute("SELECT retry_at FROM github_subscription_cooldowns WHERE credential_scope=? AND retry_at>?",
                             (credential_scope, time())).fetchone()
        return row[0] if row else None

    def _remember_cooldown(self, credential_scope, retry_at):
        with self.store.transaction() as db:
            db.execute("DELETE FROM github_subscription_cooldowns WHERE retry_at<=?", (time(),))
            db.execute("""
                INSERT INTO github_subscription_cooldowns (credential_scope, retry_at) VALUES (?, ?)
                ON CONFLICT (credential_scope) DO UPDATE SET retry_at=MAX(retry_at, excluded.retry_at)
            """, (credential_scope, retry_at))

    def _collect(self, workspace, key, snapshot, stopped):
        def current():
            if stopped is not None and stopped.is_set():
                raise InterruptedError
            with self.store.transaction(write=False) as db:
                self._current(db, self.store.load(db, workspace), key, snapshot)

        current()
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, workspace)
            _, run = self._current(db, state, key, snapshot)
            known = improvement_events.known_ci(state, run)
            configs = self._configs(state, snapshot["targets"], snapshot["public"])
        snapshots, observations = {}, []
        cooldowns = []
        attempted = succeeded = ordinary_failure = False
        failed = False
        for repo, target in snapshot["targets"].items():
            config = configs[repo]
            credential_scope = _rate_limit_key(config)
            if (retry_at := self._cooldown(credential_scope)) is not None:
                cooldowns.append(retry_at)
                continue
            try:
                current()
                attempted = True
                snapshots[repo] = remote_pr.subscription_pull(config, target)
                remote_pr.subscription_ci(config, target, current, observations, known.get(repo, {}))
            except remote_pr.SubscriptionRateLimited as error:
                self._remember_cooldown(credential_scope, error.retry_at)
                cooldowns.append(error.retry_at)
                failed = True
            except PlatformError:
                failed = ordinary_failure = True
            else:
                succeeded = True
        current()
        with self.store.transaction() as db:
            if stopped is not None and stopped.is_set():
                raise InterruptedError
            state = self.store.load(db, workspace)
            row, run = self._current(db, state, key, snapshot)
            improvement_events.note_remote_ci(state, run, observations)
            visible = {entry["repo"]: entry for entry in row["repositories"]}
            for repo, (entry, lifecycle) in snapshots.items():
                improvement_events.note_subscribed_pull(state, run, repo, lifecycle)
                prior = visible.get(repo)
                if not prior or prior["updated_at"] <= entry["updated_at"]:
                    visible[repo] = entry
            clock = time()
            interval = self.interval or (PUBLIC_INTERVAL if row["public"] else AUTHENTICATED_INTERVAL)
            row["repositories"] = [visible[repo] for repo in sorted(visible)]
            if attempted:
                row["last_checked"] = clock
            if failed or cooldowns:
                deadlines = cooldowns
                if ordinary_failure:
                    deadlines.append(clock + RETRY_DELAYS[min(row["failures"], len(RETRY_DELAYS) - 1)])
                elif succeeded:
                    deadlines.append(clock + interval)
                row.update(status="retrying", failures=row["failures"] + int(failed), next_poll=min(deadlines))
            else:
                row.update(status="active", failures=0, last_success=clock, next_poll=clock + interval)
            _record(row, clock, attempted=attempted, failed=failed, repositories=len(snapshots))
            self.store.save(db, workspace, state)

    def tick(self, stopped=None):
        if not self.lock.acquire(blocking=False):
            return False
        try:
            due = self._due()
            if not due:
                return False
            workspace, key, snapshot = due
            try:
                self._collect(workspace, key, snapshot, stopped)
            except InterruptedError:
                return False
            except SubscriptionChanged:
                with self.store.transaction() as db:
                    state = self.store.load(db, workspace)
                    row = (state or {}).get("github_subscriptions", {}).get(key)
                    if row and row["status"] != "stopped" and (row["id"], row["next_poll"]) == (
                            snapshot["id"], snapshot["next_poll"]):
                        self._stop(row)
                        self.store.save(db, workspace, state)
            return True
        finally:
            self.lock.release()

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick(stopped)
            except Exception:
                LOGGER.exception("GitHub 订阅后台读取中断")
                worked = False
            stopped.wait(0.2 if worked else 2)
