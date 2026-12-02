import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import repair_evaluation, repair_exploration, repair_skills
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, PlatformError
from rdplatform.models import QWEN_MODEL


class RepairEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.digest = "a" * 64
        self.group = {"id": "CG-" + "a" * 64, "commits": [{"repo": "platform"}, {"repo": "audit"}]}
        receipt = {"group": self.group["id"], "commits": self.group["commits"], "passed": True}
        self.report = {"checkpoint": {"digest": self.digest}, "arms": {
            key: {"checkpoint_digest": self.digest, "outcome": "passed", "passed": True, "attempts": 1,
                  "elapsed_ms": elapsed, "group": self.group, "review": receipt, "test": receipt}
            for key, elapsed in (("baseline", 20_000), ("v1", 5_000))
        }}

    def test_single_faster_equal_outcome_does_not_create_a_promotion(self):
        result = repair_evaluation.compare(self.report)
        self.assertEqual(result["verdict"], "equivalent")
        self.assertFalse(result["eligible"])
        self.assertEqual(result["duration_delta_ms"], -15_000)

    def test_fewer_attempts_to_pass_is_a_measured_improvement(self):
        self.report["arms"]["baseline"]["attempts"] = 2
        result = repair_evaluation.compare(self.report)
        self.assertEqual(result["reason"], "fewer_attempts")
        self.assertTrue(result["eligible"])

    def test_timing_or_runtime_failure_does_not_count_as_a_failed_contract(self):
        self.report["arms"]["baseline"].update(outcome="inconclusive", passed=False)
        result = repair_evaluation.compare(self.report)
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertFalse(result["eligible"])

    def test_mismatched_checkpoint_is_rejected_even_when_v1_is_faster(self):
        self.report["arms"]["v1"]["checkpoint_digest"] = "b" * 64
        with self.assertRaises(PlatformError):
            repair_evaluation.compare(self.report)

    def test_diagnostic_requires_a_pass_or_fewer_attempts_and_ignores_timing(self):
        old = self.report["arms"]
        self.report["arms"] = {"v1": old["baseline"], "diagnostic": old["v1"]}
        self.assertFalse(repair_evaluation.compare(self.report)["eligible"])
        old["baseline"].update(outcome="failed", passed=False, attempts=2)
        result = repair_evaluation.compare(self.report)
        self.assertEqual(result["reason"], "passed_only_with_diagnostic")
        self.assertTrue(result["eligible"])
        old["baseline"].update(outcome="inconclusive", passed=False)
        self.assertFalse(repair_evaluation.compare(self.report)["eligible"])


