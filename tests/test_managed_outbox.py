"""Exercise service-managed delivery using synthetic selections and an isolated database."""

import json
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import conversation_events, conversation_forwarder, conversation_outbox, project_auto, server, supervisor_lock
from rdplatform.domain import Actor, seed
from rdplatform.store import Store


class ManagedSenderTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.queue = root / "outbox"
        self.enterContext(patch.dict(os.environ, {
            "AI_RD_CONVERSATION_OUTBOX": str(self.queue),
            "MANAGED_SENDER_KEY": "synthetic-key-only-for-sender-tests",
            "OTHER_SENDER_KEY": "unrelated-key-only-for-sender-tests",
        }))
        self.scope = {"workspace": "w", "project": "p", "kind": "session", "channel": "selected",
                      "secret_env": "MANAGED_SENDER_KEY"}
        self.platform = SimpleNamespace(store=Store(root / "service.db"), conversation_sources={"local": self.scope})
        self.owner = Actor("Fixture", "w", "owner")
        state = seed("w")
        state["requirements"]["req"] = {"project": "p", "active": 1}
        state["runs"]["delivery"] = {"key": "delivery", "kind": "tracked", "version": 1, "requirement": "req", "status": "tracked_failed"}
        conversation_events.set_policy(state, self.owner, dict(project="p", source="local", revision=0, enabled=True),
                                       self.platform.conversation_sources)
        conversation_events.set_semantic_policy(state, self.owner, dict(project="p", source="local", revision=0,
                                                 enabled=True, grant_revision=1), self.platform.conversation_sources)
        with self.platform.store.transaction() as db:
            self.platform.store.save(db, "w", state)
        self.send = self.enterContext(patch.object(conversation_forwarder, "_send", return_value="observed"))
        self.clock = 1000
        self.enterContext(patch.object(conversation_outbox, "time", side_effect=lambda: self.clock))

    def worker(self):
        return conversation_outbox.ManagedSender.configured(self.platform, 8789)

    def enqueue(self, label="one", **changes):
        transcript = self.queue.parent / (label + ".jsonl")
        rows = [{"type": "session_meta", "payload": {"id": changes.get("channel", "selected")}},
                {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "示例答复"}]}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "id": label,
                    "content": [{"type": "input_text", "text": "收到记录"}]}}]
        transcript.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        args = dict(transcript=transcript, secret_env="MANAGED_SENDER_KEY", port=8789, source="local",
                    channel="selected", run="delivery", version=1, grant_revision=1, semantic_revision=1,
                    reference="check", user=(3, 0, 4), assistant=(2, 0, 4))
        return conversation_outbox.ConversationOutbox(self.queue).enqueue(**(args | changes))

    def revoke(self):
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, "w")
            conversation_events.set_semantic_policy(state, self.owner, dict(project="p", source="local", revision=1,
                                                     enabled=False, grant_revision=1), self.platform.conversation_sources)
            self.platform.store.save(db, "w", state)

    def test_disabled_by_default_or_without_a_session(self):
        with patch.dict(os.environ, {"AI_RD_CONVERSATION_OUTBOX": ""}):
            self.assertIsNone(self.worker())
        self.scope["kind"] = "group"
        self.assertIsNone(self.worker())
        self.assertFalse(self.queue.exists())

    def test_restricted_to_configured_port_alias_channel_and_secret_env(self):
        worker = self.worker()
        others = [self.enqueue("port", port=8788), self.enqueue("alias", source="other"),
                  self.enqueue("channel", channel="foreign"), self.enqueue("key", secret_env="OTHER_SENDER_KEY")]
        target = self.enqueue()
        with patch.object(conversation_forwarder, "_prepare", wraps=conversation_forwarder._prepare) as read:
            self.assertEqual(worker.tick()["message"], target["message"])
            self.assertIsNone(worker.tick())
            self.assertEqual(read.call_count, 1)
        self.assertEqual(worker.outbox.status()[:4], others)
        self.assertEqual(worker.outbox.status(target["message"])["status"], "delivered")
        self.assertEqual(self.send.call_count, 3)
        for call in self.send.call_args_list:
            self.assertEqual(call.args[:2], (worker.port, "local"))
            self.assertTrue(call.kwargs["verify_peer"])

    def test_restart_continues_after_last_confirmed_fragment(self):
        self.enqueue()
        self.send.side_effect = ["observed", conversation_forwarder.RetryableSend("connection_unconfirmed"),
                                 "duplicate", "observed"]
        row = self.worker().tick()
        self.assertEqual((row["status"], row["acknowledged"]), ("retrying", 1))
        worker = self.worker()
        self.assertIsNone(worker.tick())
        self.clock = row["next_attempt"]
        finished = worker.tick()
        self.assertEqual((finished["status"], finished["attempts"], finished["acknowledged"]), ("delivered", 2, 3))
        self.assertEqual(self.send.call_args_list[1], self.send.call_args_list[2])
        self.assertIsNone(self.worker().tick())

    def test_revoked_delivery_does_not_even_reopen_the_transcript(self):
        self.enqueue()
        self.revoke()
        with patch.object(conversation_forwarder, "_prepare") as read:
            row = self.worker().tick()
        read.assert_not_called()
        self.send.assert_not_called()
        self.assertEqual((row["status"], row["reason"]), ("stopped", "receiver_rejected"))

    def test_revoke_after_first_packet_blocks_remaining_packets(self):
        self.enqueue()
        self.send.side_effect = lambda *a, **kw: self.revoke() or "observed"
        row = self.worker().tick()
        self.assertEqual((row["status"], row["acknowledged"]), ("stopped", 1))
        self.assertEqual(self.send.call_count, 1)
        self.assertNotIn("user_excerpt", self.send.call_args.args[2])

    def test_concurrent_cli_and_service_wait_for_existing_sender(self):
        row = self.enqueue()
        worker = self.worker()
        with supervisor_lock.claim(self.queue / ".sender"):
            self.assertIsNone(worker.tick())
            self.assertIsNone(worker.outbox.tick())
        self.assertEqual(worker.outbox.status(row["message"]), row)
        self.assertEqual(worker.tick()["status"], "delivered")

    def test_stop_between_packets_keeps_progress_for_next_start(self):
        self.enqueue()
        stopped = threading.Event()
        self.send.side_effect = lambda *a, **kw: stopped.set() or "observed"
        worker = self.worker()
        worker.serve(stopped)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(worker.outbox.status()[0]["acknowledged"], 1)
        self.send.side_effect = None
        self.assertEqual(self.worker().tick()["status"], "delivered")
        self.assertEqual(self.send.call_count, 3)

    def test_invalid_source_does_not_block_other_selections(self):
        bad = self.enqueue("bad")
        good = self.enqueue("good")
        worker = self.worker()
        path = self.queue.parent / "bad.jsonl"
        path.rename(path.with_suffix(".moved"))
        try:
            path.symlink_to(path.with_suffix(".moved"))
        except OSError:
            self.skipTest("Symbolic links not supported")
        with patch.object(conversation_forwarder, "_prepare") as read:
            row = worker.tick()
        read.assert_not_called()
        self.assertEqual((row["message"], row["status"]), (bad["message"], "stopped"))
        self.assertEqual(worker.tick()["message"], good["message"])
        self.assertEqual(self.send.call_count, 3)

    def test_invalid_coordinates_do_not_starve_later_jobs(self):
        bad = self.enqueue("bad")
        good = self.enqueue("good")
        worker = self.worker()
        with worker.outbox._transaction() as db:
            raw = db.execute("SELECT job FROM outbox WHERE message=?", (bad["message"],)).fetchone()[0]
            job = json.loads(raw)
            del job["selection"]["assistant"]
            db.execute("UPDATE outbox SET job=? WHERE message=?", (json.dumps(job), bad["message"]))
        self.assertEqual(worker.tick()["status"], "stopped")
        self.assertEqual(worker.tick()["message"], good["message"])
        self.assertEqual(self.send.call_count, 3)

    def test_server_uses_bound_port_and_stops_before_shutdown(self):
        self.enqueue()
        started = threading.Event()
        ended = threading.Event()
        args = SimpleNamespace(precheck_evaluation=False, data_dir=self.queue.parent, dispatch_workers=2,
                               dispatch_executor=None, scenario=False, no_demo_login=True, dispatch_mode="thread", port=0)
        def receive(*args, **kwargs):
            started.set()
            return "observed"

        self.send.side_effect = receive
        self.platform.project_coordinator = project_auto.Coordinator(self.platform)
        configure = self.enterContext(patch.object(self.platform.project_coordinator, "configure",
                                                   wraps=self.platform.project_coordinator.configure))
        self.enterContext(patch.dict(os.environ, {"AI_RD_PROJECT_PROBES_JSON": "[]"}))
        with patch.object(server, "Platform", return_value=self.platform), patch.object(server, "build_server") as build, \
                patch.object(server, "_configured_actors", return_value={}), patch("builtins.print"):
            bound = build.return_value.__enter__.return_value
            bound.server_port = 8789
            def serving():
                configure.assert_called_once_with("[]")
                self.assertTrue(started.wait(2))
                self.assertEqual(self.platform.conversation_sender.port, 8789)
            bound.serve_forever.side_effect = serving
            for key in ("dispatch", "test_deployments", "alerts", "preproduction", "release_evolution",
                        "repair_exploration", "precheck_exploration", "pr_review_automation",
                        "github_subscriptions", "issue_workflow"):
                setattr(self.platform, key, SimpleNamespace(serve=lambda stopped: stopped.wait(3), close_clients=ended.set))
            server._run(args)
        self.assertTrue(ended.is_set())
        with supervisor_lock.claim(self.queue / ".sender"):
            self.assertTrue(started.is_set())
