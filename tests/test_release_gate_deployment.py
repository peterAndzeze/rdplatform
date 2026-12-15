import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from rdplatform import github_issues, issue_workflow, maintenance, manual_completion, promotions, release_access, release_evidence, service_catalog
from rdplatform.checks import isolation_available
from rdplatform.coordination import commit_group
from rdplatform.deployments import TestDeployments
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.git_workspace import GitWorkspace
from tests.workspace_cleanup import cleanup_workspace
from rdplatform.store import Store
from rdplatform.tracked import IntegrationBinding, RepoBinding, TrackedDelivery


SCENARIOS = [{"id": "AC-03", "title": "部分取消后保留剩余明细"}]
GATE = {"sha256": "c" * 64, "scenarios": SCENARIOS}


def output(group="candidate", passed=True):
    return json.dumps({"group": group, "scenarios": [{"id": "AC-03", "passed": passed}]})


class DeploymentScenariosTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = TestDeployments(None, Mock(), root)
        self.enterContext(patch.object(self.worker, "_check_installed", return_value=root / "source"))
        self.release = {"id": "TD-2", "group": {"id": "candidate", "commits": []}, "status": "accepting",
                        "release_gate": deepcopy(GATE), "integration": {"suite": "integration"},
                        "previous": None, "smoke_sha256": None}
        self.check = self.worker.tracked.check_snapshot

    def phase(self, env=None):
        fields, pointer, _ = self.worker._phase("lab", "P-A", env or {}, self.release, ())
        self.release.update(fields)
        return pointer

    def test_zero_exit_negative_scenario_rolls_back_and_rechecks_previous_group(self):
        previous = dict(self.release, id="TD-1", group={"id": "previous"}, status="passed")
        previous["acceptance"] = {"passed": True, "group": "previous",
                                  "checks": [{"returncode": 0, "output": output("previous")}],
                                  "scenarios": [{"id": "AC-03", "passed": True}]}
        self.release.update(previous=previous["id"], smoke_sha256="digest")
        self.check.side_effect = [(0, output(passed=False), 5), (0, output("previous"), 3)]
        self.assertEqual(self.phase(), {"active": None})
        self.assertEqual(self.release["status"], "rolling_back")
        receipt = self.release["acceptance"]
        self.assertFalse(receipt["passed"])
        self.assertTrue(receipt["error"])
        self.assertEqual(receipt["scenarios"], [{"id": "AC-03", "passed": False}])
        self.assertEqual(receipt["checks"][0]["returncode"], 0)
        self.assertEqual(self.phase({"releases": {"TD-1": previous}}), {"active": "TD-1"})
        self.assertEqual(self.release["status"], "rolled_back")
        self.assertTrue(self.release["rollback"]["receipt"]["scenarios"][0]["passed"])

    def test_rollback_cannot_restore_a_group_with_missing_original_scenario_evidence(self):
        previous = dict(self.release, id="TD-1", status="passed", acceptance={"passed": True})
        self.release.update(status="rolling_back", previous="TD-1")
        self.assertEqual(self.phase({"releases": {"TD-1": previous}}), {"active": None, "healthy": None})
        self.assertEqual(self.release["status"], "rollback_failed")
        self.check.assert_not_called()

    def test_wrong_group_missing_duplicate_or_nonzero_cannot_pass_or_be_replaced_by_smoke(self):
        self.release.update(smoke_sha256="digest")
        duplicate = json.loads(output())
        duplicate["scenarios"] *= 2
        for code, evidence in ((0, output("other")), (0, "{}"), (0, json.dumps(duplicate)), (1, output())):
            with self.subTest(evidence=evidence, code=code):
                self.release.update(status="accepting")
                self.check.side_effect = [(code, evidence, 1), (0, output(), 1)]
                self.assertEqual(self.phase(), {"active": None})
                self.assertEqual(self.release["status"], "failed")
                self.assertEqual(len(self.release["acceptance"]["checks"]), 1)

    def test_only_trusted_script_supplies_rows_and_smoke_must_still_pass(self):
        self.release.update(smoke_sha256="digest")
        for code in (0, 1):
            self.release.update(status="accepting")
            self.check.side_effect = [(0, "integration\n" + output(), 1), (code, output(passed=False), 2)]
            self.phase()
            self.assertEqual(self.release["status"], "passed" if code == 0 else "failed")
            self.assertEqual(len(self.release["acceptance"]["checks"]), 2)
            self.assertEqual(self.release["acceptance"]["scenarios"], [{"id": "AC-03", "passed": True}])

    def test_legacy_manifests_and_text_receipts_are_unchanged(self):
        self.release.pop("release_gate")
        self.assertEqual(self.worker._manifest(self.release),
                         {"environment": "test", "deployment": "TD-2", "group": "candidate", "repositories": {}})
        self.check.return_value = (0, "OK", 4)
        self.assertEqual(self.phase(), {"healthy": "TD-2"})
        self.assertNotIn("scenarios", self.release["acceptance"])


class ApprovalEvidenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root / "state.sqlite3")
        maintenance.initialize(self.store)
        self.requester = Actor("申请人", "lab", "owner", "requester")
        self.approver = Actor("审批人", "lab", "owner", "approver")
        maintenance.register_bootstrap(self.store, [self.requester, self.approver])
        self.state = seed("lab")
        self.state["projects"]["P-A"] = project("交付", "existing", ["a", "b"], "P-A")
        self.state["requirements"]["REQ-A"] = {
            "id": "REQ-A", "project": "P-A", "active": 1, "title": "取消",
            "revisions": [{"number": 1, "source": "部分取消", "status": "confirmed"}]}
        tasks = [{"repo": "a", "base": "a" * 40, "change": {"commit": "b" * 40}},
                 {"repo": "b", "base": "c" * 40, "change": {"commit": "d" * 40}}]
        group = commit_group("lab", "req-a-v1", tasks)
        fact = {"id": "F-A", "kind": "route", "path": "api.py", "line": 1, "value": "POST /cancel"}
        policy = {"design": "approved", "facts": {"a": [fact]}, "scenarios": deepcopy(SCENARIOS)}
        proof = {"passed": True, "returncode": 0, "group": group["id"], "commits": group["commits"],
                 "contracts": [{**fact, "repo": "a", "passed": True}], "script_sha256": "script",
                 "round": 1, "release_error": "", "policy_sha256": release_evidence._digest(policy),
                 "output": output(group["id"]), "scenarios": [{"id": "AC-03", "passed": True}]}
        self.run = self.state["runs"]["req-a-v1"] = {
            "key": "req-a-v1", "requirement": "REQ-A", "version": 1, "kind": "tracked",
            "status": "tracked_verified", "tasks": tasks, "commit_group": group, "release_policy": policy,
            "requirement_design": {"sha256": policy["design"]},
            "workflow": {"round": 1, "development": {"integration": {"sha256": "script", "suite": "fixed"}}},
            "integration_review": dict(deepcopy(proof), stage="review"),
            "integration_validation": dict(deepcopy(proof), stage="test"),
            "validation": [{**r, "passed": True, "returncode": 0} for r in group["commits"]]}
        self.worker = TestDeployments(self.store, Mock(), root / "test")
        self.preprod = promotions.PreproductionDeployments(self.store, Mock(), root / "preprod", self.worker)
        self.db = self.enterContext(self.store.transaction())
        self.enterContext(patch("rdplatform.deployments.isolation_available", return_value=True))
        self.enterContext(patch("rdplatform.promotions.isolation_available", return_value=True))

    def queue(self, approval=None):
        return self.worker.queue(self.state, self.run, self.requester, db=self.db, approval_id=approval)

    def passed(self):
        release = self.queue()
        group = release["group"]["id"]
        release.update(status="passed", acceptance={"at": "t", "group": group, "passed": True,
                       "checks": [{"returncode": 0, "output": output(group)}],
                       "scenarios": [{"id": "AC-03", "passed": True}]})
        self.state["test_environments"]["P-A"].update(active=release["id"], healthy=release["id"])
        return release

    def test_manual_completion_requires_the_current_reviewed_contract_and_scenarios_without_deployment(self):
        payload = manual_completion.view(self.db, self.state, self.run, self.requester)["confirmation"]
        self.assertTrue(payload)
        review = self.run["integration_review"]
        proof = self.run["integration_validation"]
        for row, field, invalid in ((proof, "round", 0), (review, "group", "other"), (proof, "output", ""),
                                    (review["contracts"][0], "passed", False),
                                    (proof["scenarios"][0], "passed", False)):
            with self.subTest(field=field), patch.dict(row, {field: invalid}), self.assertRaises(PlatformError):
                manual_completion.complete(self.db, self.state, self.run, self.requester, payload)
        with patch.dict(self.run):
            self.run.pop("release_policy")
            with self.assertRaises(PlatformError):
                manual_completion.complete(self.db, self.state, self.run, self.requester, payload)
        record = manual_completion.complete(self.db, self.state, self.run, self.requester, payload)
        self.assertEqual(record["group"], self.run["commit_group"])
        self.assertFalse(self.state.get("test_environments"))

    def test_failed_review_cannot_request_approval_or_queue_even_without_approval_policy(self):
        self.run["integration_review"]["contracts"][0]["passed"] = False
        with self.assertRaises(PlatformError):
            release_access.request_test(self.state, self.run, self.requester, db=self.db)
        with self.assertRaises(PlatformError):
            self.queue()

    def test_same_sha_rerun_or_removing_policy_invalidates_approval_and_queued_deploy(self):
        request = release_access.request_test(self.state, self.run, self.requester, db=self.db)
        release_access.decide_test(self.state, self.run, {"approval": request["id"]},
                                   self.approver, db=self.db, approve=True)
        release = self.queue(request["id"])
        original = deepcopy(release_evidence.gate(self.run))
        self.assertEqual(request["release_gate_sha256"], original["sha256"])
        self.assertEqual(self.worker._manifest(release)["release_gate"], original)
        self.run["integration_validation"]["at"] = "rerun"
        for keep in (True, False):
            if not keep:
                self.run.pop("release_policy")
            self.assertEqual(release_evidence.eligible(self.run), keep)
            self.assertNotEqual(release_evidence.gate(self.run), original)
            with self.assertRaises(PlatformError):
                release_access.require_test(self.db, self.state, self.run, request["id"])
            with self.assertRaises(PlatformError):
                self.queue()
            self.assertTrue(self.worker._authorization_error(self.db, self.state, "P-A", release))
            self.assertEqual(release["release_gate"], original)

    def test_missing_or_changed_deployment_rows_prevent_promotion_and_issue_success(self):
        release = self.passed()
        row = {"project": "P-A", "snapshot": {"id": 1, "revision": "r"}, "repository": "org/repo",
               "issue": 14, "url": "https://example.invalid/issues/14"}
        link = {"snapshot": row["snapshot"], "requirement": "REQ-A", "version": 1,
                "native_sha256": issue_workflow._key("取消", "部分取消"), "writeback": {"stage": "confirmed"}}
        self.state["github_issue_links"] = {issue_workflow._link_key(row): link}
        planned = issue_workflow._pending_writeback(self.state, row)
        self.assertEqual(planned, ("deployed", release))
        record = self.preprod.request(self.state, self.run, self.requester, db=self.db)
        self.assertEqual(self.preprod._manifest(record)["release_gate"], release["release_gate"])
        good = deepcopy(release["acceptance"])
        for invalid in ({"scenarios": []}, {"scenarios": [{"id": "AC-03", "passed": 1}]},
                        {"checks": [{"returncode": 0, "output": output(release["group"]["id"], False)}]}):
            release["acceptance"] = {**good, **invalid}
            self.assertIsNone(issue_workflow._pending_writeback(self.state, row))
            self.assertIsNone(promotions.current_test_release(self.state, self.run))
            with self.assertRaises(PlatformError):
                self.queue()
        self.preprod.decide(self.state, self.run, {"release": record["id"]}, self.approver, db=self.db, approve=True)
        self.assertEqual(record["status"], "obsolete")
        release["acceptance"] = good
        workflow = issue_workflow.IssueWorkflow.__new__(issue_workflow.IssueWorkflow)
        workflow.platform = Mock()
        with patch.object(github_issues, "send_status", return_value={"id": 8, "updated_at": "sent"}):
            workflow._writeback(self.state, {}, row, planned, {})
        self.assertEqual(link["writeback"]["release_gate_sha256"], release["release_gate"]["sha256"])

    def test_preproduction_approval_cannot_rebind_a_different_integration_script(self):
        self.passed()
        record = self.preprod.request(self.state, self.run, self.requester, db=self.db)
        self.preprod.decide(self.state, self.run, {"release": record["id"]}, self.approver, db=self.db, approve=True)
        self.assertIsNone(self.preprod._authorization_error(self.db, self.state, "P-A", record))
        record["integration"]["sha256"] = "changed"
        self.assertTrue(self.preprod._authorization_error(self.db, self.state, "P-A", record))


