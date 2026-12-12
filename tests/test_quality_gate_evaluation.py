import importlib
import unittest
from copy import deepcopy

from rdplatform import models, quality_scan
from rdplatform.coordination import commit_group
from rdplatform.domain import PlatformError


class QualityGateEvaluationTests(unittest.TestCase):
    policy = quality_scan.POLICY
    repos = ("audit", "orders")
    workspace = "gate-lab"
    run_key = "req-fixture-v1"
    script = "8" * 64
    smoke = "7" * 64
    model = {"id": "local-qwen", "label": "Local Qwen", "model": models.QWEN_MODEL, "provider": "local",
             "endpoint": "http://127.0.0.1:12345/v1", "transport": "managed-qwen",
             "runtime_scope": "9" * 64, "destination": "local"}
    skill = {"id": "QGS-fixture", "version": 1, "strategy": "fixture-rule"}

    def setUp(self):
        try:
            self.evaluation = importlib.import_module("rdplatform.quality_gate_evaluation")
        except ModuleNotFoundError as error:
            self.fail(f"Missing paired quality repair validation: {error}")

    def group(self, audit, orders):
        tasks = [{"repo": "audit", "base": "a" * 40, "change": {"commit": audit * 40}},
                 {"repo": "orders", "base": "b" * 40, "change": {"commit": orders * 40}}]
        return commit_group(self.workspace, self.run_key, tasks)

    def frozen(self):
        return {"workspace": self.workspace, "project": "P-FIXTURE", "run": self.run_key, "requirement": "REQ-FIXTURE",
                "version": 1, "gate": "QG-original", "failed_group": self.group("c", "d"), "failed_round": 1,
                "receipt_sha256": "1" * 64, "policy": self.policy, "acceptance_sha256": self.script,
                "smoke_sha256": self.smoke, "model": self.model,
                "paths": {repo: ["service.py"] for repo in self.repos}, "budget": {"max_calls": 4, "max_output_tokens": 2400},
                "skill": self.skill, "comment_sha256": "2" * 64}

    def frozen_v2(self):
        return self.frozen() | {"skill": self.skill | {"version": 3, "strategy": "scoped-quality-findings-v2"}}

    def arm(self, frozen, name, outcomes, constrained_rounds=None):
        calls = []
        attempts = []
        feedback_gate, feedback_group = frozen["gate"], frozen["failed_group"]["id"]
        for round, passed in enumerate(outcomes, start=2):
            group = self.group("e" if name == "ordinary" else "1", "f" if round == 2 else "0")
            gate = {"id": f"QG-{name}-{round}", "policy": self.policy, "group": group["id"],
                    "commits": group["commits"], "input": "git_archive", "round": round, "at": "fixture-time",
                    "retry_of": feedback_gate,
                    "passed": passed, "checks": [{"repo": item["repo"], "passed": passed} for item in group["commits"]],
                    "findings": [] if passed else [{"repo": "audit", "path": "service.py", "line": 2,
                                                     "rule": "unreviewed-delivery-placeholder", "message": "Remove marker."}]}
            development = []
            validation = []
            constrained = constrained_rounds[round - 2] if constrained_rounds is not None else {"audit"}
            for row in group["commits"]:
                repo, base, commit = row["repo"], row["base"], row["commit"]
                request = f"req-{name}-{round}-{repo}"
                mode = "ordinary"
                if name == "candidate":
                    mode = "approved_replacement" if repo in constrained else "ordinary_fallback"
                calls.append({"request": request, "repo": repo, "round": round, "base": base, "paths": ["service.py"],
                              "model": self.model, "prompt_sha256": "3" * 64, "max_output_tokens": 2400,
                              "input_tokens": 180, "output_tokens": 100, "finish_reason": "stop", "elapsed_ms": 100,
                              "feedback_gate": feedback_gate, "feedback_group": feedback_group, "mode": mode})
                development.append({"repo": repo, "base": base, "commit": commit, "request": request, "files": ["service.py"],
                                    "model": self.model["model"], "provider": "local", "destination": "local",
                                    "input_tokens": 180, "output_tokens": 100, "finish_reason": "stop",
                                    "check": {"returncode": 0}})
                validation.append({"repo": repo, "commit": commit, "passed": True, "returncode": 0, "input": "git_archive"})
            proof = {"group": group["id"], "commits": group["commits"], "passed": True, "returncode": 0,
                     "script_sha256": self.script}
            environment = None
            if passed:
                version = f"TD-{name}-{round}"
                release = {"id": version, "run": self.run_key, "status": "passed", "group": group,
                           "integration": {"sha256": self.script}, "smoke_sha256": self.smoke,
                           "quality_gate": {key: gate[key] for key in ("id", "policy", "group")},
                           "acceptance": {"group": group["id"], "passed": True,
                                          "checks": [{"returncode": 0}, {"returncode": 0}]},
                           "installed": [{**row, "artifact_sha256": "4" * 64, "tree_sha256": "5" * 64} for row in group["commits"]]}
                environment = {"active": version, "healthy": version, "releases": {version: release}}
            attempts.append({"round": round, "group": group, "gate": gate, "integration_review": proof,
                             "integration_validation": deepcopy(proof), "validation": validation,
                             "development": development, "test_environment": environment})
            feedback_gate, feedback_group = gate["id"], group["id"]
        return {"checkpoint_sha256": self.evaluation.checkpoint_sha256(frozen),
                "skill": frozen["skill"] if name == "candidate" else None, "requests": calls, "attempts": attempts,
                "boundary": {"group": frozen["failed_group"]["id"], "gate": frozen["gate"],
                             "deployment_status": 409, "writeback_stage": "confirmed",
                             "comment_sha256": frozen["comment_sha256"], "remote_comment_before_sha256": "6" * 64,
                             "remote_comment_after_sha256": "6" * 64}, "elapsed_ms": 1000}

    def test_compares_actual_matched_arms_and_derives_verified_improvement(self):
        frozen = self.frozen()
        ordinary = self.arm(frozen, "ordinary", [False, True])
        candidate = self.arm(frozen, "candidate", [True])
        result = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["verdict"], "improved")
        self.assertEqual(result["arms"]["ordinary"]["reworks"], 1)
        self.assertEqual(result["arms"]["candidate"]["reworks"], 0)
        self.assertTrue(result["arms"]["candidate"]["first_round_passed"])
        self.assertEqual(len(result["report_sha256"]), 64)
        self.assertNotIn("constrained_repositories", result["arms"]["candidate"])
        self.assertNotIn("constrained_repositories", result["arms"]["candidate"]["attempts"][0])

    def test_v2_compares_two_complete_rounds_with_exact_decisive_repository_coverage(self):
        frozen = self.frozen_v2()
        ordinary = self.arm(frozen, "ordinary", [False, False])
        candidate = self.arm(frozen, "candidate", [False, True], [{"audit"}, set(self.repos)])
        result = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["reason"], "candidate_only_passed")
        for name in ("ordinary", "candidate"):
            arm = result["arms"][name]
            self.assertEqual(arm["calls"], 4)
            self.assertEqual(arm["reworks"], 1)
            self.assertFalse(arm["first_round_passed"])
            self.assertEqual(arm["attempts"][1]["retry_of"], arm["attempts"][0]["gate"])
        self.assertEqual(result["arms"]["ordinary"]["constrained_repositories"], [])
        self.assertEqual(result["arms"]["candidate"]["constrained_repositories"], list(self.repos))
        self.assertEqual([attempt["constrained_repositories"] for attempt in result["arms"]["candidate"]["attempts"]],
                         [["audit"], list(self.repos)])

    def test_v2_prior_dual_repository_use_cannot_cover_a_fallback_in_the_passing_attempt(self):
        frozen = self.frozen_v2()
        ordinary = self.arm(frozen, "ordinary", [False, False])
        candidate = self.arm(frozen, "candidate", [False, True], [set(self.repos), {"audit"}])
        result = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertTrue(result["arms"]["candidate"]["attempts"][-1]["passed"])
        self.assertEqual(result["arms"]["candidate"]["constrained_repositories"], ["audit"])

    def test_v2_rejects_wrong_budget_duplicate_repository_calls_and_reused_gate(self):
        frozen = self.frozen_v2()
        for budget in ({"max_calls": 2, "max_output_tokens": 2400}, {"max_calls": 4, "max_output_tokens": 2399}):
            with self.subTest(budget=budget), self.assertRaises(PlatformError):
                self.evaluation.checkpoint_sha256(frozen | {"budget": budget})
        ordinary = self.arm(frozen, "ordinary", [False, False])
        candidate = self.arm(frozen, "candidate", [True], [set(self.repos)])
        extra = candidate["requests"][0] | {"request": "extra-model-request"}
        candidate["requests"].append(extra)
        with self.assertRaises(PlatformError):
            self.evaluation.validate(frozen, ordinary, candidate)
        candidate = self.arm(frozen, "candidate", [False, False], [set(self.repos), set(self.repos)])
        candidate["attempts"][1]["gate"]["id"] = candidate["attempts"][0]["gate"]["id"]
        with self.assertRaises(PlatformError):
            self.evaluation.validate(frozen, ordinary, candidate)

    def test_v2_counts_an_attributable_second_round_model_rejection_as_terminal_rework(self):
        frozen = self.frozen_v2()
        ordinary = self.arm(frozen, "ordinary", [False, False])
        ordinary["attempts"].pop()
        ordinary["requests"].pop()
        call = ordinary["requests"][-1]
        ordinary["development_failure"] = {"round": call["round"], "group": ordinary["attempts"][0]["group"],
                                            "status": "failed", "test_environment": None, "receipt": {
            "repositories": [], "model_receipt": {key: call[key] for key in (
                "request", "repo", "input_tokens", "output_tokens", "finish_reason")},
            "error": f"{call['repo']} · 本机模型响应格式不符合补丁要求",
        }}
        candidate = self.arm(frozen, "candidate", [True], [set(self.repos)])
        result = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertTrue(result["eligible"])
        arm = result["arms"]["ordinary"]
        self.assertEqual((arm["outcome"], arm["calls"], arm["reworks"]), ("failed", 3, 1))
        self.assertEqual(arm["development_failure"]["gate"], arm["attempts"][0]["gate"])
        call["feedback_gate"] = frozen["gate"]
        result = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertFalse(result["eligible"])

    def test_duration_alone_does_not_promote_equal_verified_results(self):
        frozen = self.frozen()
        ordinary = self.arm(frozen, "ordinary", [True])
        candidate = self.arm(frozen, "candidate", [True]) | {"elapsed_ms": 300}
        result = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["verdict"], "equivalent")

    def test_claims_cannot_substitute_for_authorized_call_gate_acceptance_or_boundaries(self):
        frozen = self.frozen()
        ordinary = self.arm(frozen, "ordinary", [False])
        golden = self.arm(frozen, "candidate", [True])
        faults = {
            "changed frozen inputs": lambda arm: arm.update(checkpoint_sha256="0" * 64),
            "changed Qwen runtime": lambda arm: arm["requests"][0]["model"].update(runtime_scope="0" * 64),
            "different call budget": lambda arm: arm["requests"][0].update(max_output_tokens=2399),
            "call above budget": lambda arm: arm["requests"][0].update(output_tokens=2401),
            "unmatched native proposal": lambda arm: arm["attempts"][0]["development"][0].update(request="another"),
            "old feedback": lambda arm: arm["requests"][0].update(feedback_gate="QG-other"),
            "unlinked gate": lambda arm: arm["attempts"][0]["gate"].update(retry_of="QG-other"),
            "another acceptance script": lambda arm: arm["attempts"][0]["integration_review"].update(script_sha256="0" * 64),
            "missing native gate": lambda arm: arm["attempts"][0].update(gate=None),
            "no verified denial": lambda arm: arm["boundary"].update(deployment_status=200),
            "changed source comment": lambda arm: arm["boundary"].update(comment_sha256="0" * 64),
            "new remote writeback": lambda arm: arm["boundary"].update(remote_comment_after_sha256="0" * 64),
            "no active healthy release": lambda arm: arm["attempts"][0]["test_environment"].update(healthy=None),
        }
        for name, change in faults.items():
            with self.subTest(name=name), self.assertRaises(PlatformError):
                candidate = deepcopy(golden)
                change(candidate)
                self.evaluation.validate(frozen, ordinary, candidate)

    def test_native_smoke_failure_requires_fixed_artifacts_and_verified_rollback(self):
        frozen = self.frozen()
        ordinary = self.arm(frozen, "ordinary", [True])
        candidate = self.arm(frozen, "candidate", [True])
        environment = ordinary["attempts"][0]["test_environment"]
        release = environment["releases"][environment["active"]]
        previous = self.group("2", "3")
        environment["releases"]["TD-before"] = {"id": "TD-before", "group": previous, "status": "passed"}
        environment.update(active="TD-before", healthy="TD-before")
        release.update(status="rolled_back", previous="TD-before", rollback={
            "passed": True, "target": "TD-before", "group": previous["id"],
            "receipt": {"group": previous["id"], "passed": True, "checks": [{"returncode": 0}]},
        })
        release["acceptance"].update(passed=False, checks=[{"returncode": 0}, {
            "returncode": 1, "suite": "测试环境运行检查", "output": "AssertionError: synthetic protected case",
        }])
        accepted = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertTrue(accepted["eligible"])
        self.assertEqual(accepted["arms"]["ordinary"]["attempts"][0]["rollback"], "TD-before")
        self.assertNotIn("synthetic protected case", repr(accepted))
        release["rollback"]["passed"] = False
        uncertain = self.evaluation.validate(frozen, ordinary, candidate)
        self.assertFalse(uncertain["eligible"])
        self.assertEqual(uncertain["verdict"], "inconclusive")

    def test_verified_model_rejection_can_measure_failure_but_unused_skill_cannot_promote(self):
        frozen = self.frozen()
        ordinary = self.arm(frozen, "ordinary", [False])
        ordinary["attempts"] = []
        call, = ordinary["requests"][:1]
        ordinary["requests"] = [call]
        ordinary["development_failure"] = {"round": call["round"], "group": frozen["failed_group"], "status": "failed",
                                            "test_environment": None, "receipt": {
            "repositories": [], "model_receipt": {key: call[key] for key in (
                "request", "repo", "input_tokens", "output_tokens", "finish_reason")},
            "error": f"{call['repo']} · 本机模型响应格式不符合补丁要求",
        }}
        candidate = self.arm(frozen, "candidate", [True])
        self.assertTrue(self.evaluation.validate(frozen, ordinary, candidate)["eligible"])
        for actual in candidate["requests"]:
            actual["mode"] = "ordinary_fallback"
        self.assertFalse(self.evaluation.validate(frozen, ordinary, candidate)["eligible"])
