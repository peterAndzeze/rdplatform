import unittest
from copy import deepcopy

from rdplatform import field_trials as trials
from rdplatform.domain import PlatformError


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.call = dict(repo="r", runtime="managed-qwen", model_name=trials.QWEN_MODEL, request="a",
                         max_output_tokens=2400, output_tokens=8, input_tokens=150, timeout=125, temperature=0)
        self.calls = [self.call, {**self.call, "repo": "s", "request": "b"}]

    def test_equal_budget_allows_early_success_but_no_short_diagnostic_or_extra_call(self):
        trials.validate_calls(self.calls, ["r", "s"])
        for change in ({"repo": "s"}, {"runtime": "elsewhere"}, {"max_output_tokens": 650},
                       {"output_tokens": 2401}, {"input_tokens": True}, {"request": "b"}, {"temperature": 1}):
            with self.subTest(change=change), self.assertRaises(PlatformError):
                trials.validate_calls([{**self.call, **change}, self.calls[1]], ["r", "s"])
        with self.assertRaises(PlatformError):
            trials.validate_calls(self.calls + [{**self.call, "request": "c"}], ["r", "s"])

    def test_mismatched_frozen_inputs_or_unchanged_first_attempt_block_promotion(self):
        shared = dict(group="same", receipt="receipt", smoke="smoke", development="scope", design="signed")
        base = dict(frozen=shared, first=False, attempts=2, requests=["a", "b"])
        variant = dict(frozen=deepcopy(shared), first=True, attempts=1, requests=["c", "d"])
        self.assertTrue(trials.improves(base, variant))
        for key in shared:
            with self.subTest(key=key):
                self.assertFalse(trials.improves(base, {**variant, "frozen": {**shared, key: "changed"}}))
        self.assertFalse(trials.improves({**base, "first": True}, variant))
        self.assertFalse(trials.improves(base, {**variant, "first": False}))
        self.assertFalse(trials.improves(base, {**variant, "requests": ["a", "d"]}))

    def test_reuse_is_limited_to_prechecked_repositories_without_a_finding(self):
        records = [{"repo": "r", "request": None, "reuse_reason": "no_scoped_finding", "reused": True,
                    "previous_commit": "base", "commit": "base"}, {"repo": "s", "request": "b"}]
        failure = {"group": "g", "passed": False, "failure_kind": "contract",
                   "output": '{"group":"g","passed":false,"failure_kind":"contract","findings":'
                             '[{"repository":"s","diagnostic":"missing field"}]}'}
        self.assertEqual(trials.requested(records, ["r", "s"], failure), ["s"])
        for change in ({"reused": False}, {"commit": "different"}, {"reuse_reason": None}):
            with self.assertRaises(PlatformError):
                trials.requested([{**records[0], **change}, records[1]], ["r", "s"], failure)
        with self.assertRaises(PlatformError):
            trials.requested(records, ["r", "s"], {**failure, "group": "other"})

    def test_missing_trial_evidence_cannot_be_approved_by_an_owner(self):
        from rdplatform import repair_skills as skills
        from rdplatform.domain import Actor
        row = dict(id="v1", base_version="baseline", strategy=skills.FIELD, status="review",
                   engine=skills.ENGINE, guidance=list(skills.GUIDANCE[skills.FIELD]),
                   artifact_sha256=skills._artifact(skills.FIELD), evaluation={"eligible": True},
                   source={"run": "R", "field_trial": "missing"})
        ledger = {"active": "baseline", "versions": {"v1": row}, "history": []}
        state = {"workspace": "w", "projects": {"p": {"id": "p"}}, "repair_skills": {"p": ledger}}
        with self.assertRaises(PlatformError):
            skills.approve(state, Actor("owner", "w", "owner"), {"project": "p", "version": "v1"})
        self.assertEqual(skills.snapshot(state, "p")["version"], "baseline")

    def test_unrelated_diagnostics_keep_baseline_focus(self):
        from rdplatform import repair_skills as skills
        failure = {"output": "AssertionError: earlier\nAssertionError: current"}
        self.assertEqual(skills.feedback({"strategy": skills.FIELD}, failure)["focus"], "current")
