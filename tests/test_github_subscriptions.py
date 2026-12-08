import copy
import unittest
from dataclasses import replace
from email.message import Message
from email.utils import formatdate
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import patch

from rdplatform import access, improvement_events, maintenance, remote_pr
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.platform import Platform


class GithubSubscriptionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = temporary.name
        self.owner = Actor("Owner", "example", "owner", "owner")
        self.actors = [self.owner]
        self.platform = Platform(self.directory, tracked_repos={})
        maintenance.register_bootstrap(self.platform.store, self.actors)
        self.tasks = [{"repo": "engine", "base": "a" * 40, "change": {"commit": "b" * 40}}]
        self.key = "req-fixed-v1"
        group = commit_group(self.owner.workspace, self.key, self.tasks)
        self.target = {"repo": "engine", "repository": "org/engine", "pull": 5,
                       "target": "main", "branch": f"ci/example/{self.key}/{'b' * 40}",
                       "base": self.tasks[0]["base"],
                       "commit": self.tasks[0]["change"]["commit"]}
        self.config = remote_pr.Publication("https://api.github.com", "org/engine", "ci", (7,), "GIT_WRITE", "TOKEN")
        self.policy = {"engine": {"repository": "org/engine", "target": "main", "branch_prefix": "ci",
                                  "workflows": [7], "publication": self.config.identity}}
        state = seed(self.owner.workspace)
        state["projects"]["project"] = project("Engine", "existing", ["engine"], "project")
        state["requirements"]["REQ-FIXED"] = {"id": "REQ-FIXED", "project": "project", "active": 1}
        state["runs"][self.key] = {"key": self.key, "kind": "tracked", "requirement": "REQ-FIXED", "version": 1,
                                  "status": "tracked_verified", "tasks": self.tasks, "commit_group": group,
                                  "remote_delivery": {"group": group, "repositories": [self.target]},
                                  "workflow": {"status": "completed", "stages": [], "development": {"remote_pr": self.policy}}}
        with self.platform.store.transaction() as db:
            self.platform.store.save(db, self.owner.workspace, state)
        self.patches = [
            patch.object(remote_pr, "plan", return_value=self.policy),
            patch("rdplatform.tracked.TrackedDelivery._repository",
                  return_value=SimpleNamespace(remote=SimpleNamespace(publication=self.config))),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.timestamp = 1000
        self.clock = patch("rdplatform.github_subscriptions.time", side_effect=lambda: self.timestamp)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.latest_attempt = 1
        self.remote_error = False
        self.state = "open"
        self.calls = []

    def enable(self, **extra):
        return self.platform.apply(self.owner, "set_github_subscription", {"run": self.key, "enabled": True, **extra})

    def stored(self):
        with self.platform.store.transaction(write=False) as db:
            return self.platform.store.load(db, self.owner.workspace)

    def archive(self):
        state = self.stored()
        value = improvement_events.public(state, state["runs"][self.key]) or {}
        return sorted((row["run_attempt"], row["conclusion"]) for row in value.get("ci_attempts", {}).get("attempts", ()))

    def subscription(self):
        return self.platform.github_subscriptions.public(self.stored(), self.key)

    def remote(self, config, path, **kwargs):
        self.calls.append((config.api_token_env, path))
        self.assertTrue(kwargs.get("ci_read"))
        self.assertNotIn("payload", kwargs)
        if self.remote_error:
            raise remote_pr.CIUnavailable("transient", 502)
        repo = {"full_name": self.target["repository"]}
        if path == "/pulls/5":
            return {"number": 5, "state": self.state, "merged": False, "updated_at": "2026-12-08T11:00:00Z",
                    "head": {"repo": repo, "ref": self.target["branch"], "sha": self.target["commit"]},
                    "base": {"repo": repo, "ref": "main", "sha": self.target["base"]}}
        latest = {"id": 19, "workflow_id": 7, "run_attempt": self.latest_attempt, "status": "completed",
                  "conclusion": "failure" if self.latest_attempt == 1 else "success", "head_sha": self.target["commit"],
                  "head_branch": self.target["branch"], "event": "push", "repository": repo, "head_repository": repo}
        if path == "/actions/workflows/7/runs":
            return {"total_count": 1, "workflow_runs": [latest]}
        self.assertEqual(path, "/actions/runs/19/attempts/1")
        return {**latest, "run_attempt": 1, "conclusion": "failure"}

    def tick(self):
        with patch.object(remote_pr, "_request", side_effect=self.remote):
            return self.platform.github_subscriptions.tick()

    def test_rate_limit_headers_apply_only_to_subscription_reads(self):
        config = replace(self.config, api_token_env=None)
        cases = ((429, {"Retry-After": "120"}, 1120),
                 (429, {"Retry-After": formatdate(1150, usegmt=True)}, 1150),
                 (429, {"X-RateLimit-Reset": "1400"}, 1400),
                 (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1400", "Retry-After": "120"}, 1400),
                 (403, {"Retry-After": "120", "X-RateLimit-Remaining": "12", "X-RateLimit-Reset": "1400"}, 1120),
                 (429, {}, 1060), (429, {"Retry-After": "invalid", "X-RateLimit-Reset": "9" * 20}, 1060),
                 (403, {"X-RateLimit-Remaining": "12", "X-RateLimit-Reset": "1400"}, None))
        for status, headers, deadline in cases:
            values = Message()
            for key, value in headers.items():
                values[key] = value
            error = HTTPError("https://api.github.com", status, "fixture", values, None)
            with (self.subTest(status=status, headers=headers), patch.object(remote_pr, "build_opener") as opener,
                  patch.object(remote_pr, "time", return_value=1000, create=True)):
                opener.return_value.open.side_effect = error
                with self.assertRaises(PlatformError) as subscription:
                    remote_pr.subscription_pull(config, self.target)
                self.assertEqual(getattr(subscription.exception, "retry_at", None), deadline)
                with self.assertRaises(PlatformError) as release:
                    remote_pr.verify_ci(config, self.target, lambda: None, observations=[])
                self.assertFalse(hasattr(release.exception, "retry_at"))

    def _enable_other_workspace(self, workspace, *, public=False):
        actor = Actor("Other Owner", workspace, "owner", "owner")
        self.actors.append(actor)
        maintenance.register_bootstrap(self.platform.store, self.actors)
        state = self.stored()
        state.pop("github_subscriptions", None)
        state["workspace"] = workspace
        run = state["runs"][self.key]
        group = commit_group(workspace, self.key, run["tasks"])
        target = run["remote_delivery"]["repositories"][0]
        target["branch"] = f"ci/{workspace}/{self.key}/{target['commit']}"
        run["commit_group"] = run["remote_delivery"]["group"] = group
        with self.platform.store.transaction() as db:
            self.platform.store.save(db, workspace, state)
        self.platform.apply(actor, "set_github_subscription", {"run": self.key, "enabled": True, "public": public})
        return actor

    def test_rate_limit_survives_restart_and_shares_only_its_credential(self):
        self.enable()
        self._enable_other_workspace("later-authenticated")
        public_owner = self._enable_other_workspace("later-public", public=True)

        def limited(config, path, **kwargs):
            self.calls.append((config.api_token_env, path))
            if config.api_token_env:
                raise remote_pr.SubscriptionRateLimited(1180)
            raise remote_pr.CIUnavailable("unrelated fixture", 502)

        with (patch.dict("os.environ", {"TOKEN": "fixed-fixture-credential"}),
              patch.object(remote_pr, "_request", side_effect=limited)):
            self.assertTrue(self.platform.github_subscriptions.tick())
            self.assertEqual((self.subscription()["status"], self.subscription()["next_poll"]), ("retrying", 1180))
            self.platform = Platform(self.directory, tracked_repos={})
            self.assertTrue(self.platform.github_subscriptions.tick())
            self.assertTrue(self.platform.github_subscriptions.tick())
            self.assertEqual(self.calls, [("TOKEN", "/pulls/5"), (None, "/pulls/5")])
            with self.platform.store.transaction(write=False) as db:
                shared = self.platform.store.load(db, "later-authenticated")
                blocked = self.platform.github_subscriptions.public(shared, self.key)
                self.assertEqual((blocked["status"], blocked["next_poll"], blocked["failures"], blocked["last_checked"]),
                                 ("retrying", 1180, 0, None))
        self.platform.apply(public_owner, "set_github_subscription", {"run": self.key, "enabled": False})
        self.timestamp = 1180
        with patch.dict("os.environ", {"TOKEN": "fixed-fixture-credential"}):
            self.assertTrue(self.tick())
        self.assertEqual(self.calls[-2:], [("TOKEN", "/pulls/5"), ("TOKEN", "/actions/workflows/7/runs")])
        self.assertEqual(self.subscription()["status"], "active")

    def test_history_limit_keeps_latest_receipt_and_retries_missing_attempt(self):
        self.enable(public=True)
        self.latest_attempt = 2
        path = "/actions/runs/19/attempts/1"

        def limited_history(config, requested, **kwargs):
            if requested == path:
                self.assertTrue(kwargs["subscription_read"])
                raise remote_pr.SubscriptionRateLimited(1250)
            return self.remote(config, requested, **kwargs)

        with patch.object(remote_pr, "_request", side_effect=limited_history):
            self.assertTrue(self.platform.github_subscriptions.tick())
        self.assertEqual(self.archive(), [(2, "success")])
        self.assertEqual((self.subscription()["status"], self.subscription()["next_poll"]), ("retrying", 1250))
        self.timestamp = 1250
        self.assertTrue(self.tick())
        self.assertEqual(self.archive(), [(1, "failure"), (2, "success")])

    def test_completed_delivery_polls_without_credentials_and_recovers_after_reopen(self):
        initial_workflow = copy.deepcopy(self.stored()["runs"][self.key]["workflow"])
        self.enable(public=True)
        self.assertTrue(self.tick())
        self.assertEqual(self.archive(), [(1, "failure")])
        self.assertEqual(self.subscription()["repositories"][0]["state"], "open")
        self.timestamp = self.subscription()["next_poll"]
        self.remote_error = True
        self.assertTrue(self.tick())
        self.assertEqual((self.subscription()["status"], self.subscription()["failures"]), ("retrying", 1))
        self.platform = Platform(self.directory, tracked_repos={})
        self.assertEqual(self.subscription()["failures"], 1)
        self.assertFalse(self.tick())
        self.timestamp = self.subscription()["next_poll"]
        self.remote_error = False
        self.latest_attempt = 2
        self.state = "closed"
        self.assertTrue(self.tick())
        self.assertEqual(self.archive(), [(1, "failure"), (2, "success")])
        self.assertEqual(self.subscription()["repositories"][0]["state"], "closed")
        self.assertEqual((self.subscription()["status"], self.subscription()["failures"]), ("active", 0))
        count = len(self.calls)
        self.timestamp = self.subscription()["next_poll"]
        self.assertTrue(self.tick())
        self.assertEqual(self.archive(), [(1, "failure"), (2, "success")])
        self.assertEqual(len(self.calls) - count, 2)
        self.assertTrue(all(token is None for token, _ in self.calls))
        self.assertEqual(self.stored()["runs"][self.key]["workflow"], initial_workflow)

    def test_base_drift_does_not_change_the_fixed_scope_and_webhook_notice_is_deduplicated(self):
        self.enable()
        original = self.remote

        def remote_with_drift(config, path, **kwargs):
            row = original(config, path, **kwargs)
            if path == "/pulls/5":
                row["base"]["sha"] = "c" * 40
            return row

        with patch.object(remote_pr, "_request", side_effect=remote_with_drift):
            self.assertTrue(self.platform.github_subscriptions.tick())
        self.assertEqual(self.subscription()["repositories"][0]["state"], "changed")
        self.assertEqual(self.archive(), [(1, "failure")])
        scope = {"workspace": self.owner.workspace, "project": "project", "repo": "engine",
                 "remote_repository": self.target["repository"]}
        repository = {"full_name": self.target["repository"]}
        notice = {"repository": repository, "action": "completed", "workflow_run": {
            "id": 19, "workflow_id": 7, "run_attempt": 1, "status": "completed", "conclusion": "failure",
            "event": "push", "head_sha": self.target["commit"], "head_branch": self.target["branch"],
            "head_repository": repository}}
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", notice), "observed")
        self.assertEqual(self.platform.receive_improvement_event(scope, "workflow_run", notice), "duplicate")
        self.assertEqual(self.archive(), [(1, "failure")])
        state = self.stored()
        archive = improvement_events.public(state, state["runs"][self.key])["ci_attempts"]
        self.assertEqual(archive["attempts"][0]["channels"], ["actions_api", "webhook"])

    def test_revoking_a_grant_during_request_stops_reads_and_drops_observation(self):
        self.enable()
        original = self.remote

        def revoke(config, path, **kwargs):
            value = original(config, path, **kwargs)
            with self.platform.store.transaction() as db:
                state = self.platform.store.load(db, self.owner.workspace)
                access.matrix(state)["generations"]["project"] = {"member": {self.owner.identity: 1}}
                self.platform.store.save(db, self.owner.workspace, state)
            return value

        with patch.object(remote_pr, "_request", side_effect=revoke):
            self.assertTrue(self.platform.github_subscriptions.tick())
        self.assertEqual(self.calls, [("TOKEN", "/pulls/5")])
        self.assertEqual(self.archive(), [])
        self.assertEqual(self.subscription()["status"], "stopped")

    def test_pause_and_version_change_preserve_archived_evidence(self):
        self.enable()
        self.assertTrue(self.tick())
        self.platform.apply(self.owner, "set_github_subscription", {"run": self.key, "enabled": False})
        self.timestamp += 10000
        self.assertFalse(self.tick())
        self.assertEqual(self.archive(), [(1, "failure")])
        self.enable()
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            state["requirements"]["REQ-FIXED"]["active"] = 2
            self.platform.store.save(db, self.owner.workspace, state)
        count = len(self.calls)
        self.assertTrue(self.tick())
        self.assertEqual(len(self.calls), count)
        self.assertEqual(self.subscription()["status"], "stopped")

    def test_only_a_registered_owner_can_subscribe_to_the_fixed_group(self):
        editor = Actor("Editor", self.owner.workspace, "editor", "editor")
        maintenance.register_bootstrap(self.platform.store, (self.owner, editor))
        with self.assertRaises(PlatformError):
            self.platform.apply(editor, "set_github_subscription", {"run": self.key, "enabled": True})
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            state["runs"][self.key]["remote_delivery"]["repositories"][0]["commit"] = "c" * 40
            self.platform.store.save(db, self.owner.workspace, state)
        with self.assertRaises(PlatformError):
            self.enable()
        self.assertIsNone(self.subscription())
