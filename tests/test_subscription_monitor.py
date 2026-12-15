import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import conversation_events, conversation_forwarder, conversation_outbox
from tests import test_conversation_outbox as fixtures


class SubscriptionMonitorTests(unittest.TestCase):
    setUp = fixtures.ConversationOutboxTests.setUp
    write_transcript = fixtures.ConversationOutboxTests.write_transcript
    enqueue = fixtures.ConversationOutboxTests.enqueue
    tick = fixtures.ConversationOutboxTests.tick

    def project(self, *, owner=True, port=8789, revision=3, enabled=True, managed=True, project="billing"):
        from rdplatform import subscription_monitor
        source = {"workspace": "demo", "project": "billing", "kind": "session", "channel": self.channel,
                  "secret_env": "RD_QA_OUTBOX_SECRET"}
        grant = {"enabled": enabled, "revision": 2, "semantic_enabled": True, "semantic_revision": revision,
                 "binding": conversation_events._digest(source)}
        state = {"workspace": "demo", "conversation_grants": {"billing": {"local-dev": grant}}}
        run = {"key": "delivery-1", "version": 1}
        sender = SimpleNamespace(outbox=self.outbox, port=port) if managed else None
        return subscription_monitor.conversation(state, project, run, {"local-dev": source}, sender, owner,
                                                {"total": 10, "classified": {"neutral": 7, "progress": 1}})

    def test_isolated_scope_and_minimal_public_history(self):
        self.enqueue()
        self.enqueue(run="other")
        self.assertEqual(self.project()["queued"], 1)
        self.assertEqual(self.project(port=9876)["queued"], 0)
        self.assertEqual(self.project(revision=4)["queued"], 0)
        self.assertEqual(self.project(enabled=False)["queued"], 0)
        self.assertIsNone(self.project(owner=False))
        self.assertIsNone(self.project(project="finance"))
        self.assertFalse(self.project(managed=False)["managed"])
        with patch.dict("os.environ", {"RD_QA_OUTBOX_SECRET": "a" * 35}):
            self.assertEqual(self.project()["queued"], 0)
        self.assertEqual(self.project()["classified"], 8)
        self.assertEqual(self.project()["received"], 10)
        self.assertEqual(set(self.project()["history"][0]), {"at", "status", "acknowledged", "attempts"})
        for bit in (self.context, self.selection, "secret_env", self.channel, str(self.folder), "local-dev", self.secret):
            self.assertNotIn(bit, json.dumps(self.project()))

    def test_partial_ack_and_retry_survive_sender_restart_without_duplicate_counts(self):
        job = self.enqueue()
        self.enqueue()
        self.tick("observed", conversation_forwarder.RetryableSend("connection_unconfirmed"))
        progress = self.project()
        self.assertEqual((progress["queued"], progress["retrying"], progress["recovered"]), (0, 1, 0))
        self.assertEqual(progress["history"][0]["acknowledged"], 1)
        self.clock = progress["next_attempt"]
        self.outbox = conversation_outbox.ConversationOutbox(self.folder)
        self.tick("duplicate", "accepted")
        self.enqueue()
        finished = self.project()
        self.assertEqual((finished["delivered"], finished["recovered"], finished["retrying"]), (1, 1, 0))
        self.assertIsNone(finished["next_attempt"])
        self.assertEqual(finished["history"][0]["acknowledged"], 3)
        with self.outbox._transaction(write=False) as db:
            self.assertIsNone(db.execute("SELECT job FROM outbox WHERE message=?", (job["message"],)).fetchone()[0])

    def test_changed_authority_and_unavailable_queue_are_not_delivery_success(self):
        self.enqueue()
        self.tick(conversation_forwarder.RejectedSend("receiver_rejected"))
        self.assertEqual(self.project()["stopped"], 1)
        self.assertEqual(self.project()["delivered"], 0)
        with patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("busy")):
            self.assertFalse(self.project()["available"])

    def test_legacy_queue_does_not_read_secret_until_sender_checks_selection(self):
        self.enqueue()
        with self.outbox._transaction() as db:
            db.execute("DROP TRIGGER IF EXISTS update_outbox_monitor")
            db.execute("DROP TABLE outbox_monitor")
        with patch("rdplatform.subscription_monitor.os.environ.get", side_effect=AssertionError("read unverified env")):
            self.outbox = conversation_outbox.ConversationOutbox(self.folder)
        self.assertEqual(self.project()["queued"], 0)
        self.tick("observed", "observed", "accepted")
        self.assertEqual(self.project()["delivered"], 1)

    def test_summary_not_limited_to_eight_most_recent_turns(self):
        for index in range(11):
            self.raw[3]["payload"]["id"] = f"u-{index}"
            self.write_transcript()
            self.enqueue()
        self.assertEqual(self.project()["queued"], 11)
        self.assertEqual(len(self.project()["history"]), 8)
