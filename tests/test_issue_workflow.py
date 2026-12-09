import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from rdplatform import github_issues, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


class IssueWorkflowTests(unittest.TestCase):
    issue = {"source": "selected", "issue": 31}

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(scratch)
        self.actor = Actor("Issue operator", "issue-workflow-tests", "owner", "issue-owner")
        sources = {}
        self.enterContext(patch.object(github_issues, "configured_sources", return_value=sources))
        self.restart()
        maintenance.register_bootstrap(self.app.store, (self.actor,))
        project = self.apply("create_project", name="Issue project", mode="new", repos="orders,inventory")
        sources[self.issue["source"]] = {"workspace": self.actor.workspace, "project": project["id"],
                                         "repository": "example/issues", "token_env": "ISSUE_WORKFLOW_TEST_TOKEN"}
        self.remote = {"repository": "example/issues", "number": 31, "id": 711, "title": "Cross-repo requirement",
                       "body": "# Acceptance\nOriginal GitHub snapshot", "state": "open", "revision": "a" * 64,
                       "url": "https://github.com/example/issues/issues/31", "updated_at": "2026-12-09T10:00:00Z"}
        self.fetch = self.enterContext(patch.object(github_issues, "fetch", side_effect=lambda *_: dict(self.remote)))

    def restart(self):
        self.app = Platform(self.data, tracked_repos={})

    def apply(self, action, **payload):
        return self.app.apply(self.actor, action, payload)

    def view(self):
        return self.app.view(self.actor)["github_issues"]["subscriptions"][0]

    def poll_due(self):
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.actor.workspace)
            for row in state["github_issue_subscriptions"].values():
                if row["enabled"]:
                    row["next_poll"] = 0
            self.app.store.save(db, self.actor.workspace, state)
        return self.app.issue_workflow.tick()

    def test_restart_recovers_one_import_and_one_comment_with_ambiguous_response(self):
        self.apply("subscribe_github_issue", **self.issue)
        self.assertTrue(self.poll_due())
        self.remote.update(body="# Acceptance\nLatest offline revision", revision="b" * 64)
        self.restart()
        self.assertTrue(self.poll_due())
        self.assertEqual(self.view()["snapshot"]["body"], self.remote["body"])
        with self.assertRaises(PlatformError) as stale:
            self.apply("import_github_issue", **self.issue, revision="a" * 64)
        self.assertEqual(stale.exception.status, 409)

        identity = self.apply("import_github_issue", **self.issue, revision="b" * 64)["requirement"]
        self.assertEqual(self.apply("import_github_issue", **self.issue, revision="b" * 64)["requirement"], identity)
        self.apply("confirm", requirement=identity, version=1)
        comments = {}

        def prepare(source, issue, marker, body):
            self.assertEqual(issue["revision"], "b" * 64)
            return marker, body

        def send(source, prepared):
            marker, body = prepared
            if marker not in comments:
                comments[marker] = body
                raise PlatformError("Synthetic lost response", 502)
            self.assertEqual(comments[marker], body)
            return {"id": 221, "updated_at": "2026-12-09T10:01:00Z"}

        with (patch.object(github_issues, "prepare_status", side_effect=prepare),
              patch.object(github_issues, "send_status", side_effect=send) as outbound):
            self.assertTrue(self.poll_due())
            self.assertEqual(self.view()["status"], "retrying")
            self.restart()
            self.assertTrue(self.poll_due())
            self.assertEqual(outbound.call_count, 2)
            self.assertEqual(len(comments), 1)
            self.assertEqual(self.view()["writeback"]["id"], 221)
            self.assertEqual(self.view()["writeback"]["stage"], "confirmed")
            self.remote.update(body="# Acceptance\nNew external evidence", revision="c" * 64)
            self.assertTrue(self.poll_due())
            self.assertEqual(outbound.call_count, 2)
        self.assertEqual(self.view()["status"], "update_pending")
        workspace = self.app.view(self.actor)
        self.assertEqual(list(workspace["requirements"]), [identity])
        self.assertEqual(workspace["requirements"][identity]["revisions"][0]["source"],
                         "# Acceptance\nLatest offline revision")

    def test_revocation_finishes_during_preflight_and_invalidates_prepared_write(self):
        self.apply("subscribe_github_issue", **self.issue)
        self.assertTrue(self.poll_due())
        identity = self.apply("import_github_issue", **self.issue, revision="a" * 64)["requirement"]
        self.apply("confirm", requirement=identity, version=1)
        entered = Event()
        release = Event()

        def prepare(*_):
            entered.set()
            self.assertTrue(release.wait(10), "test did not release the paused network preparation")
            return object()

        with (patch.object(github_issues, "prepare_status", side_effect=prepare),
              patch.object(github_issues, "send_status") as outbound,
              ThreadPoolExecutor(max_workers=2) as executor):
            worker = executor.submit(self.poll_due)
            try:
                self.assertTrue(entered.wait(5))
                revoked = executor.submit(self.apply, "unsubscribe_github_issue", **self.issue).result(timeout=5)
                self.assertFalse(revoked["enabled"])
                self.assertEqual(revoked["generation"], 2)
            finally:
                release.set()
            self.assertTrue(worker.result(timeout=5))
            outbound.assert_not_called()
        self.assertEqual((self.view()["status"], self.view()["writeback"]), ("stopped", None))