class ComparisonLedgerTests(unittest.TestCase):
    def setUp(self):
        self.owner = Actor("Owner", "local", "owner", "owner")
        self.project = "P-1"
        rollout = {"id": "v1", "base_version": "baseline", "status": "active", "engine": repair_skills.ENGINE,
                   "strategy": repair_skills.LEARNED, "guidance": list(repair_skills.GUIDANCE[repair_skills.LEARNED]),
                   "artifact_sha256": repair_skills._artifact(repair_skills.LEARNED), "source": {"run": "past"}}
        self.ledger = {"active": "v1", "versions": {"v1": rollout}, "history": []}
        self.state = {"workspace": "local", "projects": {self.project: {"repos": [{"name": "p"}, {"name": "a"}]}},
                      "requirements": {}, "runs": {}, "activity": [], "repair_skills": {self.project: self.ledger}}
        self.report = self.add_checkpoint("1")

    def add_checkpoint(self, name):
        key = f"req-{name}-v1"
        req = {"id": f"REQ-{name}", "title": f"Frozen case {name}", "project": self.project, "active": 1,
               "revisions": [{"number": 1, "source": f"Frozen source {name}"}]}
        self.state["requirements"][req["id"]] = req
        before = [{"repo": name, "base": digit * 40, "change": {"commit": "b" * 40}}
                  for name, digit in (("p", "1"), ("a", "2"))]
        after = deepcopy(before)
        after[0]["change"]["commit"] = "c" * 40
        failed, fixed = [commit_group("local", key, tasks) for tasks in (before, after)]
        script = "1" * 64

        def receipt(group, passed):
            return {"group": group["id"], "commits": group["commits"], "passed": passed, "returncode": 0 if passed else 1,
                    "suite": "joint", "script_sha256": script, "output": "mismatch" if not passed else "checked"}

        active = repair_skills.snapshot(self.state, self.project)
        local_model = {"transport": "managed-qwen", "destination": "local", "model": QWEN_MODEL}
        failure = {**receipt(failed, False), "failure_kind": "contract"}
        self.state["runs"][key] = {"key": key, "requirement": req["id"], "version": 1, "workflow": {
            "repair_skill": active, "repairs": [{"number": 1, "stage": "review", "prior_group": failed, "failure": failure}],
            "development": {"model": local_model, "repositories": [{"repo": "p", "paths": ["api.py"]},
            {"repo": "a", "paths": ["audit.py"]}], "integration": {"sha256": script, "suite": "joint"}}}}
        checkpoint = {"group": failed, "receipt_sha256": repair_skills._digest(failure), "checks_sha256": "2" * 64,
                      "requirement_sha256": repair_skills._digest({"id": req["id"], "title": req["title"], "version": 1,
                          "source": req["revisions"][0]["source"]}), "contract_sha256": script, "model": local_model,
                      "source_paths": {"p": ["api.py"], "a": ["audit.py"]}}
        checkpoint["digest"] = repair_skills._digest(checkpoint)
        def output(skill):
            return {"checkpoint_digest": checkpoint["digest"], "outcome": "passed", "passed": True, "attempts": 1,
                    "elapsed_ms": 500, "group": fixed, "review": receipt(fixed, True), "test": receipt(fixed, True),
                    "status": "completed", "skill": skill,
                    "repairs": [{"number": 1, "skill": skill, "status": "passed", "prior_group": failed,
                                 "failure": failure, "fixed_group": fixed}],
                    "model_receipts": [{"repository": "p", "base": "1" * 40, "files": ["api.py"], "skill": skill["version"],
                                        "repair_attempt": 1, "request": "model-result"}],
                    "verification": [{**row, "passed": True, "returncode": 0} for row in fixed["commits"]]}

        return {"schema": 1, "order": ["baseline", "v1"], "workspace": "local", "project": self.project,
                "run": key, "checkpoint": checkpoint,
                "arms": {"baseline": output(repair_skills.snapshot({}, self.project)), "v1": output(active)}}

    def test_no_improvement_records_the_comparison_without_new_version(self):
        result = repair_skills.record_comparison(self.state, self.owner, self.report)
        self.assertEqual(result["verdict"], "equivalent")
        self.assertEqual(set(self.ledger["versions"]), {"v1"})
        self.assertIs(result, repair_skills.record_comparison(self.state, self.owner, self.report))

    def test_lift_creates_a_pending_copy_of_the_proven_guidance_that_can_roll_back(self):
        baseline = self.report["arms"]["baseline"]
        last, = baseline["repairs"]
        before = {key: value for key, value in last.items() if key != "fixed_group"}
        baseline["repairs"] = [{**before, "status": "failed"}, {**last, "number": 2}]
        baseline["model_receipts"].append({**baseline["model_receipts"][0], "repair_attempt": 2})
        baseline["attempts"] = 2
        result = repair_skills.record_comparison(self.state, self.owner, self.report)
        self.assertEqual(result["candidate"], "v2")
        v1, v2 = self.ledger["versions"]["v1"], self.ledger["versions"]["v2"]
        self.assertEqual(v2["artifact_sha256"], v1["artifact_sha256"])
        self.assertEqual(self.ledger["active"], "v1")
        payload = {"project": self.project, "version": "v2"}
        repair_skills.approve(self.state, self.owner, payload)
        self.assertEqual(self.ledger["active"], "v2")
        self.assertEqual(repair_skills.prompt_version(repair_skills.snapshot(self.state, self.project)), "v1")
        repair_skills.rollback(self.state, self.owner, payload)
        self.assertEqual(self.ledger["active"], "v1")

    def test_publication_refuses_a_receipt_not_present_at_the_source_checkpoint(self):
        checkpoint = self.report["checkpoint"]
        checkpoint["receipt_sha256"] = "d" * 64
        checkpoint["digest"] = repair_skills._digest({key: value for key, value in checkpoint.items() if key != "digest"})
        for arm in self.report["arms"].values():
            arm["checkpoint_digest"] = checkpoint["digest"]
        with self.assertRaises(PlatformError):
            repair_skills.record_comparison(self.state, self.owner, self.report)

    def test_cannot_upgrade_from_an_unsupported_failed_arm(self):
        baseline = self.report["arms"]["baseline"]
        baseline.update(outcome="failed", passed=False, status="blocked", group=None, review=None, test=None)
        with self.assertRaises(PlatformError):
            repair_skills.record_comparison(self.state, self.owner, self.report)
        self.assertEqual(set(self.ledger["versions"]), {"v1"})

    def test_passed_arm_requires_fixed_repository_checks(self):
        self.report["arms"]["v1"]["verification"] = []
        with self.assertRaises(PlatformError):
            repair_skills.record_comparison(self.state, self.owner, self.report)

    def diagnostic_report(self, report=None):
        report = self.report if report is None else report
        report["order"] = ["v1", "diagnostic"]
        arms = report["arms"]
        variant = arms["diagnostic"] = arms.pop("baseline")
        tested = repair_skills.diagnostic_snapshot()
        variant["skill"] = variant["repairs"][0]["skill"] = tested
        variant["model_receipts"][0]["skill"] = tested["version"]
        return arms

    def test_better_diagnostic_enters_review_then_uses_exact_tested_protocol(self):
        arms = self.diagnostic_report()
        control = arms["v1"]
        last, = control["repairs"]
        before = {key: value for key, value in last.items() if key != "fixed_group"}
        control["repairs"] = [{**before, "status": "failed"}, {**last, "number": 2}]
        control["model_receipts"].append({**control["model_receipts"][0], "repair_attempt": 2})
        control["attempts"] = 2
        result = repair_skills.record_comparison(self.state, self.owner, self.report)
        self.assertEqual(result["candidate"], "v2")
        self.assertEqual(self.ledger["active"], "v1")
        self.assertEqual(self.ledger["versions"]["v2"]["strategy"], repair_skills.DIAGNOSTIC)
        payload = {"project": self.project, "version": "v2"}
        candidate = self.ledger["versions"]["v2"]
        original = deepcopy(candidate)
        candidate.update(strategy=repair_skills.LEARNED, guidance=list(repair_skills.GUIDANCE[repair_skills.LEARNED]),
                         artifact_sha256=repair_skills._artifact(repair_skills.LEARNED))
        with self.assertRaises(PlatformError):
            repair_skills.approve(self.state, self.owner, payload)
        candidate.update(original)
        repair_skills.approve(self.state, self.owner, payload)
        active = repair_skills.snapshot(self.state, self.project)
        self.assertEqual(active, {**arms["diagnostic"]["skill"], "version": "v2"})
        self.assertEqual(repair_skills.prompt_version(active), repair_skills.prompt_version(arms["diagnostic"]["skill"]))
        with patch.object(repair_skills.diagnostic_repair, "PROTOCOL_SHA256", "a" * 64):
            self.assertEqual(repair_skills.snapshot(self.state, self.project)["version"], "baseline")
            repair_skills.rollback(self.state, self.owner, payload)
        self.assertEqual(self.ledger["active"], "v1")

    def test_equal_diagnostic_does_not_publish_and_relabelled_strategy_is_rejected(self):
        arms = self.diagnostic_report()
        self.assertFalse(repair_skills.record_comparison(self.state, self.owner, self.report)["eligible"])
        arms["diagnostic"]["skill"] = arms["v1"]["skill"]
        with self.assertRaises(PlatformError):
            repair_skills.record_comparison(self.state, self.owner, self.report)
        self.assertEqual(set(self.ledger["versions"]), {"v1"})

    def test_expression_candidate_requires_an_independent_case(self):
        def comparison(report):
            arms = self.diagnostic_report(report)
            variant = arms["scoped"] = arms.pop("diagnostic")
            skill = repair_skills.diagnostic_snapshot(repair_skills.SCOPED_EXPRESSION)
            variant["skill"] = variant["repairs"][0]["skill"] = skill
            variant["model_receipts"][0]["skill"] = skill["version"]
            report["order"] = list(repair_evaluation.SCOPED_PAIR)
            return arms

        arms = comparison(self.report)
        control = arms["v1"]
        last, = control["repairs"]
        prior = {key: value for key, value in last.items() if key != "fixed_group"}
        control["repairs"] = [{**prior, "status": "failed"}, {**last, "number": 2}]
        control["model_receipts"].append({**control["model_receipts"][0], "repair_attempt": 2})
        control["attempts"] = 2
        result = repair_skills.record_comparison(self.state, self.owner, self.report)
        payload = {"project": self.project, "version": result["candidate"]}
        with self.assertRaisesRegex(PlatformError, "独立回归"):
            repair_skills.approve(self.state, self.owner, payload)
        independent = self.add_checkpoint("SCOPED-INDEPENDENT")
        comparison(independent)
        repair_skills.record_regression(self.state, self.owner, result["candidate"], independent)
        self.assertEqual(repair_skills.approve(self.state, self.owner, payload)["active"], result["candidate"])

    def activate_and_record_regression(self):
        self.ledger["history"].append({"event": "批准并启用", "version": "v1"})
        source = self.diagnostic_report()
        control = source["v1"]
        last, = control["repairs"]
        before = {key: value for key, value in last.items() if key != "fixed_group"}
        control["repairs"] = [{**before, "status": "failed"}, {**last, "number": 2}]
        control["model_receipts"].append({**control["model_receipts"][0], "repair_attempt": 2})
        control["attempts"] = 2
        proposal = repair_skills.record_comparison(self.state, self.owner, self.report)
        payload = {"project": self.project, "version": proposal["candidate"]}
        repair_skills.approve(self.state, self.owner, payload)
        training = self.state["runs"][self.report["run"]]
        self.assertIsNone(repair_skills.revalidation_plan(self.state, self.project, training))
        report = self.add_checkpoint("HEALTH")
        run = self.state["runs"][report["run"]]
        report["revalidation"] = repair_skills.revalidation_plan(self.state, self.project, run)
        report["order"] = ["previous", "active"]
        previous, active = report["arms"]["baseline"], report["arms"]["v1"]
        skill = source["v1"]["skill"]
        previous["skill"] = previous["repairs"][0]["skill"] = skill
        previous["model_receipts"][0]["skill"] = skill["version"]
        last, = active["repairs"]
        prior = {key: value for key, value in last.items() if key != "fixed_group"}
        active["repairs"] = [{**prior, "status": "failed"}, {**last, "number": 2}]
        active["model_receipts"].append({**active["model_receipts"][0], "repair_attempt": 2})
        active["attempts"] = 2
        report["arms"] = {"previous": previous, "active": active}
        result = repair_skills.record_revalidation(self.state, self.owner, report)
        return payload, report, result

    def test_active_revalidation_alert_is_bound_to_the_activation_and_its_report(self):
        payload, report, result = self.activate_and_record_regression()
        self.assertEqual(result["verdict"], "regressed")
        self.assertEqual(self.ledger["active"], "v2")
        self.assertEqual(set(self.ledger["versions"]), {"v1", "v2"})
        with self.assertRaises(PlatformError):
            repair_skills.record_comparison(self.state, self.owner, report)
        request = {**payload, "revalidation": result["id"]}
        evidence = self.state["repair_revalidation_evidence"][result["id"]]
        evidence["arms"]["active"]["elapsed_ms"] += 1
        with self.assertRaises(PlatformError):
            repair_skills.rollback(self.state, self.owner, request)
        self.state["repair_revalidation_evidence"][result["id"]] = deepcopy(report)
        unresolved = deepcopy(self.state)
        repair_skills.rollback(self.state, self.owner, request)
        self.assertEqual(self.ledger["active"], "v1")
        repair_skills.rollback(unresolved, self.owner, payload)
        # Recreate a previously saved activation from before the approval gate existed.
        history = unresolved["repair_skills"][self.project]["revalidations"]
        old_alert = history.pop(result["id"])
        repair_skills.approve(unresolved, self.owner, payload)
        history[result["id"]] = old_alert
        with self.assertRaises(PlatformError):
            repair_skills.rollback(unresolved, self.owner, request)
        self.assertEqual(repair_skills.snapshot(unresolved, self.project)["version"], "v2")

    def test_rolled_back_artifact_cannot_be_reenabled_or_proposed_under_a_new_version(self):
        payload, report, result = self.activate_and_record_regression()
        repair_skills.rollback(self.state, self.owner, {**payload, "revalidation": result["id"]})
        with self.assertRaisesRegex(PlatformError, "已登记退化") as failure:
            repair_skills.approve(self.state, self.owner, payload)
        self.assertEqual(failure.exception.status, 409)

        artifact = self.ledger["versions"][payload["version"]]["artifact_sha256"]
        public = repair_skills.public(self.state, self.project)["activation_blocks"][artifact]
        self.assertEqual(public["revalidation"], result["id"])
        self.assertEqual(public["failure_group"], report["checkpoint"]["group"]["id"])
        self.assertEqual(public["receipt_sha256"], report["checkpoint"]["receipt_sha256"])

        new_report = self.add_checkpoint("FRESH")
        arms = self.diagnostic_report(new_report)
        control = arms["v1"]
        last, = control["repairs"]
        first = {key: value for key, value in last.items() if key != "fixed_group"}
        control["repairs"] = [{**first, "status": "failed"}, {**last, "number": 2}]
        control["model_receipts"].append({**control["model_receipts"][0], "repair_attempt": 2})
        control["attempts"] = 2
        comparison = repair_skills.record_comparison(self.state, self.owner, new_report)
        self.assertEqual(comparison["verdict"], "improved")
        self.assertEqual(comparison["blocked_by"], result["id"])
        self.assertNotIn("candidate", comparison)
        self.assertEqual(set(self.ledger["versions"]), {"v1", "v2"})

    def test_discovery_can_try_another_candidate_when_expected_strategy_is_blocked(self):
        self.propose_expected()
        version = self.ledger["versions"]["v3"]
        self.ledger["revalidations"] = {"earlier": {"id": "earlier", "verdict": "regressed",
            "plan": {"active_sha256": version["artifact_sha256"]}}}
        run = self.state["runs"][self.report["run"]]
        active = repair_skills.snapshot(self.state, self.project)
        order, candidate = repair_exploration._proposal(self.state, self.project, run, active)
        self.assertEqual((order, candidate), (repair_evaluation.DIAGNOSTIC_PAIR, None))
        self.ledger["revalidations"]["also"] = {"id": "also", "verdict": "regressed",
            "plan": {"active_sha256": repair_skills._artifact(repair_skills.DIAGNOSTIC)}}
        self.assertEqual(repair_exploration._proposal(self.state, self.project, run, active), (None, None))

    def propose_after_regression(self):
        prior, archived, finding = self.activate_and_record_regression()
        repair_skills.rollback(self.state, self.owner, {**prior, "revalidation": finding["id"]})
        study = self.expected_comparison(self.add_checkpoint("NEW"))
        diagnostic = study["arms"]["diagnostic"]
        last, = diagnostic["repairs"]
        diagnostic["repairs"] = [{key: value for key, value in {**last, "status": "failed"}.items()
                                  if key != "fixed_group"}, {**last, "number": 2}]
        diagnostic["model_receipts"].append({**diagnostic["model_receipts"][0], "repair_attempt": 2})
        diagnostic["attempts"] = 2
        candidate = repair_skills.record_comparison(self.state, self.owner, study)["candidate"]
        return candidate, archived, finding

    def test_automatic_known_regression_waits_for_budget_and_does_not_repeat_an_attempt(self):
        from rdplatform import maintenance
        from rdplatform.platform import Platform

        candidate, archived, _ = self.propose_after_regression()
        case = archived["checkpoint"]["digest"]
        self.state["projects"][self.project].update(id=self.project, name="Known regression project")
        self.state["runs"][archived["run"]]["kind"] = "tracked"
        with TemporaryDirectory() as root:
            platform = Platform(root, tracked_repos={})
            worker = platform.repair_exploration
            maintenance.register_bootstrap(platform.store, (self.owner,))
            with platform.store.transaction() as db:
                policy = {"project": self.project, "enabled": True, "daily_limit": 1}
                repair_exploration.set_policy(db, self.state, self.owner, policy)
                ledger = self.state["repair_explorations"][self.project]
                ledger["jobs"]["earlier"] = {"status": "completed", "started_epoch": time()}
                platform.store.save(db, self.owner.workspace, self.state)

            def saved_jobs():
                with platform.store.transaction(write=False) as db:
                    state = platform.store.load(db, self.owner.workspace)
                    return repair_exploration.public(state["repair_explorations"][self.project])

            with patch.object(worker, "_execute") as execute:
                worker.tick()
                execute.assert_not_called()
                jobs = saved_jobs()
                automatic, = [job for key, job in jobs["jobs"].items() if key != "earlier"]
                self.assertEqual(automatic["status"], "queued")
                self.assertEqual(automatic["trigger"], "automatic")
                self.assertEqual(automatic["group"], archived["checkpoint"]["group"]["id"])
                self.assertEqual(jobs["used_in_window"], 1)
                request = {"project": self.project, "version": candidate, "case": case}
                self.assertEqual(platform.apply(self.owner, "request_known_skill_regression", request)["id"], automatic["id"])
                worker.tick()
                self.assertEqual(len(saved_jobs()["jobs"]), 2)
                execute.assert_not_called()

                with platform.store.transaction() as db:
                    state = platform.store.load(db, self.owner.workspace)
                    state["repair_explorations"][self.project]["jobs"]["earlier"]["started_epoch"] = 1
                    platform.store.save(db, self.owner.workspace, state)
                self.assertTrue(worker.tick())
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[2]["id"], automatic["id"])

                platform.apply(self.owner, "set_repair_exploration_policy", {**policy, "enabled": False})
                self.assertEqual(saved_jobs()["jobs"][automatic["id"]]["status"], "cancelled")
                platform.apply(self.owner, "set_repair_exploration_policy", policy)
                worker.tick()
                execute.assert_called_once()
                self.assertEqual(len(saved_jobs()["jobs"]), 2)
                manual = platform.apply(self.owner, "request_known_skill_regression", request)
                self.assertEqual(manual["trigger"], "manual")
                self.assertNotEqual(manual["id"], automatic["id"])

    def test_known_regression_requires_a_passing_report_on_original_checkpoint(self):
        candidate, archived, finding = self.propose_after_regression()
        payload = {"project": self.project, "version": candidate}
        independent = self.expected_comparison(self.add_checkpoint("INDEPENDENT"))
        repair_skills.record_regression(self.state, self.owner, candidate, independent)
        with self.assertRaisesRegex(PlatformError, "已知退化"):
            repair_skills.approve(self.state, self.owner, payload)

        checkpoint = archived["checkpoint"]["digest"]
        plan = repair_skills.known_regression_plan(self.state, self.project, candidate, checkpoint)
        self.assertEqual(plan["revalidation"], finding["id"])
        report = {**deepcopy(archived), "order": ["current", "candidate"], "known_regression": plan}
        del report["revalidation"]
        skills = repair_skills.known_regression_skills(self.state, self.project, plan)
        report["arms"] = {}
        for name, skill in skills.items():
            arm = deepcopy(archived["arms"]["previous"])
            arm["skill"] = arm["repairs"][0]["skill"] = skill
            arm["model_receipts"][0]["skill"] = skill["version"]
            report["arms"][name] = arm
        invalid = deepcopy(report)
        invalid["checkpoint"]["receipt_sha256"] = "3" * 64
        with self.assertRaises(PlatformError):
            repair_skills.record_known_regression(self.state, self.owner, invalid)
        result = repair_skills.record_known_regression(self.state, self.owner, report)
        self.assertTrue(result["passed"])
        raw = self.state["repair_known_regression_evidence"][result["id"]]
        raw["arms"]["candidate"]["elapsed_ms"] += 1
        with self.assertRaisesRegex(PlatformError, "已知退化"):
            repair_skills.approve(self.state, self.owner, payload)
        self.state["repair_known_regression_evidence"][result["id"]] = deepcopy(report)
        self.assertEqual(repair_skills.approve(self.state, self.owner, payload)["active"], candidate)

    def expected_comparison(self, report):
        def for_strategy(arm, strategy):
            skill = repair_skills.diagnostic_snapshot(strategy)
            arm = deepcopy(arm)
            arm["skill"] = arm["repairs"][0]["skill"] = skill
            arm["model_receipts"][0]["skill"] = skill["version"]
            return arm
        source = report["arms"]["v1"]
        return {**report, "order": ["diagnostic", "expected"], "arms": {
            "diagnostic": for_strategy(source, repair_skills.DIAGNOSTIC),
            "expected": for_strategy(source, repair_skills.EXPECTED_FIELD),
        }}

    def propose_expected(self):
        arms = deepcopy(self.diagnostic_report())
        control = arms["v1"]
        last, = control["repairs"]
        prior = {key: value for key, value in last.items() if key != "fixed_group"}
        control["repairs"] = [{**prior, "status": "failed"}, {**last, "number": 2}]
        control["model_receipts"].append({**control["model_receipts"][0], "repair_attempt": 2})
        control["attempts"] = 2
        self.assertEqual(repair_skills.record_comparison(self.state, self.owner, {**self.report, "arms": arms})["candidate"], "v2")
        v2 = deepcopy(self.ledger["versions"]["v2"])

        report = self.expected_comparison(self.report)
        control = report["arms"]["diagnostic"]
        last, = control["repairs"]
        prior = {key: value for key, value in last.items() if key != "fixed_group"}
        control["repairs"] = [{**prior, "status": "failed"}, {**last, "number": 2}]
        control["model_receipts"].append({**control["model_receipts"][0], "repair_attempt": 2})
        control["attempts"] = 2
        self.assertEqual(repair_skills.record_comparison(self.state, self.owner, report)["candidate"], "v3")
        self.assertEqual(self.ledger["versions"]["v2"], v2)
        self.assertEqual(self.ledger["active"], "v1")
        return report, v2, {"project": self.project, "version": "v3"}

    def test_expected_candidate_preserves_v2_and_requires_its_distinct_protocol_for_approval(self):
        main, v2, approval = self.propose_expected()
        skill = main["arms"]["expected"]["skill"]
        regression = self.expected_comparison(self.add_checkpoint("2"))
        repair_skills.record_regression(self.state, self.owner, "v3", regression)
        with patch.object(repair_skills.expected_field_repair, "PROTOCOL_SHA256", "a" * 64):
            self.assertRaises(PlatformError, repair_skills.approve, self.state, self.owner, approval)
            self.assertEqual(self.ledger["versions"]["v2"], v2)
        repair_skills.approve(self.state, self.owner, approval)
        self.assertEqual(repair_skills.snapshot(self.state, self.project), {**skill, "version": "v3"})
        repair_skills.rollback(self.state, self.owner, approval)
        self.assertEqual(self.ledger["active"], "v1")

    def test_expected_candidate_requires_independent_regression_to_enable(self):
        _, _, approval = self.propose_expected()
        with self.assertRaises(PlatformError):
            repair_skills.approve(self.state, self.owner, approval)
        self.assertEqual(self.ledger["active"], "v1")

    def test_regression_evidence_is_bound_to_digest_and_source_and_idempotent(self):
        _, _, approval = self.propose_expected()
        report = self.expected_comparison(self.add_checkpoint("2"))
        first = repair_skills.record_regression(self.state, self.owner, "v3", report)
        history = deepcopy(self.ledger["history"])
        self.assertEqual(first, repair_skills.record_regression(self.state, self.owner, "v3", report))
        self.assertEqual(self.ledger["history"], history)
        raw = self.state["repair_comparison_evidence"][first["comparison"]]
        raw["arms"]["expected"]["review"]["output"] = "edited stored evidence"
        with self.assertRaises(PlatformError):
            repair_skills.approve(self.state, self.owner, approval)
        self.state["repair_comparison_evidence"][first["comparison"]] = deepcopy(report)
        self.state["requirements"]["REQ-2"]["revisions"][0]["source"] = "edited requirement"
        with self.assertRaises(PlatformError):
            repair_skills.approve(self.state, self.owner, approval)
        self.assertEqual(self.ledger["active"], "v1")

    def test_regression_rejects_same_requirement_and_a_different_project(self):
        main, _, _ = self.propose_expected()
        with self.assertRaises(PlatformError):
            repair_skills.record_regression(self.state, self.owner, "v3", main)
        other = self.expected_comparison(self.add_checkpoint("2"))
        self.state["requirements"]["REQ-2"]["project"] = "P-elsewhere"
        with self.assertRaises(PlatformError):
            repair_skills.record_regression(self.state, self.owner, "v3", other)
        self.assertFalse(self.ledger["versions"]["v3"].get("regressions"))

    def test_regression_rejects_more_rounds_even_when_both_pass(self):
        self.propose_expected()
        report = self.expected_comparison(self.add_checkpoint("2"))
        variant = report["arms"]["expected"]
        last, = variant["repairs"]
        prior = {key: value for key, value in last.items() if key != "fixed_group"}
        variant["repairs"] = [{**prior, "status": "failed"}, {**last, "number": 2}]
        variant["model_receipts"].append({**variant["model_receipts"][0], "repair_attempt": 2})
        variant["attempts"] = 2
        with self.assertRaisesRegex(PlatformError, "轮次"):
            repair_skills.record_regression(self.state, self.owner, "v3", report)
        self.assertFalse(self.ledger["versions"]["v3"].get("regressions"))

    def test_worker_records_unsuccessful_independent_runs_without_satisfying_approval(self):
        _, _, approval = self.propose_expected()
        report = self.expected_comparison(self.add_checkpoint("2"))
        variant = report["arms"]["expected"]
        last, = variant["repairs"]
        prior = {key: value for key, value in last.items() if key != "fixed_group"}
        variant["repairs"] = [{**prior, "status": "failed"}, {**last, "number": 2}]
        variant["model_receipts"].append({**variant["model_receipts"][0], "repair_attempt": 2})
        variant["attempts"] = 2
        job = {"run": report["run"], "order": report["order"], "regression_for": "v3",
               "group": report["checkpoint"]["group"]["id"], "receipt_sha256": report["checkpoint"]["receipt_sha256"]}
        worker = repair_exploration.Worker(SimpleNamespace(store=None))
        worker._record(self.state, self.owner, job, report)

        version = self.ledger["versions"]["v3"]
        self.assertEqual(job["status"], "completed")
        self.assertIs(job["regression_registered"], False)
        attempt = version["unsuccessful_regressions"][job["comparison"]]
        self.assertEqual(attempt["requirement"], "REQ-2")
        self.assertEqual(attempt["reason"], "more_attempts")
        self.assertEqual(attempt["receipt_sha256"], job["receipt_sha256"])
        self.assertEqual(self.state["repair_comparison_evidence"][job["comparison"]], report)
        self.assertFalse(version.get("regressions"))
        with self.assertRaisesRegex(PlatformError, "独立回归"):
            repair_skills.approve(self.state, self.owner, approval)
        history = deepcopy(self.ledger["history"])
        worker._record(self.state, self.owner, job, report)
        self.assertEqual(self.ledger["history"], history)
        self.assertEqual(list(version["unsuccessful_regressions"]), [job["comparison"]])
