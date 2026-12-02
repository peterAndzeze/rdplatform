import unittest

from rdplatform.promotions import current_test_release


class PromotionEvidenceTests(unittest.TestCase):
    def test_only_the_active_healthy_and_exact_test_release_can_be_promoted(self):
        group = {"id": "CG-source", "commits": [{"repo": "a", "base": "x", "commit": "y"},
                                               {"repo": "b", "base": "z", "commit": "q"}]}
        run = {"key": "req-a-v1", "requirement": "REQ-A", "status": "tracked_verified",
               "commit_group": group}
        stage = {"id": "TD-passed", "run": run["key"], "status": "passed", "group": group,
                 "acceptance": {"passed": True, "group": group["id"]}}
        environment = {"active": "TD-passed", "healthy": "TD-passed", "releases": {"TD-passed": stage}}
        state = {"requirements": {"REQ-A": {"project": "P-A"}}, "test_environments": {"P-A": environment}}
        self.assertEqual(current_test_release(state, run), stage)
        environment["active"] = "TD-new"
        self.assertIsNone(current_test_release(state, run))
        environment["active"] = "TD-passed"
        stage["acceptance"]["group"] = "CG-other"
        self.assertIsNone(current_test_release(state, run))
