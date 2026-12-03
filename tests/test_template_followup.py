import unittest
from unittest.mock import patch

from rdplatform import delivery_trace, improvement_events, template_improvements, templates
from rdplatform.domain import Actor, PlatformError


class TemplateFollowupTests(unittest.TestCase):
    def setUp(self):
        self.actor = Actor("Tester", "test", "editor", "tester")
        self.state = {"requirements": {req: {"project": "project", "active": 1} for req in ("REQ-ORIGIN", "REQ-LATER")}}
        self.origin = {"key": "origin", "requirement": "REQ-ORIGIN", "version": 1,
                       "tasks": [{"repo": repo} for repo in ("matched", "other")]}
        failed = self.check(self.origin, "a", False)
        self.item = {"id": "change", "run": "origin", "node": "requirements_review", "value": "Check Git evidence",
                     "applied_revision": 2, "status": "approved", "source": {"kind": "conversation_rework",
                         "conversation": {"failed": failed}}}
        snapshot = {"project": "project", "nodes": {"requirements_review": {
            "improvement": "change", "value": self.item["value"]}}}
        snapshot["sha256"] = templates.snapshot_sha256(snapshot)
        self.later = {"key": "later", "requirement": "REQ-LATER", "version": 1, "code_revision": 1,
                      "workflow": {"round": 1, "code_revision": 1, "template": snapshot, "stages": [], "history": []}}
        self.state.update(runs={"origin": self.origin, "later": self.later},
                          template_improvements={"project": {"change": self.item}})

    def check(self, run, oid, passed, *, other=True, archive=True):
        receipts = [{"repo": repo, "commit": oid * 40, "suite": repo + "-tests", "passed": outcome,
                     "input": "git_archive" if archive else "remote"} for repo, outcome in
                    (("matched", passed), ("other", other))]
        trace = delivery_trace.check(self.state, run, self.actor, "test", passed and other, repositories=receipts)
        if run.get("workflow"):
            template_improvements.observe_check(self.state, run, trace, repositories=receipts)
        return trace

    def accept(self):
        self.step = {"id": "product", "role": "产品", "handoff": "product-handoff", "accepted_at": "now",
                     "assignee": {"id": "ai-employee"}}
        self.later["workflow"]["stages"] = [self.step]
        self.later["handoffs"] = [{"id": "product-handoff", "accepted_actor": "ai-employee", "accepted_at": "now",
                                   "target_role": "产品", "next_step": self.item["value"], "snapshot": {
                                       "template": self.later["workflow"]["template"],
                                       "delivery": {"key": "later"}, "requirement": {"id": "REQ-LATER", "number": 1}}}]

    def worker_check(self, oid, passed, **kwargs):
        self.later["tasks"] = [{"repo": repo, "change": {"commit": oid * 40}} for repo in ("matched", "other")]
        return self.check(self.later, oid, passed, **kwargs)

    def followup(self, visible=True):
        return template_improvements.followup(self.state, self.item, [self.later] if visible else [])

    def recurrence(self):
        self.accept()
        with patch.object(template_improvements, "freeze", return_value=self.later["workflow"]["template"]):
            self.worker_check("c", False)
        board = improvement_events._board(self.state, self.later)
        event = next(row for row in board["events"].values() if row["source"] == "template_followup_failure")
        return board, event, board["children"][event["child"]]

    def review_payload(self, event, child, *, resolution="verified", trace=None):
        payload = {"event": event["id"], "child": child["id"], "revision": child["revision"],
                   "resolution": resolution, "reason": "Reviewed the fixed Git scope"}
        if trace:
            payload["recovery"] = trace["id"]
        return payload

    def review(self, payload):
        return template_improvements.apply(self.state, self.later, self.actor, "review_template_followup", payload)

    def test_freeze_accept_and_fixed_git_receipts_are_separate(self):
        self.worker_check("b", True)
        self.assertEqual((self.followup()["frozen"], self.followup()["accepted"], self.followup()["checked"]), (1, 0, 0))
        self.accept()
        self.worker_check("b", True, archive=False)
        self.assertEqual((self.followup()["accepted"], self.followup()["checked"]), (1, 0))
        self.worker_check("b", True, other=False)
        self.assertEqual((self.followup()["checked"], self.followup()["failed"]), (1, 1))
        self.assertFalse(any(e["source"] == "template_followup_failure"
                             for e in improvement_events._board(self.state, self.later)["events"].values()))
        with patch.object(template_improvements, "freeze", return_value=self.later["workflow"]["template"]):
            first = self.worker_check("c", False)
            self.worker_check("c", False)
        events = improvement_events._board(self.state, self.later)["events"]
        followups = [e for e in events.values() if e["source"] == "template_followup_failure"]
        self.assertEqual(len(followups), 1)
        self.assertEqual(followups[0]["evidence"]["trace"], first["id"])
        self.assertEqual(followups[0]["evidence"]["suites"], {"repo:matched": "matched-tests"})
        self.item["status"] = "rolled_back"
        passed = self.worker_check("d", True)
        report = self.followup()
        self.assertEqual((report["checked"], report["passed"], report["failed"]), (1, 1, 1))
        self.assertEqual(report["checks"][0]["trace"], passed["id"])
        self.assertEqual(report["checks"][0]["handoff"], "product-handoff")
        self.assertEqual(self.followup(visible=False)["checks"], [])

    def test_wrong_handoff_and_suspended_snapshot_cannot_claim_use(self):
        self.accept()
        self.later["handoffs"][0]["next_step"] = "Unrelated guidance"
        self.worker_check("b", True)
        self.assertEqual(self.followup()["accepted"], 0)
        self.later["workflow"]["template"]["nodes"]["requirements_review"]["suspended"] = True
        self.assertEqual(self.followup()["frozen"], 0)

    def test_integration_requires_same_script_and_contract_failure_to_open_task(self):
        def integration_check(run, commit, script, failure_kind):
            receipt = {"group": commit, "commits": [{"repo": "matched", "commit": commit * 40}],
                       "suite": "integration-suite", "script_sha256": script, "passed": False,
                       "failure_kind": failure_kind}
            trace = delivery_trace.check(self.state, run, self.actor, "review", False, integration=receipt)
            if run is self.later:
                template_improvements.observe_check(self.state, run, trace, integration=receipt)
            return trace

        self.item["source"]["conversation"]["failed"] = integration_check(self.origin, "a", "script", "contract")
        self.accept()
        integration_check(self.later, "b", "different", "contract")
        self.assertEqual(self.followup()["checked"], 0)
        integration_check(self.later, "c", "script", "execution")
        self.assertEqual(self.followup()["checked"], 1)
        events = improvement_events._board(self.state, self.later)["events"]
        self.assertFalse(any(e["source"] == "template_followup_failure" for e in events.values()))
        with patch.object(template_improvements, "freeze", return_value=self.later["workflow"]["template"]):
            integration_check(self.later, "d", "script", "contract")
        self.assertEqual(sum(e["source"] == "template_followup_failure" for e in events.values()), 1)

    def test_generic_resolution_leaves_recurrence_for_individual_review(self):
        _, event, child = self.recurrence()
        improvement_events._insert(self.state, self.later, "confirmed_friction", "separate", "workflow", None, {})
        improvement_events.decide(self.state, self.later, self.actor, improvement_events.RESOLVE,
                                  {"child": child["id"], "revision": child["revision"],
                                   "resolution": "done", "reason": "Only handled the other event"})
        self.assertEqual(event["state"], "open")
        self.assertEqual(self.followup()["pending_review"], 1)
        decision = self.review(self.review_payload(event, child, resolution="dismiss"))
        self.assertEqual(decision["followup_review"]["resolution"], "dismiss")
        self.assertNotIn("recovery", decision["followup_review"])
        self.assertEqual(self.followup()["dismissed_review"], 1)

    def test_recovery_requires_latest_verified_receipt_and_human_confirmation(self):
        _, event, child = self.recurrence()
        passed = self.worker_check("d", True)
        self.assertEqual(event["state"], "open")
        self.assertEqual(self.followup()["verified_recovery"], 0)
        self.worker_check("d", True, other=False)
        with self.assertRaises(PlatformError) as stale:
            self.review(self.review_payload(event, child, trace=passed))
        self.assertEqual(stale.exception.status, 409)
        self.worker_check("d", True)
        self.later["workflow"]["round"] += 1
        with self.assertRaises(PlatformError):
            self.review(self.review_payload(event, child, trace=passed))
        latest = self.worker_check("d", True)
        payload = self.review_payload(event, child, trace=latest)
        result = self.review(payload)
        self.assertEqual(result["followup_review"]["recovery"]["trace"], latest["id"])
        self.assertEqual(result["followup_review"]["recovery"]["kind"], "changed_commit")
        self.assertEqual(result["followup_review"]["actor"]["id"], self.actor.identity)
        self.assertEqual(self.review(payload), result)
        self.assertEqual(self.followup()["verified_recovery"], 1)

    def test_same_commit_rerun_is_distinct_from_changed_commit(self):
        _, event, child = self.recurrence()
        passed = self.worker_check("c", True)
        review = self.review(self.review_payload(event, child, trace=passed))["followup_review"]
        self.assertEqual(review["recovery"]["kind"], "rerun")

    def test_reassociated_commit_is_stale_until_workflow_runs_new_checks(self):
        _, event, child = self.recurrence()
        passed = self.worker_check("d", True)
        self.later["code_revision"] += 2
        with self.assertRaises(PlatformError) as stale:
            self.review(self.review_payload(event, child, trace=passed))
        self.assertEqual(stale.exception.status, 409)

    def test_a_fresh_same_commit_failure_reopens_the_reviewed_event_once(self):
        board, event, child = self.recurrence()
        passed = self.worker_check("c", True)
        payload = self.review_payload(event, child, trace=passed)
        self.review(payload)
        with patch.object(template_improvements, "freeze", return_value=self.later["workflow"]["template"]):
            new_failure = self.worker_check("c", False)
            revision = child["revision"]
            self.worker_check("c", False)
        self.assertEqual(event["state"], "open")
        self.assertEqual(event["evidence"]["trace"], new_failure["id"])
        self.assertEqual(event["followup_history"][0]["recovery"]["trace"], passed["id"])
        self.assertEqual(child["revision"], revision)
        self.assertEqual(sum(row["source"] == "template_followup_failure" for row in board["events"].values()), 1)
        with self.assertRaises(PlatformError):
            self.review(payload)

    def test_pr_baseline_matches_the_full_registered_commit_map_and_failing_pr_repository(self):
        self.origin["tasks"] = [{"repo": name, "change": {"commit": "b" * 40}} for name in ("matched", "other")]
        source = {"kind": "pr_review", "pr": {"repo": "matched", "head": "b" * 40, "group": "group"}}
        wrong_sha = self.check(self.origin, "a", False)
        wrong_repo = self.check(self.origin, "b", True, other=False)
        unproven = self.check(self.origin, "b", False, archive=False)
        legacy = self.check(self.origin, "b", False, archive=False)
        del legacy["suites"]
        matching = self.check(self.origin, "b", False)
        with patch.object(improvement_events, "registered_group", return_value={"id": "group", "commits": [
                {"repo": task["repo"], "commit": task["change"]["commit"]} for task in self.origin["tasks"]]}):
            self.assertIsNone(template_improvements._source_failure(self.state, self.origin, source, wrong_sha["id"]))
            self.assertIsNone(template_improvements._source_failure(self.state, self.origin, source, wrong_repo["id"]))
            self.assertIsNone(template_improvements._source_failure(self.state, self.origin, source, unproven["id"]))
            options = template_improvements._baseline_source(self.state, self.origin, source)["failure_options"]
            self.assertEqual([option["id"] for option in options], [matching["id"]])
            proof = template_improvements._source_failure(self.state, self.origin, source, matching["id"])
            self.assertEqual(proof["failing_suites"], {"repo:matched": "matched-tests"})
            self.assertEqual(proof["commits"], {"matched": "b" * 40, "other": "b" * 40})

    def test_friction_baseline_only_uses_directly_confirmed_failed_git_trace(self):
        old = self.check(self.origin, "b", False)
        chosen = self.check(self.origin, "c", False)
        source = {"kind": "friction", "evidence": ["review", chosen["id"], "feedback"]}
        self.assertIsNone(template_improvements._source_failure(self.state, self.origin, source, old["id"]))
        self.assertEqual(template_improvements._source_failure(self.state, self.origin, source, chosen["id"])["id"],
                         chosen["id"])

    def test_non_conversation_template_tracks_use_with_and_without_baseline(self):
        self.accept()
        original = self.item["source"]["conversation"]["failed"]
        source = self.item["source"] = {"kind": "friction", "evidence": ["review", original["id"], "feedback"]}
        self.worker_check("b", True)
        self.assertEqual(self.followup()["comparison"], "missing_baseline")
        self.assertEqual((self.followup()["accepted"], self.followup()["checked"]), (1, 0))
        self.item["failure_baseline"] = template_improvements._source_failure(self.state, self.origin, source, original["id"])
        self.worker_check("c", True)
        self.assertEqual(self.followup()["comparison"], "ready")
        self.assertEqual((self.followup()["checked"], self.followup()["passed"]), (1, 1))
