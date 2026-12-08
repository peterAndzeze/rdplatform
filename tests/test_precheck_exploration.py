"""Exercise the server-owned evaluation queue with explicit fixture reports."""

import sys
import unittest
from dataclasses import replace
from unittest.mock import patch

from rdplatform import maintenance, model_transport, precheck_exploration, precheck_profiles
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from tests import test_precheck_platform as fixtures


COMPATIBILITY_PLAN = "b" * 64


class PrecheckExplorationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PlatformPrecheckSkillTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.platform = self.fixture.platform
        self.actor = self.fixture.owner
        self.primary, _ = self.fixture.failed_run(self.fixture.project, "Adjust receipt decoding")
        self.independent, _ = self.fixture.failed_run(self.fixture.project, "Preserve the second receipt type")
        self.payload = {"project": self.fixture.project, "primary": self.primary,
                        "independent": self.independent, "strategy": "entrypoint"}
        self.event = self.event_for(self.primary)

    def request(self, **updates):
        return self.fixture.apply("request_precheck_evaluation", **(self.payload | updates))

    def preview(self, **updates):
        return self.fixture.apply("preview_precheck_evaluation", **(self.payload | {"event": self.event} | updates))

    def state(self):
        with self.platform.store.transaction(write=False) as db:
            return self.platform.store.load(db, self.actor.workspace)

    def event_for(self, run):
        event, = self.state()["delivery_improvements"][run]["events"]
        return event

    def public(self):
        return self.platform.view(self.actor)["precheck_evaluations"][self.fixture.project]["jobs"]

    def supplied_report(self, actor, source, strategy, *, authorize, arm_order, lock_fds):
        self.assertEqual(actor, self.actor)
        self.assertEqual(strategy, "entrypoint")
        with self.platform.store.transaction(write=False) as db:
            authorize(db, self.platform.store.load(db, actor.workspace))
        self.orders.append(arm_order)
        return self.fixture.comparison_fixture(source)

    def compatible_worker(self, *, failing_run=None):
        self.compatibility_plan = self.enterContext(patch("rdplatform.precheck_compatibility.plan", return_value={
            "command": (sys.executable, "-B", "-c", "pass"),
            "sha256": COMPATIBILITY_PLAN,
        }))
        job = self.request()

        def report(actor, source, strategy, **options):
            result = self.supplied_report(actor, source, strategy, **options)
            point = source["checkpoint"]
            self.assertEqual(source["compatibility_sha256"], COMPATIBILITY_PLAN)
            result["compatibility"] = {
                "plan_sha256": COMPATIBILITY_PLAN,
                "checkpoint_digest": point["digest"],
                "base": {"commit": point["base"], "returncode": 0, "output_sha256": "c" * 64},
                "candidate": {"commit": result["arms"]["candidate"]["verification"]["commit"],
                              "returncode": int(point["run"] == failing_run), "output_sha256": "d" * 64},
            }
            return result

        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=report) as native:
            self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(native.call_count, 2)
        return self.public()[job["id"]]

    def test_owner_previews_exact_event_and_pair_without_changing_state_or_refs(self):
        before = self.state()
        repo = self.fixture.root / "repo"
        refs = GitWorkspace.git(repo, "for-each-ref").stdout
        with patch.object(model_transport, "chat") as model, patch.object(self.platform.store, "save") as save:
            preview = self.preview()
            self.assertEqual(self.preview(), preview)

        self.assertEqual(preview["status"], "ready")
        self.assertEqual(preview["event"], self.event)
        self.assertRegex(preview["proof"], r"^[a-f0-9]{64}$")
        self.assertEqual([case["run"] for case in preview["cases"]], [self.primary, self.independent])
        self.assertEqual(set(preview), {"status", "event", "proof", "cases", "comparison_inputs"})
        model.assert_not_called()
        save.assert_not_called()
        self.assertEqual(self.state(), before)
        self.assertEqual(GitWorkspace.git(repo, "for-each-ref").stdout, refs)

    def test_public_comparison_inputs_use_frozen_sources_for_preview_queue_and_history(self):
        for compatibility in (None, COMPATIBILITY_PLAN):
            with self.subTest(compatibility=compatibility):
                pair = ({} if compatibility is None else {
                    "primary": self.fixture.failed_run(self.fixture.project, "Validate the third receipt")[0],
                    "independent": self.fixture.failed_run(self.fixture.project, "Validate the fourth receipt")[0],
                })
                event = self.event_for(pair.get("primary", self.primary))
                plan = None if compatibility is None else {
                    "command": (sys.executable, "-B", "-c", "pass"), "sha256": compatibility,
                }
                with patch("rdplatform.precheck_compatibility.plan", return_value=plan):
                    preview = self.preview(**pair, event=event)
                    queued = self.request(**pair, event=event, preview=preview["proof"])

                project, job_id = self.fixture.project, queued["id"]
                with self.platform.store.transaction() as db:
                    state = self.platform.store.load(db, self.actor.workspace)
                    job = state["precheck_evaluations"][project][job_id]
                    self.assertNotIn("comparison_inputs", job)
                    for case in job["cases"]:
                        self.assertEqual(set(case), {"run", "requirement", "version", "repo", "draft", "failure_sha256"})
                    job["status"] = "completed"
                    self.platform.store.save(db, self.actor.workspace, state)

                expected = []
                for source in job["sources"]:
                    point = source["checkpoint"]
                    row = {key: point[key] for key in ("run", "base", "draft", "failure_sha256", "command_sha256")}
                    self.assertEqual((point["max_calls"], point["max_output_tokens"]), (2, 1100))
                    row.update(max_calls=2, max_output_tokens=1100)
                    if compatibility is not None:
                        self.assertEqual(source["compatibility_sha256"], compatibility)
                        row["compatibility_sha256"] = compatibility
                    expected.append(row)

                self.assertEqual([row["run"] for row in expected], [pair.get("primary", self.primary),
                                                                    pair.get("independent", self.independent)])
                history = self.public()[job_id]
                self.assertEqual(history["status"], "completed")
                for result in (preview, queued, history):
                    self.assertNotIn("sources", result)
                    self.assertEqual(result["comparison_inputs"], expected)
                reader_view = self.platform.view(self.fixture.reader)
                self.assertNotIn(project, reader_view.get("precheck_evaluations", {}))

    def test_preview_rejects_wrong_event_incompatible_pair_and_unauthorized_owner(self):
        cross_project, _ = self.fixture.failed_run(self.fixture.other_project, "A distinct project")
        unregistered = Actor("Unregistered owner", self.actor.workspace, "owner", "unregistered")
        outside_workspace = Actor("Other workspace", "other-workspace", "owner", self.actor.identity)
        cases = (({"event": self.event_for(self.independent)}, 409), ({"independent": self.primary}, 409),
                 ({"independent": cross_project}, 404), ({"actor": self.fixture.reader}, 403),
                 ({"actor": unregistered}, 401), ({"actor": outside_workspace}, 401),
                 ({"strategy": "unknown"}, 409), ({"report": "untrusted"}, 400))
        before = self.state()
        with patch.object(model_transport, "chat") as model:
            for changes, status in cases:
                with self.subTest(changes=changes), self.assertRaises(PlatformError) as failure:
                    self.preview(**changes)
                self.assertEqual(failure.exception.status, status)
        model.assert_not_called()
        self.assertEqual(self.state(), before)

    def test_preview_reads_drafts_and_blobs_without_allowing_lazy_git_fetch(self):
        development = self.platform.development
        strategy = precheck_profiles.STRUCTURED
        strategies = {**development.precheck_strategies, strategy: ("2" * 64, self.fixture.candidate_adapter)}
        manifest = {**development.precheck_manifest, strategy: "2" * 64}
        with patch.object(development, "precheck_strategies", strategies), \
             patch.object(development, "precheck_manifest", manifest), \
             patch.object(GitWorkspace, "git", wraps=GitWorkspace.git) as git:
            self.assertEqual(self.preview(strategy=strategy)["status"], "ready")
        read_ops = {"ls-tree", "cat-file", "rev-list", "diff-tree"}
        reads = [call for call in git.call_args_list if call.args[1] in read_ops]
        self.assertEqual({call.args[1] for call in reads}, read_ops)
        pins = [call for call in git.call_args_list if call.args[1:3] == ("rev-parse", "--verify")
                and call.args[-1].startswith("refs/ai-rd-precheck/")]
        self.assertEqual(len(pins), 2)
        self.assertTrue(all(call.kwargs.get("local_only") is True for call in reads + pins))
        self.assertFalse(any(call.args[1] in {"update-ref", "fetch"} for call in git.call_args_list))

    def test_queue_rejects_a_preview_after_either_failure_moves_or_closes(self):
        preview = self.preview()
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["runs"][self.independent]["evidence_revision"] += 1
            self.platform.store.save(db, self.actor.workspace, state)
        after_drift = self.state()
        with self.assertRaises(PlatformError) as failure:
            self.request(event=self.event, preview=preview["proof"])
        self.assertEqual(failure.exception.status, 409)
        self.assertEqual(self.state(), after_drift)
        preview = self.preview()
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["delivery_improvements"][self.primary]["events"][self.event]["state"] = "done"
            self.platform.store.save(db, self.actor.workspace, state)
        after_close = self.state()
        for request in (self.preview, lambda: self.request(event=self.event, preview=preview["proof"])):
            with self.assertRaises(PlatformError) as failure:
                request()
            self.assertEqual(failure.exception.status, 409)
        self.assertEqual(self.state(), after_close)

    def test_queue_rejects_preview_after_confirming_a_new_requirement_version(self):
        preview = self.preview()
        requirement = preview["cases"][0]["requirement"]
        self.fixture.apply("revise", requirement=requirement, source="# 验收\nKeep the changed receipt format")
        self.fixture.apply("confirm", requirement=requirement, version=2)
        before = self.state()
        with self.assertRaises(PlatformError) as failure:
            self.request(event=self.event, preview=preview["proof"])
        self.assertEqual(failure.exception.status, 409)
        self.assertEqual(self.state(), before)

    def test_event_queue_links_only_to_its_exact_pair_and_is_idempotent(self):
        preview = self.preview()
        for extras in ({"event": self.event}, {"preview": preview["proof"]},
                       {"event": self.event, "preview": "0" * 64}):
            with self.assertRaises(PlatformError):
                self.request(**extras)
        self.assertFalse(self.platform.view(self.actor)["precheck_evaluations"])

        legacy = self.request()
        self.assertNotIn("event", legacy)
        reversed_pair = {"primary": self.independent, "independent": self.primary,
                         "event": self.event_for(self.independent)}
        reversed_preview = self.preview(**reversed_pair)
        with self.assertRaises(PlatformError) as failure:
            self.request(**reversed_pair, preview=reversed_preview["proof"])
        self.assertEqual(failure.exception.status, 409)
        self.assertNotIn("event", self.public()[legacy["id"]])

        linked = self.request(event=self.event, preview=preview["proof"])
        self.assertEqual(linked, {**legacy, "event": self.event})
        self.assertEqual(self.request(event=self.event, preview=preview["proof"]), linked)
        self.assertEqual(self.public()[legacy["id"]], linked)
        event = self.state()["delivery_improvements"][self.primary]["events"][self.event]
        self.assertEqual(event["state"], "open")

    def test_owner_queues_exactly_once_and_worker_registers_pending_from_both_results(self):
        first = self.request()
        self.assertEqual(first["status"], "queued")
        self.assertEqual(self.request()["id"], first["id"])
        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=self.supplied_report) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(runner.call_count, 2)
        self.assertEqual(self.orders, [("control", "candidate"), ("candidate", "control")])
        final = self.public()[first["id"]]
        self.assertEqual((final["status"], final["pending_version"]), ("completed", "v1"))
        self.assertEqual(self.platform.view(self.actor)["precheck_skills"][self.fixture.project]["active"], "baseline")
        self.assertNotIn("sources", final)
        self.assertNotIn("authority", str(final))
        self.assertFalse(self.platform.precheck_exploration.tick())
        self.assertNotIn("compatibility", final["results"][0])
        self.assertEqual(self.fixture.apply("approve_precheck_skill", project=self.fixture.project,
                                           version="v1", generation=0)["version"], "v1")

    def test_compatibility_failure_preserves_improvement_without_a_pending_version(self):
        job = self.compatible_worker(failing_run=self.independent)
        self.assertEqual((job["status"], job["pending_version"]), ("completed", None))
        first, second = job["results"]
        for case in (first, second):
            self.assertEqual(case["verdict"], "improved")
            self.assertEqual(case["reason"], "candidate_only_delivered")
            self.assertEqual(case["arms"]["candidate"]["outcome"], "delivered")
            self.assertEqual(case["compatibility"]["plan_sha256"], COMPATIBILITY_PLAN)
        self.assertEqual([case["compatibility"]["candidate"]["returncode"] for case in (first, second)], [0, 1])
        self.assertEqual([case["eligible"] for case in (first, second)], [True, False])
        self.assertFalse(self.platform.view(self.actor)["precheck_skills"])
        self.assertEqual(self.state()["delivery_improvements"][self.primary]["events"][self.event]["state"], "open")

    def test_compatible_pending_version_persists_proof_and_can_be_approved(self):
        job = self.compatible_worker()
        self.assertEqual((job["status"], job["pending_version"]), ("completed", "v1"))
        ledger = self.state()["precheck_skills"][self.fixture.project]
        rows = ledger["versions"]["v1"]["evidence"]
        self.assertEqual([row["report"]["compatibility"] for row in rows],
                         [case["compatibility"] for case in job["results"]])
        with patch.object(model_transport, "chat") as model:
            approval = self.fixture.apply("approve_precheck_skill", project=self.fixture.project, version="v1", generation=0)
        model.assert_not_called()
        self.assertEqual((approval["version"], approval["generation"]), ("v1", 1))

    def test_approval_rejects_changed_compatibility_evidence(self):
        job = self.compatible_worker()
        self.assertEqual(job["pending_version"], "v1")
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            row = state["precheck_skills"][self.fixture.project]["versions"]["v1"]["evidence"][0]
            row["report"]["compatibility"]["candidate"]["output_sha256"] = "e" * 64
            self.platform.store.save(db, self.actor.workspace, state)
        before = self.state()
        with self.assertRaises(PlatformError) as denied:
            self.fixture.apply("approve_precheck_skill", project=self.fixture.project, version="v1", generation=0)
        self.assertEqual(denied.exception.status, 409)
        self.assertEqual(self.state(), before)

    def test_approval_rejects_a_changed_compatibility_plan_on_same_repository(self):
        job = self.compatible_worker()
        self.assertEqual(job["pending_version"], "v1")
        self.compatibility_plan.return_value = {**self.compatibility_plan.return_value, "sha256": "e" * 64}
        before = self.state()
        with self.assertRaises(PlatformError) as denied:
            self.fixture.apply("approve_precheck_skill", project=self.fixture.project, version="v1", generation=0)
        self.assertEqual(denied.exception.status, 409)
        self.assertEqual(self.state(), before)

    def test_non_improvement_is_archived_without_a_version(self):
        preview = self.preview()
        key = self.request(event=self.event, preview=preview["proof"])["id"]
        self.orders = []

        def no_lift(*args, **kwargs):
            report = self.supplied_report(*args, **kwargs)
            check = report["arms"]["candidate"]["verification"]
            check.update(returncode=1, failure_kind="contract", gate="preview")
            return report

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=no_lift):
            self.assertTrue(self.platform.precheck_exploration.tick())
        result = self.public()[key]
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(result["pending_version"])
        self.assertEqual(result["event"], self.event)
        self.assertEqual([row["verdict"] for row in result["results"]], ["no_improvement", "no_improvement"])
        self.assertFalse(self.platform.view(self.actor)["precheck_skills"])
        event = self.state()["delivery_improvements"][self.primary]["events"][self.event]
        self.assertEqual(event["state"], "open")

    def test_no_client_report_cross_project_or_same_source_can_be_queued(self):
        other, _ = self.fixture.failed_run(self.fixture.other_project, "A different project")
        for invalid in ({"independent": other}, {"independent": self.primary}, {"report": {}}, {"strategy": "fake"}):
            with self.subTest(invalid=invalid), self.assertRaises(PlatformError):
                self.request(**invalid)
        with self.assertRaises(PlatformError):
            self.fixture.apply("request_precheck_evaluation", actor=self.fixture.reader, **self.payload)
        self.assertFalse(self.platform.view(self.actor)["precheck_evaluations"])

    def test_checkpoint_drift_cancels_before_second_run_or_registration(self):
        key = self.request()["id"]
        self.orders = []

        def changed(*args, **kwargs):
            report = self.supplied_report(*args, **kwargs)
            with self.platform.store.transaction() as db:
                state = self.platform.store.load(db, self.actor.workspace)
                state["runs"][self.independent]["evidence_revision"] += 1
                self.platform.store.save(db, self.actor.workspace, state)
            return report

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=changed) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(self.public()[key]["status"], "cancelled")
        self.assertEqual(self.public()[key]["results"], [])
        self.assertFalse(self.platform.view(self.actor)["precheck_skills"])

    def test_interrupted_job_can_be_retried_once_for_each_explicit_attempt(self):
        first = self.request()
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["precheck_evaluations"][self.fixture.project][first["id"]]["status"] = "running"
            self.platform.store.save(db, self.actor.workspace, state)

        self.assertTrue(self.platform.precheck_exploration.tick())
        self.assertEqual(self.request()["status"], "failed")
        successor = self.request(retry_of=first["id"])
        self.assertNotEqual(first["id"], successor["id"])
        self.assertEqual(successor["retry_of"], first["id"])
        self.assertEqual(self.request(retry_of=first["id"])["id"], successor["id"])

    def interrupt_after_first_pair(self, *, report_update=None):
        preview = self.preview()
        job = self.request(event=self.event, preview=preview["proof"])
        self.orders = []

        def interrupted(actor, source, strategy, **options):
            if source["checkpoint"]["run"] == self.independent:
                raise KeyboardInterrupt
            report = self.supplied_report(actor, source, strategy, **options)
            if report_update:
                report_update(report)
            return report

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=interrupted) as runner:
            with self.assertRaises(KeyboardInterrupt):
                self.platform.precheck_exploration.tick()
        self.assertEqual(runner.call_count, 2)
        return job["id"]

    def test_interruption_checkpoints_a_verified_pair_and_only_retries_the_rest(self):
        original = self.interrupt_after_first_pair()
        running = self.public()[original]
        self.assertEqual(running["status"], "running")
        self.assertEqual([row["run"] for row in running.get("results", [])], [self.primary])
        self.assertNotIn("pair_receipts", running)
        with patch.object(precheck_exploration.Worker, "_run_pair") as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
            runner.assert_not_called()
        failed = self.public()[original]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["results"], running["results"])
        self.assertFalse(self.platform.view(self.actor)["precheck_skills"])

        retry = self.request(retry_of=original)["id"]
        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=self.supplied_report) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
            self.assertEqual([call.args[1]["checkpoint"]["run"] for call in runner.call_args_list], [self.independent])
        completed = self.public()[retry]
        self.assertEqual(self.orders, [precheck_exploration.FORWARD[::-1]])
        self.assertEqual((completed["status"], completed["pending_version"]), ("completed", "v1"))
        self.assertEqual(completed["results"][0], failed["results"][0])
        self.assertEqual([row["run"] for row in completed["results"]], [self.primary, self.independent])
        self.assertEqual(self.public()[original], failed)

    def test_inconclusive_pair_is_not_a_reusable_completed_prefix(self):
        def leave_unverified(report):
            report["arms"]["control"]["requests"].pop()

        original = self.interrupt_after_first_pair(report_update=leave_unverified)
        self.assertTrue(self.platform.precheck_exploration.tick())
        retry = self.request(retry_of=original)["id"]
        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=self.supplied_report) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
            self.assertEqual([call.args[1]["checkpoint"]["run"] for call in runner.call_args_list],
                             [self.primary, self.independent])
        self.assertEqual(self.public()[retry]["pending_version"], "v1")

    def test_changed_archived_report_is_not_reused(self):
        original = self.interrupt_after_first_pair()
        self.assertTrue(self.platform.precheck_exploration.tick())
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            stored = state["precheck_evaluations"][self.fixture.project][original]["pair_receipts"][0]
            stored["report"]["order"] = list(precheck_exploration.FORWARD)
            self.platform.store.save(db, self.actor.workspace, state)

        retry = self.request(retry_of=original)["id"]
        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=self.supplied_report) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
            self.assertEqual(runner.call_count, 2)
        self.assertEqual(self.public()[retry]["pending_version"], "v1")

    def test_retry_after_both_pairs_were_saved_can_finish_without_model_work(self):
        original = self.request()["id"]
        self.orders = []
        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=self.supplied_report), \
                patch("rdplatform.precheck_skills.record_candidate", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.platform.precheck_exploration.tick()
        self.assertEqual(len(self.public()[original]["results"]), 2)
        self.assertTrue(self.platform.precheck_exploration.tick())
        retry = self.request(retry_of=original)["id"]
        with patch.object(precheck_exploration.Worker, "_run_pair") as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
            runner.assert_not_called()
        self.assertEqual(self.public()[retry]["pending_version"], "v1")

    def test_replacement_authority_cannot_reuse_a_verified_prefix(self):
        original = self.interrupt_after_first_pair()
        self.assertTrue(self.platform.precheck_exploration.tick())
        replacement = Actor("Replacement owner", self.actor.workspace, "owner", "replacement-resume")
        maintenance.register_bootstrap(self.platform.store, [replacement])
        with self.platform.store.transaction() as db:
            db.execute("UPDATE workspace_members SET enabled = 0 WHERE workspace = ? AND principal = ?",
                       (self.actor.workspace, self.actor.identity))
        new = self.platform.apply(replacement, "request_precheck_evaluation", {**self.payload, "retry_of": original})

        def report(actor, source, _strategy, *, authorize, **_options):
            self.assertEqual(actor, replacement)
            with self.platform.store.transaction(write=False) as db:
                authorize(db, self.platform.store.load(db, actor.workspace))
            return self.fixture.comparison_fixture(source)

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=report) as runner:
            self.assertTrue(self.platform.precheck_exploration.tick())
            self.assertEqual([call.args[1]["checkpoint"]["run"] for call in runner.call_args_list],
                             [self.primary, self.independent])
        row = self.platform.view(replacement)["precheck_evaluations"][self.fixture.project]["jobs"][new["id"]]
        self.assertEqual((row["status"], row["pending_version"]), ("completed", "v1"))

    def test_retried_job_keeps_event_only_for_the_original_ordered_sources(self):
        preview = self.preview()
        first = self.request(event=self.event, preview=preview["proof"])
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["precheck_evaluations"][self.fixture.project][first["id"]]["status"] = "failed"
            self.platform.store.save(db, self.actor.workspace, state)

        with self.assertRaises(PlatformError):
            self.request(retry_of=first["id"], primary=self.independent, independent=self.primary)
        second = self.request(retry_of=first["id"])
        self.assertEqual(second["event"], self.event)
        self.assertEqual(self.public()[second["id"]]["event"], self.event)

    def test_replacement_owner_retries_cancelled_event_with_fresh_authorization(self):
        preview = self.preview()
        first = self.request(event=self.event, preview=preview["proof"])
        replacement = Actor("Replacement owner", self.actor.workspace, "owner", "replacement-owner")
        maintenance.register_bootstrap(self.platform.store, [replacement])
        with self.platform.store.transaction() as db:
            db.execute("UPDATE workspace_members SET enabled = 0 WHERE workspace = ? AND principal = ?",
                       (self.actor.workspace, self.actor.identity))

        with patch.object(precheck_exploration.Worker, "_run_pair") as disallowed:
            self.assertTrue(self.platform.precheck_exploration.tick())
            disallowed.assert_not_called()
        selection = {**self.payload, "event": self.event}
        fresh = self.platform.apply(replacement, "preview_precheck_evaluation", selection)
        self.assertNotEqual(fresh["proof"], preview["proof"])
        new = self.platform.apply(replacement, "request_precheck_evaluation",
                                  {**selection, "preview": fresh["proof"], "retry_of": first["id"]})
        self.assertEqual((new["status"], new["event"], new["retry_of"]), ("queued", self.event, first["id"]))
        saved = self.state()["precheck_evaluations"][self.fixture.project][new["id"]]["sources"]
        self.assertTrue(all(source["authority"]["id"] == replacement.identity for source in saved))

    def test_approval_rejects_current_alias_with_different_protected_configuration(self):
        version = self.compatible_worker()["pending_version"]
        self.assertEqual(version, "v1")
        args = {"project": self.fixture.project, "version": version, "generation": 0}
        key = (self.actor.workspace, "local")
        binding = self.platform.tracked.repos[key]
        self.platform.tracked.repos[key] = replace(binding, suite="changed check")

        with self.assertRaises(PlatformError) as denied:
            self.fixture.apply("approve_precheck_skill", **args)

        self.assertEqual(denied.exception.status, 409)
        self.assertEqual(self.platform.view(self.actor)["precheck_skills"][self.fixture.project]["active"], "baseline")

    def test_runtime_without_a_bounded_installed_pair_cannot_enqueue(self):
        with patch.object(self.platform.development, "precheck_strategies", {}):
            self.assertFalse(self.platform.view(self.actor)["precheck_evaluation_options"])
            with self.assertRaises(PlatformError) as error:
                self.request()
        self.assertEqual(error.exception.status, 409)
        self.assertFalse(self.platform.view(self.actor)["precheck_evaluations"])

    def test_old_repository_proof_is_hidden_after_project_scope_changes(self):
        self.request()
        version = self.fixture.record_fixture()
        before = self.platform.view(self.actor)
        self.assertTrue(before["precheck_evaluations"][self.fixture.project]["jobs"])
        self.assertIn(version, before["precheck_skills"][self.fixture.project]["versions"])

        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state["projects"][self.fixture.project]["repos"] = []
            self.platform.store.save(db, self.actor.workspace, state)

        after = self.platform.view(self.actor)
        self.assertFalse(after["precheck_evaluations"][self.fixture.project]["jobs"])
        self.assertFalse(after["precheck_skills"][self.fixture.project]["versions"])
