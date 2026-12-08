"""Exercise the trusted executor with fixture model receipts and test results."""

import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, maintenance, model_transport, models, precheck_evaluation, precheck_experiment, precheck_skills
from rdplatform.development import RepairPatchError, retain_precheck_attempts
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding, TrackedDelivery


class PrecheckExperimentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        GitWorkspace.git(self.repo, "init", "--initial-branch=main")
        (self.repo / "app.py").write_text("print('old')\n")
        (self.repo / "check.py").write_text("print('fixed protected runner fixture')\n")
        GitWorkspace.git(self.repo, "add", ".")
        GitWorkspace.git(self.repo, "commit", "-m", "Base")
        self.actor = Actor("Fixture owner", "precheck-eval", "owner", "fixture-owner")
        self.repos = {(self.actor.workspace, "local"): RepoBinding(
            self.repo, (sys.executable, "-B", "check.py"), protected_paths=("check.py",),
        )}
        self.calls = []
        self.check_locks = []
        self.revoke = False
        self.preview_failure = False
        self.preview_rejected = False
        self.feedback_dependent = False
        self.review_timeout = False
        self.mismatched_budget = False
        self.selected_feedback = []
        self.platform = Platform(root / "state", tracked_repos=self.repos, development_proposal=self.failed_proposal,
                                 precheck_strategies={"baseline": ("0" * 64, self.adapter("control", "incorrect")),
                                                      "candidate": ("1" * 64, self.adapter("candidate", "new"))})
        self.platform.models["fixture-qwen"] = {"id": "fixture-qwen", "label": "Fixture Qwen", "provider": "local",
            "model": models.QWEN_MODEL, "runtime": "managed-qwen", "runtime_dir": "/private/tmp/fixture-qwen",
            "base_url": "http://127.0.0.1:8795/v1", "workspaces": [self.actor.workspace]}
        maintenance.register_bootstrap(self.platform.store, [self.actor])
        project = self.action("create_project", name="Fixture project", mode="existing", repos="local")["id"]
        for employee in self.action("configure_employees"):
            self.action("set_access_grant", project=project, kind="employee", subject=access.employee_id(employee),
                        repos=["local"], write_repos=["local"] if employee["role"] == "业务系统开发" else [],
                        environments={"test": ["test"]} if employee["role"] == "测试" else {})
        req = self.action("create_requirement", project=project, title="Fixture check", source="# 验收\n输出 new")
        self.action("confirm", requirement=req["id"], version=1)
        self.run = self.action("start_delivery", requirement=req["id"], version=1)["key"]
        isolated = patch("rdplatform.development.isolation_available", return_value=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        protected = patch.object(TrackedDelivery, "check_snapshot", autospec=True, side_effect=self.check_snapshot)
        protected.start()
        self.addCleanup(protected.stop)
        transport = patch.object(model_transport, "_request", side_effect=self.transport_fixture)
        transport.start()
        self.addCleanup(transport.stop)
        self.action("start_workflow", run=self.run, development_model="fixture-qwen", source_paths="app.py")
        while self.platform.dispatch.tick():
            pass
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.actor.workspace)
            self.source = precheck_skills.freeze_source(db, state, self.actor, self.run,
                                                       self.platform.development.precheck_manifest, max_output_tokens=700)

    def action(self, action, **payload):
        return self.platform.apply(self.actor, action, payload)

    def check_snapshot(self, _tracked, _binding, target, locks, **_options):
        self.check_locks.append(locks)
        if self.feedback_dependent and "needs-feedback" in (target / "app.py").read_text():
            # The command must be free to run while the workspace remains writable.
            with closing(sqlite3.connect(self.platform.store.path, timeout=0)) as db:
                db.execute("BEGIN IMMEDIATE")
        assert (target / "check.py").read_text() == "print('fixed protected runner fixture')\n"
        if (target / "app.py").read_text() == "print('new')\n":
            return 0, "OK\n", 1
        return 1, "AssertionError: protected output did not match\n", 1

    @staticmethod
    def failed_proposal(*_args):
        return {"edits": [{"path": "app.py", "old": "print('old')", "new": "print('bad')"}]}, {"request": "original"}

    def adapter(self, name, value):
        def propose(_model, requirement, _base, files, *, authorize, max_tokens, verify):
            def send(ordinal, purpose):
                budget = max_tokens + 1 if self.mismatched_budget else max_tokens
                response = model_transport.chat(_model, {"model": _model["model"], "max_tokens": budget,
                    "fixture_arm": name, "fixture_request": name + f"-{ordinal}", "fixture_source": files["app.py"],
                    "fixture_ordinal": ordinal}, authorize=authorize)
                return {"request": response["id"], "output_tokens": response["usage"]["completion_tokens"],
                        "finish_reason": response["choices"][0]["finish_reason"], "purpose": purpose, "ordinal": ordinal}

            first = send(1, "proposal")
            if self.revoke:
                with self.platform.store.transaction() as db:
                    db.execute("UPDATE workspace_members SET enabled = 0 WHERE principal = ?", (self.actor.identity,))
            proof = requirement["precheck_feedback"]
            edit = {"path": "app.py", "old": files["app.py"].rstrip(), "new": f"print({value!r})"}
            proposal = {"edits": [edit]}
            selected = first
            if (self.preview_failure or self.preview_rejected) and name == "control":
                second = send(2, "proposal")
                self.assertEqual(verify(proposal)["returncode"], 1)
                second["status"] = "rejected" if self.preview_rejected else "check_failed"
                raise RepairPatchError("Protected preview rejected the patch", diagnostic={"kind": "protected_precheck"},
                                       model_receipt={**second, "precheck_attempts": [first, second]})
            if self.feedback_dependent and name == "control":
                preview = verify({"edits": [{**edit, "new": "print('needs-feedback')"}]})
                self.selected_feedback.append(preview["returncode"])
                second = send(2, "proposal")
                self.assertNotEqual(preview["returncode"], 0)
                selected = second
                proposal = {"edits": [{**edit, "new": "print('new')"}]}
            else:
                if self.review_timeout and name == "candidate":
                    self.assertEqual(verify(proposal)["returncode"], 0)
                with retain_precheck_attempts([first], proof):
                    second = send(2, "review")
            return proposal, {**selected, "precheck_attempts": [first, second], "precheck_input": {
                key: proof[key] for key in ("request", "suite", "check_sha256", "draft_commit")}}

        return propose

    def transport_fixture(self, _model, payload, *, authorize, **_options):
        with authorize() if authorize else nullcontext():
            self.calls.append((payload["fixture_arm"], payload["max_tokens"], payload["fixture_source"]))
        if self.review_timeout and payload["fixture_request"] == "candidate-2":
            raise TimeoutError("fixture review transport timed out")
        return {"id": payload["fixture_request"], "usage": {"prompt_tokens": 10, "completion_tokens": 4},
                "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}

    def stored_state(self):
        with self.platform.store.transaction(write=False) as db:
            return self.platform.store.load(db, self.actor.workspace)

    def test_paired_dispatch_verifies_real_git_snapshots_and_keeps_source_read_only(self):
        state = self.stored_state()
        refs = GitWorkspace.git(self.repo, "for-each-ref").stdout

        report = precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")

        verdict = precheck_evaluation.compare(report)
        self.assertTrue(verdict["eligible"])
        self.assertEqual(self.calls, [("control", 700, "print('bad')\n")] * 2 + [("candidate", 700, "print('bad')\n")] * 2)
        self.assertEqual(report["arms"]["control"]["verification"]["gate"], "preview")
        candidate = report["arms"]["candidate"]["verification"]
        self.assertEqual((candidate["gate"], candidate["input"], candidate["paths"]), ("registered", "git_archive", ["app.py"]))
        self.assertEqual(verdict["arms"]["candidate"]["first_proposal_precheck"], "passed")
        self.assertEqual(verdict["arms"]["candidate"]["first_proposal_verification"]["request"], "candidate-1")
        protocol = verdict["arms"]["candidate"]["protocol_sha256"]
        normalized = precheck_skills._normalize_report(self.source, report, protocol)
        self.assertEqual(precheck_evaluation.compare(normalized["report"]), verdict)
        self.assertEqual(self.stored_state(), state)
        self.assertEqual(GitWorkspace.git(self.repo, "for-each-ref").stdout, refs)
        self.assertNotEqual(GitWorkspace.git(self.repo, "cat-file", "-t", candidate["commit"], check=False).returncode, 0)

    def test_independent_compatibility_checks_exact_base_and_candidate_git_archives(self):
        from rdplatform import precheck_compatibility

        key = (self.actor.workspace, "local")
        binding = replace(self.repos[key], precheck_compatibility=(sys.executable, "check.py"))
        observed = []

        def check(tracked, bound, target, locks, **options):
            if bound.test_command[1:3] == ("-B", "-c"):
                self.assertTrue(options.get("isolated"))
                self.assertEqual(bound.test_command[3], (target / "check.py").read_text())
                observed.append((target / "app.py").read_text())
                return int(observed[-1] == "print('new')\n"), "compatibility output\n", 1
            return self.check_snapshot(tracked, bound, target, locks, **options)

        before = GitWorkspace.git(self.repo, "for-each-ref").stdout
        with patch.dict(self.repos, {key: binding}), \
             patch.object(TrackedDelivery, "check_snapshot", new=check):
            plan = precheck_compatibility.plan(self.platform.tracked, binding, self.source["checkpoint"])
            source = {**self.source, "binding_sha256": precheck_experiment.binding_fingerprint(binding),
                      "compatibility_sha256": plan["sha256"]}
            report = precheck_experiment.run_pair(self.platform, self.actor, source, "candidate")

        self.assertEqual(observed, ["print('old')\n", "print('new')\n"])
        self.assertEqual(report["compatibility"]["base"]["returncode"], 0)
        self.assertEqual(report["compatibility"]["candidate"]["returncode"], 1)
        self.assertEqual(report["compatibility"]["candidate"]["commit"], report["arms"]["candidate"]["verification"]["commit"])
        self.assertTrue(precheck_evaluation.compare(report)["eligible"])
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(GitWorkspace.git(self.repo, "for-each-ref").stdout, before)

    def test_adapter_protected_preview_failure_binds_its_actual_terminal_request_and_commit(self):
        self.preview_failure = True

        report = precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")

        proof = report["arms"]["control"]["verification"]
        self.assertEqual((proof["gate"], proof["request"], proof["returncode"]), ("preview", "control-2", 1))
        verdict = precheck_evaluation.compare(report)
        self.assertTrue(verdict["eligible"])
        self.assertEqual(verdict["arms"]["control"]["first_proposal_precheck"], "not_run")
        report["arms"]["control"]["first_proposal_verification"] = proof
        with self.assertRaises(PlatformError):
            precheck_evaluation.compare(report)

    def test_protected_rejection_still_has_the_unique_host_preview(self):
        self.preview_rejected = True

        report = precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")

        proof = report["arms"]["control"]["verification"]
        self.assertEqual((proof["gate"], proof["request"], proof["failure_kind"]), ("preview", "control-2", "contract"))

    def test_interrupted_second_request_keeps_the_first_verified_preview(self):
        self.review_timeout = True
        report = precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")

        finding = precheck_evaluation.compare(report)
        candidate = finding["arms"]["candidate"]
        self.assertEqual((candidate["calls"], candidate["first_proposal_precheck"]), (1, "passed"))
        self.assertEqual(candidate["first_proposal_verification"]["request"], "candidate-1")
        self.assertEqual(finding["verdict"], "inconclusive")

    def test_installed_runtime_adapter_receives_the_evaluated_budget_and_protected_preview(self):
        self.feedback_dependent = True
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.actor.workspace)
            matching = precheck_skills.freeze_source(db, state, self.actor, self.run,
                                                     self.platform.development.precheck_manifest, max_output_tokens=1100)
        comparison = precheck_experiment.run_pair(self.platform, self.actor, matching, "candidate")
        tested = comparison["arms"]["control"]
        self.assertEqual(tested["verification"]["request"], "control-2")
        self.assertEqual(tested["first_proposal_verification"]["request"], "control-1")
        self.assertEqual(tested["first_proposal_verification"]["returncode"], 1)
        self.assertEqual(precheck_evaluation.compare(comparison)["arms"]["control"]["first_proposal_precheck"], "failed")
        self.assertEqual(self.selected_feedback, [1])
        expected_calls = [call for call in self.calls if call[0] == "control"]
        self.calls.clear()
        self.check_locks.clear()
        status = GitWorkspace.git(self.repo, "status", "--short").stdout

        self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="original")
        while self.platform.dispatch.tick():
            pass

        self.assertEqual(self.calls, expected_calls)
        self.assertEqual(self.selected_feedback, [1, 1])
        self.assertTrue(all(self.check_locks))
        live = self.stored_state()["runs"][self.run]
        self.assertEqual(live["status"], "tracked_verified")
        self.assertEqual(GitWorkspace.git(self.repo, "status", "--short").stdout, status)
        self.assertEqual(GitWorkspace.git(self.repo, "for-each-ref", "--format=%(objectname)", "refs/ai-rd/").stdout.splitlines(),
                         [live["tasks"][0]["change"]["commit"]])

    def test_adapter_cannot_send_an_unfrozen_output_budget(self):
        self.mismatched_budget = True
        with self.assertRaises(PlatformError):
            precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")
        self.assertEqual(self.calls, [])

    def test_incomplete_adapter_contract_stops_before_either_arm_sends(self):
        lookup = self.platform.development.precheck_adapter

        def lacking_budget(pin):
            return (lambda model, requirement, base, files, *, authorize: None) if pin["strategy"] == "candidate" else lookup(pin)

        with patch.object(self.platform.development, "precheck_adapter", side_effect=lacking_budget), self.assertRaises(PlatformError):
            precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")

        self.assertEqual(self.calls, [])

    def test_remote_binding_or_changed_check_recipe_cannot_start_an_experiment(self):
        key = (self.actor.workspace, "local")
        original = self.repos[key]
        for binding in (replace(original, test_command=(sys.executable, "check.py")), replace(original, remote=object())):
            with self.subTest(binding=binding), patch.dict(self.platform.tracked.repos, {key: binding}):
                with self.assertRaises(PlatformError):
                    precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")
        self.assertEqual(self.calls, [])

    def test_binding_protection_changes_invalidate_the_queued_fingerprint(self):
        key = (self.actor.workspace, "local")
        binding = self.repos[key]
        source = {**self.source, "binding_sha256": precheck_experiment.binding_fingerprint(binding)}
        drifted = replace(binding, protected_paths=("check.py", "tools/"))

        with patch.dict(self.platform.tracked.repos, {key: drifted}), self.assertRaisesRegex(PlatformError, "仓库绑定"):
            precheck_experiment.run_pair(self.platform, self.actor, source, "candidate")

        self.assertEqual(self.calls, [])

    def test_parent_validation_lock_is_retained_by_every_trial_check(self):
        descriptor = os.open(self.repo / "check.py", os.O_RDONLY)
        self.addCleanup(os.close, descriptor)
        self.check_locks.clear()
        self.preview_failure = True

        precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate", lock_fds=(descriptor,))

        self.assertTrue(self.check_locks)
        self.assertTrue(all(descriptor in locks for locks in self.check_locks))

    def test_operator_revocation_stops_a_second_request_without_changing_the_source_run(self):
        self.revoke = True
        with self.assertRaises(PlatformError):
            precheck_experiment.run_pair(self.platform, self.actor, self.source, "candidate")
        self.assertEqual([call[0] for call in self.calls], ["control"])
        self.assertEqual(self.stored_state()["runs"][self.run]["workflow"]["status"], "blocked")
