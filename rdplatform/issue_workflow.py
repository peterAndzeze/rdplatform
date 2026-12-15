"""Selected GitHub Issues, native requirement intake and scoped status writeback."""

import json
import logging
import os
import re
from hashlib import sha256
from threading import Event, Lock
from time import time

from . import access, deployments, github_issues, maintenance, promotions, release_access
from .domain import PlatformError, activity, now, text


SUBSCRIBE = "subscribe_github_issue"
UNSUBSCRIBE = "unsubscribe_github_issue"
IMPORT = "import_github_issue"
ACTIONS = {SUBSCRIBE, UNSUBSCRIBE, IMPORT}
STATUS_TEXT = {"confirmed": "研发平台：需求已确认。", "deployed": "研发平台：测试环境交付已通过验收。"}
LOGGER = logging.getLogger(__name__)


def _key(*fields):
    return sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _source_scope(state, actor, source):
    if source is None or source["workspace"] != actor.workspace:
        return False
    project = state["projects"].get(source["project"])
    return bool(project and access.allowed(state, actor, project["id"], repos=access.project_repositories(project),
                                           environment="test"))


def _authorized(db, state, source, authority):
    project = state["projects"].get(source["project"])
    if project is None or source["workspace"] != state["workspace"] or not authority.get("registered"):
        return False
    actor = maintenance._actor(state["workspace"], maintenance._member(db, state["workspace"], authority["id"]))
    return bool(actor and actor.role == "owner" and access.execution_allowed(
        db, state, authority, project["id"], repos=access.project_repositories(project), environment="test",
    ))


def _stop(row, message=None):
    row.update(enabled=False, generation=row["generation"] + 1, next_poll=None, error=message)


def _link_key(row):
    return _key(row["project"], row["repository"], row["issue"])


def _link(state, row):
    return state.get("github_issue_links", {}).get(_link_key(row))


def _target(state, row, link):
    if not (row.get("snapshot") and link and row["snapshot"]["revision"] == link["snapshot"]["revision"]
            and row["snapshot"]["id"] == link["snapshot"]["id"]):
        return None, None
    requirement = state["requirements"].get(link["requirement"])
    if not requirement or requirement["project"] != row["project"] or requirement.get("active") != link["version"]:
        return None, None
    version = requirement["revisions"][-1]
    if (version["number"] != link["version"] or version["status"] != "confirmed"
            or _key(requirement["title"], version["source"]) != link["native_sha256"]):
        return None, None
    run = state["runs"].get(f"{requirement['id'].lower()}-v{link['version']}")
    if (run and run.get("kind") == "tracked" and len(run["tasks"]) >= 2 and deployments.release_eligible(run)
            and (release := promotions.current_test_release(state, run))
            and release_access.tracked_release_is_current(state, run, row["project"], release["group"])):
        return "deployed", release
    return "confirmed", None


def _status_can_advance(previous, target):
    return target is not None and (previous is None or previous["stage"] == "confirmed" and target == "deployed")


def _pending_writeback(state, row):
    link = _link(state, row)
    stage, release = _target(state, row, link)
    if stage is not None and _status_can_advance(link.get("writeback"), stage):
        return stage, release
    return None


def _writeback_authorized(db, state, row, planned):
    link = _link(state, row)
    run = state["runs"].get(f"{link['requirement'].lower()}-v{link['version']}")
    _, release = planned
    if release:
        return run is not None and release_access.test_source_authorized(db, state, run, release)
    return run is None or release_access.delivery_authorized(db, state, run)


def _snapshot_view(snapshot):
    return {key: snapshot[key] for key in ("title", "body", "state", "updated_at")}


