"""The human-completion and release barriers must agree on the exact verified artifact."""
import unittest
from copy import deepcopy

from rdplatform import business_gates as gates, release_evidence
from rdplatform.coordination import commit_group


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        repos = ["orders", "stock"]
        source = """# 验收
- AC-01 门店订单五件取消三件，剩余两件并保留优惠券绑定
- AC-02 重复投递同一请求只释放三件库存
- AC-03 最后一件取消，券在首次受理时刻到期则关闭绑定，尚未到期则返还"""
        self.state = {"workspace": "space", "projects": {"p": {"mode": "new", "repos": [{"name": r} for r in repos]}},
                      "requirements": {"R": {"project": "p", "revisions": [{"number": 1, "source": source}]}}}
        run = self.run_data = {"key": "r-v1", "version": 1, "requirement": "R", "code_revision": 2,
                               "status": "tracked_verified", "evidence_revision": 3,
                               "workflow": {"round": 1, "status": "completed",
                                            "development": {"integration": {"sha256": "a"*64}}},
                               "tasks": [{"repo": r, "base": "0"*40, "change": {"commit": str(i+1)*40}}
                                         for i, r in enumerate(repos)]}
        gates.freeze(self.state, run)
        group = run["commit_group"] = commit_group("space", run["key"], run["tasks"])
        run["validation"] = [dict(repo=c["repo"], commit=c["commit"], passed=True, returncode=0) for c in group["commits"]]
        for key in ["integration_review", "integration_validation"]:
            run[key] = dict(group=group["id"], commits=group["commits"], script_sha256="a"*64, passed=True, returncode=0)
        policy = run[gates.POLICY]
        self.outcome = dict(group=group["id"], commits=group["commits"], script_sha256=policy["plan"]["script_sha256"],
                            plan_sha256=policy["plan_sha256"], results=[
                                dict(id=c["id"], repo=c["repo"], passed=True, detail="ok") for c in policy["plan"]["cases"]])

    def test_stale_missing_and_wrong_evidence(self):
        run = self.run_data
        self.assertFalse(release_evidence.eligible(run))
        for field in ("group", "commits", "script_sha256", "plan_sha256", "results"):
            self.assertFalse(gates.record(self.state, run, dict(self.outcome, **{field: None})))
        for value in (1, "ok", None):
            data = deepcopy(self.outcome)
            data["results"][0]["passed"] = value
            self.assertFalse(gates.record(self.state, run, data))
        data = deepcopy(self.outcome)
        data["results"][1] = data["results"][0]
        self.assertFalse(gates.record(self.state, run, data))
        self.assertTrue(gates.record(self.state, run, self.outcome)["passed"])
        self.assertTrue(release_evidence.eligible(run))
        for path in (("integration_review", "returncode"), ("integration_validation", "script_sha256"),
                     ("workflow", "round"), ("code_revision",), ("evidence_revision",), ("validation", 0, "commit"),
                     ("commit_group", "id"), ("tasks", 0, "change", "commit"), (gates.POLICY, "plan_sha256"),
                     (gates.RECEIPTS, 0, "results", 0, "detail"), (gates.POLICY,), (gates.RECEIPTS,)):
            altered = deepcopy(run)
            row = altered
            for key in path[:-1]:
                row = row[key]
            del row[path[-1]]
            self.assertFalse(release_evidence.eligible(altered), path)
        self.state["requirements"]["R"]["revisions"][0]["source"] += "\n- AC-04 新规则"
        self.assertFalse(gates.valid_policy(self.state, run))
        self.assertFalse(gates.record(self.state, run, self.outcome))

    def test_failure_must_come_from_test_and_match_group(self):
        run = self.run_data
        self.outcome["results"][0].update(passed=False, detail="failed")
        self.assertFalse(gates.record(self.state, run, self.outcome)["passed"])
        failure = gates.failure(run)
        self.assertTrue(gates.matches_failure(run, failure))
        self.assertFalse(gates.matches_failure(run, dict(failure, output="fake")))
        self.assertFalse(release_evidence.eligible(run))
        run["commit_group"]["id"] = "other"
        self.assertFalse(gates.matches_failure(run, failure))
        self.assertTrue(release_evidence.eligible({}))
