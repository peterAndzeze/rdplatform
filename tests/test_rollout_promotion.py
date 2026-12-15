"""A currently serving group is not necessarily eligible for new release decisions."""

import unittest

from rdplatform import issue_workflow, managed_baselines, promotions, release_evidence
from rdplatform.checks import isolation_available
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from tests import test_release_gate_deployment as gate
from tests import test_service_rollout as staged


class RolloutPromotionTests(unittest.TestCase):
    setUp = gate.ApprovalEvidenceTests.setUp
    queue = gate.ApprovalEvidenceTests.queue
    passed = gate.ApprovalEvidenceTests.passed

    def request(self):
        return self.preprod.request(self.state, self.run, self.requester, db=self.db)

    def approve(self, record):
        return self.preprod.decide(self.state, self.run, {"release": record["id"]}, self.approver,
                                   db=self.db, approve=True)

    def candidate(self, phase="installing"):
        release = {"id": "TD-other", "run": "req-other-v1", "status": phase,
                   "rollout": {"traffic": "held", "services": [], "reverted": []}}
        project = self.state["requirements"]["REQ-A"]["project"]
        self.state["test_environments"][project]["releases"][release["id"]] = release
        return release

    def test_pending_approval_pauses_then_recovers_only_for_unchanged_source(self):
        source = self.passed()
        pending = self.request()
        candidate = self.candidate()
        test = self.state["test_environments"]["P-A"]
        preprod = self.state["preproduction_environments"]["P-A"]
        for phase in ("queued", "installing", "accepting", "rolling_back"):
            with self.subTest(phase=phase):
                candidate["status"] = phase
                self.assertEqual(source["id"], test["active"])
                self.assertEqual(test["active"], test["healthy"])
                view = self.preprod.workspace_environment(self.db, self.state, "P-A", preprod)
                self.assertFalse(view["releases"][pending["id"]]["usable"])
                with self.assertRaises(PlatformError):
                    self.request()
                with self.assertRaises(PlatformError):
                    self.approve(pending)
                self.assertEqual(pending["status"], promotions.WAITING)
        candidate["status"] = "rolled_back"
        self.assertEqual(self.approve(pending)["status"], "queued")

    def test_running_promotion_and_issue_writeback_pause_during_staging(self):
        source = self.passed()
        record = self.approve(self.request())
        row = {"project": "P-A", "snapshot": {"id": 1, "revision": "r"}, "repository": "org/repo", "issue": 14}
        self.state["github_issue_links"] = {issue_workflow._link_key(row): {
            "snapshot": row["snapshot"], "requirement": "REQ-A", "version": 1,
            "native_sha256": issue_workflow._key("取消", "部分取消"), "writeback": {"stage": "confirmed"}}}
        self.assertEqual(issue_workflow._pending_writeback(self.state, row), ("deployed", source))
        candidate = self.candidate()
        self.assertIsNone(issue_workflow._pending_writeback(self.state, row))
        self.assertTrue(self.preprod._authorization_error(self.db, self.state, "P-A", record))
        candidate["status"] = "failed"
        self.assertEqual(issue_workflow._pending_writeback(self.state, row), ("deployed", source))

    def test_promotion_expires_when_candidate_takes_over(self):
        self.passed()
        pending = self.request()
        candidate = self.candidate()
        self.state["test_environments"]["P-A"].update(active=candidate["id"], healthy=candidate["id"])
        candidate["status"] = "passed"
        promotions.expire_requests(self.state, "P-A")
        self.assertEqual(pending["status"], "obsolete")
        with self.assertRaises(PlatformError):
            self.approve(pending)

    def test_staged_rollout_freezes_existing_template_baseline_adoption(self):
        project = self.state["projects"].pop("P-A")
        project.update(mode="new", id="P-ABCD1234")
        self.state["projects"][project["id"]] = project
        self.state["requirements"]["REQ-A"]["project"] = project["id"]
        for repo in project["repos"]:
            task = next(t for t in self.run["tasks"] if t["repo"] == repo["name"])
            task["managed_repo"] = GitWorkspace.managed_key(project["id"], task["repo"])
            task["change"]["candidate_ref"] = "refs/ai-rd/" + task["repo"]
            repo["baseline"] = task["base"]
        source = self.queue()
        source.update(status="passed", acceptance={"at": "t", "group": source["group"]["id"], "passed": True,
                      "checks": [{"returncode": 0, "output": gate.output(source["group"]["id"])}],
                      "scenarios": [{"id": "AC-03", "passed": True}]})
        self.state["test_environments"][project["id"]].update(active=source["id"], healthy=source["id"])
        self.assertEqual(managed_baselines._source(self.state, self.run, project), source)
        self.candidate()
        self.assertIsNone(managed_baselines._source(self.state, self.run, project))

    def test_preproduction_view_never_discloses_service_checks(self):
        record = {"test_rollout_sha256": "a" * 64,
                  "release_gate": {"sha256": "g", "services": [{"check_sha256": "s", "repo": "a"}]}}
        for evidence in (None, {"sha256": "r", "checks": {"raw": "hidden"}}):
            if evidence:
                record["remote_evidence"] = evidence
            view = promotions.public_release(record)
            self.assertEqual(view["release_gate"], {"sha256": "g"})
            self.assertEqual(view["test_rollout_sha256"], record["test_rollout_sha256"])
            self.assertIn("services", record["release_gate"])

    def test_changed_rollout_invalidates_existing_baseline_digest(self):
        source = self.passed()
        legacy = managed_baselines._source_digest(source)
        source["rollout"] = {"services": [{"repo": "a", "status": "ready"}], "traffic": "switched"}
        digest = managed_baselines._source_digest(source)
        self.assertNotEqual(legacy, digest)
        source["rollout"]["traffic"] = "held"
        self.assertNotEqual(digest, managed_baselines._source_digest(source))

    def test_source_digest_must_match_even_if_the_same_group_passed(self):
        current = self.passed()
        record = self.request()
        remote = {"release_gate": current["release_gate"], "test_rollout_sha256": "a" * 64}
        self.assertFalse(promotions._matches_source(record, current, remote))
        record["test_rollout_sha256"] = "a" * 64
        self.assertTrue(promotions._matches_source(record, current, remote))
        changed = {**remote, "test_rollout_sha256": "b" * 64}
        self.assertFalse(promotions._matches_source(record, current, changed))
        self.assertFalse(promotions._matches_source(record, current, {"release_gate": current["release_gate"]}))


