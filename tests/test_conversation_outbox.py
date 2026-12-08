import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rdplatform import conversation_forwarder, conversation_outbox


class ConversationOutboxTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.transcript = folder / "authorized.jsonl"
        self.folder = folder / "outbox"
        self.channel = "cab0d426-4351-4143-86dd-f852dea2d7b4"
        self.secret = "isolated-local-outbox-proof-key-only"
        self.participant = "source-side-participant"
        self.context = "selected assistant evidence"
        self.selection = "only the selected user evidence"
        self.raw = [
            {"type": "session_meta", "payload": {"id": self.channel}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                "content": [{"type": "output_text", "text": self.context}]}},
            {"type": "response_item", "payload": {"type": "reasoning", "summary": "private-unselected-chain"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "id": "u-1",
                "content": [{"type": "input_text", "text": self.selection}]}},
        ]
        self.write_transcript()
        env = patch.dict("os.environ", {"RD_QA_OUTBOX_SECRET": self.secret})
        env.start()
        self.addCleanup(env.stop)
        self.outbox = conversation_outbox.ConversationOutbox(self.folder)
        self.clock = 1000
        clock = patch("rdplatform.conversation_outbox.time", side_effect=lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)

    def write_transcript(self):
        self.transcript.write_text("\n".join(json.dumps(row) for row in self.raw) + "\n", encoding="utf-8")

    def enqueue(self, **changes):
        options = {"transcript": self.transcript, "channel": self.channel, "source": "local-dev", "run": "delivery-1",
                   "version": 1, "grant_revision": 2, "semantic_revision": 3, "reference": "check-1",
                   "user": (4, 0, len(self.selection)), "assistant": (2, 0, len(self.context)), "participant": self.participant,
                   "secret_env": "RD_QA_OUTBOX_SECRET", "port": 8789}
        return self.outbox.enqueue(**(options | changes))

    def tick(self, *replies):
        with patch.object(conversation_forwarder, "_send", side_effect=replies) as send:
            result = self.outbox.tick()
        return result, send.call_args_list

    def test_enqueue_is_idempotent_and_persists_no_excerpts_or_secrets(self):
        first = self.enqueue()
        self.assertEqual(first, self.enqueue())
        self.assertEqual((first["status"], first["attempts"], first["acknowledged"]), ("queued", 0, 0))
        self.assertEqual(self.outbox.status(first["message"]), first)
        with self.assertRaisesRegex(ValueError, "同一轮次"):
            self.enqueue(reference="check-2")
        for path in self.folder.glob("*.sqlite3*"):
            raw = path.read_bytes()
            for private in (self.secret, self.participant, self.context, self.selection, "private-unselected-chain"):
                self.assertNotIn(private.encode(), raw)

    def test_restarts_resume_partial_or_ambiguous_submissions(self):
        job = self.enqueue()
        interrupted = conversation_forwarder.RetryableSend("response_unconfirmed")
        status, sent = self.tick("observed", interrupted)
        self.assertEqual((status["status"], status["acknowledged"], status["attempts"]), ("retrying", 1, 1))
        user_packet, receipt_packet = [item.args[2] for item in sent]
        self.assertEqual((user_packet["role"], receipt_packet["role"]), ("user", "tool"))
        self.outbox = conversation_outbox.ConversationOutbox(self.folder)
        result, sent = self.tick()
        self.assertIsNone(result)
        self.assertFalse(sent)
        self.clock = status["next_attempt"]
        status, sent = self.tick("duplicate", interrupted)
        self.assertEqual((status["status"], status["acknowledged"], status["attempts"]), ("retrying", 2, 2))
        self.assertEqual(sent[0].args[2], receipt_packet)
        semantic = sent[1].args[2]
        self.assertEqual((semantic["message"], semantic["user_excerpt"], semantic["assistant_excerpt"]),
                         (job["message"], self.selection, self.context))
        self.clock = status["next_attempt"]
        self.outbox = conversation_outbox.ConversationOutbox(self.folder)
        status, sent = self.tick("duplicate")
        self.assertEqual((status["status"], status["acknowledged"], status["attempts"]), ("delivered", 3, 3))
        self.assertEqual([item.args[2] for item in sent], [semantic])
        self.assertTrue(sent[0].kwargs["verify_peer"])

    def test_changed_selection_and_explicit_rejection_are_terminal(self):
        self.enqueue()
        self.raw[3]["payload"]["content"][0]["text"] = "edited evidence with identical range"
        self.write_transcript()
        row, calls = self.tick()
        self.assertEqual((row["status"], row["reason"]), ("stopped", "selection_changed"))
        self.assertFalse(calls)

        self.raw[3]["payload"]["id"] = "u-2"
        self.write_transcript()
        self.enqueue()
        row, calls = self.tick(conversation_forwarder.RejectedSend("receiver_rejected"))
        self.assertEqual((row["status"], row["reason"], row["next_attempt"]), ("stopped", "receiver_rejected", None))
        self.assertEqual(len(calls), 1)
        self.clock += 1000
        self.assertEqual(self.tick(), (None, []))

    def test_authenticated_ignored_is_terminal_and_unknown_or_truncated_response_retries(self):
        conn = MagicMock()
        reply = conn.getresponse.return_value.__enter__.return_value
        reply.status = 202
        auth = patch.object(conversation_forwarder, "_authenticate_listener")
        connect = patch.object(conversation_forwarder, "HTTPConnection", return_value=conn)
        with auth as authenticate, connect:
            packet = {"action": "turn_fragment"}
            reply.read.return_value = b'{"status":"ignored"}'
            reply.length = len(reply.read.return_value)
            with self.assertRaises(conversation_forwarder.RejectedSend):
                conversation_forwarder._send(8789, "local-dev", packet, self.secret, verify_peer=True)
            reply.read.return_value = b'{"status":"unknown"}'
            with self.assertRaises(conversation_forwarder.RetryableSend):
                conversation_forwarder._send(8789, "local-dev", packet, self.secret, verify_peer=True)
            reply.read.return_value = b'{"status":"observed"}'
            reply.length = len(reply.read.return_value) + 3
            with self.assertRaises(conversation_forwarder.RetryableSend):
                conversation_forwarder._send(8789, "local-dev", packet, self.secret, verify_peer=True)
            self.assertEqual(authenticate.call_count, 3)
