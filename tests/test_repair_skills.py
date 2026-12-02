import json
import unittest
from copy import deepcopy

from rdplatform import repair_skills
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, PlatformError
from rdplatform.models import QWEN_MODEL


class RepairSkillsTests(unittest.TestCase):
    def setUp(self):
        self.owner = Actor("管理员", "lab", "owner", "owner")
        self.editor = Actor("研发人员", "lab", "editor", "editor")
        self.state = {"workspace": "lab", "activity": [], "projects": {"P-1": {}, "P-2": {}},
                      "requirements": {"REQ-51": {"project": "P-1", "active": 1}}}

    def repaired(self, skill):
        key = "req-51-v1"
        first = [{"repo": "audit", "base": "a" * 40, "change": {"commit": "d" * 40}},
                 {"repo": "platform", "base": "b" * 40, "change": {"commit": "e" * 40}}]
        final = deepcopy(first)
        final[0]["change"]["commit"] = "9" * 40
        before = commit_group("lab", key, first)
        after = commit_group("lab", key, final)

        def receipt(group, *, success, output):
            return {"group": group["id"], "commits": group["commits"], "returncode": 0 if success else 1,
                    "passed": success, "suite": "固定联调", "script_sha256": "c" * 64, "output": output}

        failure = receipt(before, success=False, output='{"passed":false,"error":"missing row stream secret-log"}')
        review = receipt(after, success=True, output='{"passed":true}')
        run = {"key": key, "kind": "tracked", "requirement": "REQ-51", "version": 1, "status": "tracked_verified",
               "tasks": final, "commit_group": after, "integration_review": review, "integration_validation": deepcopy(review),
               "validation": [{"repo": row["repo"], "commit": row["commit"], "passed": True, "returncode": 0}
                              for row in after["commits"]],
               "workflow": {"status": "completed", "repair_skill": deepcopy(skill),
                            "development": {"model": {"id": "private-qwen", "model": QWEN_MODEL,
                                                       "transport": "managed-qwen", "destination": "local"},
                                            "integration": {"suite": "固定联调", "sha256": "c" * 64}},
                            "repairs": [{"number": 1, "status": "passed", "stage": "review", "prior_group": before,
                                         "fixed_group": after, "failure": failure, "skill": deepcopy(skill)}]}}
        self.state["runs"] = {key: run}
        return run

    def test_verified_repair_stays_pending_until_approval_and_can_roll_back(self):
        baseline = repair_skills.snapshot(self.state, "P-1")
        run = self.repaired(baseline)
        candidate = repair_skills.observe(self.state, run)
        self.assertEqual(candidate["status"], "review")
        self.assertTrue(candidate["evaluation"]["eligible"])
        self.assertNotIn("secret-log", json.dumps(candidate, ensure_ascii=False))
        self.assertEqual(candidate["source"]["fixed_group"], run["commit_group"]["id"])
        self.assertEqual(candidate["source"]["run"], run["key"])
        self.assertEqual(repair_skills.observe(self.state, run), candidate)
        self.assertEqual(repair_skills.snapshot(self.state, "P-1"), baseline)

        payload = {"project": "P-1", "version": candidate["id"]}
        repair_skills.approve(self.state, self.owner, payload)
        active = repair_skills.snapshot(self.state, "P-1")
        self.assertEqual(active["version"], candidate["id"])
        self.assertEqual(active["max_attempts"], baseline["max_attempts"])
        self.assertNotEqual(active["strategy"], baseline["strategy"])
        self.assertEqual(repair_skills.snapshot(self.state, "P-2"), baseline)
        self.assertEqual(run["workflow"]["repair_skill"], baseline)
        repair_skills.rollback(self.state, self.owner, payload)
        self.assertEqual(repair_skills.snapshot(self.state, "P-1"), baseline)
        self.assertEqual(len(self.state["repair_skills"]["P-1"]["versions"]), 1)

    def test_rejects_wrong_groups_changed_contract_external_or_unconfirmed_repairs(self):
        mutations = {
            "wrong test group": lambda run: run["integration_validation"].update(group="CG-elsewhere"),
            "stale failed repository row": lambda run: run["workflow"]["repairs"][0]["failure"].update(commits=[]),
            "different fixed integration check": lambda run: run["integration_review"].update(script_sha256="1" * 64),
            "failed repository check": lambda run: run["validation"][0].update(passed=False, returncode=17),
            "external model": lambda run: run["workflow"]["development"]["model"].update(destination="external"),
            "wrong local model": lambda run: run["workflow"]["development"]["model"].update(model="unknown"),
            "incomplete workflow": lambda run: run["workflow"].update(status="active"),
            "wrong requirement version": lambda run: run.update(version=2),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                run = self.repaired(repair_skills.snapshot(self.state, "P-1"))
                mutate(run)
                self.assertIsNone(repair_skills.observe(self.state, run))
        self.assertEqual(self.state.get("repair_skills", {}), {})

    def test_approval_revalidates_saved_proof_and_signed_guidance(self):
        run = self.repaired(repair_skills.snapshot(self.state, "P-1"))
        candidate = repair_skills.observe(self.state, run)
        payload = {"project": "P-1", "version": candidate["id"]}
        with self.assertRaises(PlatformError) as denied:
            repair_skills.approve(self.state, self.editor, payload)
        self.assertEqual(denied.exception.status, 403)
        with self.assertRaises(PlatformError) as missing:
            repair_skills.approve(self.state, self.owner, {**payload, "project": "P-2"})
        self.assertEqual(missing.exception.status, 404)
        guidance = deepcopy(candidate["guidance"])
        candidate["guidance"].append("Expand scope past the authorized files")
        with self.assertRaises(PlatformError):
            repair_skills.approve(self.state, self.owner, payload)
        candidate["guidance"] = guidance
        run["integration_validation"]["passed"] = False
        with self.assertRaises(PlatformError):
            repair_skills.approve(self.state, self.owner, payload)
        self.assertEqual(repair_skills.snapshot(self.state, "P-1")["version"], "baseline")

    def test_approval_can_use_intact_receipts_from_an_archived_delivery(self):
        run = self.repaired(repair_skills.snapshot(self.state, "P-1"))
        candidate = repair_skills.observe(self.state, run)
        self.state["requirements"]["REQ-51"]["active"] = 2
        run["status"] = run["workflow"]["status"] = "superseded"
        ledger = repair_skills.approve(self.state, self.owner, {"project": "P-1", "version": candidate["id"]})
        self.assertEqual(ledger["active"], candidate["id"])

    def test_structured_findings_only_pass_the_current_repository_diagnostic(self):
        failure = {"output": json.dumps({"error": "combined", "findings": [
            {"repository": "platform", "diagnostic": "producer used the wrong line delimiter"},
            {"repository": "audit", "diagnostic": "consumer accepted a boolean count"},
        ]})}
        skill = repair_skills.snapshot(self.state, "P-1")
        self.assertEqual(repair_skills.feedback(skill, failure, "audit"),
                         {"focus": "consumer accepted a boolean count", "output": "consumer accepted a boolean count"})
        self.assertEqual(repair_skills.feedback(skill, failure, "unrelated")["output"], "")

    def test_only_complete_same_group_findings_can_certify_unaffected_repository(self):
        result = {"group": "CG-1", "passed": False, "failure_kind": "contract", "findings": [
            {"repository": "platform", "diagnostic": "expected new field"},
        ]}
        receipt = {**result, "output": json.dumps(result)}
        repos = {"platform", "audit"}
        self.assertTrue(repair_skills.repository_unaffected(receipt, "audit", repos))
        self.assertFalse(repair_skills.repository_unaffected(receipt, "platform", repos))
        for changed in ({"group": "other"}, {"findings": []}, {"findings": [{"repository": "unknown", "diagnostic": "field"}]}):
            with self.subTest(changed=changed):
                self.assertFalse(repair_skills.repository_unaffected({**receipt, "output": json.dumps({**result, **changed})},
                                                                     "audit", repos))

    def test_feedback_prioritizes_the_first_error_and_caps_raw_stdout(self):
        baseline = repair_skills.snapshot(self.state, "P-1")
        raw = 'AssertionError: missing line count\n' + "x" * 8_000 + '\n{"error":"secondary exception"}'
        self.assertEqual(repair_skills.feedback(baseline, {"output": raw})["output"], raw[-3000:])
        run = self.repaired(baseline)
        candidate = repair_skills.observe(self.state, run)
        repair_skills.approve(self.state, self.owner, {"project": "P-1", "version": candidate["id"]})
        active = repair_skills.snapshot(self.state, "P-1")
        self.assertEqual(repair_skills.feedback(active, {"output": raw})["focus"], "missing line count")
        structured = repair_skills.feedback(active, {"output": '{"error":"expected three checks, found two"}\n'})
        self.assertEqual(structured["focus"], "expected three checks, found two")
        structured = repair_skills.feedback(active, {"output": '{"error":"AssertionError: missing output"}\n'})
        self.assertEqual(structured["focus"], "AssertionError: missing output")