@unittest.skipUnless(isolation_available(), "requires macOS sandbox")
class InstalledContractTests(unittest.TestCase):
    def test_pinned_script_runs_on_git_archives_and_restores_only_previous_scenario_group(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, directory)
        root = Path(directory.name).resolve()
        store = Store(root / "state.sqlite3")
        maintenance.initialize(store)
        owner = Actor("申请人", "lab", "owner", "requester")
        reviewer = Actor("审批人", "lab", "owner", "approver")
        maintenance.register_bootstrap(store, [owner, reviewer])
        state = seed("lab")
        repos = ["orders", "stock"]
        state["projects"]["P-A"] = project("订单", "existing", repos, "P-A")
        bindings = {}

        def commit(path, value):
            (path / "version").write_text(value)
            GitWorkspace.git(path, "add", ".")
            GitWorkspace.git(path, "commit", "-m", value)
            return GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()

        baselines = {}
        for repo in repos:
            path = root / repo
            path.mkdir()
            GitWorkspace.git(path, "init", "--initial-branch=main")
            (path / "routes.py").write_text(f'@router.post("/{repo}")\ndef cancel(): pass\n')
            if repo == "orders":
                (path / "check.py").write_text(
                    "import json, sys\nfrom pathlib import Path\n"
                    "m = json.loads(Path(sys.argv[1]).read_text())\n"
                    "versions = {Path(r['path'], 'version').read_text() for r in m['repositories'].values()}\n"
                    "ok = len(versions) == 1 and ('environment' not in m or versions == {'good'})\n"
                    "print(json.dumps({'group': m['group'], 'scenarios': [{'id':'AC-03', 'passed':ok}]}))\n")
            baselines[repo] = commit(path, "baseline")
            bindings["lab", repo] = RepoBinding(path, (sys.executable, "-B", "-m", "py_compile", "routes.py"))
        preset = IntegrationBinding("orders", "check.py", "双仓核对")
        tracked = TrackedDelivery(bindings, root / "locks", {("lab", frozenset(repos)): preset})
        test = TestDeployments(store, tracked, root / "test")
        preprod = promotions.PreproductionDeployments(store, tracked, root / "preprod", test)
        for version in ("good", "broken"):
            tasks = [{"repo": repo, "base": baselines[repo], "change": {"commit": commit(root / repo, version)}}
                     for repo in repos]
            integration = tracked.integration_config("lab", tasks)
            key = f"req-{version}-v1"
            req = f"REQ-{version.upper()}"
            state["requirements"][req] = {"id": req, "project": "P-A", "active": 1}
            profiles = {r: {"baseline": b, "facts": service_catalog._scan(root / r, b)[0]} for r, b in baselines.items()}
            state["requirement_reviews"] = {req: {"1": {"service_context": {"profiles": profiles}}}}
            design = {"catalog_sha256": service_catalog._hash(profiles), "sha256": "approved",
                      "clauses": [{"kind": "scenario", "text": "AC-03 部分取消"}]}
            run = state["runs"][key] = {"key": key, "status": "tracked_verified", "kind": "tracked",
                "requirement": req, "version": 1, "tasks": tasks, "commit_group": commit_group("lab", key, tasks),
                "requirement_design": design, "integration": integration, "release_round": 1,
                "workflow": {"round": 1, "development": {"integration": integration}}}
            release_evidence.freeze(state, run)
            for role, field in (("review", "integration_review"), ("test", "integration_validation")):
                run[field] = tracked.integrate("lab", dict(run, release_stage=role), ())
                self.assertTrue(run[field]["passed"], run[field])
            run["validation"] = tracked.verify("lab", run)
            with store.transaction() as db:
                queued = test.queue(state, run, owner, db=db)
                store.save(db, "lab", state)
            for _ in range(4):
                test.tick()
            with store.transaction(write=False) as db:
                state = store.load(db, "lab")
            env = state["test_environments"]["P-A"]
            release = env["releases"][queued["id"]]
            if version == "good":
                self.assertEqual(release["status"], "passed", release)
                previous = release
                with store.transaction() as db:
                    request = preprod.request(state, run, owner, db=db)
                    preprod.decide(state, run, {"release": request["id"]}, reviewer, db=db, approve=True)
                    store.save(db, "lab", state)
                for _ in range(3):
                    preprod.tick()
                with store.transaction(write=False) as db:
                    state = store.load(db, "lab")
                promoted = state["preproduction_environments"]["P-A"]["releases"][request["id"]]
                self.assertEqual(promoted["status"], "passed", promoted)
                self.assertEqual(promoted["release_gate"], release["release_gate"])
                self.assertTrue(release_evidence.accepted(promoted))
                baselines = {t["repo"]: t["change"]["commit"] for t in tasks}
            else:
                self.assertEqual(release["status"], "rolled_back", release)
                self.assertEqual(release["acceptance"]["checks"][0]["returncode"], 0)
                self.assertFalse(release["acceptance"]["scenarios"][0]["passed"])
                self.assertEqual(env["active"], previous["id"])
                self.assertEqual(release["rollback"]["receipt"]["group"], previous["group"]["id"])
                self.assertTrue(release["rollback"]["receipt"]["scenarios"][0]["passed"])
