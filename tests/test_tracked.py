import os
import subprocess
import sys
import tempfile
import json
import unittest
import hmac
from hashlib import sha256
from pathlib import Path
from threading import Thread
from time import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from rdplatform import access, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.server import build_server
from rdplatform.tracked import RepoBinding
from rdplatform.workflow import LEASE_SECONDS


class TrackedDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.repo = root / "code"
        self.repo.mkdir()
        GitWorkspace.git(self.repo, "init", "--initial-branch=main")
        (self.repo / ".gitignore").write_text("local-cache\n")
        GitWorkspace.git(self.repo, "add", ".gitignore")
        self.base = self.commit("import sys\nsys.exit(1)\n")
        self.system = Platform(root / "state", tracked_repos={
            ("development", "project-local"): RepoBinding(self.repo, (sys.executable, "-B", "check.py")),
        })
        self.actor = Actor("Owner", "development", "owner")
        project = self.op("create_project", name="平台工程", mode="existing", repos="project-local")
        self.project = project["id"]
        req = self.op("create_requirement", project=project["id"], title="真实 Git 交付", source="# 验收\n执行固定测试")
        self.requirement = req["id"]
        self.op("confirm", requirement=self.requirement, version=1)
        self.run = self.op("start_delivery", requirement=self.requirement, version=1)["key"]

    def commit(self, source):
        (self.repo / "check.py").write_text(source)
        GitWorkspace.git(self.repo, "add", "check.py")
        GitWorkspace.git(self.repo, "commit", "-m", "Update project check")
        return GitWorkspace.git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def op(self, action, **payload):
        return self.system.apply(self.actor, action, payload)

    def grant_repository(self, *actors):
        maintenance.register_bootstrap(self.system.store, (self.actor, *actors))
        for actor in actors:
            self.op("set_access_grant", project=self.project, kind="member", subject=actor.identity,
                    repos=["project-local"], environments={"test": ["read"]})

    def test_real_validation_runs_committed_code_and_tracks_receipts(self):
        broken = self.commit("import sys\nprint('broken'); sys.exit(1)\n")
        tracked = self.op("tracked_commit", run=self.run, repo="project-local", commit=broken)
        self.assertEqual(tracked["tasks"][0]["base"], self.base)
        self.assertIn("check.py", tracked["tasks"][0]["change"]["files"])
        result = self.op("tracked_validate", run=self.run)
        self.assertEqual(result["status"], "tracked_failed")
        self.assertEqual(result["validation"][0]["commit"], broken)
        self.assertIn("broken", result["validation"][0]["output"])

        passed = self.commit("print('verified expected output')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=passed)
        result = self.op("tracked_validate", run=self.run)
        self.assertEqual(result["status"], "tracked_verified")
        self.assertEqual(result["validation"][0]["commit"], passed)
        self.assertEqual(result["validation"][0]["returncode"], 0)
        self.assertIn("verified expected output", result["validation"][0]["output"])
        events = self.system.view(self.actor)["runs"][self.run]["trace"]["events"]
        self.assertEqual([(row["passed"], row["commits"]["project-local"]) for row in events],
                         [(True, passed), (False, broken)])

    def test_delivery_feedback_is_idempotent_and_requires_current_trace_scope(self):
        editor = Actor("Product", self.actor.workspace, "editor", "trace-editor")
        unscoped = Actor("Read code", self.actor.workspace, "viewer", "trace-code-only")
        self.grant_repository(editor, unscoped)
        self.op("set_access_grant", project=self.project, kind="member", subject=unscoped.identity,
                repos=["project-local"], environments={})
        data = {"run": self.run, "category": "correction", "note": "以首次成功受理时间为准",
                "submission": "0018e5e9-9127-4dc6-9cec-6dc392d23ac1"}
        first = self.system.apply(editor, "record_delivery_feedback", data)
        again = self.system.apply(editor, "record_delivery_feedback", data)
        self.assertEqual(first, again)
        with self.assertRaises(PlatformError) as mismatch:
            self.system.apply(editor, "record_delivery_feedback", {**data, "note": "Changed meaning"})
        self.assertEqual(mismatch.exception.status, 409)
        visible = self.system.view(editor)["runs"][self.run]["trace"]
        self.assertEqual(visible["version"], 1)
        self.assertEqual(visible["counts"]["feedback"], 1)
        self.assertEqual(visible["events"], [first])
        self.assertNotIn("trace", self.system.view(unscoped)["runs"][self.run])
        self.assertNotIn(self.run, self.system.view(Actor("Elsewhere", "external", "owner"))["runs"])
        self.op("revise", requirement=self.requirement, source="新版验收规则")
        self.op("confirm", requirement=self.requirement, version=2)
        new_run = self.op("start_delivery", requirement=self.requirement, version=2)["key"]
        with self.assertRaises(PlatformError) as wrong_version:
            self.system.apply(editor, "record_delivery_feedback", {**data, "run": new_run, "reference": first["id"]})
        self.assertEqual(wrong_version.exception.status, 404)
        self.op("revoke_access_grant", project=self.project, kind="member", subject=editor.identity)
        self.assertNotIn(self.run, self.system.view(editor)["runs"])
        with self.assertRaises(PlatformError) as revoked:
            self.system.apply(editor, "record_delivery_feedback", data)
        self.assertEqual(revoked.exception.status, 404)

    def test_dirty_checkout_and_sample_actions_are_rejected(self):
        commit = self.commit("print('valid')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=commit)
        (self.repo / "check.py").write_text("raise RuntimeError('modified')\n")
        with self.assertRaisesRegex(PlatformError, "工作区存在"):
            self.op("tracked_validate", run=self.run)
        with self.assertRaises(PlatformError):
            self.op("run_model", run=self.run)
        state = self.system.view(self.actor)
        self.assertIsNone(state["runs"][self.run]["validation"])
        self.assertIsNone(state["evolution"])

    def feedback(self, category, note, reference="", submission=None):
        return self.op("record_delivery_feedback", run=self.run, category=category, note=note,
                       reference=reference, submission=submission or str(uuid4()))

    def test_signed_turn_reconstruction_requires_complete_distinct_evidence(self):
        trace = self.friction_check("raise SystemExit(1)\n")
        alias = "structured-session"
        self.system.conversation_sources = {alias: {"workspace": self.actor.workspace, "project": self.project,
            "kind": "session", "channel": "turns", "secret_env": "TEST_TURNS_KEY"}}
        self.op("set_conversation_source", project=self.project, source=alias, revision=0, enabled=True)
        metadata = {"source": alias, "channel": "turns", "run": self.run, "version": 1, "grant_revision": 1}

        def emit(turn, action="turn_fragment", **data):
            return self.system.receive_conversation_event(alias, {**metadata, "action": action, "message": turn, **data})

        def view():
            return self.system.view(self.actor)["runs"][self.run]

        issue = str(uuid4())
        self.assertEqual(emit(issue, index=1, count=2, role="tool", reference=trace), "observed")
        self.assertEqual(view()["conversation_turns"][0]["status"], "collecting")
        self.assertEqual(emit(issue, index=1, count=2, role="tool", reference=trace), "duplicate")
        self.assertEqual(emit(issue, index=0, count=2, role="user", signal="correction"), "accepted")
        board = view()["improvement"]
        intake, = [event for row in board["children"] if row["kind"] == "conversation_review" for event in row["events"]]
        self.assertEqual(intake["evidence"]["turn_ids"], [issue])
        self.assertEqual(view()["conversation_turns"][0]["status"], "candidate")
        self.assertEqual(emit(issue, index=0, count=2, role="user", signal="context"), "ignored")

        pending, other, repeated, next_turn = (str(uuid4()) for _ in range(4))
        speaker = sha256(b"scoped-speaker").hexdigest()

        def progress(key, participant, result):
            self.assertEqual(emit(key, index=1, count=2, role="tool", reference=trace), "observed")
            self.assertEqual(emit(key, index=0, count=2, role="user", signal="progress", speaker=participant), result)

        progress(pending, speaker, "observed")
        progress(other, sha256(b"another-speaker").hexdigest(), "observed")
        progress(repeated, speaker, "accepted")
        self.assertEqual(emit(pending, "turn_withdrawn"), "observed")
        events = [event for row in view()["improvement"]["children"] if row["kind"] == "conversation_review" for event in row["events"]]
        progress_event = next(event for event in events if event["evidence"]["category"] == "progress")
        self.assertEqual(progress_event["state"], "withdrawn")
        self.assertEqual(emit(pending, index=0, count=2, role="user", signal="progress", speaker=speaker), "duplicate")
        self.assertEqual(next(row for row in view()["conversation_turns"] if row["id"] == repeated)["status"], "awaiting_repeat")
        progress(next_turn, speaker, "accepted")
        self.assertNotIn(speaker, json.dumps(view()))

        completion = self.friction_check("print('fixed')\n")
        repeated_receipt = str(uuid4())
        for index, reference in ((1, trace), (2, completion), (3, trace)):
            self.assertEqual(emit(repeated_receipt, index=index, count=4, role="tool", reference=reference), "observed")
        self.assertEqual(emit(repeated_receipt, index=0, count=4, role="user", signal="correction"), "accepted")
        reconstructed = next(event for row in view()["improvement"]["children"] for event in row["events"]
                             if event["evidence"].get("turn_ids") == [repeated_receipt])
        self.assertEqual(reconstructed["evidence"]["reference"], trace)
        unblocked = str(uuid4())
        self.assertEqual(emit(unblocked, index=1, count=2, role="tool", reference=completion), "observed")
        self.assertEqual(emit(unblocked, index=0, count=2, role="user", signal="context"), "observed")
        self.assertEqual(next(row for row in view()["conversation_turns"] if row["id"] == unblocked)["status"], "evidence_only")

    def test_local_conversation_semantics_require_consent_and_current_evidence(self):
        trace = self.friction_check("raise SystemExit(1)\n")
        alias = "semantic-session"
        self.system.conversation_sources = {alias: {"workspace": self.actor.workspace, "project": self.project,
            "kind": "session", "channel": "selected", "secret_env": "TEST_SEMANTIC_SOURCE_KEY"}}
        self.enterContext(patch.dict(os.environ, {"TEST_SEMANTIC_SOURCE_KEY": "isolated-semantic-signing-key-for-tests"}))
        policy = {"project": self.project, "source": alias}
        self.op("set_conversation_source", **policy, revision=0, enabled=True)
        self.system.models["local-qwen"] = {"id": "local-qwen", "label": "Test Qwen", "model": "fixture", "provider": "local",
            "runtime": "managed-qwen", "runtime_dir": "/private/tmp/test-conversation-semantic-qwen",
            "base_url": "http://127.0.0.1:8795/v1", "workspaces": [self.actor.workspace]}

        def emit(turn, action="turn_fragment", **data):
            return self.system.receive_conversation_event(alias, {"source": alias, "channel": "selected",
                "run": self.run, "version": 1, "grant_revision": 1, "message": turn, "action": action, **data})

        def fill(signal="unclassified", **extra):
            turn = str(uuid4())
            self.assertEqual(emit(turn, index=1, count=2, role="tool", reference=trace), "observed")
            expected = "accepted" if signal == "correction" else "observed"
            self.assertEqual(emit(turn, index=0, count=2, role="user", signal=signal, **extra), expected)
            return turn

        def view():
            return self.system.view(self.actor)["runs"][self.run]

        def candidate(turn):
            return next((event for child in view()["improvement"]["children"] for event in child["events"]
                         if turn in event["evidence"].get("turn_ids", [])), None)

        sentence = "首笔订单金额算重了"
        excerpts = {"user_excerpt": sentence + "，请核对。", "assistant_excerpt": "我重复计算了订单金额。"}
        human_turn = fill("correction")
        turn = fill()
        with patch("rdplatform.model_transport.chat") as chat:
            self.assertEqual(emit(turn, "analyze_turn_semantics", semantic_revision=1, **excerpts), "ignored")
            chat.assert_not_called()
        self.op("set_conversation_semantic_policy", **policy, revision=0, grant_revision=1, enabled=True)

        def analyze(turn):
            return emit(turn, "analyze_turn_semantics", semantic_revision=1, **excerpts)

        def respond(segment=1, revoke=False, category="correction"):
            def provider(model, request, *, authorize, timeout):
                with authorize():
                    self.assertEqual(model["provider"], "local")
                    self.assertEqual(model["id"], "local-qwen")
                    self.assertEqual(json.loads(request["messages"][1]["content"])["user_segments"],
                                     [{"number": 1, "text": excerpts["user_excerpt"]}])
                if revoke:
                    self.op("set_conversation_semantic_policy", **policy, revision=1, grant_revision=1, enabled=False)
                return {"id": "chatcmpl-output-derived", "choices": [{"message": {"content": json.dumps(
                    {"category": category, "segment": segment})}}]}
            return provider

        self.assertEqual(next(row["status"] for row in view()["conversation_turns"] if row["id"] == turn), "awaiting_semantics")
        self.assertIsNone(candidate(turn))
        with patch("rdplatform.model_transport.chat", side_effect=respond()) as chat:
            self.assertEqual(analyze(turn), "accepted")
            self.assertEqual(analyze(turn), "duplicate")
            self.assertEqual(emit(turn, "analyze_turn_semantics", semantic_revision=1,
                                  **{**excerpts, "user_excerpt": "不同的文本不能覆盖同一回执"}), "ignored")
            chat.assert_called_once()
        evidence = candidate(turn)["evidence"]
        self.assertEqual(evidence["turn_semantics"][0]["category"], "correction")
        self.assertEqual(evidence["turn_semantics"][0]["evidence_length"], len(excerpts["user_excerpt"]))
        self.assertRegex(evidence["turn_semantics"][0]["request"], r"^[a-f0-9]{32}$")
        self.assertEqual(view()["improvement"]["conversation_review"],
                         {"pending": 1, "reviewed": 0, "adopted": 0, "dismissed": 0, "withdrawn": 0})
        weak = fill()
        with patch("rdplatform.model_transport.chat", side_effect=respond(9)):
            with self.assertRaises(PlatformError) as invalid:
                analyze(weak)
            self.assertEqual(invalid.exception.status, 503)
            self.assertIsNone(candidate(weak))
        with patch("rdplatform.model_transport.chat", side_effect=respond(0, category="neutral")):
            self.assertEqual(analyze(weak), "observed")
        self.assertIsNone(candidate(weak))
        short = fill()
        with patch("rdplatform.model_transport.chat") as chat:
            self.assertEqual(emit(short, "analyze_turn_semantics", semantic_revision=1,
                                  **{**excerpts, "user_excerpt": "继续"}), "observed")
            chat.assert_not_called()
        self.assertIsNone(candidate(short))
        excluded = fill()
        with patch("rdplatform.model_transport.chat", side_effect=respond()):
            self.assertEqual(analyze(excluded), "accepted")
        for feedback, route in ((turn, "diagnosis"), (excluded, "dismiss")):
            child = next(row for row in view()["improvement"]["children"] if row["id"] == candidate(feedback)["child"])
            self.op("route_delivery_improvement", run=self.run, child=child["id"], revision=child["revision"],
                    resolution=route, reason="核对原消息与固定 Git 证据")
        self.assertEqual(view()["improvement"]["conversation_review"],
                         {"pending": 0, "reviewed": 2, "adopted": 1, "dismissed": 1, "withdrawn": 0})
        cancelled = fill()
        sent = []

        def revoke_between_stages(model, request, *, authorize, timeout):
            name = request["response_format"]["json_schema"]["name"]
            with authorize():
                sent.append(name)
            self.op("set_conversation_semantic_policy", **policy, revision=1, grant_revision=1, enabled=False)
            return {"choices": [{"message": {"content": json.dumps({"category": "progress", "segment": 1})}}]}

        with patch("rdplatform.model_transport.chat", side_effect=revoke_between_stages) as chat:
            self.assertEqual(emit(cancelled, "analyze_turn_semantics", semantic_revision=1,
                                  **{**excerpts, "user_excerpt": "上次联调还没跑完，请接着检查。"}), "ignored")
            self.assertEqual(chat.call_count, 2)
        self.assertEqual(sent, ["conversation_friction"])
        self.assertIsNone(candidate(cancelled))
        self.assertFalse(candidate(turn)["active"])
        self.assertTrue(candidate(human_turn)["active"])
        self.assertEqual(view()["improvement"]["conversation_review"],
                         {"pending": 0, "reviewed": 2, "adopted": 1, "dismissed": 1, "withdrawn": 2})
        self.assertEqual(next(row["status"] for row in view()["conversation_turns"] if row["id"] == turn), "withdrawn")
        with self.system.store.transaction(write=False) as db:
            snapshot = json.dumps(self.system.store.load(db, self.actor.workspace), ensure_ascii=False)
        for excerpt in excerpts.values():
            self.assertNotIn(excerpt, snapshot)
            self.assertNotIn(excerpt, json.dumps(view(), ensure_ascii=False))
        self.assertNotIn("chatcmpl-output-derived", snapshot)
        self.op("set_conversation_semantic_policy", **policy, revision=2, grant_revision=1, enabled=True)
        with patch("rdplatform.model_transport.chat") as chat:
            self.assertEqual(emit(cancelled, "analyze_turn_semantics", semantic_revision=3, **excerpts), "ignored")
            chat.assert_not_called()
        self.op("set_conversation_source", **policy, revision=1, enabled=False)
        self.op("set_conversation_source", **policy, revision=2, enabled=True)
        with self.assertRaises(PlatformError) as stale_form:
            self.op("set_conversation_semantic_policy", **policy, revision=3, grant_revision=1, enabled=True)
        self.assertEqual(stale_form.exception.status, 409)

    def test_signed_conversation_feedback_attaches_to_existing_diagnosis_and_can_be_revoked(self):
        trace = self.friction_check("raise SystemExit(1)\n")
        original = self.system.view(self.actor)["runs"][self.run]["improvement"]["children"][0]["events"][0]
        source = {"workspace": self.actor.workspace, "project": self.project, "kind": "group",
                  "channel": "team-qa", "secret_env": "CONVERSATION_TEST_KEY"}
        self.system.conversation_sources = {"qa-group": source}
        policy = {"project": self.project, "source": "qa-group"}
        grant = self.op("set_conversation_source", **policy, enabled=True, revision=0)
        payload = {"action": "created", "source": "qa-group", "channel": "team-qa", "message": str(uuid4()), "run": self.run,
                   "version": 1, "grant_revision": grant["revision"], "category": "correction", "reference": original["id"]}
        secret = "test-source-signing-key-for-isolated-conversation-tests"
        editor = Actor("Scoped reviewer", self.actor.workspace, "editor", "conversation-reviewer")
        self.grant_repository(editor)

        def emit(server, body, *, signed=True):
            raw = json.dumps(body).encode()
            signature = "sha256=" + hmac.new(secret.encode(), raw, sha256).hexdigest()
            request = Request(f"http://127.0.0.1:{server.server_port}/api/improvement/conversations/qa-group", data=raw,
                              headers={"Content-Type": "application/json", "X-Conversation-Signature-256":
                                       signature if signed else signature[:-1]})
            try:
                with urlopen(request, timeout=5) as response:
                    return response.status, json.load(response)["status"]
            except HTTPError as error:
                return error.code, None

        with patch.dict(os.environ, {"CONVERSATION_TEST_KEY": secret}):
            with build_server(self.system, 0, {"owner-token": self.actor, "editor-token": editor}) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    self.assertEqual(emit(server, payload, signed=False)[0], 401)
                    self.assertEqual(emit(server, {**payload, "content": "unretained source text"})[0], 400)
                    self.assertEqual(emit(server, {**payload, "source": "different"}), (202, "ignored"))
                    self.assertEqual(emit(server, {**payload, "channel": "different"}), (202, "ignored"))
                    self.assertEqual(emit(server, {**payload, "reference": trace[:-1]}), (202, "ignored"))
                    self.assertEqual(emit(server, payload), (202, "accepted"))
                    self.assertEqual(emit(server, payload), (202, "duplicate"))
                    current = self.system.view(editor)["runs"][self.run]["improvement"]
                    pending = next(row for row in current["children"] if row["kind"] == "conversation_review")
                    review = {"run": self.run, "child": pending["id"], "revision": pending["revision"],
                              "resolution": "diagnosis", "reason": "核对同一已登记的失败"}
                    self.system.apply(editor, "route_delivery_improvement", review)
                    current = self.system.view(editor)["runs"][self.run]["improvement"]
                    diagnosis, = [row for row in current["children"] if row["kind"] == "diagnosis"]
                    event, = diagnosis["events"]
                    self.assertEqual(event["id"], original["id"])
                    self.assertEqual(len(event["conversation_links"]), 1)
                    self.assertNotIn("unretained source text", json.dumps(current))
                    self.assertNotIn("team-qa", json.dumps(current))
                    newer = {**payload, "message": str(uuid4()), "reference": trace}
                    self.assertEqual(emit(server, newer), (202, "accepted"))
                    pending = next(row for row in self.system.view(editor)["runs"][self.run]["improvement"]["children"]
                                   if row["kind"] == "conversation_review" and row["status"] == "open")
                    self.system.apply(editor, "route_delivery_improvement", {**review, "child": pending["id"],
                                      "revision": pending["revision"]})
                    merged = self.system.view(editor)["runs"][self.run]["improvement"]
                    original_child, = [row for row in merged["children"] if row["kind"] == "diagnosis"]
                    self.assertEqual(len(original_child["events"][0]["conversation_links"]), 2)
                    self.assertEqual(emit(server, {**newer, "message": str(uuid4())}), (202, "accepted"))
                    pending = next(row for row in self.system.view(editor)["runs"][self.run]["improvement"]["children"]
                                   if row["kind"] == "conversation_review" and row["status"] == "open")
                    self.op("set_conversation_source", **policy, enabled=False, revision=grant["revision"])
                    self.assertEqual(emit(server, {**newer, "message": str(uuid4())}), (202, "ignored"))
                    with self.assertRaises(PlatformError):
                        self.system.apply(editor, "route_delivery_improvement", {**review, "child": pending["id"],
                                          "revision": pending["revision"]})
                    self.op("set_conversation_source", **policy, enabled=True, revision=grant["revision"] + 1)
                    self.assertEqual(emit(server, payload), (202, "ignored"))
                    current = self.system.view(editor)["runs"][self.run]["improvement"]
                    event = next(row["events"][0] for row in current["children"] if row["kind"] == "diagnosis")
                    self.assertEqual(event["id"], original["id"])
                    self.assertFalse(event.get("conversation_links"))
                    revised = {**payload, "message": str(uuid4()), "grant_revision": grant["revision"] + 2}
                    self.assertEqual(emit(server, revised), (202, "accepted"))
                    verified_project = self.system.view(self.actor)["conversation_sources"][self.project][0]
                    self.assertTrue(verified_project["enabled"])
                finally:
                    server.shutdown()
                    worker.join()
        root = self.system.store.path.parent
        with patch.dict(os.environ, {"AI_RD_CONVERSATION_SOURCES_JSON": "{}"}):
            Platform(root, tracked_repos={})
        with patch.dict(os.environ, {"AI_RD_CONVERSATION_SOURCES_JSON": json.dumps({"qa-group": source})}):
            restarted = Platform(root, tracked_repos={})
        current = restarted.view(self.actor)["conversation_sources"][self.project][0]
        self.assertFalse(current["enabled"])
        self.assertEqual(current["revision"], grant["revision"] + 3)
        board = restarted.view(self.actor)["runs"][self.run]["improvement"]
        self.assertFalse(any(row["status"] == "open" for row in board["children"] if row["kind"] == "conversation_review"))

    def friction_check(self, source):
        commit = self.commit(source)
        self.op("tracked_commit", run=self.run, repo="project-local", commit=commit)
        self.op("tracked_validate", run=self.run)
        return self.system.view(self.actor)["runs"][self.run]["trace"]["events"][0]["id"]

    def test_delivery_improvements_route_evidence_and_aggregate_subtasks(self):
        failed = self.friction_check("raise SystemExit(1)\n")
        feedback = self.feedback("correction", "需要核对首次受理时间口径", failed)
        self.feedback("progress", "流程正常推进", failed)
        self.assertEqual(self.system.view(self.actor)["runs"][self.run]["improvement"]["summary"]["open"], 1)
        self.op("review_delivery_friction", run=self.run, candidate=feedback["id"], revision=0,
                status="confirmed", classification="knowledge_missing", reason="缺少历史规则")
        current = self.system.view(self.actor)["runs"][self.run]["improvement"]
        self.assertEqual({row["kind"] for row in current["children"]}, {"diagnosis", "knowledge"})
        self.assertEqual(current["status"], "in_progress")
        diagnosis = next(row for row in current["children"] if row["kind"] == "diagnosis")
        payload = {"run": self.run, "child": diagnosis["id"], "revision": diagnosis["revision"],
                   "resolution": "done", "reason": "已核对固定提交的失败原因"}
        self.op("resolve_delivery_improvement", **payload)
        self.assertEqual(self.op("resolve_delivery_improvement", **payload)["status"], "done")
        self.assertEqual(self.system.view(self.actor)["runs"][self.run]["improvement"]["summary"]["open"], 1)
        self.op("review_delivery_friction", run=self.run, candidate=feedback["id"], revision=1,
                status="excluded", reason="改判为需求变更")
        current = self.system.view(self.actor)["runs"][self.run]["improvement"]
        self.assertEqual(current["status"], "completed")
        self.assertEqual(current["summary"], {"open": 0, "done": 1, "withdrawn": 1})

    def test_confirmed_friction_to_independent_approval_and_frozen_rollback(self):
        editor = Actor("Independent reviewer", self.actor.workspace, "editor", "knowledge-reviewer")
        self.grant_repository(editor)
        check = self.friction_check("print('passed')\n")
        feedback = self.feedback("correction", "并发回执必须以首次受理时间为准", check)
        review = {"run": self.run, "candidate": feedback["id"], "revision": 0,
                  "status": "confirmed", "classification": "knowledge_missing", "reason": "规格之外的历史约定"}
        self.op("review_delivery_friction", **review)
        candidate = self.op("propose_delivery_knowledge", run=self.run, candidate=feedback["id"], revision=1,
                            category="project_standard", title="并发回执时间口径", trigger="并发回执",
                            rule="并发回执以首次受理时间为准。", rationale="重试时间会改变验收结果",
                            boundary="适用同一业务单的重复提交", reusable="跨需求复用验收口径")
        self.assertEqual(candidate["source"]["evidence"], [check, feedback["id"]])
        self.assertEqual(candidate["source"]["git"][0]["base"], self.base)
        with self.assertRaisesRegex(PlatformError, "独立校验"):
            self.op("approve_delivery_knowledge", run=self.run, knowledge=candidate["id"])
        req = self.op("create_requirement", project=self.project, title="并发回执重试验收",
                      source="# 验收\n并发回执以首次受理时间为准，使用原记录时间。")
        self.op("confirm", requirement=req["id"], version=1)
        evaluate = {"run": self.run, "knowledge": candidate["id"], "requirement": req["id"],
                     "version": 1, "excerpt": "首次受理时间", "negative": "活动公告",
                    "expected_rule": "并发回执以首次受理时间为准。", "basis": "独立需求的验收标准"}
        with self.assertRaisesRegex(PlatformError, "独立"):
            self.op("evaluate_delivery_knowledge", **evaluate)
        proof = self.system.apply(editor, "evaluate_delivery_knowledge", evaluate)
        self.assertEqual(proof["comparison"], {"baseline": False, "candidate": True})
        published = self.op("approve_delivery_knowledge", run=self.run, knowledge=candidate["id"])
        self.assertEqual(published["status"], "approved")
        following = self.op("start_delivery", requirement=req["id"], version=1)["key"]
        handoff = self.op("prepare_handoff", run=following, target_role="业务系统开发", next_step="核对规则")
        self.assertEqual(handoff["snapshot"]["knowledge"][0]["version"], 1)
        self.op("rollback_delivery_knowledge", run=self.run, knowledge=candidate["id"])
        active = self.system.view(self.actor)["runs"][self.run]["knowledge_evolution"]["candidates"][0]
        self.assertFalse(active["active"])
        self.assertEqual(self.system.view(self.actor)["runs"][following]["handoffs"][0]["snapshot"]["knowledge"],
                         handoff["snapshot"]["knowledge"])

    def test_workflow_friction_changes_a_frozen_product_handoff_after_fresh_approval(self):
        reviewer = Actor("Independent reviewer", self.actor.workspace, "editor", "workflow-reviewer")
        self.grant_repository(reviewer)
        trace = self.friction_check("print('passed')\n")
        feedback = self.feedback("correction", "交接指引需要核对回执版本", trace)
        self.op("review_delivery_friction", run=self.run, candidate=feedback["id"], revision=0,
                status="confirmed", classification="workflow_tool", reason="交接步骤缺少版本核对")
        sources = self.system.view(self.actor)["runs"][self.run]["template_improvement"]["sources"]
        event, source = next(iter(sources.items()))
        value = "核对需求版本与回执标识，再交给开发岗。"
        proposal = {"run": self.run, "event": event, "revision": source["revision"], "node": "requirements_review",
                    "value": value, "reason": "增加岗位交接的核对步骤"}
        fixture = self.op("create_requirement", project=self.project, title="核对新版回执", source="交接前核对回执版本")
        self.op("confirm", requirement=fixture["id"], version=1)

        def evaluate(change):
            return self.system.apply(reviewer, "evaluate_template_improvement", {
                "run": self.run, "change": change, "requirement": fixture["id"], "version": 1,
                "expected": value, "excerpt": "交接前核对回执版本", "reason": "对照另一条需求的岗位交接指引"})

        old = self.op("propose_template_improvement", **proposal)
        self.assertTrue(evaluate(old["id"])["passed"])
        self.op("template_override", project=self.project, node="integration_review", text="先核对回执组",
                version=1, project_revision=0)
        with self.assertRaisesRegex(PlatformError, "模板基线已变化"):
            self.op("approve_template_improvement", run=self.run, change=old["id"])
        fresh = self.op("propose_template_improvement", **proposal)
        self.assertNotEqual(old["id"], fresh["id"])
        self.assertEqual(evaluate(fresh["id"])["after"]["handoff"], value)
        self.op("approve_template_improvement", run=self.run, change=fresh["id"])
        with self.assertRaisesRegex(PlatformError, "负责人"):
            self.system.apply(reviewer, "template_override", {"project": self.project, "node": "requirements_review",
                              "text": "覆盖已批准提示", "version": 1, "project_revision": 2})
        for employee in self.op("configure_employees"):
            if employee["role"] == "产品":
                self.op("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                        repos=["project-local"], environments={})
        run = self.op("start_delivery", requirement=fixture["id"], version=1)["key"]
        self.op("start_workflow", run=run)
        self.assertTrue(self.system.dispatch.tick())
        handoff = self.system.view(self.actor)["runs"][run]["handoffs"][0]
        self.assertEqual((handoff["target_role"], handoff["next_step"]), ("产品", value))
        self.op("template_override", project=self.project, node="requirements_review", text="项目负责人随后手动更新",
                version=1, project_revision=2)
        with self.assertRaisesRegex(PlatformError, "后续修改"):
            self.op("rollback_template_improvement", run=self.run, change=fresh["id"], reason="恢复前一值")
        self.assertEqual(self.system.view(self.actor)["runs"][run]["handoffs"][0]["next_step"], value)

    def test_knowledge_rejects_git_duplicates_and_stale_or_unimproved_versions(self):
        reviewer = Actor("Independent reviewer", self.actor.workspace, "editor", "knowledge-reviewer")
        viewer = Actor("Code reader", self.actor.workspace, "viewer", "knowledge-code-reader")
        self.grant_repository(reviewer, viewer)
        self.op("set_access_grant", project=self.project, kind="member", subject=viewer.identity,
                repos=["project-local"], environments={})
        check = self.friction_check("print('passed')\n")
        feedback = self.feedback("correction", "回执规则待补充", check)
        review = {"run": self.run, "candidate": feedback["id"], "revision": 0,
                  "status": "confirmed", "classification": "knowledge_missing", "reason": "规则缺失"}
        self.op("review_delivery_friction", **review)
        draft = {"run": self.run, "candidate": feedback["id"], "revision": 1,
                 "category": "project_standard", "title": "回执口径", "trigger": "回执",
                 "rule": "import sys", "rationale": "口径", "boundary": "项目内", "reusable": "跨版本"}

        with self.assertRaisesRegex(PlatformError, "固定 Git 基线"):
            self.op("propose_delivery_knowledge", **draft)
        first = self.op("propose_delivery_knowledge", **{**draft, "rule": "回执必须使用首次受理时间"})
        second = self.op("propose_delivery_knowledge", **{**draft, "rule": "回执使用最早提交时间"})
        self.assertNotIn("knowledge_evolution", self.system.view(viewer)["runs"][self.run])

        req = self.op("create_requirement", project=self.project, title="独立回执验收", source="订单回执使用首次受理时间")
        self.op("confirm", requirement=req["id"], version=1)
        fixture = {"run": self.run, "knowledge": first["id"], "requirement": req["id"],
                    "version": 1, "excerpt": "首次受理时间", "negative": "销售回执",
                   "expected_rule": "回执必须使用首次受理时间", "basis": "验收组已确认口径"}
        self.assertFalse(self.system.apply(reviewer, "evaluate_delivery_knowledge", fixture)["passed"])
        self.assertTrue(self.system.apply(reviewer, "evaluate_delivery_knowledge", {**fixture, "negative": "活动公告"})["passed"])
        self.op("approve_delivery_knowledge", run=self.run, knowledge=first["id"])
        with self.assertRaisesRegex(PlatformError, "生效版本已变化"):
            self.system.apply(reviewer, "evaluate_delivery_knowledge", {**fixture, "knowledge": second["id"]})

        merged = self.op("propose_delivery_knowledge", **{**draft, "rule": "回执必须使用首次受理时间", "rationale": "新佐证"})
        self.assertEqual((merged["status"], merged["merged_into"]), ("merged", first["id"]))
        replacement = self.op("propose_delivery_knowledge", **{**draft, "trigger": "订单回执", "rule": "订单回执必须使用首次受理时间"})
        self.assertTrue(self.system.apply(reviewer, "evaluate_delivery_knowledge",
                        {**fixture, "knowledge": replacement["id"], "expected_rule": "订单回执必须使用首次受理时间"})["passed"])
        active = self.op("approve_delivery_knowledge", run=self.run, knowledge=replacement["id"])
        self.assertEqual(active["version"], 2)
        following = self.op("start_delivery", requirement=req["id"], version=1)["key"]
        event_commit = self.commit("print('after knowledge use')\n")
        self.op("tracked_commit", run=following, repo="project-local", commit=event_commit)
        self.op("tracked_validate", run=following)
        events = self.system.view(self.actor)["runs"][following]["trace"]["events"]
        retry = self.op("record_delivery_feedback", run=following, category="correction",
                        note="仍缺少回执口径", reference=events[0]["id"], submission=str(uuid4()))
        self.op("review_delivery_friction", **{**review, "run": following, "candidate": retry["id"], "knowledge": active["id"]})
        view = self.system.view(self.actor)
        item = next(row for row in view["runs"][self.run]["knowledge_evolution"]["candidates"] if row["id"] == active["id"])
        self.assertEqual((item["effect"]["observed"], item["effect"]["passed"], item["effect"]["confirmed_recurrences"]), (1, 1, 1))
        self.op("rollback_delivery_knowledge", run=self.run, knowledge=active["id"])
        req3 = self.op("create_requirement", project=self.project, title="回退后交付", source="订单回执采用已有规则")
        self.op("confirm", requirement=req3["id"], version=1)
        fresh = self.op("start_delivery", requirement=req3["id"], version=1)["key"]
        self.assertEqual(self.system.view(self.actor)["runs"][fresh]["knowledge_evolution"]["snapshot"][0]["id"], first["id"])

    def test_friction_candidates_require_feedback_and_evidence_without_counting_ordinary_progress(self):
        failed = self.friction_check("raise SystemExit(1)\n")
        passed = self.friction_check("print('test passed')\n")
        self.op("start_workflow", run=self.run)
        self.feedback("correction", "旧系统口径待核对")
        self.feedback("context", "正常补充上线日期", passed)
        self.feedback("progress", "确认后继续", passed)
        self.feedback("progress", "下一个步骤", passed)
        linked = self.feedback("correction", "验收结果遗漏首次受理时间", passed)
        context = self.feedback("context", "日志缺少项目的历史回退口径", failed)
        submission = str(uuid4())
        first = self.feedback("progress", "请恢复阻塞的验证", failed, submission)
        self.feedback("progress", "请恢复阻塞的验证", failed, submission)
        board = self.system.view(self.actor)["runs"][self.run]["friction"]
        self.assertEqual(board["counts"], {"pending": 2, "confirmed": 0, "excluded": 0})
        second = self.feedback("progress", "同一验证仍阻塞，请检查", failed)
        self.feedback("progress", "继续看同一条失败", failed)
        board = self.system.view(self.actor)["runs"][self.run]["friction"]
        self.assertEqual(board["counts"], {"pending": 3, "confirmed": 0, "excluded": 0})
        rows = {row["category"]: row for row in board["candidates"]}
        self.assertEqual(rows["correction"]["feedback"][0]["id"], linked["id"])
        self.assertEqual(rows["context"]["feedback"][0]["id"], context["id"])
        self.assertEqual(rows["progress"]["reference"]["id"], failed)
        self.assertEqual([event["id"] for event in rows["progress"]["feedback"]], [first["id"], second["id"]])

    def test_friction_reviews_are_reasoned_versioned_and_revocable(self):
        editor = Actor("Product reviewer", self.actor.workspace, "editor", "friction-editor")
        reader = Actor("Code reader", self.actor.workspace, "viewer", "friction-code-reader")
        self.grant_repository(editor, reader)
        self.op("set_access_grant", project=self.project, kind="member", subject=reader.identity,
                repos=["project-local"], environments={})
        passed = self.friction_check("print('passed')\n")
        self.feedback("correction", "补丁未遵守已确认的业务口径", passed)
        board = self.system.view(editor)["runs"][self.run]["friction"]
        candidate = board["candidates"][0]["id"]
        data = {"run": self.run, "candidate": candidate, "revision": 0, "status": "confirmed",
                "classification": "knowledge_missing", "reason": "复核后确认项目口径未提供"}
        with self.assertRaises(PlatformError) as missing_classification:
            self.system.apply(editor, "review_delivery_friction", {**data, "classification": ""})
        self.assertEqual(missing_classification.exception.status, 400)
        result = self.system.apply(editor, "review_delivery_friction", data)
        self.assertEqual(result["revision"], 1)
        self.assertEqual(self.system.apply(editor, "review_delivery_friction", data), result)
        dismiss = {**data, "status": "excluded", "classification": "", "reason": "独立验收证实属于正常修订"}
        with self.assertRaises(PlatformError) as stale:
            self.system.apply(editor, "review_delivery_friction", dismiss)
        self.assertEqual(stale.exception.status, 409)
        result = self.system.apply(editor, "review_delivery_friction", {**dismiss, "revision": 1})
        self.assertEqual(result["revision"], 2)
        published = self.system.view(editor)["runs"][self.run]["friction"]
        self.assertEqual(published["counts"], {"pending": 0, "confirmed": 0, "excluded": 1})
        self.assertEqual([row["status"] for row in published["candidates"][0]["history"]], ["confirmed", "excluded"])
        self.assertNotIn("friction", self.system.view(reader)["runs"][self.run])
        self.op("revise", requirement=self.requirement, source="另一个需求版本的验收规则")
        self.op("confirm", requirement=self.requirement, version=2)
        next_run = self.op("start_delivery", requirement=self.requirement, version=2)["key"]
        with self.assertRaises(PlatformError) as other_version:
            self.system.apply(editor, "review_delivery_friction", {**data, "run": next_run})
        self.assertEqual(other_version.exception.status, 404)
        self.op("revoke_access_grant", project=self.project, kind="member", subject=editor.identity)
        with self.assertRaises(PlatformError) as revoked:
            self.system.apply(editor, "review_delivery_friction", data)
        self.assertEqual(revoked.exception.status, 404)

    def test_test_inputs_exclude_ignored_live_worktree_files(self):
        (self.repo / "local-cache").write_text("stale cache")
        commit = self.commit("from pathlib import Path\nassert not Path('local-cache').exists()\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=commit)
        result = self.op("tracked_validate", run=self.run)
        self.assertEqual(result["status"], "tracked_verified")
        receipt, = result["validation"]
        self.assertEqual(receipt["input"], "git_archive")
        self.assertEqual(receipt["receipt_schema"], "rdplatform.git-archive/v1")
        self.assertIs(type(receipt["elapsed_ms"]), int)
        self.assertGreaterEqual(receipt["elapsed_ms"], 0)
        self.assertEqual(receipt["output_lines"], 0)
        saved, = self.system.view(self.actor)["runs"][self.run]["validation"]
        self.assertEqual(saved, receipt)

    def test_managed_project_alias_does_not_bind_to_the_tracked_checkout(self):
        project = self.op("create_project", name="另一个项目", mode="new", repos="project-local")
        req = self.op("create_requirement", project=project["id"], title="另一需求", source="背景")
        self.op("confirm", requirement=req["id"], version=1)
        run = self.op("start_delivery", requirement=req["id"], version=1)
        task, = run["tasks"]
        self.assertEqual(task["base"], project["repos"][0]["baseline"])
        self.assertNotEqual(task["base"], self.base)
        binding = self.system.tracked.binding_for_task(self.actor.workspace, task)
        self.assertNotEqual(binding.path, self.repo)
        unrelated = self.commit("print('only in the existing project')\n")
        with self.assertRaises(PlatformError):
            self.op("tracked_commit", run=run["key"], repo=task["repo"], commit=unrelated)

    def test_native_handoff_pins_and_preserves_delivery_evidence(self):
        checked = self.commit("print('checked for handoff')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=checked)
        self.op("tracked_validate", run=self.run)
        args = {"run": self.run, "target_role": "测试", "next_step": "核对已通过的预设测试"}
        first = self.op("prepare_handoff", **args)
        self.assertEqual(self.op("prepare_handoff", **args)["id"], first["id"])
        self.assertEqual(first["snapshot"]["requirement"]["number"], 1)
        self.assertEqual(first["snapshot"]["repositories"][0]["commit"], checked)
        self.assertEqual(first["snapshot"]["verification"][0]["returncode"], 0)
        self.assertEqual(first["created_by"], "Owner")

        changed = self.commit("print('a subsequent change')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=changed)
        with self.assertRaisesRegex(PlatformError, "已变化"):
            self.op("accept_handoff", run=self.run, handoff=first["id"])
        saved = self.system.view(self.actor)["runs"][self.run]["handoffs"][0]
        self.assertEqual(saved["state"], "stale")
        self.assertEqual(saved["snapshot"]["repositories"][0]["commit"], checked)

    def test_repository_read_does_not_reveal_validation_logs_or_handoffs(self):
        checked = self.commit("print('secured ' + 'test log')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=checked)
        self.op("tracked_validate", run=self.run)
        self.op("prepare_handoff", run=self.run, target_role="研发", next_step="核对敏感回执")
        editor = Actor("Repo editor", "development", "editor")
        maintenance.register_bootstrap(self.system.store, [self.actor, editor])
        self.op("set_access_grant", project=self.project, kind="member", subject=editor.identity,
                repos=["project-local"], environments={})
        world = self.system.view(editor)
        run = world["runs"][self.run]
        self.assertEqual(run["tasks"][0]["change"]["commit"], checked)
        self.assertEqual(run["status"], "scope_limited")
        self.assertFalse({"validation", "validation_history", "workflow", "handoffs", "integration_history"} & set(run))
        self.assertNotIn("secured test log", json.dumps(run))
        with self.assertRaises(PlatformError) as denied:
            self.system.apply(editor, "prepare_handoff", {"run": self.run})
        self.assertEqual(denied.exception.status, 403)

    def test_native_handoff_captures_authenticated_recipient(self):
        packet = self.op("prepare_handoff", run=self.run, target_role="研发", next_step="补齐 Git 证据")
        actor = Actor("Reviewer", "development", "editor")
        self.grant_repository(actor)
        args = {"run": self.run, "handoff": packet["id"]}
        for deny, code in ((Actor("Reader", "development", "viewer"), 403),
                           (Actor("Outside", "outside", "owner"), 404)):
            with self.assertRaises(PlatformError) as failure:
                self.system.apply(deny, "accept_handoff", args)
            self.assertEqual(failure.exception.status, code)
        accepted = self.system.apply(actor, "accept_handoff", args)
        self.assertEqual(accepted["accepted_by"], "Reviewer")
        self.assertEqual(accepted["state"], "accepted")
        self.assertEqual(self.system.apply(actor, "accept_handoff", args)["accepted_at"], accepted["accepted_at"])
        with self.assertRaisesRegex(PlatformError, "已由"):
            self.op("accept_handoff", **args)

    def test_reselecting_previous_commit_does_not_reactivate_an_old_handoff(self):
        first = self.commit("print('first revision')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=first)
        packet = self.op("prepare_handoff", run=self.run, target_role="研发", next_step="接手第一版")
        later = self.commit("print('second revision')\n")
        self.op("tracked_commit", run=self.run, repo="project-local", commit=later)
        self.op("tracked_commit", run=self.run, repo="project-local", commit=first)
        with self.assertRaisesRegex(PlatformError, "已变化"):
            self.op("accept_handoff", run=self.run, handoff=packet["id"])

    def test_distinct_users_with_equal_display_names_do_not_share_acceptance(self):
        first = Actor("王工", "development", "editor", principal="engineer-1")
        second = Actor("王工", "development", "editor", principal="engineer-2")
        self.grant_repository(first, second)
        packet = self.op("prepare_handoff", run=self.run, target_role="测试", next_step="阅读 Git 证据")
        args = {"run": self.run, "handoff": packet["id"]}
        self.system.apply(first, "accept_handoff", args)
        with self.assertRaisesRegex(PlatformError, "已由"):
            self.system.apply(second, "accept_handoff", args)
        last_action = self.system.view(self.actor)["activity"][-1]
        self.assertEqual(last_action["actor"]["id"], "engineer-1")

    def test_previous_external_action_is_not_exposed(self):
        self.assertNotIn("autowonder", self.system.view(self.actor)["integrations"])
        with self.assertRaises(PlatformError) as failure:
            self.op("autowonder_sync", requirement=self.requirement, version=1)
        self.assertEqual(failure.exception.status, 400)

    def test_commit_inputs_and_namespace_binding_are_checked(self):
        for commit in ("HEAD", "a" * 40, self.base):
            with self.assertRaises(PlatformError):
                self.op("tracked_commit", run=self.run, repo="project-local", commit=commit)
        outside = Actor("Other", "outside", "owner")
        self.assertEqual(self.system.view(outside)["tracked_repositories"], [])
        with self.assertRaises(PlatformError) as denied:
            self.system.apply(outside, "tracked_commit", {"run": self.run})
        self.assertEqual(denied.exception.status, 404)


class RoleWorkflowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        GitWorkspace.git(self.repo, "init", "--initial-branch=main")
        self.commit("print('base')\n")
        self.path = root / "state"
        self.bindings = {("development", "native"): RepoBinding(self.repo, (sys.executable, "-B", "run.py"))}
        self.platform = Platform(self.path, tracked_repos=self.bindings)
        self.owner = Actor("负责人", "development", "owner")
        project = self.op("create_project", name="平台研发", mode="existing", repos="native")
        self.project = project["id"]
        req = self.op("create_requirement", project=project["id"], title="真实接力", source="# 验收\n运行真实仓库测试")
        self.req = req["id"]
        self.op("confirm", requirement=self.req, version=1)
        self.run = self.op("start_delivery", requirement=self.req, version=1)["key"]

    def commit(self, text):
        (self.repo / "run.py").write_text(text)
        GitWorkspace.git(self.repo, "add", "run.py")
        GitWorkspace.git(self.repo, "commit", "-m", "Update workflow test")
        return GitWorkspace.git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def op(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def pump(self):
        for _ in range(20):
            if not self.platform.dispatch.tick():
                return self.platform.view(self.owner)["runs"][self.run]
        self.fail("岗位接力未进入可等待状态")

    def begin(self):
        self.configure_scoped_employees()
        return self.op("start_workflow", run=self.run)

    def configure_scoped_employees(self):
        for employee in self.op("configure_employees"):
            environments = {"test": ["test"]} if employee["role"] == "测试" else {}
            self.op("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                    repos=["native"], environments=environments)

    def record(self, source):
        commit = self.commit(source)
        self.op("tracked_commit", run=self.run, repo="native", commit=commit)
        return commit

    def test_employees_auto_claim_and_handoff_with_actual_git_test(self):
        workflow = self.begin()
        self.assertEqual(self.op("start_workflow", run=self.run)["id"], workflow["id"])
        run = self.pump()
        steps = run["workflow"]["stages"]
        self.assertEqual([step["status"] for step in steps], ["completed", "waiting_evidence", "queued", "queued"])
        self.assertEqual(steps[1]["assignee"]["name"], "业务开发工程师")
        self.assertEqual(len(run["handoffs"]), 2)

        commit = self.record("print('actual fixed snapshot ran')\n")
        done = self.pump()
        self.assertEqual(done["workflow"]["status"], "completed")
        self.assertEqual([step["role"] for step in done["workflow"]["stages"]], ["产品", "业务系统开发", "研发", "测试"])
        self.assertEqual([packet["target_role"] for packet in done["handoffs"]], ["产品", "业务系统开发", "研发", "测试"])
        self.assertTrue(all(packet["state"] == "accepted" for packet in done["handoffs"]))
        self.assertEqual(done["validation"][0]["commit"], commit)
        self.assertIn("actual fixed snapshot ran", done["validation"][0]["output"])
        self.assertEqual(done["validation"][0]["input"], "git_archive")

    def test_failed_tests_block_and_changed_commit_opens_new_round(self):
        self.begin()
        self.record("import sys\nprint('FAIL gate'); sys.exit(1)\n")
        result = self.pump()
        self.assertEqual(result["workflow"]["status"], "blocked")
        self.assertEqual(result["validation"][0]["returncode"], 1)
        self.assertEqual(result["validation"][0]["receipt_schema"], "rdplatform.git-archive/v1")
        self.assertEqual(result["validation"][0]["output_lines"], 1)
        self.assertEqual(result["workflow"]["stages"][-1]["status"], "failed")
        self.record("print('fixed')\n")
        recovered = self.pump()
        self.assertEqual(recovered["workflow"]["status"], "completed")
        self.assertEqual(recovered["workflow"]["round"], 2)
        self.assertEqual(recovered["workflow"]["history"][0]["status"], "blocked")
        self.assertEqual(len(recovered["handoffs"]), 7)

    def test_missing_employee_waits_and_owner_configures_roster(self):
        denied = Actor("访客", "development", "editor")
        with self.assertRaises(PlatformError) as forbidden:
            self.platform.apply(denied, "start_workflow", {"run": self.run})
        self.assertEqual(forbidden.exception.status, 403)
        self.op("start_workflow", run=self.run)
        self.assertEqual(self.pump()["workflow"]["stages"][0]["status"], "waiting_employee")
        self.op("configure_employees")
        self.assertEqual(self.pump()["workflow"]["stages"][0]["status"], "waiting_employee")
        self.configure_scoped_employees()
        self.assertEqual(self.pump()["workflow"]["stages"][1]["status"], "waiting_evidence")

    def take_test_job(self):
        for _ in range(12):
            _, job = self.platform.dispatch.advance()
            if job is not None:
                return job
        self.fail("测试任务未被后台领取")

    def test_restart_reclaims_expired_test_without_duplicate_handoff(self):
        self.begin()
        self.record("print('recovered from expired lease')\n")
        expired = self.take_test_job()
        resumed = Platform(self.path, tracked_repos=self.bindings)
        with patch("rdplatform.workflow.time", return_value=time() + LEASE_SECONDS + 1):
            changed, replacement = resumed.dispatch.advance()
        self.assertTrue(changed)
        self.assertNotEqual(expired.lease, replacement.lease)
        receipts = resumed.tracked.verify("development", replacement.snapshot)
        self.assertFalse(self.platform.dispatch.finish(expired, receipts))
        self.assertTrue(resumed.dispatch.finish(replacement, receipts))
        run = resumed.view(self.owner)["runs"][self.run]
        self.assertEqual(run["workflow"]["status"], "completed")
        self.assertEqual(len(run["handoffs"]), 4)
        self.assertEqual(len(run["validation_history"]), 1)
        self.assertNotIn("lease", run["workflow"]["stages"][-1])

    def test_manual_and_automatic_validation_share_the_test_slot(self):
        self.op("configure_employees")
        self.record("print('can only run once at a time')\n")
        with self.platform.tracked.validation_slot("development", self.run) as slot:
            self.assertIsNotNone(slot)
            with self.assertRaisesRegex(PlatformError, "已有测试在运行"):
                self.op("start_workflow", run=self.run)
        self.op("start_workflow", run=self.run)
        with self.assertRaisesRegex(PlatformError, "测试岗位负责验收"):
            self.op("tracked_validate", run=self.run)

    @unittest.skipIf(os.name == "nt", "child inherits the POSIX execution slot")
    def test_child_holds_test_slot_after_server_releases_its_descriptor(self):
        with self.platform.tracked.validation_slot("development", self.run) as slot:
            child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                                     stdin=subprocess.PIPE, pass_fds=slot)
        try:
            restarted = Platform(self.path, tracked_repos=self.bindings)
            with restarted.tracked.validation_slot("development", self.run) as slot:
                self.assertIsNone(slot)
        finally:
            child.communicate(timeout=5)
        with restarted.tracked.validation_slot("development", self.run) as slot:
            self.assertIsNotNone(slot)

    def test_new_validation_attempt_clears_old_pass_and_records_execution_error(self):
        self.record("print('manual pass before turning on automation')\n")
        self.assertEqual(self.op("tracked_validate", run=self.run)["status"], "tracked_verified")
        self.begin()
        (self.repo / "run.py").write_text("print('uncommitted')\n")
        blocked = self.pump()
        self.assertEqual(blocked["workflow"]["status"], "blocked")
        self.assertEqual(blocked["status"], "tracked_failed")
        self.assertIsNone(blocked["validation"])
        self.assertIn("工作区存在未提交变更", blocked["validation_error"])
        self.assertTrue(blocked["validation_history"][0][0]["passed"])
        GitWorkspace.git(self.repo, "checkout", "--", "run.py")
        self.op("retry_workflow", run=self.run)
        done = self.pump()
        self.assertEqual(done["status"], "tracked_verified")
        self.assertNotIn("validation_error", done)
        self.assertEqual(len(done["handoffs"]), 4)

    def test_atomic_lease_and_old_requirement_callback_is_discarded(self):
        self.begin()
        self.record("print('obsolete if a new requirement is confirmed')\n")
        job = self.take_test_job()
        other = Platform(self.path, tracked_repos=self.bindings)
        self.assertEqual(other.dispatch.advance(), (False, None))
        current = self.op("start_delivery", requirement=self.req, version=1)
        self.assertNotIn("lease", current["workflow"]["stages"][-1])
        existing = self.op("tracked_commit", run=self.run, repo="native",
                           commit=job.snapshot["tasks"][0]["change"]["commit"])
        self.assertNotIn("lease", existing["workflow"]["stages"][-1])
        receipts = self.platform.tracked.verify("development", job.snapshot)
        rev = self.op("revise", requirement=self.req, source="# 修改后的验收\n需要重新接力")
        self.op("confirm", requirement=self.req, version=rev["number"])
        self.assertFalse(self.platform.dispatch.finish(job, receipts))
        old = self.platform.view(self.owner)["runs"][self.run]
        self.assertEqual(old["workflow"]["status"], "superseded")
        self.assertIsNone(old["validation"])
