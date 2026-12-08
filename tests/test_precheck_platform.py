"""Platform lifecycle tests. All model and comparison evidence is synthetic here."""

import sys
import tempfile
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, maintenance, models, precheck_exploration, precheck_skills
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


MANIFEST = {"baseline": "0" * 64, "entrypoint": "1" * 64}
MODEL = {"id": "fixture-qwen", "label": "Test Qwen", "provider": "local", "model": models.QWEN_MODEL,
         "runtime": "managed-qwen", "runtime_dir": "/private/tmp/fixture-qwen", "base_url": "http://127.0.0.1:8795/v1",
         "workspaces": ["precheck-fixture"]}


class PlatformPrecheckSkillTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        repo = self.root / "repo"
        repo.mkdir()
        GitWorkspace.git(repo, "init", "--initial-branch=main")
        (repo / "app.py").write_text("print('old')\n")
        (repo / "check.py").write_text("raise ValueError('fixture uses the mocked executor')\n")
        GitWorkspace.git(repo, "add", ".")
        GitWorkspace.git(repo, "commit", "-m", "Platform precheck test baseline")
        self.owner = Actor("Fixture owner", "precheck-fixture", "owner", "owner-fixture")
        self.reader = Actor("Fixture reader", self.owner.workspace, "editor", "reader-fixture")
        self.selected = []
        self.actual_strategy = "entrypoint"
        self.baseline_adapter = self.adapter("baseline")
        self.candidate_adapter = self.adapter("entrypoint")
        strategies = {"baseline": (MANIFEST["baseline"], self.baseline_adapter),
                      "entrypoint": (MANIFEST["entrypoint"], self.candidate_adapter)}
        bindings = {(self.owner.workspace, "local"): RepoBinding(repo, (sys.executable, "-B", "check.py"), protected_paths=("check.py",))}
        self.platform = Platform(self.root / "state", tracked_repos=bindings,
                                 development_proposal=self.initial_proposal, precheck_strategies=strategies)
        self.platform.models[MODEL["id"]] = MODEL
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.reader))
        self.project = self.apply("create_project", name="Fixture project", mode="existing", repos="local")["id"]
        self.other_project = self.apply("create_project", name="Separate project", mode="existing", repos="local")["id"]
        for project in (self.project, self.other_project):
            for employee in self.apply("configure_employees"):
                self.apply("set_access_grant", project=project, kind="employee", subject=access.employee_id(employee),
                           repos=["local"], write_repos=["local"] if employee["role"] == "业务系统开发" else [],
                           environments={"test": ["test"]} if employee["role"] == "测试" else {})

    def apply(self, action, actor=None, **payload):
        return self.platform.apply(actor or self.owner, action, payload)

    def adapter(self, strategy):
        def improve(_model, requirement, _base, files, **_options):
            self.selected.append(strategy)
            feedback = requirement["precheck_feedback"]
            actual_strategy = self.actual_strategy if strategy == "entrypoint" else strategy
            precheck_input = {key: feedback[key] for key in ("request", "suite", "check_sha256", "draft_commit")}
            receipt = {"request": strategy + "-fixture", "precheck_strategy": actual_strategy,
                       "precheck_input": precheck_input}
            edit = {"path": "app.py", "old": files["app.py"].rstrip(), "new": "print('new')"}
            return {"edits": [edit]}, receipt

        return improve

    @staticmethod
    def initial_proposal(_model, requirement, _base, _files):
        request = "original-" + requirement["id"]
        edit = {"path": "app.py", "old": "print('old')", "new": f"print({request!r})"}
        return {"edits": [edit]}, {"request": request}

    @staticmethod
    def check_snapshot(_binding, target, _locks, **_options):
        if (target / "app.py").read_text() == "print('new')\n":
            return 0, "OK\n", 1
        return 1, "AssertionError: expected new\n", 1

    def failed_run(self, project, description):
        requirement = self.apply("create_requirement", project=project, title=description, source="# 验收\n" + description)
        self.apply("confirm", requirement=requirement["id"], version=1)
        run = self.apply("start_delivery", requirement=requirement["id"], version=1)["key"]
        with patch("rdplatform.development.isolation_available", return_value=True), \
             patch.object(self.platform.tracked, "check_snapshot", side_effect=self.check_snapshot):
            self.apply("start_workflow", run=run, development_model=MODEL["id"], source_paths="app.py")
            while self.platform.dispatch.tick():
                pass
        return run, "original-" + requirement["id"]

    @staticmethod
    def comparison_fixture(source):
        checkpoint = source["checkpoint"]
        arms = {}
        for name, strategy, code in (("control", "baseline", 1), ("candidate", "entrypoint", 0)):
            request = f"fixture-{checkpoint['run']}-{name}"
            calls = [{"request": request, "purpose": "proposal", "finish_reason": "stop", "output_tokens": 30,
                      "max_output_tokens": 1100},
                     {"request": request + "-review", "purpose": "review", "finish_reason": "stop", "output_tokens": 20,
                      "max_output_tokens": 1100}]
            verification = {key: checkpoint[key] for key in ("repo", "base", "draft", "command_sha256", "paths")}
            verification.update(request=request, commit=sha256(request.encode()).hexdigest()[:40], gate="preview" if code else "registered",
                                returncode=code, check_sha256=sha256(name.encode()).hexdigest(), input="git_archive",
                                failure_kind="contract" if code else None)
            arms[name] = {"checkpoint_digest": checkpoint["digest"], "protocol_sha256": MANIFEST[strategy], "requests": calls,
                          "verification": verification}
        return {"checkpoint": checkpoint, "arms": arms}

    def record_fixture(self):
        first, _ = self.failed_run(self.project, "Check input decoding")
        second, _ = self.failed_run(self.project, "Check distinct output counters")
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            a, b = (precheck_exploration.freeze(self.platform, db, state, self.owner, run)
                    for run in (first, second))
            version = precheck_skills.record_candidate(db, state, self.owner, MANIFEST, "entrypoint",
                                                       a, self.comparison_fixture(a), b, self.comparison_fixture(b))
            self.platform.store.save(db, self.owner.workspace, state)
        return version["id"]

    def verified_precheck_retry(self):
        version = self.record_fixture()
        target, request = self.failed_run(self.project, "Check a later delivery")
        self.apply("approve_precheck_skill", project=self.project, version=version, generation=0)
        with patch("rdplatform.development.isolation_available", return_value=True), \
             patch.object(self.platform.tracked, "check_snapshot", side_effect=self.check_snapshot):
            self.apply("retry_workflow", run=target, use_precheck_feedback=True, precheck_request=request)
            while self.platform.dispatch.tick():
                pass
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
        return version, target, state

    def test_public_approval_and_rollback_persist_with_project_visibility_and_generation_cas(self):
        version = self.record_fixture()
        request = {"project": self.project, "version": version, "generation": 0}
        approve, rollback = "approve_precheck_skill", "rollback_precheck_skill"
        self.assertNotIn(self.project, self.platform.view(self.reader).get("precheck_skills", {}))
        self.apply("set_access_grant", project=self.project, kind="member", subject=self.reader.identity,
                   repos=["local"], environments={"test": ["read"]})
        before = self.platform.view(self.reader)["precheck_skills"][self.project]
        self.assertEqual((before["active"], before["generation"], before["versions"][version]["status"]), ("baseline", 0, "review"))
        self.assertNotIn("evidence", before["versions"][version])
        self.assertEqual(before["versions"][version]["usage"], [])

        for actor, mutation in ((self.reader, {}), (Actor("Fixture stranger", self.owner.workspace, "owner", "stranger"), {}),
                                (self.owner, {"project": self.other_project}), (self.owner, {"report": {}})):
            with self.subTest(actor=actor, mutation=mutation), self.assertRaises(PlatformError):
                self.apply(approve, actor=actor, **(request | mutation))
        self.assertEqual(self.platform.view(self.reader)["precheck_skills"][self.project], before)
        self.apply(approve, **request)
        active = self.platform.view(self.reader)["precheck_skills"][self.project]
        self.assertEqual((active["active"], active["generation"], active["versions"][version]["status"]), (version, 1, "active"))
        self.assertEqual((active["history"][-1]["action"], active["history"][-1]["active_after"]), ("approved", version))
        with self.assertRaises(PlatformError):
            self.apply(rollback, **request)
        self.apply(rollback, **(request | {"generation": 1}))
        restored = self.platform.view(self.owner)["precheck_skills"][self.project]
        self.assertEqual((restored["active"], restored["generation"], restored["versions"][version]["status"]), ("baseline", 2, "rolled_back"))
        self.assertEqual((restored["history"][-1]["action"], restored["history"][-1]["active_after"]), ("rolled_back", "baseline"))
        self.assertNotIn(self.other_project, self.platform.view(self.owner)["precheck_skills"])

    def test_candidate_version_links_to_its_completed_evaluation(self):
        first, _ = self.failed_run(self.project, "Check input decoding")
        second, _ = self.failed_run(self.project, "Check distinct output counters")
        job = self.apply("request_precheck_evaluation", project=self.project, primary=first,
                         independent=second, strategy="entrypoint")

        def report(_actor, source, _strategy, **_options):
            return self.comparison_fixture(source)

        with patch.object(precheck_exploration.Worker, "_run_pair", side_effect=report):
            self.assertTrue(self.platform.precheck_exploration.tick())

        view = self.platform.view(self.owner)
        completed = view["precheck_evaluations"][self.project]["jobs"][job["id"]]
        self.assertEqual(completed["status"], "completed")
        version = completed["pending_version"]
        self.assertEqual(view["precheck_skills"][self.project]["versions"][version]["evaluation"], job["id"])

        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
        stored = state["precheck_evaluations"][self.project][job["id"]]
        for key, value in (("status", "running"), ("protocol", "f" * 64)):
            with self.subTest(key=key):
                original = stored[key]
                stored[key] = value
                ledger = precheck_skills.public(state, self.owner, self.project, MANIFEST)
                self.assertNotIn("evaluation", ledger["versions"][version])
                stored[key] = original

    def test_development_resolves_only_the_exact_installed_adapter(self):
        initial = precheck_skills.snapshot({}, self.project, MANIFEST)
        self.assertIs(self.platform.development.precheck_adapter(initial), self.baseline_adapter)
        active = {"version": "v1", "strategy": "entrypoint", "protocol_sha256": MANIFEST["entrypoint"], "generation": 1}
        self.assertIs(self.platform.development.precheck_adapter(active), self.candidate_adapter)
        for drifted in ({**active, "protocol_sha256": "7" * 64}, {**active, "strategy": "unknown"}):
            with self.subTest(drifted=drifted), self.assertRaises(PlatformError):
                self.platform.development.precheck_adapter(drifted)
        vanilla = Platform(self.root / "vanilla", tracked_repos={})
        self.assertIsNone(vanilla.development.precheck_adapter(None))

    def test_rollback_between_claim_and_execution_stops_the_pinned_retry(self):
        version = self.record_fixture()
        target, request = self.failed_run(self.project, "Check a later delivery")
        self.apply("approve_precheck_skill", project=self.project, version=version, generation=0)
        self.apply("retry_workflow", run=target, use_precheck_feedback=True, precheck_request=request)
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
            development = next(row for row in state["runs"][target]["workflow"]["stages"] if row["id"] == "development")
            pin = development["resume_precheck"]["skill"]
        self.assertEqual(pin, {"version": version, "strategy": "entrypoint", "protocol_sha256": MANIFEST["entrypoint"], "generation": 1})
        changed, job = self.platform.dispatch.advance()
        self.assertTrue(changed)
        self.assertEqual((job.run, job.stage), (target, "development"))
        self.apply("rollback_precheck_skill", project=self.project, version=version, generation=1)
        with self.assertRaises(PlatformError):
            self.platform.dispatch._execute_job(job, ())
        self.assertEqual(self.selected, [])
        self.assertIsNone(self.platform.view(self.owner)["runs"][target]["tasks"][0]["change"])

    def test_current_pinned_retry_uses_the_approved_adapter_and_verifies_its_git_candidate(self):
        version, target, state = self.verified_precheck_retry()
        run = self.platform.view(self.owner)["runs"][target]
        self.assertEqual(self.selected, ["entrypoint"])
        self.assertEqual(run["status"], "tracked_verified")
        commit = run["tasks"][0]["change"]["commit"]
        self.assertEqual(run["validation"][0]["commit"], commit)

        event, = state["delivery_improvements"][target]["events"].values()
        resolution = event["resolved_by"]
        trace = state["delivery_interactions"][target][resolution["trace"]]
        self.assertEqual((event["state"], resolution["commits"], trace["stage"]), ("done", {"local": commit}, "test"))
        expected = [{"run": target, "requirement": run["requirement"], "requirement_version": run["version"],
                     "generation": 1, "repo": "local", "commit": commit, "event": event["id"],
                     "trace": trace["id"], "request": "entrypoint-fixture", "verified_at": trace["at"]}]

        def usage(actor):
            return self.platform.view(actor)["precheck_skills"][self.project]["versions"][version]["usage"]

        self.assertEqual(usage(self.owner), expected)
        self.assertNotIn(self.project, self.platform.view(self.reader)["precheck_skills"])
        grant = {"project": self.project, "kind": "member", "subject": self.reader.identity}
        self.apply("set_access_grant", **grant, repos=["local"])
        self.assertNotIn(self.project, self.platform.view(self.reader)["precheck_skills"])
        self.apply("set_access_grant", **grant, repos=["local"], environments={"test": ["read"]})
        self.assertEqual(usage(self.reader), expected)
        self.apply("rollback_precheck_skill", project=self.project, version=version, generation=1)
        self.assertEqual(usage(self.reader), expected)
        self.apply("revoke_access_grant", **grant)
        self.assertNotIn(self.project, self.platform.view(self.reader)["precheck_skills"])

    def test_verified_baseline_fallback_is_not_use_of_the_pinned_version(self):
        self.actual_strategy = "baseline"
        version, target, state = self.verified_precheck_retry()
        event, = state["delivery_improvements"][target]["events"].values()
        self.assertEqual(state["runs"][target]["status"], "tracked_verified")
        self.assertEqual(event["state"], "done")
        ledger = self.platform.view(self.owner)["precheck_skills"][self.project]
        self.assertEqual(ledger["active"], version)
        self.assertEqual(ledger["versions"][version]["usage"], [])

    def test_usage_requires_matching_git_resolution_and_activation_proof(self):
        version, target, state = self.verified_precheck_retry()
        stages = state["runs"][target]["workflow"]["stages"]
        development = next(index for index, row in enumerate(stages) if row["id"] == "development")
        event, = state["delivery_improvements"][target]["events"]
        trace = state["delivery_improvements"][target]["events"][event]["resolved_by"]["trace"]
        skill = ("runs", target, "workflow", "stages", development, "receipt", "precheck_skill")
        resolution = ("delivery_improvements", target, "events", event, "resolved_by")
        test_trace = ("delivery_interactions", target, trace)
        for path, value in ((skill + ("protocol_sha256",), "f" * 64), (skill + ("generation",), 2),
                            (resolution + ("commits", "local"), "a" * 40),
                            (resolution + ("trace",), "check-unrelated-fixture"),
                            (test_trace + ("passed",), False)):
            with self.subTest(path=path):
                changed = deepcopy(state)
                parent = changed
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                ledger = precheck_skills.public(changed, self.owner, self.project, MANIFEST)
                self.assertEqual(ledger["versions"][version]["usage"], [])
