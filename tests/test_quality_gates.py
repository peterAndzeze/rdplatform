import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from rdplatform import development, maintenance, model_handoff_context, quality_gates, quality_scan
from rdplatform.coordination import commit_group
from rdplatform.deployments import release_eligible
from rdplatform.domain import Actor, PlatformError
from rdplatform.managed_development import ManagedDevelopment
from tests import test_managed_baseline_adoption as adoption_fixture


class QualityGateReleaseEvidenceTests(unittest.TestCase):
    def test_release_requires_current_pass_for_the_exact_commit_group_when_policy_is_frozen(self):
        tasks = [{"repo": "audit", "base": "a" * 40, "change": {"commit": "b" * 40}},
                 {"repo": "orders", "base": "c" * 40, "change": {"commit": "d" * 40}}]
        group = commit_group("gate-fixture", "req-a-v1", tasks)
        proof = {"passed": True, "returncode": 0, "group": group["id"], "commits": group["commits"]}
        run = {"status": "tracked_verified", "commit_group": group, "integration_review": proof,
               "integration_validation": deepcopy(proof), "workflow": {"round": 2},
               "validation": [{"repo": item["repo"], "commit": item["commit"], "passed": True, "returncode": 0}
                              for item in group["commits"]]}
        self.assertTrue(release_eligible(run), "historical non-gated runs retain their eligibility")
        run["quality_policy"] = quality_scan.POLICY
        self.assertFalse(release_eligible(run), "missing current gate receipt cannot authorize release")

        exact = {"id": "QG-fixture", "policy": quality_scan.POLICY, "group": group["id"],
                 "commits": group["commits"], "round": 2, "passed": True}
        stale_commits = deepcopy(group["commits"])
        stale_commits[1]["commit"] = "e" * 40
        for wrong in ({"passed": False}, {"round": 1}, {"group": "CG-old"},
                      {"commits": stale_commits}, {"policy": "old-policy"}):
            with self.subTest(wrong=wrong):
                run[quality_gates.RECEIPTS] = [exact, {**exact, **wrong}]
                self.assertFalse(release_eligible(run))
        run[quality_gates.RECEIPTS] = [exact]
        self.assertTrue(release_eligible(run))


class QualityGateModelContractTests(unittest.TestCase):
    def test_reviewed_retry_constrains_old_edit_to_an_approved_baseline_anchor(self):
        old = 'return {"reference": reference, "quantity": quantity}'
        new = 'return {"reference": reference, "quantity": quantity, "reviewed": True}'
        rejected = 'return {"reference": reference, "quantity": quantity, "reviewed": False}'
        requirement = {"source": f"First candidate used `{quality_scan.PLACEHOLDER}`. "
                                 f"Final acceptance requires replacing `{old}` with `{new}`.",
                       "quality_gate_feedback": {"gate": "QG-fixture", "group": "CG-fixture", "findings": [
                           {"repo": "orders", "path": "service.py", "line": 2, "rule": "unreviewed-delivery-placeholder",
                            "message": f"Rejected candidate included {rejected}."}]}}
        model = {"provider": "local", "base_url": "http://127.0.0.1:8795/v1", "runtime": "managed-qwen",
                 "model": "fixture"}
        edit = {"path": "service.py", "old": old, "new": new}
        response = {"id": "fixture-request", "choices": [{"message": {"content": json.dumps({"edits": [edit]})}}]}
        class BoundGroup:
            def scoped_for_development(self, workspace, tasks):
                return self

        requirement["repository"] = "orders"
        runtime = ManagedDevelopment(BoundGroup(), {}, model_handoff_context.propose)
        snapshot = {"requirement": requirement, "tasks": [{"repo": "orders"}]}

        def execute(scoped, *_args, **_kwargs):
            return scoped.propose(model, requirement, "a" * 40,
                {"service.py": "def build_record(reference, quantity):\n    " + old + "\n"})

        with patch.object(development.Development, "execute", autospec=True, side_effect=execute), patch.object(
                development.model_transport, "chat", return_value=response) as send:
            proposal, _ = runtime.execute("fixture", snapshot, ())
        body = send.call_args.args[1]
        properties = body["response_format"]["json_schema"]["schema"]["properties"]["edits"]["items"]["properties"]
        self.assertEqual(properties["old"]["enum"], [old])
        self.assertEqual(properties["path"]["enum"], ["service.py"])
        payload = json.loads(body["messages"][1]["content"])
        self.assertNotIn(quality_scan.PLACEHOLDER, payload["requirement"]["source"])
        self.assertIn(new, payload["requirement"]["source"])
        self.assertIn("REMEDIATION", payload["quality_gate_phase"])
        self.assertEqual(proposal, {"edits": [edit]})


class QualityGateNativeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = adoption_fixture.ManagedBaselineAdoptionTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.platform = self.fixture.platform
        self.owner = self.fixture.owner
        self.reviewer = self.fixture.requester
        self.scoped_editor = Actor("Repository reader", self.owner.workspace, "editor", "repo-only")
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.reviewer, self.scoped_editor))
        self.fixture.action("set_access_grant", project=self.fixture.project, kind="member",
                            subject=self.scoped_editor.identity, repos=list(self.fixture.repositories), environments={})
        runtime = self.fixture.data / "synthetic-qwen"
        self.platform.models["local-fixture"].update(runtime="managed-qwen", runtime_dir=str(runtime))
        self.platform.development.propose = self.propose
        self.inject_failure = True
        self.model_feedback = {}

    def propose(self, model, requirement, base, files, **options):
        repo = requirement["repository"]
        self.model_feedback[repo] = requirement.get("quality_gate_feedback") or {}
        label = "rd_unreviewed_" + "delivery" if self.inject_failure and repo == "audit" else "reviewed fixture"
        return {"edits": [{"path": "service.py", "old": "CONTRACT_VERSION = 1",
                           "new": f"CONTRACT_VERSION = 1\n# {label}"}]}, {"request": f"gate-fixture-{repo}"}

    def start(self):
        requirement = self.fixture.action("create_requirement", project=self.fixture.project, title="质量回执验收",
                                          source="# 验收\n核对两个仓库的固定版本。")
        self.fixture.action("confirm", requirement=requirement["id"], version=1)
        store = self.platform.store
        with store.transaction() as db:
            state = store.load(db, self.owner.workspace)
            state["github_issue_links"] = {"authorized-issue": {"requirement": requirement["id"], "version": 1}}
            store.save(db, self.owner.workspace, state)
        return self.fixture.action("start_delivery", requirement=requirement["id"], version=1)

    def run_until_idle(self):
        for _ in range(12):
            if not self.platform.dispatch.tick():
                return
        self.fail("fixture did not reach a workflow boundary")

    def read(self, run, actor=None):
        return self.platform.view(actor or self.owner)["runs"][run["key"]]

    def failed_run(self):
        run = self.start()
        with self.fixture.fixture_checks():
            self.fixture.start_development(run)
            self.run_until_idle()
        failed = self.read(run)
        self.assertEqual(failed["status"], "tracked_failed", failed.get("workflow"))
        return run, failed, failed["quality_gate"]["current"]

    def test_native_retry_closes_only_reviewed_failure_and_hides_raw_receipts_without_test_scope(self):
        run, failed, gate = self.failed_run()
        self.assertTrue(all(row["passed"] for row in failed["validation"]))
        self.assertEqual(gate["group"], failed["commit_group"]["id"])
        self.assertEqual(gate["findings"][0]["repo"], "audit")
        self.assertIn(gate["id"], json.dumps(self.read(run, self.reviewer)))

        limited = self.read(run, self.scoped_editor)
        rediscovered = self.fixture.action("start_delivery", actor=self.scoped_editor,
                                          requirement=run["requirement"], version=1)
        for projection in (limited, rediscovered):
            self.assertEqual(projection["key"], run["key"])
            self.assertNotIn("quality_gate", projection)
            self.assertNotIn(quality_gates.RECEIPTS, projection)
            self.assertNotIn(gate["id"], json.dumps(projection))

        retry = {"run": run["key"], "gate": gate["id"]}
        with self.assertRaises(PlatformError):
            self.fixture.action(quality_gates.RETRY, **retry)
        self.fixture.action(quality_gates.REVIEW, actor=self.reviewer, reason="已复现固定检查结果", **retry)
        reviewed = self.read(run)
        self.assertEqual(reviewed["quality_gate"]["status"], "reviewed")
        child, = reviewed["improvement"]["children"]
        self.assertEqual(child["status"], "open")

        with self.fixture.fixture_checks():
            self.fixture.action(quality_gates.RETRY, **retry)
            store = self.platform.store
            with store.transaction(write=False) as db:
                state = store.load(db, self.owner.workspace)
                current = state["runs"][run["key"]]
                same_group = {**gate, "passed": True, "findings": [],
                              "checks": [{**row, "passed": True} for row in gate["checks"]]}
                self.assertIsNone(quality_gates.record(state, current, same_group))
            self.inject_failure = False
            self.run_until_idle()

        repaired = self.read(run)
        self.assertEqual(repaired["status"], "tracked_verified", repaired.get("workflow"))
        self.assertTrue(repaired["test_deployment_eligible"])
        previous, replacement = repaired["quality_gate"]["history"]
        self.assertEqual((previous["id"], replacement["retry_of"]), (gate["id"], gate["id"]))
        self.assertNotEqual(replacement["group"], gate["group"])
        self.assertEqual((replacement["round"], replacement["group"], replacement["commits"]),
                         (gate["round"] + 1, repaired["commit_group"]["id"], repaired["commit_group"]["commits"]))
        child, = repaired["improvement"]["children"]
        self.assertEqual((child["status"], child["events"][0]["resolved_by"]["gate"]), ("done", replacement["id"]))
        self.assertEqual(self.model_feedback["audit"]["gate"], gate["id"])
        self.assertTrue(self.model_feedback["audit"]["findings"])
        self.assertFalse(self.model_feedback["orders"].get("findings"))

    def test_revoking_original_developer_after_retry_queues_stops_before_model_call(self):
        run, _, gate = self.failed_run()
        retry = {"run": run["key"], "gate": gate["id"]}
        self.fixture.action(quality_gates.REVIEW, actor=self.reviewer, reason="已复核固定检查", **retry)
        with self.fixture.fixture_checks():
            self.fixture.action(quality_gates.RETRY, **retry)
            roster = self.platform.view(self.owner)["access"]["employees"]
            developer = next(employee["id"] for employee in roster if employee["role"] == "业务系统开发")
            self.fixture.action("revoke_access_grant", project=self.fixture.project, kind="employee", subject=developer)
            self.model_feedback.clear()
            self.run_until_idle()
        stopped = self.read(run)
        self.assertEqual(stopped["workflow"]["status"], "blocked")
        self.assertFalse(stopped["test_deployment_eligible"])
        self.assertEqual(self.model_feedback, {}, "a stale repair tried to send findings to the model")
        only, = stopped["quality_gate"]["history"]
        self.assertEqual(only["id"], gate["id"])
        self.assertNotIn("replacement", only)


if __name__ == "__main__":
    unittest.main()
