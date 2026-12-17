"""Standard role outputs only use the current requirement version and verified receipts."""

import json
import unittest
from copy import deepcopy
from hashlib import sha256

from rdplatform import requirement_design, team_evidence
from rdplatform.coordination import commit_group
from rdplatform.domain import CASE_V2, DEFAULT_EMPLOYEES, revision, seed


class TeamEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.state = seed("store-demo")
        self.req = self.state["requirements"]["REQ-042"]
        self.version = revision(2, CASE_V2, status="confirmed")
        self.req["revisions"].append(self.version)
        self.req["active"] = 2
        self.digest = sha256(CASE_V2.encode()).hexdigest()

    def read(self):
        return team_evidence.evidence(self.state, self.req, self.version)

    def test_four_output_contracts_are_read_only_and_show_the_correct_revision(self):
        before = deepcopy(self.state)
        card = self.read()
        self.assertEqual(self.state, before)
        self.assertEqual(list(card), ["intake", "product", "engineering", "qa"])
        self.assertEqual(list(card), [role["id"] for role in team_evidence.ROLES])
        for role in team_evidence.ROLES:
            self.assertTrue(set(role["roles"]) <= {r["role"] for r in DEFAULT_EMPLOYEES})
            self.assertEqual(len(role["fields"]), 3)
            row = card[role["id"]]
            self.assertEqual(list(row["suggestions"]), [field["id"] for field in role["fields"]])
            self.assertRegex(row["fingerprint"], "^[0-9a-f]{64}$")
            self.assertTrue(any("REQ-042" in s and "v2" in s for s in row["sources"]))
        self.assertIn("首次受理时间", card["intake"]["suggestions"]["changes"])
        self.assertNotIn("## 验收", card["intake"]["suggestions"]["changes"])
        self.assertIn("-", card["intake"]["suggestions"]["changes"])
        self.assertIn("首次受理时间", card["product"]["suggestions"]["rules"])
        self.assertIn("AC-03", card["product"]["suggestions"]["acceptance"])
        self.assertIn("AC-03", card["qa"]["suggestions"]["scenarios"])
        self.assertFalse(card["qa"]["suggestions"]["checks"])
        self.assertFalse(card["engineering"]["suggestions"]["commits"])
        first = team_evidence.evidence(self.state, self.req, self.req["revisions"][0])
        self.assertNotIn("首次受理时间", str(first))

    def test_answer_is_separate_from_questions_and_exclusions_never_become_requirements(self):
        link = dict(document="DOC-1", version=5, requirement=self.req["id"], number=2, source_sha256=self.digest,
                    questions=[dict(text="返券以何时为准？", start_line=3), dict(text="新增券种？", start_line=3)],
                    check_subject={"secret": "hidden-subject"})
        self.state["document_links"] = {"REQ-042/2": link}
        initial = self.read()
        link["check"] = dict(revision=1, decisions=[], answers=[
            dict(decision="answered", note="以首次受理的服务端时间为准"),
            dict(decision="dismissed", note="本次不涉及新券种")])
        updated = self.read()
        self.assertEqual(initial["intake"], updated["intake"])
        self.assertIn("返券以何时为准", updated["intake"]["suggestions"]["questions"])
        self.assertIn("服务端时间", updated["product"]["suggestions"]["decisions"])
        self.assertNotIn("本次不涉及新券种", str(updated))
        self.assertNotIn("hidden-subject", str(updated))
        self.assertNotEqual(initial["product"]["fingerprint"], updated["product"]["fingerprint"])
        link["source_sha256"] = "stale"
        self.assertNotIn("服务端时间", str(self.read()))

    def test_approved_design_labels_dependencies_and_rejects_unrelated_or_modified_plans(self):
        self.req["sample"] = False
        plan = dict(requirement=self.req["id"], version=2, source_sha256=self.digest, based_on=3,
                    compatibility="保留旧券编号", release="交外部流水线", clauses=[],
                    tasks=[dict(repo="store-order", requires=[], baseline="a"*40),
                           dict(repo="promotion-service", requires=["store-order"], baseline="b"*40)])
        plan.update(status="approved", sha256=requirement_design._digest(plan))
        self.state["requirement_reviews"] = {self.req["id"]: {"2": {"plan": plan, "revision": 4}}}
        row = self.read()["engineering"]
        self.assertIn("保留旧券编号", row["suggestions"]["compatibility"])
        self.assertIn("promotion-service", row["suggestions"]["tasks"])
        self.assertIn("store-order", row["suggestions"]["tasks"])
        plan["compatibility"] = "假冒旧设计"
        self.assertNotIn("假冒旧设计", str(self.read()))

    def run_with_commits(self):
        self.req["sample"] = False
        key = "req-042-v2"
        tasks = [dict(repo=r, base="a"*40, change={"commit": value*40}) for r, value in
                 (("store-order", "b"), ("promotion-service", "c"))]
        group = commit_group(self.state["workspace"], key, tasks)
        run = dict(key=key, requirement=self.req["id"], kind="tracked", version=2,
                   tasks=tasks, commit_group=group, integration={"sha256": "d"*64})
        self.state["runs"][key] = run
        return run, dict(group=group["id"], commits=group["commits"], script_sha256="d"*64,
                         passed=True, returncode=0, output="secret-in-check-log")

    def test_same_git_group_and_script_required_no_logs_or_false_pass(self):
        run, receipt = self.run_with_commits()
        before = self.read()
        run["integration_review"] = receipt
        reviewed = self.read()
        self.assertEqual(before["product"], reviewed["product"])
        self.assertEqual(before["intake"], reviewed["intake"])
        self.assertIn("研发联调通过", reviewed["engineering"]["suggestions"]["commits"])
        self.assertNotIn("secret-in-check-log", str(reviewed))
        run["integration_validation"] = dict(receipt, passed=False, returncode=1)
        failed = self.read()
        self.assertIn("测试联调失败", failed["qa"]["suggestions"]["checks"])
        self.assertIn("失败", failed["qa"]["suggestions"]["risks"])
        self.assertEqual(reviewed["engineering"], failed["engineering"])
        for changes in (dict(script_sha256="f"*64), dict(group="wrong"), dict(commits=[])):
            run["integration_validation"] = dict(receipt, **changes)
            self.assertNotIn("测试联调通过", str(self.read()))
        run["tasks"][0]["change"]["commit"] = "e"*40
        self.assertNotIn("研发联调通过", str(self.read()))
        self.assertNotIn(run["commit_group"]["id"], str(self.read()))

    def test_frozen_workflow_driver_and_store_validation_match_the_current_group(self):
        run, receipt = self.run_with_commits()
        run["workflow"] = dict(development=dict(integration=run.pop("integration")))
        run["integration_review"] = receipt
        run["integration_validation"] = receipt
        run["validation"] = [dict(repo=c["repo"], commit=c["commit"], passed=True, returncode=0,
                                  output="raw-test-log") for c in receipt["commits"]]
        report = self.read()
        self.assertIn("测试联调通过", report["qa"]["suggestions"]["checks"])
        self.assertIn("store-order 仓库检查通过", report["qa"]["suggestions"]["checks"])
        self.assertNotIn("raw-test-log", str(report))
        run["validation"][0]["commit"] = "a"*40
        run["workflow"]["development"]["integration"]["sha256"] = "f"*64
        self.assertFalse(self.read()["qa"]["suggestions"]["checks"])

    def test_only_reviewed_assignments_are_suggested_before_approval(self):
        link = dict(document="DOC-1", version=5, requirement=self.req["id"], number=2, source_sha256=self.digest,
                    facts=[dict(text="过期券关闭绑定"), dict(text="暂不做")],
                    check=dict(revision=1, answers=[], decisions=[
                        dict(decision="adopted", repos=["promotion-service"], note="首受时间"),
                        dict(decision="dismissed", repos=[], note="不在范围")]))
        self.state["document_links"] = {"REQ-042/2": link}
        row = self.read()["engineering"]["suggestions"]["tasks"]
        self.assertIn("promotion-service", row)
        self.assertIn("过期券关闭绑定", row)
        self.assertNotIn("暂不做", row)
        self.assertNotIn("已批准", row)

    def test_sample_scenarios_cannot_be_used_for_another_commit(self):
        commits = {"store-order": "a"*40, "promotion-service": "b"*40}
        run = dict(key="req-042-v2", requirement="REQ-042", version=2,
                   tasks=[dict(repo=r, change={"commit": sha}) for r, sha in commits.items()],
                   tests=[dict(id="AC-03", passed=True)], test_commits=dict(commits))
        self.state["runs"][run["key"]] = run
        self.assertIn("AC-03", self.read()["qa"]["suggestions"]["checks"])
        run["test_commits"]["store-order"] = "f"*40
        self.assertFalse(self.read()["qa"]["suggestions"]["checks"])

    def test_sensitive_text_and_non_visible_run_excluded_and_non_displayed_tail_still_hashed(self):
        run, receipt = self.run_with_commits()
        run["requirement"] = "other"
        run["integration_review"] = receipt
        self.req["revisions"][-1] = self.version = revision(2, "# 规则\n- api_key=must-not-leak\n- " + "规"*2400)
        before = self.read()
        self.assertNotIn("must-not-leak", json.dumps(before))
        self.assertNotIn("研发联调通过", str(before))
        self.assertTrue(all(len(v) <= 2000 for r in before.values() for v in r["suggestions"].values()))
        self.version["source"] += "补充"
        self.assertNotEqual(self.read()["product"]["fingerprint"], before["product"]["fingerprint"])
