import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rdplatform import improvement_events, maintenance, remote_pr, workflow
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.platform import Platform


class CIAttemptArchiveTests(unittest.TestCase):
    def setUp(self):
        self.target = {"repo": "engine", "repository": "org/engine", "pull": 5,
                       "commit": "a" * 40, "branch": "ai-rd/test/candidate",
                       "target": "main", "base": "b" * 40}
        group = {"id": "fixed-group", "commits": [{"repo": "engine", "commit": "a" * 40}]}
        self.step = {"id": "review", "status": "waiting_ci", "retry_at": 900}
        self.run = {"key": "req-test-v1", "kind": "tracked", "requirement": "REQ-TEST", "version": 1,
                    "status": "tracked_ready", "tasks": [{"repo": "engine", "status": "ready_for_tests"}], "commit_group": group,
                    "remote_delivery": {"group": group, "repositories": [self.target]},
                    "workflow": {"status": "active", "stages": [self.step], "history": [], "development": {"remote_pr": {
                        "engine": {"repository": "org/engine", "workflows": [7]}}}}}
        self.state = {"workspace": "test", "requirements": {"REQ-TEST": {"id": "REQ-TEST", "project": "project", "active": 1}},
                      "runs": {self.run["key"]: self.run}}
        self.scope = {"workspace": "test", "project": "project", "repo": "engine", "remote_repository": "org/engine"}

    def api(self, attempt, conclusion, status="completed"):
        receipt = {"id": 19, "workflow_id": 7, "run_attempt": attempt, "status": status,
                   "conclusion": conclusion, "head_sha": self.target["commit"], "head_branch": self.target["branch"],
                   "output": "private-provider-details"}
        improvement_events.note_remote_ci(self.state, self.run, [{**self.target, "receipt": receipt}])

    def notice(self, attempt, conclusion, **changes):
        evidence = {"id": 19, "workflow_id": 7, "run_attempt": attempt, "status": "completed", "event": "push",
                    "conclusion": conclusion, "head_sha": self.target["commit"], "head_branch": self.target["branch"],
                    "head_repository": {"full_name": self.target["repository"]}, **changes}
        return improvement_events.receive(self.state, self.scope, "workflow_run", {
            "repository": {"full_name": self.target["repository"]}, "action": "completed", "workflow_run": evidence})

    def archive(self):
        return (improvement_events.public(self.state, self.run) or {}).get("ci_attempts", {})

    def check_remote(self, attempt, history, *, current=lambda: None, serialize=False):
        target = self.target
        repository = {"full_name": target["repository"]}
        config = remote_pr.Publication("http://127.0.0.1:8080", target["repository"], "ai-rd", (7,), None, None)
        pull = {"number": target["pull"], "state": "open",
                "head": {"repo": repository, "ref": target["branch"], "sha": target["commit"]},
                "base": {"repo": repository, "ref": target["target"], "sha": target["base"]}}
        latest = {"id": 19, "workflow_id": 7, "run_attempt": attempt, "status": "completed", "conclusion": "success",
                  "head_sha": target["commit"], "head_branch": target["branch"], "event": "push",
                  "repository": repository, "head_repository": repository}
        paths = []

        def read(_config, path, **kwargs):
            paths.append(path)
            if path == "/pulls/5":
                return pull
            if path == "/actions/workflows/7/runs":
                return {"workflow_runs": [latest]}
            number = int(path.removeprefix("/actions/runs/19/attempts/"))
            effect = history[number]
            if isinstance(effect, Exception):
                raise effect
            return {**latest, "run_attempt": number, "conclusion": "failure", **effect}

        known = improvement_events.known_ci(self.state, self.run).get(target["repo"], {})
        if serialize:
            known = {str(key): entry for key, entry in known.items()}
        observations = []
        with patch.object(remote_pr, "_request", side_effect=read):
            receipts = remote_pr.verify_ci(config, target, current, observations=observations, known=known)
        improvement_events.note_remote_ci(self.state, self.run, observations)
        return receipts, paths

    def test_api_backfills_missed_terminal_attempt_without_a_webhook(self):
        receipts, paths = self.check_remote(2, {1: {}})
        self.assertEqual(receipts[0]["run_attempt"], 2)
        self.assertEqual(paths[-1], "/actions/runs/19/attempts/1")
        rows = self.archive()["attempts"]
        self.assertEqual([(row["run_attempt"], row["conclusion"], row["channels"]) for row in rows],
                         [(2, "success", ["actions_api"]), (1, "failure", ["actions_api"])])
        self.assertEqual(improvement_events.known_ci(self.state, self.run)["engine"][7]["run_attempt"], 2)
        self.assertEqual(self.check_remote(2, {}, serialize=True)[1], ["/pulls/5", "/actions/workflows/7/runs"])
        self.assertEqual(self.archive()["total"], 2)

    def test_backfill_archives_older_attempt_after_latest_is_already_observed(self):
        self.api(2, "success")
        self.check_remote(2, {1: {}})
        self.assertEqual({row["run_attempt"] for row in self.archive()["attempts"]}, {1, 2})
        self.assertEqual(improvement_events.known_ci(self.state, self.run)["engine"][7]["run_attempt"], 2)

    def test_backfill_checks_scope_and_bounds_reads_without_changing_the_gate(self):
        receipts, paths = self.check_remote(10, {7: {"head_sha": "c" * 40}, 8: {"run_attempt": True},
                                                9: remote_pr.CIUnavailable("temporary", 502)})
        self.assertEqual(paths[2:], [f"/actions/runs/19/attempts/{number}" for number in (7, 8, 9)])
        self.assertEqual((receipts[0]["run_attempt"], self.archive()["total"]), (10, 1))

    def test_backfill_rechecks_authorization_before_each_request(self):
        checks = iter((None, None))

        def revoke():
            try:
                next(checks)
            except StopIteration:
                raise PlatformError("revoked", 403)

        with self.assertRaisesRegex(PlatformError, "revoked"):
            self.check_remote(2, {}, current=revoke)
        self.assertFalse(self.archive())

    def test_history_contains_terminal_api_attempts_once_in_observation_order(self):
        self.api(1, None, "in_progress")
        self.assertFalse(self.archive())
        self.api(1, "failure")
        self.api(1, "failure")
        self.api(1, "success")
        self.api(2, "success")
        self.api(2, "success")
        archive = self.archive()
        self.assertEqual(archive.get("total"), 2)
        rows = archive["attempts"]
        self.assertEqual([(row["run_attempt"], row["conclusion"], row["channels"]) for row in rows],
                         [(2, "success", ["actions_api"]), (1, "failure", ["actions_api"])])
        self.assertEqual(set(rows[0]), {"repo", "group", "pull", "head", "branch", "id", "workflow_id",
                                        "run_attempt", "conclusion", "observed_at", "channels"})

    def test_webhook_before_api_is_published_only_after_an_exact_match(self):
        self.notice(1, "timed_out")
        self.notice(1, "failure")
        self.notice(2, "failure")
        self.assertFalse(self.archive())
        self.api(1, "failure")
        self.api(2, "success")
        archive = self.archive()
        self.assertEqual(archive.get("total"), 2)
        self.assertEqual([row["channels"] for row in archive["attempts"]],
                         [["actions_api"], ["actions_api", "webhook"]])

    def test_reobserved_legacy_watermark_is_archived_without_accepting_a_conflict(self):
        self.api(1, "failure")
        state_board = self.state["delivery_improvements"][self.run["key"]]
        state_board.pop("ci_attempts", None)
        self.api(1, "success")
        self.assertFalse(self.archive())
        self.api(1, "failure")
        rows = self.archive().get("attempts", [])
        self.assertEqual([row["conclusion"] for row in rows], ["failure"])

    def test_contradictory_notice_cannot_claim_the_api_diagnosis_channel(self):
        self.notice(1, "timed_out")
        self.api(1, "failure")
        self.assertEqual(self.notice(1, "timed_out"), "ignored")
        event, = improvement_events.public(self.state, self.run)["children"][0]["events"]
        self.assertEqual((event["evidence"]["conclusion"], event["channels"]), ("failure", ["actions_api"]))
        self.assertEqual(self.archive()["attempts"][0]["channels"], ["actions_api"])
        self.assertEqual(self.notice(1, "failure"), "observed")
        self.assertEqual(self.archive()["attempts"][0]["channels"], ["actions_api", "webhook"])

    def test_late_matching_notice_enriches_archived_history_without_resuming_old_delivery(self):
        self.api(1, "failure")
        self.api(2, "success")
        self.run["status"] = "superseded"
        self.state["requirements"]["REQ-TEST"]["active"] = 2
        workflow.archive(self.run)
        self.assertEqual(self.notice(2, "failure"), "ignored")
        self.assertEqual(self.notice(2, "success", head_sha="b" * 40), "ignored")
        self.assertEqual(self.notice(3, "success"), "ignored")
        self.assertEqual(self.notice(2, "success"), "observed")
        self.assertEqual(self.notice(2, "success"), "duplicate")
        rows = self.archive()["attempts"]
        self.assertEqual([(row["run_attempt"], row["conclusion"], row["channels"]) for row in rows],
                         [(2, "success", ["actions_api", "webhook"]), (1, "failure", ["actions_api"])])
        self.assertIsNone(self.step.get("lease"))
        self.assertEqual((self.run["workflow"]["status"], self.step["status"], self.step["retry_at"]),
                         ("superseded", "superseded", 900))

    def test_retry_preserves_original_group_when_repo_ran_against_two_groups(self):
        self.api(1, "success")
        new_group = {**self.run["commit_group"], "id": "retried-group"}
        self.run["commit_group"] = self.run["remote_delivery"]["group"] = new_group
        self.api(1, "success")
        self.assertEqual(self.notice(1, "success"), "observed")
        rows = self.archive()["attempts"]
        self.assertEqual([(row["group"], row["channels"]) for row in rows],
                         [("retried-group", ["actions_api", "webhook"]), ("fixed-group", ["actions_api", "webhook"])])

    def test_workspace_archive_is_persisted_and_requires_all_repos_and_test_read(self):
        self.api(1, "success")
        self.run["tasks"].append({"repo": "audit", "status": "ready_for_tests"})
        state = {**seed("test"), **self.state}
        state["projects"]["project"] = project("Engineering", "existing", ("engine", "audit"), "project")
        state["requirements"]["REQ-TEST"]["sample"] = False
        owner = Actor("Owner", "test", "owner", "owner")
        viewer = Actor("Viewer", "test", "viewer", "viewer")
        with TemporaryDirectory() as directory:
            platform = Platform(directory, tracked_repos={})
            maintenance.register_bootstrap(platform.store, (owner, viewer))
            with platform.store.transaction() as db:
                platform.store.save(db, owner.workspace, state)
            grant = {"project": "project", "kind": "member", "subject": viewer.identity}
            platform.apply(owner, "set_access_grant", {**grant, "repos": ["engine"], "environments": {"test": ["read"]}})
            self.assertNotIn(self.run["key"], platform.view(viewer)["runs"])
            platform.apply(owner, "set_access_grant", {**grant, "repos": ["engine", "audit"], "environments": {}})
            self.assertNotIn("improvement", platform.view(viewer)["runs"][self.run["key"]])
            platform.apply(owner, "set_access_grant", {**grant, "repos": ["engine", "audit"],
                                                       "environments": {"test": ["read"]}})
            reopened = Platform(directory, tracked_repos={})
            improvement = reopened.view(viewer)["runs"][self.run["key"]]["improvement"]
            self.assertEqual(improvement["ci_attempts"]["attempts"][0]["conclusion"], "success")
            self.assertEqual(improvement["children"], [])
