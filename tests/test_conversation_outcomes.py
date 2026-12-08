"""In-memory fixture coverage for staff-recorded conversation outcomes."""

import unittest

from rdplatform import delivery_trace, improvement_events, template_improvements
from rdplatform.domain import Actor, PlatformError, revision, seed
from rdplatform.platform import authorize_action


RECORD_OUTCOME = "record_conversation_outcome"


class ConversationOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.actor = Actor("Fixture reviewer", "test-workspace", "editor", "fixture-reviewer")
        self.run = {"key": "req-fixture-v1", "requirement": "REQ-FIXTURE", "kind": "tracked",
                    "version": 1, "status": "tracked_verified", "tasks": [{"repo": "repo"}]}
        self.state = {"requirements": {"REQ-FIXTURE": {"project": "project", "active": 1}}}
        self.failed = self.check(False, "a")
        self.event = self.intake("first", self.failed)

    def check(self, passed, character, *, stage="test", repo="repo", run=None, suite="fixture-repository-test"):
        target = self.run if run is None else run
        return delivery_trace.check(self.state, target, self.actor, stage, passed,
                                    repositories=[{"repo": repo, "commit": character * 40, "passed": passed,
                                                   "suite": suite}])["id"]

    def intake(self, message, reference, *, semantic=True, turn_reference=None):
        proof = {"reference": reference, "reference_source": "check", "conversation_source": "fixture",
                 "conversation_kind": "local", "message": message, "category": "correction"}
        if semantic:
            proof["turn_semantics"] = [{"category": "correction", "evidence_sha256": "a" * 64}]
        if turn_reference:
            proof["turn_receipts"] = [{"reference": turn_reference}]
        key = ("fixture", message)
        improvement_events._insert(self.state, self.run, "conversation_feedback", key,
                                   "conversation_review", "repo", proof)
        identifier = improvement_events._id("conversation_feedback", key)
        return self.board()["events"][identifier]

    def board(self):
        return improvement_events._board(self.state, self.run)

    def child(self, event=None):
        return self.board()["children"][(event or self.event)["child"]]

    def route(self, event=None, resolution="diagnosis"):
        child = self.child(event)
        return improvement_events.decide(self.state, self.run, self.actor, improvement_events.ROUTE,
                                        {"child": child["id"], "revision": child["revision"],
                                         "resolution": resolution, "reason": "Fixture staff decision"})

    def record(self, *, event=None, failed=None, passed, revision=None):
        child = self.child(event)
        return improvement_events.decide(self.state, self.run, self.actor, RECORD_OUTCOME,
                                        {"child": child["id"], "revision": revision or child["revision"],
                                         "failed": failed or self.failed, "passed": passed,
                                         "reason": "Fixture record linking check evidence"})

    def outcome_options(self, event=None):
        child = self.child(event)
        public = improvement_events.public(self.state, self.run)
        return next(row for row in public["children"] if row["id"] == child["id"]).get("conversation_outcome_options")

    def test_projection_finds_the_fixed_pair_behind_101_newer_trace_records(self):
        self.route()
        passed = self.check(True, "b")
        for _ in range(101):
            delivery_trace.operation(self.state, self.run, self.actor, "fixture-followup")

        trace = delivery_trace.public(self.state, self.run)
        self.assertTrue(trace["truncated"])
        self.assertEqual(len(trace["events"]), 100)
        self.assertTrue({self.failed, passed}.isdisjoint(row["id"] for row in trace["events"]))
        self.assertEqual(self.outcome_options(), {
            "failed": [{"id": self.failed, "commits": {"repo": "a" * 40}}],
            "passed": [{"id": passed, "commits": {"repo": "b" * 40}}],
        })
        self.assertEqual(self.record(passed=passed)["passed"]["id"], passed)

    def test_projection_uses_only_the_linked_failure_and_eligible_passes(self):
        self.check(False, "c")
        self.check(True, "b")
        self.route()
        self.check(True, "a")
        self.check(True, "d", stage="review")
        self.check(True, "e", repo="outside")
        self.check(True, "f", suite="unrelated-check")
        self.check(True, "c", run={**self.run, "key": "other-run"})
        self.assertEqual(self.outcome_options(), {"failed": [], "passed": []})

        passed = self.check(True, "d")
        self.assertEqual(self.outcome_options(), {
            "failed": [{"id": self.failed, "commits": {"repo": "a" * 40}}],
            "passed": [{"id": passed, "commits": {"repo": "d" * 40}}],
        })

    def test_projection_omits_unassigned_and_recorded_intakes_and_hides_used_pairs(self):
        other = self.intake("second", self.failed)
        self.assertIsNone(self.outcome_options())
        self.route()
        self.route(other)
        passed = self.check(True, "b")
        self.assertEqual(self.outcome_options(), {
            "failed": [{"id": self.failed, "commits": {"repo": "a" * 40}}],
            "passed": [{"id": passed, "commits": {"repo": "b" * 40}}],
        })
        self.record(passed=passed)
        self.assertIsNone(self.outcome_options())
        self.assertEqual(self.outcome_options(other), {"failed": [], "passed": []})

    def test_projection_bounds_the_passes_to_recent_eligible_receipts(self):
        self.route()
        passed = [self.check(True, "b") for _ in range(25)]
        options = self.outcome_options()
        self.assertIsNotNone(options)
        self.assertEqual([row["id"] for row in options["passed"]], passed[-20:][::-1])

    def test_staff_routed_semantic_outcome_is_measured_and_idempotent(self):
        self.route()
        revision = self.child()["revision"]
        passed = self.check(True, "b")
        first = self.record(passed=passed, revision=revision)
        self.assertEqual(first, self.record(passed=passed, revision=revision))
        self.assertEqual(first["failed"]["id"], self.failed)
        self.assertEqual(first["passed"]["commits"], {"repo": "b" * 40})
        self.assertEqual(first["recorded_by"]["id"], self.actor.identity)
        public = improvement_events.public(self.state, self.run)
        self.assertEqual(public["conversation_review"],
                         {"pending": 0, "reviewed": 1, "adopted": 1, "dismissed": 0, "withdrawn": 0})
        self.assertEqual(public["conversation_outcomes"], {"measured": 1})
        child = next(row for row in public["children"] if row["id"] == self.event["child"])
        self.assertEqual(child["events"][0]["conversation_outcome"], first)

    def test_existing_pass_must_be_after_route_and_on_changed_git_commits(self):
        before_route = self.check(True, "b")
        self.route()
        for passed in (before_route, self.check(True, "a"), self.check(True, "c", stage="review"),
                       self.check(True, "d", repo="other"), self.check(True, "e", suite="unrelated-check")):
            with self.subTest(passed=passed), self.assertRaises(PlatformError) as error:
                self.record(passed=passed)
            self.assertEqual(error.exception.status, 409)
        self.assertEqual(improvement_events.public(self.state, self.run)["conversation_outcomes"], {"measured": 0})

    def test_historical_failure_uses_its_recorded_diagnosis_suite(self):
        delivery_trace.evidence(self.state, self.run)[self.failed].pop("suites", None)
        self.route()
        with self.assertRaises(PlatformError):
            self.record(passed=self.check(True, "b", suite="unrelated-check"))
        passed = self.check(True, "c")
        self.assertEqual([row["id"] for row in self.outcome_options()["passed"]], [passed])
        self.assertEqual(self.record(passed=passed)["passed"]["id"], passed)

    def test_missing_or_malformed_passing_suites_do_not_surface_a_pair(self):
        self.route()
        passed = self.check(True, "b")
        receipt = delivery_trace.evidence(self.state, self.run)[passed]
        receipt.pop("suites")
        self.assertEqual(self.outcome_options(), {"failed": [], "passed": []})
        for suites in (None, "fixture-repository-test", ["fixture-repository-test"],
                       {"repo:repo": "fixture-repository-test", "invalid": 1}):
            with self.subTest(suites=suites):
                receipt["suites"] = suites
                self.assertEqual(self.outcome_options(), {"failed": [], "passed": []})
                with self.assertRaisesRegex(PlatformError, "通过回执须覆盖失败检查使用的测试套件") as error:
                    self.record(passed=passed)
                self.assertEqual(error.exception.status, 409)

    def test_explicit_malformed_failed_suites_cannot_use_the_legacy_fallback(self):
        self.route()
        passed = self.check(True, "b")
        receipt = delivery_trace.evidence(self.state, self.run)[self.failed]
        for suites in (None, [], True, {"repo:repo": False}, {7: "fixture-repository-test"}):
            with self.subTest(suites=suites):
                receipt["suites"] = suites
                self.assertEqual(self.outcome_options(), {"failed": [], "passed": []})
                with self.assertRaisesRegex(PlatformError, "通过回执须覆盖失败检查使用的测试套件") as error:
                    self.record(passed=passed)
                self.assertEqual(error.exception.status, 409)

    def test_unrelated_failure_cross_delivery_pass_and_stale_child_are_rejected(self):
        unrelated = self.check(False, "c")
        self.route()
        passed = self.check(True, "b")
        cross = self.check(True, "e", run={**self.run, "key": "other-run"})
        for kwargs in ({"failed": unrelated, "passed": passed}, {"passed": cross},
                       {"passed": passed, "revision": self.child()["revision"] - 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PlatformError) as error:
                self.record(**kwargs)
            self.assertIn(error.exception.status, {404, 409})

    def test_unreviewed_dismissed_nonsemantic_and_withdrawn_intake_cannot_be_measured(self):
        dismissed = self.intake("dismissed", self.failed)
        nonsemantic = self.intake("nonsemantic", self.failed, semantic=False)
        withdrawn = self.intake("withdrawn", self.failed)
        self.route(dismissed, "dismiss")
        self.route(nonsemantic)
        self.route(withdrawn)
        withdrawn.update(active=False, state="withdrawn")
        passed = self.check(True, "b")
        for event in (self.event, dismissed, nonsemantic, withdrawn):
            with self.subTest(event=event["id"]), self.assertRaises(PlatformError) as error:
                self.record(event=event, passed=passed)
            self.assertEqual(error.exception.status, 409)

    def test_multiple_candidates_do_not_double_count_the_same_receipt_pair(self):
        second = self.intake("second", self.failed)
        self.route()
        self.route(second)
        passed = self.check(True, "b")
        self.record(passed=passed)
        with self.assertRaises(PlatformError) as error:
            self.record(event=second, passed=passed)
        self.assertEqual(error.exception.status, 409)
        with self.assertRaises(PlatformError):
            self.record(event=second, passed=self.check(True, "b"))
        self.assertEqual(improvement_events.public(self.state, self.run)["conversation_outcomes"], {"measured": 1})

    def test_unrelated_repository_change_is_not_rework_on_the_failed_repository(self):
        self.run["tasks"].append({"repo": "other"})

        def check(passed, left, right):
            return delivery_trace.check(self.state, self.run, self.actor, "test", passed, repositories=[
                {"repo": "repo", "commit": left * 40, "passed": passed, "suite": "repository-check"},
                {"repo": "other", "commit": right * 40, "passed": True, "suite": "other-check"},
            ])["id"]

        failed = check(False, "a", "b")
        event = self.intake("multi-repo", failed)
        self.route(event)
        with self.assertRaises(PlatformError):
            self.record(event=event, failed=failed, passed=check(True, "a", "c"))
        passed = check(True, "d", "c")
        self.assertEqual(self.record(event=event, failed=failed, passed=passed)["passed"]["id"], passed)

    def test_failure_can_be_anchored_by_a_turn_receipt_or_its_local_diagnosis(self):
        diagnosis = next(event for event in self.board()["events"].values() if event["source"] == "local_validation")
        event = self.intake("via-diagnosis", "model-fixture", turn_reference=diagnosis["id"])
        self.route(event)
        passed = self.check(True, "b")
        self.assertEqual(self.record(event=event, passed=passed)["failed"]["id"], self.failed)

    def test_verified_workflow_conversation_becomes_a_scoped_template_source(self):
        self.route(resolution="workflow")
        workflow = next(event for event in self.board()["events"].values()
                        if event["source"] == "reviewed_conversation_feedback")
        self.assertIsNone(improvement_events.workflow_source(self.state, self.run, workflow["id"]))
        revision = self.board()["children"][workflow["child"]]["revision"]
        passed = self.check(True, "b")
        outcome = self.record(passed=passed)
        source = improvement_events.workflow_source(self.state, self.run, workflow["id"])
        self.assertEqual(source["kind"], "conversation_rework")
        self.assertEqual(source["conversation"]["failed"], outcome["failed"])
        self.assertEqual(source["conversation"]["passed"], outcome["passed"])
        self.assertEqual(source["conversation"]["reviewed_by"]["id"], self.actor.identity)
        self.assertNotIn("reason", source["conversation"])
        self.assertEqual(self.board()["children"][workflow["child"]]["revision"], revision + 1)
        self.record(passed=passed, revision=outcome["revision"])
        self.assertEqual(improvement_events.workflow_source(self.state, self.run, workflow["id"]), source)
        self.assertEqual(self.board()["children"][workflow["child"]]["revision"], revision + 1)
        self.event.update(active=False, state="withdrawn")
        self.assertIsNone(improvement_events.workflow_source(self.state, self.run, workflow["id"]))
        self.assertEqual(self.event["conversation_outcome"], outcome)

    def test_template_from_verified_rework_requires_independent_approval_and_current_evidence(self):
        seeded = seed(self.actor.workspace)
        self.state.update({key: seeded[key] for key in ("activity", "template", "workspace")})
        self.state["projects"] = {"project": {"id": "project"}}
        self.state["runs"] = {self.run["key"]: self.run}
        self.state["requirements"][self.run["requirement"]]["id"] = self.run["requirement"]
        self.state["requirements"]["REQ-OTHER"] = {
            "id": "REQ-OTHER", "project": "project", "active": 1, "title": "独立核对",
            "revisions": [revision(1, "交接前核对同套件通过回执", status="confirmed")],
        }
        self.route(resolution="workflow")
        self.record(passed=self.check(True, "b"))
        board = template_improvements.public(self.state, self.run)
        event, source = next(iter(board["sources"].items()))
        self.assertEqual(board["candidates"], [])
        value = "交接前核对同套件通过回执。"
        proposal = {"event": event, "revision": source["revision"], "node": "requirements_review",
                    "value": value, "reason": "交接核对"}

        def act(action, actor=self.actor, **payload):
            return template_improvements.apply(self.state, self.run, actor, action, payload)

        with self.assertRaises(PlatformError):
            act(template_improvements.PROPOSE, **(proposal | {"node": "test_deploy_policy", "value": "automatic"}))
        candidate = act(template_improvements.PROPOSE, **proposal)
        self.assertEqual(candidate["id"], act(template_improvements.PROPOSE, **proposal)["id"])
        with self.assertRaises(PlatformError):
            act(template_improvements.PROPOSE, **(proposal | {"node": "integration_review"}))
        owner = Actor("Owner", self.actor.workspace, "owner", "fixture-owner")
        with self.assertRaises(PlatformError):
            act(template_improvements.APPROVE, owner, change=candidate["id"])
        reviewer = Actor("Independent reviewer", self.actor.workspace, "editor", "independent-reviewer")
        review = act(template_improvements.EVALUATE, reviewer, change=candidate["id"], requirement="REQ-OTHER",
                     version=1, excerpt="交接前核对同套件通过回执", expected=value, reason="核对后续需求")
        self.assertTrue(review["passed"])
        act(template_improvements.APPROVE, owner, change=candidate["id"])
        prior = template_improvements.freeze(self.state, "project")
        self.assertEqual(prior["nodes"]["requirements_review"]["value"], value)
        self.event.update(active=False, state="withdrawn")
        template_improvements.reconcile(self.state, "project")
        current = template_improvements.freeze(self.state, "project")
        self.assertTrue(current["nodes"]["requirements_review"]["suspended"])
        self.assertEqual(prior["nodes"]["requirements_review"]["value"], value)
        self.assertTrue(any(row["source"] == "template_source_recheck" for row in self.board()["events"].values()))
        rolled = act(template_improvements.ROLLBACK, owner, change=candidate["id"], reason="回退来源失效的指引")
        self.assertEqual(rolled["status"], "rolled_back")

    def test_project_repo_and_test_scope_guard_the_staff_link(self):
        self.state["runs"] = {self.run["key"]: self.run}
        self.state["projects"] = {"project": {"repos": [{"name": "repo"}]}}
        grant = {"repos": ["repo"], "write_repos": [], "environments": {}}
        self.state["access"] = {"grants": {"project": {"member": {self.actor.identity: grant}}}}
        payload = {"run": self.run["key"]}
        with self.assertRaises(PlatformError) as no_environment:
            authorize_action(self.state, self.actor, RECORD_OUTCOME, payload)
        self.assertEqual(no_environment.exception.status, 403)
        grant["environments"] = {"test": ["read"]}
        authorize_action(self.state, self.actor, RECORD_OUTCOME, payload)
        grant["repos"] = []
        with self.assertRaises(PlatformError) as no_repository:
            authorize_action(self.state, self.actor, RECORD_OUTCOME, payload)
        self.assertEqual(no_repository.exception.status, 403)

    def test_old_staff_decision_requires_a_provably_later_check(self):
        self.route()
        decision = self.child()["decisions"][-1]
        decision.pop("outcome_after")
        decision["at"] = "2026-12-01T09:00:00+00:00"
        passed = self.check(True, "b")
        receipt = delivery_trace.evidence(self.state, self.run)[passed]
        receipt["at"] = decision["at"]
        with self.assertRaises(PlatformError) as same_second:
            self.record(passed=passed)
        self.assertEqual(same_second.exception.status, 409)
        receipt["at"] = "2026-12-01T09:00:01+00:00"
        self.assertEqual(self.record(passed=passed)["passed"]["id"], passed)
