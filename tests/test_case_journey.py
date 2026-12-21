import tempfile
import unittest

from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.workspace_cleanup import cleanup_workspace


class CaseJourneyTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, self.directory)
        self.platform = Platform(self.directory.name, tracked_repos={})
        self.actor = Actor("Owner", "store-demo", "owner")

    def apply(self, action, **values):
        return self.platform.apply(self.actor, action, values)

    def start(self):
        self.apply("start_delivery", requirement="REQ-042", version=1)
        self.apply("demo_revision")
        self.apply("confirm", requirement="REQ-042", version=2)
        self.apply("start_delivery", requirement="REQ-042", version=2)
        return "req-042-v2"

    def test_preview_resumes_original_commit_in_fresh_a_window(self):
        key = self.start()
        run = self.apply("run_model", run=key)
        with self.assertRaises(PlatformError) as denied:
            self.apply("handoff", run=key, model="outside-adapter")
        self.assertEqual(403, denied.exception.status)
        preview = self.apply("preview_case_context", run=key, model="A", used_window=95)
        self.assertLessEqual(preview["characters"], preview["budget"])
        self.assertTrue(preview["excluded"])
        self.assertIn(run["checkpoint"]["commit"], preview["summary"])
        resumed = self.apply("handoff", run=key, model="A", used_window=95)
        self.assertEqual("A", resumed["model_history"][-1]["model"])
        self.assertEqual(run["checkpoint"]["commit"], resumed["tasks"][2]["verification"]["commit"])

    def test_trial_and_release_history_share_frozen_evidence(self):
        key = self.start()
        self.apply("run_model", run=key)
        self.apply("handoff", run=key)
        trial = self.apply("preview_case", run=key, case="AC-03")
        self.assertTrue(trial["result"]["passed"])
        self.assertFalse(self.platform.view(self.actor)["runs"][key]["tests"])
        tested = self.apply("validate", run=key)
        self.assertEqual(tested["test_commits"], trial["commits"])
        failure = self.apply("deploy", run=key)["release"]
        self.assertFalse(failure["flag_open"])
        self.assertEqual("failed", failure["history"][-1]["services"]["promotion-service"]["state"])
        recovered = self.apply("retry_release", run=key)["release"]
        self.assertTrue(recovered["flag_open"])
        self.assertEqual(["deploying", "partial", "verified"], [item["status"] for item in recovered["history"]])
        self.assertTrue(all(case["passed"] for case in recovered["history"][-1]["verification"]))

    def test_partial_release_from_previous_version_keeps_its_failure_receipt(self):
        key = self.start()
        for action in ("run_model", "handoff", "validate", "deploy"):
            self.apply(action, run=key)
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            release = state["runs"][key]["release"]
            for field in ("history", "id", "commits", "environment"):
                del release[field]
            self.platform.store.save(db, self.actor.workspace, state)

        history = self.apply("retry_release", run=key)["release"]["history"]
        self.assertEqual(["partial", "verified"], [event["status"] for event in history])
        self.assertEqual(history[0]["services"]["promotion-service"]["state"], "failed")
        self.assertIsNone(history[0]["at"])

    def test_project_policy_auto_promotes_only_the_selected_project(self):
        project = self.apply("create_project", name="其它项目", mode="existing", repos="ledger")
        self.apply("set_policy", project="P-01", auto_promote=True)
        key = self.start()
        for action in ("run_model", "handoff", "validate", "evaluate_skill"):
            self.apply(action, run=key)
        view = self.platform.view(self.actor)
        self.assertEqual(view["evolution"]["status"], "active")
        self.assertTrue(view["skill_policies"]["P-01"])
        self.assertFalse(view["skill_policies"][project["id"]])
