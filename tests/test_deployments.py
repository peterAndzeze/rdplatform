import unittest

from rdplatform.deployments import release_eligible


class DeploymentEvidenceTests(unittest.TestCase):
    def test_all_checks_must_match_one_exact_group(self):
        group = {"id": "CG-proof", "commits": [{"repo": "a", "base": "a" * 40, "commit": "b" * 40},
                                              {"repo": "b", "base": "c" * 40, "commit": "d" * 40}]}
        proof = {"passed": True, "returncode": 0, "group": group["id"], "commits": group["commits"]}
        run = {"status": "tracked_verified", "commit_group": group, "integration_review": proof.copy(),
               "integration_validation": proof.copy(), "validation": [
                   {"repo": row["repo"], "commit": row["commit"], "passed": True, "returncode": 0}
                   for row in group["commits"]
               ]}
        self.assertTrue(release_eligible(run))
        run["validation"][0]["commit"] = "e" * 40
        self.assertFalse(release_eligible(run))
        run["validation"][0]["commit"] = group["commits"][0]["commit"]
        run["integration_review"]["group"] = "CG-other"
        self.assertFalse(release_eligible(run))