class IssueWorkflow:
    def __init__(self, platform):
        self.platform = platform
        self.store = platform.store
        self.sources = github_issues.configured_sources()
        self.interval = int(os.environ.get("AI_RD_GITHUB_ISSUE_POLL_SECONDS", "15"))
        if not 5 <= self.interval <= 3600:
            raise ValueError("GitHub Issue 同步间隔须为 5 至 3600 秒")
        self.lock = Lock()
        self._retire_changed_sources()

    def _source_for_row(self, row):
        source = self.sources.get(row["source"])
        if source is not None and github_issues.source_fingerprint(source) == row["source_sha256"]:
            return source
        return None

    def _retire_changed_sources(self):
        with self.store.transaction() as db:
            for workspace in self.store.workspaces(db):
                state = self.store.load(db, workspace)
                changed = False
                for row in state.get("github_issue_subscriptions", {}).values():
                    if row["enabled"] and self._source_for_row(row) is None:
                        _stop(row, "GitHub Issue 来源配置已变化")
                        changed = True
                if changed:
                    self.store.save(db, workspace, state)

    def apply(self, db, state, actor, action, payload):
        actor = maintenance.check_actor(db, actor, owner=True, registered=True)
        fields = {"source", "issue", "revision"} if action == IMPORT else {"source", "issue"}
        number = payload.get("issue")
        if payload.keys() != fields or type(number) is not int or not 1 <= number <= 2_147_483_647:
            raise PlatformError("请指定已配置来源和 GitHub Issue 编号", 400)
        alias = text(payload, "source", 80)
        source = self.sources.get(alias)
        if not _source_scope(state, actor, source):
            raise PlatformError("GitHub Issue 来源不存在或超出项目授权", 404)
        project = source["project"]
        fingerprint = github_issues.source_fingerprint(source)
        key = _key(alias, number, fingerprint)
        rows = state.setdefault("github_issue_subscriptions", {})
        row = rows.get(key)
        if action == SUBSCRIBE:
            if row and row["enabled"] and _authorized(db, state, source, row["authority"]):
                return self._view(state, row, manage=True)
            if row is None:
                repo = source["repository"]
                row = rows[key] = {"source": alias, "project": project, "repository": repo, "issue": number,
                                   "source_sha256": fingerprint, "generation": 0, "snapshot": None,
                                   "url": f"https://github.com/{repo}/issues/{number}", "last_checked": None}
            row.update(enabled=True, generation=row["generation"] + 1, next_poll=time(), error=None, failures=0,
                       authority=access.subject(db, state, actor, project))
            activity(state, "已授权同步 GitHub Issue", f"{alias} #{number}", project, actor=actor)
            return self._view(state, row, manage=True)
        if row is None:
            raise PlatformError("此 GitHub Issue 尚未订阅", 404)
        if action == UNSUBSCRIBE:
            if row["enabled"]:
                _stop(row)
                activity(state, "已停止同步 GitHub Issue", f"{alias} #{number}", project, actor=actor)
            return self._view(state, row, manage=True)

        digest = text(payload, "revision", 64)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise PlatformError("请选择已核对的 GitHub Issue 修订", 400)
        if not row["enabled"] or not _authorized(db, state, source, row["authority"]):
            raise PlatformError("GitHub Issue 订阅或授权已失效", 403)
        link = _link(state, row)
        if link and digest == link["snapshot"]["revision"]:
            return self._view(state, row, manage=True)
        snapshot = row.get("snapshot")
        if (link or not snapshot or row.get("observed_generation") != row["generation"]
                or row["error"] or digest != snapshot["revision"]):
            raise PlatformError("Issue 修订已变化或已有关联需求，请核对更新证据", 409)
        requirement = self.platform.create_requirement(state, {"project": project, "title": snapshot["title"],
            "source": snapshot["body"] if snapshot["body"].strip() else snapshot["title"],
            "filename": f"GitHub-Issue-{number}.md"})
        link = {"requirement": requirement["id"], "version": 1, "snapshot": snapshot,
                "native_sha256": _key(requirement["title"], requirement["revisions"][0]["source"])}
        state.setdefault("github_issue_links", {})[_link_key(row)] = link
        activity(state, "已从 GitHub Issue 导入需求", f"{alias} #{number} · {digest[:12]}", requirement["id"], actor=actor)
        return self._view(state, row, manage=True)

    def _view(self, state, row, *, manage):
        snapshot = row.get("snapshot")
        link = _link(state, row)
        imported = link["snapshot"]["revision"] if link else None
        revision = snapshot["revision"] if snapshot else None
        enabled = row["enabled"]
        fresh = snapshot and row.get("observed_generation") == row["generation"]
        status = "stopped" if not enabled else "retrying" if row["error"] else "waiting" if not fresh else (
            "available" if not link else "imported" if imported == revision else "update_pending")
        result = {key: row[key] for key in ("source", "issue", "project", "url", "enabled", "generation", "error",
                                          "last_checked", "next_poll")}
        posted = link.get("writeback") if link else None
        writeback = dict(posted) if posted else None
        if enabled and fresh and (pending := _pending_writeback(state, row)):
            writeback = {"status": "pending", "stage": pending[0]}
        result.update(title=snapshot["title"] if snapshot else None, revision=revision, imported_revision=imported,
                      requirement=link["requirement"] if link else None, requirement_version=link["version"] if link else None,
                      status=status, writeback=writeback,
                      can_import=bool(manage and enabled and fresh and not link and not row["error"]))
        if manage and snapshot:
            result["snapshot"] = _snapshot_view(snapshot)
        if manage and link:
            result["imported_snapshot"] = _snapshot_view(link["snapshot"])
        return result

    def view(self, db, state, actor):
        manage = actor.role == "owner" and maintenance.authorization_revision(db, actor.workspace, actor.identity) is not None
        visible = {alias: source for alias, source in self.sources.items() if _source_scope(state, actor, source)}
        sources = [{"alias": alias, "project": source["project"], "repository": source["repository"]}
                   for alias, source in sorted(visible.items())]
        subscriptions = [self._view(state, row, manage=manage) for row in state.get("github_issue_subscriptions", {}).values()
                         if row["source"] in visible and self._source_for_row(row)]
        return {"sources": sources, "subscriptions": subscriptions, "can_manage": manage}

    def _due(self):
        due = None
        clock = time()
        with self.store.transaction(write=False) as db:
            for workspace in self.store.workspaces(db):
                state = self.store.load(db, workspace)
                for key, row in state.get("github_issue_subscriptions", {}).items():
                    if row["enabled"] and row["next_poll"] <= clock and (due is None or row["next_poll"] < due[2]["next_poll"]):
                        due = workspace, key, row
        return due

    def _current(self, db, state, key, captured):
        row = state.get("github_issue_subscriptions", {}).get(key)
        if (row is None or not row["enabled"] or row["generation"] != captured["generation"]
                or row["next_poll"] != captured["next_poll"]):
            return None, None
        source = self._source_for_row(row)
        if not source or not _authorized(db, state, source, row["authority"]):
            return row, None
        return row, source

    def _prepare(self, workspace, key, captured, snapshot):
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, workspace)
            row, source = self._current(db, state, key, captured)
            planned = _pending_writeback(state, {**row, "snapshot": snapshot}) if source else None
            if planned and not _writeback_authorized(db, state, row, planned):
                return planned, None, "交付或测试部署授权已变化，已阻止 Issue 回写"
        if not planned:
            return None, None, None
        marker = _key(workspace, _link_key(row), snapshot["id"])
        try:
            prepared = github_issues.prepare_status(source, snapshot, marker, STATUS_TEXT[planned[0]])
            return planned, prepared, None
        except PlatformError as failure:
            return planned, None, str(failure)

    def _writeback(self, state, source, row, planned, prepared):
        stage, release = planned
        if release:
            try:
                self.platform.test_deployments._check_installed(state["workspace"], row["project"], release)
            except (OSError, ValueError, PlatformError) as error:
                raise PlatformError("测试部署制品待重新核对，暂缓 Issue 回写") from error
        receipt = github_issues.send_status(source, prepared)
        comment = receipt["id"]
        result = {"status": "posted", "stage": stage, "at": receipt["updated_at"], "id": comment,
                  "url": f"{row['url']}#issuecomment-{comment}"}
        if release:
            result.update(release=release["id"], group=release["group"]["id"])
            if gate := release.get("release_gate"):
                result["release_gate_sha256"] = gate["sha256"]
        _link(state, row)["writeback"] = result

    def _poll(self, workspace, key, captured, stopped):
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, workspace)
            row, source = self._current(db, state, key, captured)
        snapshot = error = planned = prepared = None
        if source and not stopped.is_set():
            try:
                snapshot = github_issues.fetch(source, row["issue"])
            except PlatformError as failure:
                error = str(failure)
        if stopped.is_set():
            return
        if snapshot is not None:
            planned, prepared, error = self._prepare(workspace, key, captured, snapshot)
        with self.store.transaction() as db:
            state = self.store.load(db, workspace)
            row, source = self._current(db, state, key, captured)
            if row is None or stopped.is_set():
                return
            if not source:
                _stop(row, "GitHub Issue 来源或负责人授权已变化")
            else:
                if snapshot is not None:
                    row.update(snapshot=snapshot, observed_generation=row["generation"])
                    current = _pending_writeback(state, row)
                    if current != planned:
                        error = None
                    elif prepared is not None and not _writeback_authorized(db, state, row, current):
                        error = "交付或测试部署授权已变化，已阻止 Issue 回写"
                    elif prepared is not None:
                        try:
                            self._writeback(state, source, row, current, prepared)
                        except PlatformError as failure:
                            error = str(failure)
                failures = min(row.get("failures", 0) + 1, 6) if error else 0
                delay = max(self.interval, min(self.interval * 2 ** failures, 900))
                row.update(last_checked=now(), next_poll=time() + delay, failures=failures, error=error)
            self.store.save(db, workspace, state)

    def tick(self, stopped=None):
        stopped = stopped or Event()
        if stopped.is_set() or not self.lock.acquire(blocking=False):
            return False
        try:
            if due := self._due():
                self._poll(*due, stopped)
                return True
            return False
        finally:
            self.lock.release()

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick(stopped)
            except Exception:
                LOGGER.exception("GitHub Issue 定时同步中断")
                worked = False
            stopped.wait(0.2 if worked else 2)
