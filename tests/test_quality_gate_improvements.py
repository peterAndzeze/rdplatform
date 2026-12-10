import unittest

from rdplatform import improvement_events


def receipt(identifier, group, passed, inventory="commit-inventory"):
    return {"id": identifier, "group": group, "policy": "issue-source-policy-v1", "passed": passed,
            "commits": [{"repo": "orders", "base": "base-orders", "commit": "commit-orders"},
                        {"repo": "inventory", "base": "base-inventory", "commit": inventory}]}


class QualityGateImprovementTests(unittest.TestCase):
    def test_review_does_not_close_failure_and_exact_new_group_recovers_it(self):
        req = {"id": "REQ-1", "project": "P-1"}
        state = {"requirements": {req["id"]: req}}
        run = {"key": "req-1-v1", "requirement": req["id"]}
        failed = receipt("QG-1", "CG-FAILED", False)
        fixed = receipt("QG-2", "CG-FIXED", True, "fixed-inventory")
        improvement_events.note_quality_failure(state, run, failed)
        improvement_events.note_quality_failure(state, run, failed)
        improvement_events.finish_quality_failure(state, run, failed, fixed)
        child, = improvement_events.public(state, run)["children"]
        self.assertEqual((child["status"], child["event_count"], child["manual_resolution_available"]),
                         ("open", 1, False))
        review = {"actor": {"id": "reviewer", "name": "Reviewer"}, "reason": "Validated the finding", "at": "now"}
        improvement_events.review_quality_failure(state, run, failed, review)
        improvement_events.finish_quality_failure(state, run, failed, receipt("QG-1B", "CG-FAILED", True))
        child, = improvement_events.public(state, run)["children"]
        self.assertEqual(child["status"], "open")
        self.assertEqual(child["events"][0]["evidence"]["review"], review)
        improvement_events.finish_quality_failure(state, run, failed, fixed)
        child, = improvement_events.public(state, run)["children"]
        event, = child["events"]
        self.assertEqual((child["status"], event["evidence"]["gate"], event["resolved_by"]["gate"]),
                         ("done", "QG-1", "QG-2"))
        self.assertEqual(event["resolved_by"]["commits"]["inventory"], "fixed-inventory")
