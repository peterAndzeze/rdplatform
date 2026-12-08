import json
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rdplatform import access, maintenance
from rdplatform.domain import Actor, project, revision, seed
from rdplatform.platform import Platform


class ConversationMeasurementTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.platform = Platform(directory, tracked_repos={})
        self.owner = Actor("Fixture owner", "test-workspace", "owner", "owner")
        self.member = Actor("Fixture member", self.owner.workspace, "viewer", "member")
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.member))
        self.run_key = "req-measurement-v1"
        self.project_id = "P-MEASUREMENT"
        self.state = seed(self.owner.workspace)
        self.state["projects"][self.project_id] = project("Fixture", "existing", ["repo"], self.project_id)
        self.state["requirements"]["REQ-MEASUREMENT"] = {
            "id": "REQ-MEASUREMENT", "project": self.project_id, "active": 1, "title": "Fixture",
            "sample": False, "revisions": [revision(1, "Fixture scope", status="confirmed")],
        }
        self.state["runs"][self.run_key] = {
            "key": self.run_key, "requirement": "REQ-MEASUREMENT", "kind": "tracked",
            "version": 1, "status": "tracked_failed", "tasks": [{"repo": "repo", "status": "failed"}],
        }
        source = "fixture-session"
        self.platform.conversation_sources = {source: {
            "workspace": self.owner.workspace, "project": self.project_id, "kind": "session",
            "channel": "one-session", "secret_env": "CONVERSATION_MEASUREMENT_FIXTURE",
        }}
        self.save()
        self.platform.apply(self.owner, "set_conversation_source",
                            {"project": self.project_id, "source": source, "revision": 0, "enabled": True})
        self.platform.apply(self.owner, "set_conversation_semantic_policy", {
            "project": self.project_id, "source": source, "revision": 0, "grant_revision": 1, "enabled": True,
        })
        with self.platform.store.transaction(write=False) as db:
            self.state = self.platform.store.load(db, self.owner.workspace)
        self.inbox = self.state.setdefault("conversation_turns", {}).setdefault(self.project_id, {}).setdefault(source, {})
        self.enterContext(patch("rdplatform.conversation_turns.time", return_value=1000))

    def save(self):
        with self.platform.store.transaction() as db:
            self.platform.store.save(db, self.owner.workspace, self.state)

    def turn(self, *, status="awaiting_semantics", category=None, analysis=None, grant_revision=1, run=None):
        number = len(self.inbox) + 1
        key = f"turn-{number}"
        row = {"run": run or self.run_key, "status": status, "grant_revision": grant_revision,
               "at": f"2026-12-{1 + number // 24:02d}T{number % 24:02d}:00:00Z", "parts": {}, "count": 2}
        if analysis:
            row["semantic_analysis"] = {"revision": 1, "digest": "secret-fixture-digest", **analysis}
        if category:
            row["signal"] = category
            row["semantic_analysis"] = {"status": "finished", "revision": 1, "digest": "secret-fixture-digest",
                                        "suggestion": {"category": category, "method": "local_model"}}
        self.inbox[key] = row
        return key

    def run_view(self, actor=None):
        return self.platform.view(actor or self.owner)["runs"][self.run_key]

    def test_finished_labels_and_work_states_are_counted_beyond_the_visible_rows(self):
        first = self.turn(status="evidence_only", category="neutral")
        for _ in range(30):
            self.turn(status="evidence_only", category="neutral")
        self.turn(status="awaiting_repeat", category="progress")
        self.turn(status="candidate", category="correction")
        self.turn(status="evidence_only", category="context")
        self.turn(status="collecting")
        self.turn()
        self.turn(analysis={"status": "running", "until": 1010})
        self.turn(analysis={"status": "running", "until": 1000})
        self.turn(analysis={"status": "retry"})
        self.turn(status="evidence_only")
        self.turn(status="withdrawn", category="correction")
        self.turn(status="evidence_only", category="progress", grant_revision=0)
        discarded = self.turn(analysis={"status": "discarded"})
        self.turn(status="evidence_only", category="correction", run="another-delivery")
        self.save()

        run = self.run_view()
        summary = run["conversation_turn_summary"]
        self.assertEqual(summary, {
            "total": 43,
            "classified": {"correction": 1, "context": 1, "progress": 1, "neutral": 31},
            "collecting": 1, "awaiting_analysis": 1, "running": 1, "retry": 2,
            "structured": 1, "inactive": 3,
        })
        rows = run["conversation_turns"]
        self.assertEqual(len(rows), 30)
        self.assertNotIn(first, {row["id"] for row in rows})
        self.assertEqual(next(row["status"] for row in rows if row["id"] == discarded), "stale")
        self.assertEqual(set(rows[0]), {"id", "source", "at", "status", "signal", "semantic", "received", "expected", "event"})
        self.assertNotIn("secret-fixture-digest", json.dumps(run))
        self.assertNotIn("conversation_review", run.get("improvement", {}))

    def test_summary_requires_test_and_repository_read_and_hides_revoked_classifications(self):
        finished = self.turn(status="evidence_only", category="progress")
        self.turn()
        grants = access.matrix(self.state)["grants"].setdefault(self.project_id, {}).setdefault("member", {})
        grant = {"repos": ["repo"], "write_repos": [], "environments": {}}
        grants[self.member.identity] = grant
        self.save()
        self.assertNotIn("conversation_turn_summary", self.run_view(self.member))
        self.assertNotIn("conversation_turns", self.run_view(self.member))

        grant["environments"]["test"] = ["read"]
        self.save()
        self.assertEqual(self.run_view(self.member)["conversation_turn_summary"]["classified"]["progress"], 1)
        grant["repos"] = []
        self.save()
        self.assertNotIn(self.run_key, self.platform.view(self.member)["runs"])

        self.platform.apply(self.owner, "set_conversation_semantic_policy", {
            "project": self.project_id, "source": "fixture-session", "revision": 1, "grant_revision": 1,
            "enabled": False,
        })
        after = self.run_view()["conversation_turn_summary"]
        self.assertEqual((after["classified"]["progress"], after["inactive"]), (0, 1))
        self.assertEqual((after["awaiting_analysis"], after["structured"]), (0, 1))
        self.assertIsNone(next(row["semantic"] for row in self.run_view()["conversation_turns"] if row["id"] == finished))
