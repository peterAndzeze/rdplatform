import unittest
from unittest.mock import patch

from rdplatform import delivery_trace, improvement_events, template_improvements, templates
from rdplatform.domain import Actor


class TemplateFollowupTests(unittest.TestCase):
    def setUp(self):
        self.actor = Actor("Tester", "test", "editor", "tester")
        self.state = {"requirements": {req: {"project": "project"} for req in ("REQ-ORIGIN", "REQ-LATER")}}
        self.origin = {"key": "origin", "requirement": "REQ-ORIGIN", "version": 1}
        failed = self.check(self.origin, "a", False)
        self.item = {"id": "change", "run": "origin", "node": "requirements_review", "value": "Check Git evidence",
                     "applied_revision": 2, "status": "approved", "source": {"kind": "conversation_rework",
                         "conversation": {"failed": failed}}}
        snapshot = {"project": "project", "nodes": {"requirements_review": {
            "improvement": "change", "value": self.item["value"]}}}
        snapshot["sha256"] = templates.snapshot_sha256(snapshot)
        self.later = {"key": "later", "requirement": "REQ-LATER", "version": 1,
                      "workflow": {"round": 1, "template": snapshot, "stages": [], "history": []}}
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
        return self.check(self.later, oid, passed, **kwargs)

    def followup(self, visible=True):
        return template_improvements.followup(self.state, self.item, [self.later] if visible else [])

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
