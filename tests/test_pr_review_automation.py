import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, improvement_events, maintenance, pr_review_automation
from rdplatform.domain import Actor, PlatformError, seed
from rdplatform.platform import Platform


class ReviewAutomationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.platform = Platform(Path(tmp.name), tracked_repos={})
        self.owner = Actor("Owner", "engineering", "owner", "owner")
        self.editor = Actor("Editor", "engineering", "editor", "editor")
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.editor))
        self.project, self.run, self.repo = "P-1", "req-1-v1", "producer"
        self.comment = "复核历史订单时请沿用首次受理时间口径"
        self.commit = "c" * 40
        self.receipt = {"category": "knowledge", "method": "local_model", "request": "qwen-1",
                        "comment_sha256": sha256(self.comment.encode()).hexdigest(), "evidence_sha256": "0" * 64}
        with self.platform.store.transaction() as db:
            state = seed(self.owner.workspace)
            state["projects"][self.project] = {"id": self.project, "name": "项目", "repos": [{"name": self.repo}]}
            state["requirements"]["REQ-1"] = {"id": "REQ-1", "project": self.project, "active": 1}
            state["agents"] = [{"role": "研发", "name": "研判工"}]
            self.employee = access.employee_id(state["agents"][0])
            target = {"repo": self.repo, "repository": "team/producer", "pull": 4, "commit": self.commit,
                      "branch": "ai-rd/engineering/req-1-v1/" + self.commit}
            group = {"id": "group-1"}
            run = {"key": self.run, "requirement": "REQ-1", "kind": "tracked", "version": 1,
                   "tasks": [{"repo": self.repo, "change": {"commit": self.commit}}],
                   "status": "tracked_verified", "commit_group": group,
                   "workflow": {"development": {"remote_pr": {self.repo: {"repository": "team/producer"}}}},
                   "remote_delivery": {"group": group, "repositories": [target]}}
            state["runs"][self.run] = run
            proof = {"repo": self.repo, "head": self.commit, "group": "group-1", "pull": 4, "comment": 9,
                     "branch": target["branch"], "body_sha256": sha256(self.comment.encode()).hexdigest()}
            improvement_events._insert(state, run, "pull_request_review_comment", (self.repo, 4, 9),
                                       "review", self.repo, proof)
            self.platform.store.save(db, self.owner.workspace, state)
        self.op("set_access_grant", project=self.project, kind="employee", subject=self.employee,
                repos=[self.repo], environments={"test": ["read"]})
        self.op("set_access_grant", project=self.project, kind="member", subject=self.editor.identity,
                repos=[self.repo], environments={"test": ["read"]})

    def op(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def child(self):
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
            return improvement_events.public(state, state["runs"][self.run])["children"][0]

    def test_expired_lease_can_resume_then_only_new_receipt_is_saved(self):
        worker = self.platform.pr_review_automation
        self.op("set_pr_review_automation", project=self.project, enabled=True, daily_limit=20, revision=0)
        draft = self.child()
        with patch.object(worker, "clock", return_value=100):
            old = worker.claim()
            self.assertIsNotNone(old)
            self.assertIsNone(worker.claim())
        with patch.object(worker, "clock", return_value=200):
            renewed = worker.claim()
            self.assertIsNotNone(renewed)
            self.assertFalse(worker.finish(old, self.receipt))
            self.assertTrue(worker.finish(renewed, self.receipt))
        child = self.child()
        analysis = child["events"][0]["analysis"]
        self.assertEqual((analysis["status"], analysis["attempts"], analysis["suggestion"]["request"]),
                         ("suggested", 2, "qwen-1"))
        self.assertEqual(child["status"], "open")
        with self.assertRaises(PlatformError) as stale:
            self.platform.apply(self.editor, "route_delivery_improvement", {
                "run": self.run, "child": draft["id"], "revision": draft["revision"],
                "resolution": "knowledge", "reason": "旧页面"})
        self.assertEqual(stale.exception.status, 409)

    def test_revoked_employee_and_stale_machine_cannot_route_after_manual_takeover(self):
        worker = self.platform.pr_review_automation
        self.op("set_pr_review_automation", project=self.project, enabled=True, daily_limit=20, revision=0)
        claimed = worker.claim()
        self.op("revoke_access_grant", project=self.project, kind="employee", subject=self.employee)
        self.assertFalse(worker.finish(claimed, self.receipt))
        self.assertEqual(self.child()["events"][0]["analysis"]["status"], "handover")
        child = self.child()
        result = self.platform.apply(self.editor, "route_delivery_improvement", {
            "run": self.run, "child": child["id"], "revision": child["revision"],
            "resolution": "knowledge", "reason": "独立核对原 PR"})
        self.assertEqual(result["events"][0]["analysis"]["status"], "manual")
        self.assertFalse(worker.finish(claimed, self.receipt))

    def test_retry_limit_and_daily_budget_survive_new_worker(self):
        worker = self.platform.pr_review_automation
        self.op("set_pr_review_automation", project=self.project, enabled=True, daily_limit=3, revision=0)
        for clock in (100, 115, 175):
            with patch.object(worker, "clock", return_value=clock):
                job = worker.claim()
                self.assertIsNotNone(job)
                self.assertTrue(worker.finish(job, failure=pr_review_automation.AnalysisError("model_reply", request="qa-invalid")))
                self.assertIsNone(worker.claim())
        child = self.child()
        analysis = child["events"][0]["analysis"]
        self.assertEqual((analysis["status"], analysis["attempts"]), ("handover", 3))
        self.assertIn("qa-invalid", [entry.get("request") for entry in analysis["history"]])
        self.op("retry_pr_review_automation", run=self.run, child=child["id"], revision=child["revision"])
        restarted = pr_review_automation.Worker(self.platform)
        with patch.object(restarted, "clock", return_value=176):
            self.assertIsNone(restarted.claim())
        with patch.object(restarted, "clock", return_value=90_000):
            self.assertIsNotNone(restarted.claim())

    def test_comment_output_must_quote_source_and_cloud_is_never_contacted(self):
        model = {"provider": "local", "base_url": "http://127.0.0.1:8795/v1", "model": "qwen"}
        def response(quote):
            import json
            return {"id": "chatcmpl-qa-model-request", "choices": [{"message": {
                "content": json.dumps({"category": "knowledge", "quote": quote})}}]}
        with patch.object(pr_review_automation.model_transport, "chat", return_value=response("并不存在于原文")) as chat:
            with self.assertRaises(pr_review_automation.AnalysisError) as invalid:
                pr_review_automation.suggest(model, self.comment, None)
            self.assertEqual(invalid.exception.request, "chatcmpl-qa-model-request")
            sent = chat.call_args.args[1]["messages"][-1]["content"]
            self.assertIn(self.comment, sent)
            self.assertNotIn(self.commit, sent)
        leaked_id = response("private_source")
        leaked_id["id"] = "chatcmpl-private_source_comment"
        with patch.object(pr_review_automation.model_transport, "chat", return_value=leaked_id):
            answer = pr_review_automation.suggest(model, "private_source_comment", None)
            self.assertTrue(answer["request"].startswith("sha256:"))
            self.assertNotIn("private_source_comment", str(answer))
        with patch.object(pr_review_automation.model_transport, "chat", return_value=response("首次受理时间")) as chat:
            answer = pr_review_automation.suggest(model, self.comment, None)
            self.assertEqual(answer["category"], "knowledge")
            self.assertNotIn("首次受理时间", str(answer))
            chat.reset_mock()
            with self.assertRaises(pr_review_automation.AnalysisError):
                pr_review_automation.suggest({**model, "provider": "chat"}, self.comment, None)
            chat.assert_not_called()

    def test_signed_edits_and_deletes_revoke_old_proposal_and_pending_derived_work(self):
        worker = self.platform.pr_review_automation
        self.op("set_pr_review_automation", project=self.project, enabled=True, daily_limit=20, revision=0)
        scope = {"workspace": self.owner.workspace, "project": self.project,
                 "repo": self.repo, "remote_repository": "team/producer"}
        branch = "ai-rd/engineering/req-1-v1/" + self.commit

        def submit(action, body, stamp):
            raw = {"repository": {"full_name": "team/producer"}, "action": action,
                   "pull_request": {"number": 4, "head": {"sha": self.commit, "ref": branch}},
                   "comment": {"id": 9, "commit_id": self.commit, "user": {"type": "User"},
                               "body": body, "updated_at": stamp}}
            return self.platform.receive_improvement_event(scope, "pull_request_review_comment", raw)

        signed_old = worker.claim()
        old_child = self.child()
        self.assertEqual(submit("edited", "新内容由当前提交的验收决定", "2026-12-02T10:00:01Z"), "accepted")
        self.assertFalse(worker.finish(signed_old, self.receipt))
        self.assertNotIn("analysis", self.child()["events"][0])
        self.assertEqual(submit("edited", "过时内容", "2026-12-02T10:00:00Z"), "duplicate")
        self.assertEqual(submit("edited", "同秒产生不同内容", "2026-12-02T10:00:01Z"), "accepted")
        self.assertEqual(submit("edited", "新内容由当前提交的验收决定", "2026-12-02T10:00:01Z"), "duplicate")
        self.assertEqual(self.child()["events"][0]["analysis"]["reason"], "ambiguous_edit")
        self.assertIsNone(worker.claim())
        self.assertEqual(submit("edited", "可确认的新修订", "2026-12-02T10:00:02Z"), "accepted")
        self.assertNotIn("analysis", self.child()["events"][0])
        with self.assertRaises(PlatformError) as stale:
            self.op("route_delivery_improvement", run=self.run, child=old_child["id"], revision=old_child["revision"],
                    resolution="knowledge", reason="旧版本")
        self.assertEqual(stale.exception.status, 409)
        current = self.child()
        self.op("route_delivery_improvement", run=self.run, child=current["id"], revision=current["revision"],
                resolution="knowledge", reason="确认当前内容")
        self.assertEqual(submit("deleted", None, "2026-12-02T10:00:02Z"), "accepted")
        self.assertEqual(submit("created", self.comment, "2026-12-02T09:59:59Z"), "duplicate")
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
            board = improvement_events.public(state, state["runs"][self.run])
        self.assertEqual(board["summary"], {"open": 0, "done": 0, "withdrawn": 2})

    def test_metrics_use_human_reviews_as_adoption_denominator(self):
        worker = self.platform.pr_review_automation
        self.op("set_pr_review_automation", project=self.project, enabled=True, daily_limit=20, revision=0)
        self.assertTrue(worker.finish(worker.claim(), self.receipt))
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
        report = pr_review_automation.public_policy(state, self.project)["metrics"]
        self.assertEqual((report["local_suggestions"], report["model_reviewed"], report["model_adopted"]), (1, 0, 0))

        child = self.child()
        self.op("route_delivery_improvement", run=self.run, child=child["id"], revision=child["revision"],
                resolution="diagnosis", reason="人工复核后改派")
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
        report = pr_review_automation.public_policy(state, self.project)["metrics"]
        self.assertEqual((report["local_suggestions"], report["model_reviewed"], report["model_adopted"]), (1, 1, 0))
        self.assertEqual(report["human_overrides"], 1)
