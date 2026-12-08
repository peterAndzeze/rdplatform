import json
import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from rdplatform import conversation_semantics, improvement_events, maintenance
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.platform import Platform


class ConversationSemanticReceiverTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"TEST_CONVERSATION_RECEIVER_KEY": "isolated-receiver-signature-for-tests"}))
        self.owner = Actor("Fixture owner", "test-workspace", "owner", "receiver-owner")
        self.platform = Platform(self.directory, tracked_repos={})
        maintenance.register_bootstrap(self.platform.store, (self.owner,))
        self.platform.conversation_sources = {"receiver-test": {
            "workspace": self.owner.workspace, "project": "project", "kind": "session",
            "channel": "fixture-session", "secret_env": "TEST_CONVERSATION_RECEIVER_KEY",
        }}
        self.platform.models["local-qwen"] = {
            "id": "local-qwen", "model": "Fixture Qwen", "provider": "local", "runtime": "managed-qwen",
            "base_url": "http://127.0.0.1:8795/v1", "workspaces": [self.owner.workspace],
        }
        self.run = {"key": "req-fixture-v1", "requirement": "REQ-FIXTURE", "kind": "tracked",
                    "version": 1, "status": "tracked_failed", "tasks": [{"repo": "repo"}]}
        self.clock = 1000
        self.enterContext(patch.object(conversation_semantics, "time", side_effect=lambda: self.clock))
        state = seed(self.owner.workspace)
        state["projects"]["project"] = project("Fixture", "existing", ["repo"], "project")
        state["requirements"]["REQ-FIXTURE"] = {"project": "project", "active": 1}
        state["runs"][self.run["key"]] = self.run
        self.anchors = []
        for index in range(3):
            key = ("diagnosis", index)
            improvement_events._insert(state, self.run, "local_validation", key, "diagnosis", "repo", {})
            self.anchors.append(improvement_events._id("local_validation", key))
        with self.platform.store.transaction() as db:
            self.platform.store.save(db, self.owner.workspace, state)
        self.platform.apply(self.owner, "set_conversation_source",
                            {"project": "project", "source": "receiver-test", "revision": 0, "enabled": True})
        self.set_semantic_policy(enabled=True, revision=0)

    def set_semantic_policy(self, *, enabled, revision):
        self.platform.apply(self.owner, "set_conversation_semantic_policy", {
            "project": "project", "source": "receiver-test", "revision": revision, "grant_revision": 1,
            "enabled": enabled,
        })

    def set_blockers(self, *open_anchors):
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            board = improvement_events._board(state, self.run)
            for anchor in self.anchors:
                board["events"][anchor]["state"] = "open" if anchor in open_anchors else "done"
            self.platform.store.save(db, self.owner.workspace, state)

    def emit(self, payload):
        return self.platform.receive_conversation_event("receiver-test", payload)

    def request(self, user_excerpt="收到，本轮状态已同步。"):
        base = {"source": "receiver-test", "channel": "fixture-session", "run": self.run["key"],
                "version": 1, "grant_revision": 1, "message": str(uuid4())}
        fragment = base | {"action": "turn_fragment", "count": 4}
        self.assertEqual(self.emit(fragment | {"index": 0, "role": "user", "signal": "unclassified"}), "observed")
        for index, anchor in enumerate(self.anchors, 1):
            self.assertEqual(self.emit(fragment | {"index": index, "role": "tool", "reference": anchor}), "observed")
        return base | {"action": "analyze_turn_semantics", "semantic_revision": 1,
                       "user_excerpt": user_excerpt, "assistant_excerpt": "已登记检查回执。"}

    def analysis(self, message):
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
        turn = state["conversation_turns"]["project"]["receiver-test"][message["message"]]
        return turn["semantic_analysis"]

    @staticmethod
    def answer(category, segment):
        return {"choices": [{"message": {"content": json.dumps({"category": category, "segment": segment})}}]}

    def reply_with(self, change=lambda: None):
        def provider(model, request, *, authorize, timeout):
            with authorize():
                self.assertEqual(model["runtime"], "managed-qwen")
            change()
            return self.answer("neutral", 0)

        return provider

    def test_open_diagnosis_changes_retry_same_payload_without_leaving_the_source_busy(self):
        first, second, third = self.anchors
        cases = [
            ((), (first,)),
            ((first, second), (first, third)),
            ((first, second), (first,)),
            ((first,), ()),
        ]
        for before, after in cases:
            with self.subTest(before=before, after=after):
                self.set_blockers(*before)
                message = self.request()
                with patch("rdplatform.model_transport.chat", side_effect=self.reply_with(lambda: self.set_blockers(*after))):
                    with self.assertRaises(PlatformError) as retry:
                        self.emit(message)
                self.assertEqual(retry.exception.status, 503)
                retained = self.analysis(message)
                self.assertEqual(retained["status"], "retry")
                self.assertNotIn("until", retained)
                self.assertNotIn("suggestion", retained)
                with patch("rdplatform.model_transport.chat", side_effect=self.reply_with()) as provider:
                    self.assertEqual(self.emit(message | {"user_excerpt": "替换内容不能覆盖此回执。"}), "ignored")
                    provider.assert_not_called()
                    self.assertEqual(self.emit(message), "observed")
                    self.assertEqual(self.emit(message), "duplicate")
                    provider.assert_called_once()
                self.assertEqual(self.analysis(message)["digest"], retained["digest"])

    def test_diagnosis_changes_cannot_authorize_the_second_model_send(self):
        self.set_blockers(self.anchors[0])
        message = self.request("这次联调仍未通过，请接着处理原失败。")
        sent = []

        def provider(model, request, *, authorize, timeout):
            with authorize():
                sent.append(request["response_format"]["json_schema"]["name"])
            self.set_blockers()
            return self.answer("progress", 1)

        with patch("rdplatform.model_transport.chat", side_effect=provider):
            with self.assertRaises(PlatformError) as retry:
                self.emit(message)
        self.assertEqual(retry.exception.status, 503)
        self.assertEqual(sent, ["conversation_friction"])
        self.assertEqual(self.analysis(message)["status"], "retry")

    def test_withdrawal_never_creates_a_candidate_or_blocks_an_unrelated_turn(self):
        message = self.request()
        withdrawal = {key: message[key] for key in ("source", "channel", "run", "version", "grant_revision", "message")}
        following = self.request()
        with patch("rdplatform.model_transport.chat", side_effect=self.reply_with(
                lambda: self.emit(withdrawal | {"action": "turn_withdrawn"}))):
            self.assertEqual(self.emit(message), "ignored")
        discarded = self.analysis(message)
        self.assertEqual(discarded["status"], "discarded")
        self.assertNotIn("until", discarded)
        with patch("rdplatform.model_transport.chat", side_effect=self.reply_with()) as provider:
            self.assertEqual(self.emit(message), "ignored")
            provider.assert_not_called()
            self.assertEqual(self.emit(following), "observed")

    def test_revocation_is_terminal_for_that_semantic_generation(self):
        message = self.request()
        with patch("rdplatform.model_transport.chat", side_effect=self.reply_with(
                lambda: self.set_semantic_policy(enabled=False, revision=1))):
            self.assertEqual(self.emit(message), "ignored")
        self.assertEqual(self.analysis(message)["status"], "discarded")
        self.set_semantic_policy(enabled=True, revision=2)
        with patch("rdplatform.model_transport.chat", side_effect=self.reply_with()) as provider:
            self.assertEqual(self.emit(message), "ignored")
            self.assertEqual(self.emit(message | {"semantic_revision": 3}), "ignored")
            provider.assert_not_called()

    def test_expired_response_acknowledges_completed_replacement_as_duplicate(self):
        message = self.request()
        replacement = None

        def take_over_and_complete():
            nonlocal replacement
            self.clock += conversation_semantics.LEASE_SECONDS + 1
            with patch("rdplatform.model_transport.chat", side_effect=self.reply_with()):
                self.assertEqual(self.emit(message), "observed")
            replacement = self.analysis(message)

        with patch("rdplatform.model_transport.chat", side_effect=self.reply_with(take_over_and_complete)):
            self.assertEqual(self.emit(message), "duplicate")
        self.assertEqual(self.analysis(message), replacement)
        self.assertEqual(self.emit(message), "duplicate")

    def test_expired_response_keeps_unconfirmed_replacement_retryable(self):
        for status in ("running", "retry"):
            with self.subTest(status=status):
                self.clock += conversation_semantics.LEASE_SECONDS
                message = self.request()
                replacement = None

                def take_over():
                    nonlocal replacement
                    self.clock += conversation_semantics.LEASE_SECONDS + 1
                    if status == "running":
                        with patch("rdplatform.model_transport.chat", side_effect=KeyboardInterrupt):
                            with self.assertRaises(KeyboardInterrupt):
                                self.emit(message)
                    else:
                        with patch("rdplatform.model_transport.chat", return_value={"choices": []}):
                            with self.assertRaises(PlatformError) as retry:
                                self.emit(message)
                        self.assertEqual(retry.exception.status, 503)
                    replacement = self.analysis(message)

                with patch("rdplatform.model_transport.chat", side_effect=self.reply_with(take_over)):
                    with self.assertRaises(PlatformError) as busy:
                        self.emit(message)
                self.assertEqual(busy.exception.status, 503)
                self.assertEqual(replacement["status"], status)
                self.assertEqual(self.analysis(message), replacement)
                self.clock = max(self.clock, replacement.get("until", 0))
                with patch("rdplatform.model_transport.chat", side_effect=self.reply_with()) as provider:
                    self.assertEqual(self.emit(message), "observed")
                    self.assertEqual(self.emit(message), "duplicate")
                    provider.assert_called_once()

    def test_reopened_receiver_can_retry_an_interrupted_lease_after_its_deadline(self):
        message = self.request()
        with patch("rdplatform.model_transport.chat", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.emit(message)
        interrupted = self.analysis(message)
        self.assertEqual(interrupted["status"], "running")

        previous = self.platform
        with patch.dict(os.environ, {"AI_RD_CONVERSATION_SOURCES_JSON": json.dumps(previous.conversation_sources)}):
            self.platform = Platform(self.directory, tracked_repos={})
        self.platform.models = previous.models
        with patch("rdplatform.model_transport.chat", side_effect=self.reply_with()) as provider:
            with self.assertRaises(PlatformError) as busy:
                self.emit(message)
            self.assertEqual(busy.exception.status, 503)
            provider.assert_not_called()
            self.clock = interrupted["until"]
            self.assertEqual(self.emit(message), "observed")
            self.assertEqual(self.emit(message), "duplicate")
            provider.assert_called_once()
        self.assertEqual(self.analysis(message)["digest"], interrupted["digest"])