@unittest.skipUnless(isolation_available(), "requires isolation")
class StagedPromotionTests(unittest.TestCase):
    setUp = staged.ServiceRolloutTests.setUp
    start = staged.ServiceRolloutTests.start
    commit = staged.ServiceRolloutTests.commit
    queue = staged.ServiceRolloutTests.queue
    tick = staged.ServiceRolloutTests.tick
    prepare = staged.ServiceRolloutTests.prepare

    def test_preproduction_installs_exact_approved_rollout_and_rejects_rebound_receipt(self):
        self.prepare()
        self.tick(5)
        self.assertEqual(self.release["status"], "passed", self.release.get("error"))
        run = self.state["runs"][self.run_key]
        worker = promotions.PreproductionDeployments(self.store, self.tracked, self.root / "pp", self.worker)
        with self.store.transaction() as db:
            request = worker.request(self.state, run, self.owner, db=db)
            digest = self.release["acceptance"]["rollout_sha256"]
            self.assertEqual(request["test_rollout_sha256"], digest)
            self.assertNotIn("services", promotions.public_release(request)["release_gate"])
            # A replacement receipt for the same commits cannot satisfy the previous approval.
            self.release["rollout"]["services"][0]["elapsed_ms"] += 1
            self.release["acceptance"]["rollout_sha256"] = release_evidence._digest(self.release["rollout"])
            worker.decide(self.state, run, {"release": request["id"]}, self.reviewer, db=db, approve=True)
            self.assertEqual(request["status"], "obsolete")
            self.release["rollout"]["services"][0]["elapsed_ms"] -= 1
            self.release["acceptance"]["rollout_sha256"] = digest
            fresh = worker.request(self.state, run, self.owner, db=db)
            worker.decide(self.state, run, {"release": fresh["id"]}, self.reviewer, db=db, approve=True)
            self.assertEqual(worker._manifest(fresh)["test_rollout_sha256"], digest)
            self.store.save(db, "lab", self.state)
        for _ in range(3):
            self.assertTrue(worker.tick())
        with self.store.transaction(write=False) as db:
            environment = self.store.load(db, "lab")["preproduction_environments"]["P-A"]
            record = environment["releases"][fresh["id"]]
        self.assertEqual(record["status"], "passed", record.get("error"))
        self.assertEqual(record["test_rollout_sha256"], digest)
        self.assertEqual(record["group"], self.release["group"])
        self.assertEqual(record["id"], environment["healthy"])
