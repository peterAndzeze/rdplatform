import unittest
from copy import deepcopy
from unittest.mock import patch

from rdplatform import access
from rdplatform.coordination import commit_group, repository_plan
from rdplatform.domain import PlatformError


class CoordinationTests(unittest.TestCase):
    def test_integration_exit_code_one_distinguishes_contract_from_execution_fault(self):
        from rdplatform.tracked import TrackedDelivery

        classify = TrackedDelivery._integration_failure
        self.assertEqual(classify(1, "ImportError: cannot import checker", "group"), "execution")
        self.assertEqual(classify(1, '{"group":"wrong","passed":false,"failure_kind":"contract","error":"wrong count"}',
                                  "group"), "execution")
        self.assertEqual(classify(1, '{"group":"group","passed":false,"failure_kind":"contract","error":"wrong count"}',
                                  "group"), "contract")

    def test_dependencies_order_the_work_and_reject_invalid_edges(self):
        tasks = [{"repo": "consumer"}, {"repo": "provider"}, {"repo": "ui"}]
        files = "consumer:app.py\nprovider:api.py\nui:web/app.js"
        plan = repository_plan(tasks, files, "consumer:provider\nui:consumer")
        self.assertEqual([entry["repo"] for entry in plan], ["provider", "consumer", "ui"])
        self.assertEqual(plan[-1]["requires"], ["consumer"])
        for invalid in ("provider:provider", "ui:missing", "ui:consumer\nconsumer:ui"):
            with self.subTest(invalid=invalid), self.assertRaises(PlatformError):
                repository_plan(tasks, files, invalid)

    def test_commit_group_identity_covers_scope_baseline_and_each_sha(self):
        tasks = [{"repo": "a", "base": "a" * 40, "change": {"commit": "b" * 40}},
                 {"repo": "b", "base": "c" * 40, "change": {"commit": "d" * 40}}]
        first = commit_group("ns", "req-abcd-v1", tasks)
        self.assertEqual(first, commit_group("ns", "req-abcd-v1", list(reversed(tasks))))
        self.assertNotEqual(first["id"], commit_group("other", "req-abcd-v1", tasks)["id"])
        tasks[0]["change"]["commit"] = "e" * 40
        self.assertNotEqual(first["id"], commit_group("ns", "req-abcd-v1", tasks)["id"])


class MultiRepositoryWorkflowTests(unittest.TestCase):
    def setUp(self):
        import sys
        import tempfile
        from pathlib import Path

        from rdplatform.domain import Actor
        from rdplatform.git_workspace import GitWorkspace
        from rdplatform.platform import Platform
        from rdplatform.tracked import IntegrationBinding, RepoBinding

        if sys.platform != "darwin":
            self.skipTest("automatic development checks use macOS isolation")
        isolated = tempfile.TemporaryDirectory()
        self.addCleanup(isolated.cleanup)
        root = Path(isolated.name)
        self.git = GitWorkspace.git
        self.base = {}
        bindings = {}
        for repo in ("provider", "consumer"):
            repo_root = root / repo
            repo_root.mkdir()
            self.git(repo_root, "init", "--initial-branch=main")
            (repo_root / "api.py").write_text("VALUE = 'baseline'\n")
            check = "from api import VALUE\nassert VALUE == 'checked'\n"
            if repo == "consumer":
                check += (
                    "import os, json\nfrom pathlib import Path\n"
                    "manifest = Path(os.environ['AI_RD_REPO_MANIFEST'])\n"
                    "repos = json.loads(manifest.read_text())['repositories']\n"
                    "provider = manifest.parent / repos['provider']['path']\n"
                    "assert \"VALUE = 'checked'\" in (provider / 'api.py').read_text()\n"
                )
                (repo_root / "integrate.py").write_text(
                    "import json, sys\nfrom pathlib import Path\n"
                    "manifest = Path(sys.argv[1])\n"
                    "data = json.loads(manifest.read_text())\n"
                    "for repo in data['repositories'].values():\n"
                    "    assert (manifest.parent / repo['path'] / 'api.py').read_text().strip() == \"VALUE = 'checked'\"\n"
                    "print('joint check', data['group'])\n"
                )
            (repo_root / "check.py").write_text(check)
            self.git(repo_root, "add", ".")
            self.git(repo_root, "commit", "-m", "Initialize")
            self.base[repo] = self.git(repo_root, "rev-parse", "HEAD").stdout.strip()
            bindings[("lab", repo)] = RepoBinding(repo_root, (sys.executable, "-B", "check.py"))
        self.bindings = bindings
        preset = {("lab", frozenset(("provider", "consumer"))): IntegrationBinding("consumer", "integrate.py", "joint")}
        self.calls = []
        self.fail_second_repository = False
        self.actor = Actor("owner", "lab", "owner")
        self.platform = Platform(root / "state", bindings, self.propose, preset)
        self.platform.models["codex"] = {"id": "codex", "provider": "local", "base_url": "http://127.0.0.1:12345/v1", "model": "fixture",
                                         "label": "Fixture", "workspaces": ["lab"]}
        project = self.action("create_project", name="Existing", mode="existing", repos="consumer,provider")
        self.project = project["id"]
        req = self.action("create_requirement", project=project["id"], title="Cross repo", source="# Acceptance\nBoth checked")
        self.action("confirm", requirement=req["id"], version=1)
        for employee in self.action("configure_employees"):
            environments = {"test": ["test"]} if employee["role"] == "测试" else {}
            writable = ["consumer", "provider"] if employee["role"] == "业务系统开发" else []
            self.action("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                        repos=["consumer", "provider"], write_repos=writable, environments=environments)
            if employee["role"] == "测试":
                self.tester = access.employee_id(employee)
        self.key = self.action("start_delivery", requirement=req["id"], version=1)["key"]

    def action(self, operation, **payload):
        return self.platform.apply(self.actor, operation, payload)

    def propose(self, model, requirement, base, files):
        self.calls.append(requirement)
        bad = self.fail_second_repository and requirement["repository"] == "consumer"
        return {"edits": [{"path": "api.py", "old": "'baseline'", "new": "'broken'" if bad else "'checked'"}]}, {
            "request": "fixture-" + requirement["repository"]
        }

    def start_workflow(self, deploy=False):
        if deploy:
            self.grant_automatic_test_deployment()
        self.action("start_workflow", run=self.key, development_model="codex",
                    source_paths="consumer:api.py\nprovider:api.py", dependencies="consumer:provider",
                    deploy_to_test=deploy)

    def grant_automatic_test_deployment(self):
        self.action("set_access_grant", project=self.project, kind="employee", subject=self.tester,
                    repos=["consumer", "provider"], environments={"test": ["test", "deploy"]})

    def pump(self):
        for _ in range(12):
            if not self.platform.dispatch.tick():
                break
        return self.platform.view(self.actor)["runs"][self.key]

    def run_workflow(self):
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            self.start_workflow()
            return self.pump()

    def test_both_roles_check_identical_commits_in_dependency_order(self):
        run = self.run_workflow()
        self.assertEqual(run["workflow"]["status"], "completed", run["workflow"]["stages"])
        self.assertEqual([call["repository"] for call in self.calls], ["provider", "consumer"])
        original = {task["repo"]: task["change"]["commit"] for task in run["tasks"]}
        context = self.calls[1]["checked_dependencies"]["provider"]
        self.assertEqual(context, {"commit": original["provider"], "files": {"api.py": "VALUE = 'checked'\n"}})
        self.assertEqual(run["integration_review"]["group"], run["commit_group"]["id"])
        self.assertEqual(run["integration_validation"]["group"], run["commit_group"]["id"])
        self.assertEqual(run["integration_review"]["commits"], run["integration_validation"]["commits"])
        self.assertEqual(run["handoffs"][-1]["snapshot"]["commit_group"], run["commit_group"])
        self.assertEqual([record["commit"] for record in run["validation"]],
                         [original[task["repo"]] for task in run["tasks"]])
        self.assertEqual(
            self.git(self.bindings["lab", "provider"].path, "rev-parse", "HEAD").stdout.strip(),
            self.base["provider"],
        )

    def test_second_repo_failure_does_not_publish_a_partial_group(self):
        self.fail_second_repository = True
        run = self.run_workflow()
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertEqual(run["workflow"]["stages"][1]["status"], "failed")
        self.assertEqual([row["check"]["returncode"] for row in run["workflow"]["stages"][1]["receipt"]["repositories"]],
                         [0, 1])
        self.assertNotIn("commit_group", run)
        self.assertTrue(all(not task["change"] for task in run["tasks"]))
        for binding in self.bindings.values():
            self.assertEqual(self.git(binding.path, "for-each-ref", "refs/ai-rd/").stdout, "")

    def test_publication_recovers_the_same_set_after_a_repo_ref_is_created(self):
        from time import time

        from rdplatform.workflow import LEASE_SECONDS

        worker = self.platform.dispatch
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            self.start_workflow()
            self.assertEqual(worker.advance(), (True, None))
            _, job = worker.advance()
            result = worker._execute_job(job, ())
            self.assertTrue(worker._save_publication(job, result))
            first = result["repositories"][0]
            ref = f"refs/ai-rd/lab/{self.key}/{first['commit']}"
            self.git(self.bindings["lab", first["repo"]].path, "update-ref", ref, first["commit"])
            partial = self.platform.view(self.actor)["runs"][self.key]
            self.assertNotIn("commit_group", partial)
            self.assertNotIn("publication", partial["workflow"]["stages"][1])
            with patch("rdplatform.workflow.time", return_value=time() + LEASE_SECONDS + 1):
                run = self.pump()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(run["workflow"]["status"], "completed")
        self.assertEqual({task["repo"]: task["change"]["commit"] for task in run["tasks"]},
                         {row["repo"]: row["commit"] for row in result["repositories"]})

    def test_joint_exception_does_not_record_a_successful_acceptance(self):
        run_joint = self.platform.tracked.integrate

        def fail_test_joint(workspace, snapshot, lock, *, is_current=None):
            if not observed:
                observed.append(snapshot["commit_group"])
                return run_joint(workspace, snapshot, lock, is_current=is_current)
            raise PlatformError("联合环境暂不可用")

        observed = []
        with patch.object(self.platform.tracked, "integrate", side_effect=fail_test_joint):
            result = self.run_workflow()
        self.assertEqual(result["status"], "tracked_failed")
        self.assertEqual(result["workflow"]["status"], "blocked")
        self.assertTrue(all(item["passed"] for item in result["validation"]))
        self.assertIn("联合环境", result["validation_error"])
        actions = self.platform.view(self.actor)["activity"]
        self.assertFalse(any(entry["title"] == "真实工程验收通过" for entry in actions))
        self.action("retry_workflow", run=self.key)
        resumed = self.pump()
        self.assertEqual(resumed["status"], "tracked_verified")
        self.assertEqual(resumed["commit_group"], observed[0])

    def start_repairable_workflow(self, repair_cancelled=False, incomplete=False, invalid_first=False):
        from rdplatform.models import QWEN_MODEL

        model = self.platform.models["codex"]
        model.update(model=QWEN_MODEL, runtime="managed-qwen", runtime_dir="/private/tmp/qwen-test-fixture")
        first_proposal = self.propose

        def propose(model, requirement, base, files):
            repo = requirement["repository"]
            repair = requirement.get("repair")
            if repair:
                self.calls.append(requirement)
                if invalid_first and repair["attempt"] == 1:
                    return {"edits": [{"path": "other.py", "old": "unsafe", "new": "checked"}]}, {"request": "invalid-patch"}
                if repair_cancelled:
                    view = self.platform.view(self.actor)
                    developer = next(row["id"] for row in view["access"]["employees"] if row["role"] == "业务系统开发")
                    self.action("revoke_access_grant", project=self.project, kind="employee", subject=developer)
                state = "unsafe" + (str(repair["attempt"] - 1) if incomplete and repair["attempt"] > 1 else "")
                replacement = f"\nSTATE = 'unsafe{repair['attempt']}'" if incomplete else ""
                return {"edits": [{"path": "api.py", "old": f"\nSTATE = '{state}'", "new": replacement}]
                                  if repo == "consumer" else []}, {"request": "repair-" + repo}
            result, receipt = first_proposal(model, requirement, base, files)
            if repo == "consumer":
                result["edits"][0]["new"] += "\nSTATE = 'unsafe'"
            return result, receipt

        self.platform.development.propose = propose
        self.start_workflow()

    def test_fixed_integration_failure_returns_to_developer_without_revising_requirement(self):
        self.start_repairable_workflow()
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed", run["workflow"]["stages"])
        self.assertEqual(run["version"], 1)
        repair, = run["workflow"]["repairs"]
        self.assertEqual(repair["status"], "passed")
        self.assertFalse(repair["failure"]["passed"])
        self.assertEqual(repair["stage"], "review")
        self.assertNotEqual(repair["prior_group"]["id"], repair["fixed_group"]["id"])
        self.assertEqual(repair["fixed_group"], run["commit_group"])
        self.assertEqual(run["integration_review"]["group"], run["integration_validation"]["group"])
        self.assertEqual([call["version"] for call in self.calls], [1, 1, 1, 1])
        self.assertEqual(self.calls[-1]["repair"]["prior_group"], repair["prior_group"]["id"])
        self.assertEqual([row for row in repair["prior_group"]["commits"] if row["repo"] == "provider"],
                         [row for row in repair["fixed_group"]["commits"] if row["repo"] == "provider"])
        original = self.platform.view(self.actor)["requirements"][run["requirement"]]
        self.assertEqual(len(original["revisions"]), 1)
        ledger = self.platform.view(self.actor)["repair_skills"][self.project]
        self.assertEqual(ledger["active"], "baseline")
        candidate, = ledger["versions"].values()
        self.assertEqual(candidate["status"], "review")

    def test_autonomous_repair_evaluation_keeps_the_first_failure_while_delivery_continues(self):
        from rdplatform import maintenance, repair_comparison, repair_skills

        maintenance.register_bootstrap(self.platform.store, (self.actor,))
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            strategy = repair_skills.LEARNED
            state.setdefault("repair_skills", {})[self.project] = {"active": "v1", "history": [
                {"event": "批准并启用", "version": "v1"}], "versions": {"v1": {
                    "id": "v1", "status": "active", "engine": repair_skills.ENGINE, "strategy": strategy,
                    "guidance": list(repair_skills.GUIDANCE[strategy]), "artifact_sha256": repair_skills._artifact(strategy)
                }}}
            self.platform.store.save(db, self.actor.workspace, state)
        self.action("set_repair_exploration_policy", project=self.project, enabled=True, daily_limit=1)
        self.start_repairable_workflow()
        for _ in range(7):
            self.platform.dispatch.tick()
            current = self.platform.view(self.actor)["runs"][self.key].get("improvement")
            if current:
                break
        child = next(row for row in current["children"] if row["kind"] == "diagnosis")
        self.assertFalse(child["manual_resolution_available"])
        with self.assertRaisesRegex(PlatformError, "测试通过回执"):
            self.action("resolve_delivery_improvement", run=self.key, child=child["id"], revision=child["revision"],
                        reason="提前关闭", resolution="done")
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed")
        collection = self.platform.view(self.actor)["repair_explorations"][self.project]
        job, = collection["jobs"].values()
        failure = run["workflow"]["repairs"][0]
        self.assertNotEqual(failure["prior_group"], run["commit_group"])
        self.assertEqual(job["group"], failure["prior_group"]["id"])
        self.assertEqual(job["status"], "queued")
        self.assertNotIn("frozen_run", job)
        child = next(row for row in run["improvement"]["children"] if row["kind"] == "diagnosis")
        event, = child["events"]
        self.assertEqual(job["diagnosis_event"], event["id"])
        self.assertEqual(event["evidence"]["receipt_sha256"], job["receipt_sha256"])
        self.assertEqual(event["repair_evaluation"]["id"], job["id"])
        self.assertEqual(event["repair_evaluation"]["status"], "queued")
        self.assertEqual(event["resolved_by"]["trace"], next(check["id"] for check in run["trace"]["events"]
                         if check["kind"] == "check" and check["stage"] == "test" and check["passed"]))
        self.assertNotEqual(event["resolved_by"]["group"], event["evidence"]["group"])
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.actor.workspace)
            frozen = state["repair_explorations"][self.project]["jobs"][job["id"]]["frozen_run"]
        captured = repair_comparison._capture(self.platform, self.actor, self.key, frozen)
        self.assertEqual(captured["checkpoint"]["group"], failure["prior_group"])
        self.action("set_repair_exploration_policy", project=self.project, enabled=False, daily_limit=1)
        self.assertFalse(self.platform.repair_exploration.tick())
        job, = self.platform.view(self.actor)["repair_explorations"][self.project]["jobs"].values()
        self.assertEqual(job["status"], "cancelled")
        after = self.platform.view(self.actor)["runs"][self.key]["improvement"]
        event = next(event for child in after["children"] for event in child["events"] if event["id"] == job["diagnosis_event"])
        self.assertEqual(event["repair_evaluation"]["status"], "cancelled")
        self.assertEqual(event["state"], "done")

    def test_archived_failure_restores_the_original_group_only_in_the_replay_copy(self):
        from rdplatform import repair_comparison

        self.start_repairable_workflow()
        self.pump()
        with self.platform.store.transaction(write=False) as db:
            run = self.platform.store.load(db, self.actor.workspace)["runs"][self.key]
        before = deepcopy(run)
        frozen = repair_comparison._restore_first_failure(self.actor.workspace, run)
        first = before["workflow"]["repairs"][0]
        self.assertEqual(frozen["commit_group"], first["prior_group"])
        self.assertEqual(frozen["workflow"]["repairs"][0]["failure"], first["failure"])
        self.assertEqual(frozen["workflow"]["repairs"][0]["status"], "queued")
        self.assertEqual(run, before)
        self.assertNotEqual(run["commit_group"], frozen["commit_group"])

    def test_repair_employee_revocation_rejects_returned_patch_and_stops_handoff(self):
        self.start_repairable_workflow(repair_cancelled=True)
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "blocked")
        repair, = run["workflow"]["repairs"]
        self.assertEqual(repair["status"], "failed")
        self.assertEqual(run["commit_group"], repair["prior_group"])
        self.assertNotIn("fixed_group", repair)
        self.assertEqual(len(self.calls), 3)

    def test_live_contract_failure_queues_revalidation_for_the_enabled_skill(self):
        from rdplatform import maintenance, repair_comparison, repair_skills

        maintenance.register_bootstrap(self.platform.store, (self.actor,))
        versions = {
            version: {"id": version, "base_version": previous, "status": status, "engine": repair_skills.ENGINE,
                      "strategy": strategy, "guidance": list(repair_skills.GUIDANCE[strategy]),
                      "artifact_sha256": repair_skills._artifact(strategy), "source": {"requirement": "REQ-TRAINING"}}
            for version, previous, status, strategy in (
                ("v1", "baseline", "inactive", repair_skills.LEARNED),
                ("v2", "v1", "active", repair_skills.DIAGNOSTIC),
            )
        }
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            state.setdefault("repair_skills", {})[self.project] = {"active": "v2", "versions": versions, "history": [
                {"event": "批准并启用", "version": "v1"}, {"event": "批准并启用", "version": "v2"},
            ]}
            self.platform.store.save(db, self.actor.workspace, state)
        self.action("set_repair_exploration_policy", project=self.project, enabled=True, daily_limit=1)
        self.start_repairable_workflow()
        for _ in range(8):
            self.platform.dispatch.tick()
            view = self.platform.view(self.actor)
            if jobs := view["repair_explorations"][self.project]["jobs"]:
                break
        job, = jobs.values()
        self.assertEqual(job["order"], ["previous", "active"])
        self.assertEqual((job["revalidation"]["previous_version"], job["revalidation"]["active_version"]), ("v1", "v2"))
        event = next(event for child in view["runs"][self.key]["improvement"]["children"] for event in child["events"]
                     if event["id"] == job["diagnosis_event"])
        self.assertEqual(event["repair_evaluation"]["skill"], {"version": "v2", "status": "active"})
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.actor.workspace)
            frozen = state["repair_explorations"][self.project]["jobs"][job["id"]]["frozen_run"]
        capture = repair_comparison._capture(self.platform, self.actor, self.key, frozen, job["revalidation"])
        self.assertEqual(capture["skills"]["active"]["version"], "v2")
        self.assertEqual(capture["checkpoint"]["group"]["id"], job["group"])

    def test_repair_stops_after_two_unsuccessful_rechecks_and_keeps_each_group(self):
        self.start_repairable_workflow(incomplete=True)
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "blocked")
        first, second = run["workflow"]["repairs"]
        self.assertEqual([first["status"], second["status"]], ["failed", "failed"])
        self.assertEqual(first["fixed_group"], second["prior_group"])
        self.assertEqual(second["fixed_group"], run["commit_group"])
        self.assertFalse(run["test_deployment_eligible"])
        diagnosis = {event["id"]: event for child in run["improvement"]["children"] for event in child["events"]}
        self.assertNotEqual(first["diagnosis_event"], second["diagnosis_event"])
        for repair in (first, second):
            self.assertEqual(diagnosis[repair["diagnosis_event"]]["state"], "open")
            self.assertNotIn("repair_evaluation", diagnosis[repair["diagnosis_event"]])
        self.assertEqual(len(self.calls), 6)
        with self.assertRaises(PlatformError):
            self.action("retry_workflow", run=self.key)

    def test_rejected_repair_patch_retries_under_the_same_failed_group_and_budget(self):
        self.start_repairable_workflow(invalid_first=True)
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed")
        first, second = run["workflow"]["repairs"]
        self.assertEqual(first["status"], "failed")
        self.assertNotIn("fixed_group", first)
        self.assertEqual(second["status"], "passed")
        self.assertEqual(first["prior_group"], second["prior_group"])
        self.assertEqual(second["previous_check"]["repository"], "provider")
        self.assertEqual(len(self.calls), 5)

    def test_legacy_repair_rejects_python_syntax_before_writing_a_candidate_commit(self):
        self.start_repairable_workflow()
        ordinary = self.platform.development.propose
        commit_candidate = self.platform.tracked.commit_candidate
        malformed = "'checked' if"

        def propose(model, requirement, base, files):
            if requirement["repository"] == "provider" and requirement.get("repair", {}).get("attempt") == 1:
                return {"edits": [{"path": "api.py", "old": "'checked'", "new": malformed}]}, {"request": "bad-syntax"}
            return ordinary(model, requirement, base, files)

        def commit(binding, base, root, paths, key):
            self.assertNotIn(malformed, (root / "api.py").read_text())
            return commit_candidate(binding, base, root, paths, key)

        self.platform.development.propose = propose
        with patch.object(self.platform.tracked, "commit_candidate", side_effect=commit):
            run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed")
        first, second = run["workflow"]["repairs"]
        self.assertNotIn("fixed_group", first)
        self.assertEqual(first["prior_group"], second["prior_group"])
        self.assertEqual(second["previous_check"]["model_receipt"]["request"], "bad-syntax")
        diagnostic = second["previous_check"]["diagnostic"]
        self.assertEqual((diagnostic["kind"], diagnostic["path"], diagnostic["line"]), ("invalid_syntax", "api.py", 1))

    def start_diagnostic_repair(self, bad_proposal, *, skill=None):
        import json

        from rdplatform import repair_skills

        self.start_repairable_workflow()
        for _ in range(3):
            self.assertTrue(self.platform.dispatch.tick())
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.actor.workspace)
            run = state["runs"][self.key]
            flow = run["workflow"]
            flow["repair_skill"] = skill if skill is not None else repair_skills.diagnostic_snapshot()
            repair, = flow["repairs"]
            repair["skill"] = flow["repair_skill"]
            prior = repair["failure"]
            prior["output"] = json.dumps({"group": prior["group"], "passed": False, "failure_kind": "contract",
                                         "findings": [{"repository": "consumer", "diagnostic": "Remove the unsafe state"}]})
            self.platform.store.save(db, self.actor.workspace, state)

        def propose(model, requirement, base, files):
            self.calls.append(requirement)
            self.assertEqual(requirement["repository"], "consumer")
            if requirement["repair"]["attempt"] == 1:
                return bad_proposal()
            return {"edits": [{"path": "api.py", "old": "\nSTATE = 'unsafe'", "new": ""}]}, {"request": "corrected"}

        self.platform.development.propose = propose

    def test_legacy_repair_rechecks_and_reuses_the_unaffected_candidate(self):
        from rdplatform import repair_skills

        def valid():
            return {"edits": [{"path": "api.py", "old": "\nSTATE = 'unsafe'", "new": ""}]}, {"request": "local"}

        self.start_diagnostic_repair(valid, skill=repair_skills._snapshot_for("v1", repair_skills.LEARNED))
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed")
        repair, = run["workflow"]["repairs"]
        old_provider = next(row for row in repair["prior_group"]["commits"] if row["repo"] == "provider")
        provider, consumer = run["workflow"]["stages"][1]["receipt"]["repositories"]
        self.assertEqual(provider["commit"], old_provider["commit"])
        self.assertEqual(provider["reuse_reason"], "no_scoped_finding")
        self.assertEqual(provider["check"]["returncode"], 0)
        self.assertIsNone(provider["request"])
        self.assertEqual(consumer["dependencies"], {"provider": old_provider["commit"]})
        self.assertEqual([call["repository"] for call in self.calls[2:]], ["consumer"])

    def test_failed_reuse_precheck_returns_the_same_repository_to_the_model(self):
        from rdplatform import repair_skills

        def valid():
            return {"edits": [{"path": "api.py", "old": "\nSTATE = 'unsafe'", "new": ""}]}, {"request": "local"}

        self.start_diagnostic_repair(valid, skill=repair_skills._snapshot_for("v1", repair_skills.LEARNED))
        check_candidate = self.platform.tracked.check_candidate
        downstream_proposal = self.platform.development.propose
        saw_reuse_check = False

        def check(workspace, repo, *args, **kwargs):
            nonlocal saw_reuse_check
            if repo == "provider" and not saw_reuse_check:
                saw_reuse_check = True
                return 1, "AssertionError: unverified candidate", 1
            return check_candidate(workspace, repo, *args, **kwargs)

        def propose(model, requirement, base, files):
            if requirement["repository"] == "provider":
                self.calls.append(requirement)
                return {"edits": []}, {"request": "rechecked"}
            return downstream_proposal(model, requirement, base, files)

        with patch.object(self.platform.tracked, "check_candidate", side_effect=check):
            self.platform.development.propose = propose
            run = self.pump()
        self.assertTrue(saw_reuse_check)
        self.assertEqual(run["workflow"]["status"], "completed")
        provider, consumer = self.calls[2:]
        self.assertEqual(provider["repository"], "provider")
        self.assertEqual(provider["repair"]["previous_check"]["output"], "AssertionError: unverified candidate")
        self.assertEqual(consumer["repository"], "consumer")
        receipt = run["workflow"]["stages"][1]["receipt"]["repositories"][0]
        self.assertEqual(receipt["request"], "rechecked")
        self.assertNotIn("reuse_reason", receipt)

    def test_diagnostic_repair_returns_numbered_patch_error_and_skips_unaffected_model(self):
        from rdplatform.diagnostic_repair import DiagnosticPatchError

        def invalid():
            raise DiagnosticPatchError("malformed_json", "Expected a closing brace", line=1, column=24)

        self.start_diagnostic_repair(invalid)
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed", run["workflow"]["stages"])
        first, second = run["workflow"]["repairs"]
        self.assertEqual(first["prior_group"], second["prior_group"])
        self.assertEqual(second["previous_check"]["diagnostic"]["kind"], "malformed_json")
        self.assertEqual(second["previous_check"]["diagnostic"]["column"], 24)
        self.assertEqual(len(self.calls), 4)
        receipts = run["workflow"]["stages"][1]["receipt"]["repositories"]
        self.assertIsNone(receipts[0]["request"])
        self.assertTrue(receipts[0]["reused"])
        self.assertEqual(receipts[0]["check"]["returncode"], 0)

    def test_diagnostic_repair_uses_repository_error_and_failed_draft_in_second_round(self):
        def invalid():
            return {"edits": [{"path": "api.py", "old": "'unsafe'", "new": "undefined_value"}]}, {"request": "faulty"}

        self.start_diagnostic_repair(invalid)
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed", run["workflow"]["stages"])
        check = self.calls[-1]["repair"]["previous_check"]
        self.assertEqual(check["diagnostic"]["kind"], "NameError")
        self.assertEqual(check["diagnostic"]["path"], "api.py")
        self.assertIn("undefined_value", self.calls[-1]["repair"]["failed_draft"][0]["replacement"])

    def test_review_retry_after_repair_cannot_bypass_revoked_developer_authority(self):
        original = self.platform.tracked.integrate
        counter = 0

        def integrate(*args, **kwargs):
            nonlocal counter
            counter += 1
            if counter == 2:
                raise PlatformError("联调环境暂不可用")
            return original(*args, **kwargs)

        self.start_repairable_workflow()
        with patch.object(self.platform.tracked, "integrate", side_effect=integrate):
            run = self.pump()
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertTrue(run["workflow"]["repairs"][0].get("fixed_group"))
        view = self.platform.view(self.actor)
        developer = next(row["id"] for row in view["access"]["employees"] if row["role"] == "业务系统开发")
        self.action("revoke_access_grant", project=self.project, kind="employee", subject=developer)
        with self.assertRaises(PlatformError):
            self.action("retry_workflow", run=self.key)

    def test_frozen_integration_preset_change_stops_repair_before_model_call(self):
        from dataclasses import replace

        self.start_repairable_workflow()
        for _ in range(3):
            self.assertTrue(self.platform.dispatch.tick())
        pending = self.platform.view(self.actor)["runs"][self.key]
        self.assertEqual(pending["workflow"]["repairs"][0]["status"], "queued")
        preset = self.platform.tracked.integrations
        key, = preset
        preset[key] = replace(preset[key], suite="Changed suite after queue")
        run = self.pump()
        self.assertEqual(run["workflow"]["status"], "blocked")
        self.assertEqual(run["commit_group"], pending["commit_group"])
        self.assertEqual(len(self.calls), 2)

    def deployments(self):
        for _ in range(12):
            if not self.platform.test_deployments.tick():
                break
        workspace = self.platform.view(self.actor)
        project = workspace["requirements"][workspace["runs"][self.key]["requirement"]]["project"]
        return workspace["test_environments"][project]

    def next_delivery(self):
        world = self.platform.view(self.actor)
        old = world["requirements"][world["runs"][self.key]["requirement"]]
        req = self.action("create_requirement", title="Next version to deploy", source="# Scenario\nCheck the joint set",
                          project=old["project"])
        self.action("confirm", requirement=req["id"], version=1)
        self.key = self.action("start_delivery", requirement=req["id"], version=1)["key"]

    def test_auto_deployment_restores_predecessor_and_redeploys_exact_group(self):
        self.run_workflow()
        self.platform.test_deployments.smoke = (
            b"import os\nfrom pathlib import Path\n"
            b"(Path(os.environ['TMPDIR']) / 'new-probe').touch(exist_ok=False)\n"
        )
        baseline = self.action("deploy_test", run=self.key)["id"]
        env = self.deployments()
        self.assertEqual(env["active"], baseline)
        self.assertEqual(env["releases"][baseline]["status"], "passed")

        self.next_delivery()
        self.platform.test_deployments.smoke = b"raise SystemExit(19)\n"
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            self.start_workflow(deploy=True)
            candidate = self.pump()
        env = self.deployments()
        failed = next(row for row in env["releases"].values() if row["run"] == self.key)
        self.assertEqual(failed["status"], "rolled_back")
        self.assertEqual([check["returncode"] for check in failed["acceptance"]["checks"]], [0, 19])
        self.assertEqual(failed["rollback"]["target"], baseline)
        self.assertTrue(failed["rollback"]["receipt"]["passed"])
        self.assertEqual(env["active"], baseline)
        self.assertEqual([{key: row[key] for key in ("repo", "base", "commit")} for row in failed["installed"]],
                         candidate["commit_group"]["commits"])

        self.platform.test_deployments.smoke = None
        retry = self.action("deploy_test", run=self.key)["id"]
        self.assertNotEqual(retry, failed["id"])
        resumed = self.deployments()
        active = resumed["releases"][resumed["active"]]
        self.assertEqual(active["status"], "passed")
        self.assertEqual(active["group"], candidate["commit_group"])
        self.assertEqual(self.action("deploy_test", run=self.key)["id"], retry)

    def test_first_failed_deployment_does_not_activate_unverified_group(self):
        from rdplatform import maintenance
        from rdplatform.domain import Actor

        self.run_workflow()
        editor = Actor("Editor", "lab", "editor")
        maintenance.register_bootstrap(self.platform.store, (self.actor, editor))
        self.action("set_access_grant", project=self.project, kind="member", subject=editor.identity,
                    repos=["consumer", "provider"], environments={"test": ["read"]})
        with self.assertRaises(PlatformError) as forbidden:
            self.platform.apply(editor, "deploy_test", {"run": self.key})
        self.assertEqual(forbidden.exception.status, 403)
        self.platform.test_deployments.smoke = b"raise SystemExit(20)\n"
        release = self.action("deploy_test", run=self.key)["id"]
        env = self.deployments()
        self.assertIsNone(env["active"])
        self.assertIsNone(env["healthy"])
        self.assertEqual(env["releases"][release]["status"], "failed")

    def test_revocation_during_staging_does_not_publish_bundle(self):
        from unittest.mock import patch

        from rdplatform import maintenance
        from rdplatform.domain import Actor

        self.run_workflow()
        executor = Actor("Deployment operator", "lab", "editor")
        maintenance.register_bootstrap(self.platform.store, (self.actor, executor))
        self.action("set_access_grant", project=self.project, kind="member", subject=executor.identity,
                    repos=["consumer", "provider"], environments={"test": ["deploy"]})
        deployment = self.platform.apply(executor, "deploy_test", {"run": self.key})
        worker = self.platform.test_deployments
        self.assertTrue(worker.tick())
        intact = worker._integrity

        def revoke_after_check(path, record):
            rows = intact(path, record)
            self.action("revoke_access_grant", project=self.project, kind="member", subject=executor.identity)
            return rows

        with patch.object(worker, "_integrity", side_effect=revoke_after_check):
            self.assertTrue(worker.tick())
        env = self.deployments()
        self.assertIsNone(env["active"])
        self.assertEqual(env["releases"][deployment["id"]]["status"], "failed")
        self.assertFalse(worker._release_path("lab", self.project, deployment).exists())

    def test_damaged_rollback_target_can_be_restored_by_redeploying_its_group(self):
        self.run_workflow()
        old_key = self.key
        baseline = self.action("deploy_test", run=old_key)["id"]
        env = self.deployments()
        workspace = self.platform.view(self.actor)
        previous = env["releases"][baseline]
        project = workspace["requirements"][workspace["runs"][old_key]["requirement"]]["project"]
        directory = self.platform.test_deployments._release_path("lab", project, previous)
        (directory / "source" / "provider" / "api.py").write_text("damaged\n")
        self.next_delivery()
        self.run_workflow()
        self.platform.test_deployments.smoke = b"raise SystemExit(19)\n"
        rejected = self.action("deploy_test", run=self.key)["id"]
        env = self.deployments()
        self.assertEqual(env["releases"][rejected]["status"], "rollback_failed")
        self.assertIsNone(env["active"])
        self.assertIsNone(env["healthy"])
        self.platform.test_deployments.smoke = None
        recovered = self.action("deploy_test", run=old_key)["id"]
        self.assertNotEqual(recovered, baseline)
        env = self.deployments()
        self.assertEqual(env["active"], recovered)
        self.assertEqual(env["releases"][recovered]["group"], previous["group"])

    def preproduction_environment(self):
        for _ in range(12):
            if not self.platform.preproduction.tick():
                break
        workspace = self.platform.view(self.actor)
        old = workspace["requirements"][workspace["runs"][self.key]["requirement"]]
        return workspace["preproduction_environments"][old["project"]]

    def test_preproduction_copies_test_artifacts_after_owner_approval(self):
        from rdplatform import maintenance
        from rdplatform.domain import Actor

        self.run_workflow()
        test = self.action("deploy_test", run=self.key)
        self.deployments()
        editor = Actor("Requester", "lab", "editor", principal="requester")
        maintenance.register_bootstrap(self.platform.store, (self.actor, editor))
        self.action("set_access_grant", project=self.project, kind="member", subject=editor.identity,
                    repos=["consumer", "provider"], environments={"test": ["read"], "preproduction": ["request"]})
        request = self.platform.apply(editor, "request_preproduction", {"run": self.key})
        self.assertEqual(request["test_release"], test["id"])
        self.assertFalse(self.platform.preproduction.tick())
        args = {"run": self.key, "release": request["id"]}
        with self.assertRaises(PlatformError) as denied:
            self.platform.apply(editor, "approve_preproduction", args)
        self.assertEqual(denied.exception.status, 403)
        outsider = Actor("External owner", "elsewhere", "owner")
        with self.assertRaises(PlatformError) as foreign:
            self.platform.apply(outsider, "approve_preproduction", args)
        self.assertEqual(foreign.exception.status, 404)
        self.action("reject_preproduction", **args, note="需要验收记录")
        self.assertFalse(self.platform.preproduction.tick())
        retry = self.platform.apply(editor, "request_preproduction", {"run": self.key})
        self.assertNotEqual(retry["id"], request["id"])
        args["release"] = retry["id"]
        self.action("approve_preproduction", **args, note="验收通过")
        workspace = self.platform.view(self.actor)
        project = workspace["requirements"][workspace["runs"][self.key]["requirement"]]["project"]
        test_path = self.platform.test_deployments._release_path("lab", project, test)
        (test_path / "source" / "provider" / "unversioned").mkdir()
        for task in workspace["runs"][self.key]["tasks"]:
            binding = self.bindings["lab", task["repo"]]
            self.git(binding.path, "update-ref", "-d", task["change"]["candidate_ref"])
        env = self.preproduction_environment()
        promoted = env["releases"][env["active"]]
        self.assertEqual(promoted["status"], "passed")
        target = self.platform.preproduction._release_path("lab", project, promoted)
        self.assertFalse((target / "source" / "provider" / "unversioned").exists())
        self.assertEqual(promoted["decision"]["note"], "验收通过")
        self.assertEqual(promoted["installed"][0]["artifact_sha256"], retry["test_versions"][0]["artifact_sha256"])
        self.assertEqual(promoted["installed"][1]["tree_sha256"], retry["test_versions"][1]["tree_sha256"])
        self.assertEqual(self.action("approve_preproduction", **args)["id"], retry["id"])
        self.assertEqual(self.deployments()["active"], test["id"])

    def test_preproduction_failure_rolls_back_without_changing_test_version(self):
        from rdplatform import maintenance
        from rdplatform.domain import Actor

        approver = Actor("Approver", "lab", "owner", principal="approver")
        maintenance.register_bootstrap(self.platform.store, (self.actor, approver))
        self.run_workflow()
        self.action("deploy_test", run=self.key)
        self.deployments()
        first = self.action("request_preproduction", run=self.key)
        self.platform.apply(approver, "approve_preproduction", {"run": self.key, "release": first["id"]})
        self.assertEqual(self.preproduction_environment()["active"], first["id"])

        self.next_delivery()
        self.run_workflow()
        test = self.action("deploy_test", run=self.key)
        self.deployments()
        second = self.action("request_preproduction", run=self.key)
        self.platform.preproduction.smoke = b"raise SystemExit(19)\n"
        self.platform.apply(approver, "approve_preproduction", {"run": self.key, "release": second["id"]})
        env = self.preproduction_environment()
        rejected = env["releases"][second["id"]]
        self.assertEqual(rejected["status"], "rolled_back")
        self.assertEqual(rejected["rollback"]["target"], first["id"])
        self.assertEqual([step["returncode"] for step in rejected["acceptance"]["checks"]], [0, 19])
        self.assertEqual(env["active"], first["id"])
        self.assertEqual(self.deployments()["active"], test["id"])

    def test_new_requirement_version_expires_pending_preproduction_request(self):
        self.run_workflow()
        self.action("deploy_test", run=self.key)
        self.deployments()
        promotion = self.action("request_preproduction", run=self.key)
        requirement = self.platform.view(self.actor)["runs"][self.key]["requirement"]
        updated = self.action("revise", requirement=requirement, source="# 新版本\n新的验收口径")
        self.action("confirm", requirement=requirement, version=updated["number"])
        env = self.preproduction_environment()
        self.assertEqual(env["releases"][promotion["id"]]["status"], "obsolete")
        self.assertIsNone(env["active"])

    def test_external_cicd_is_default_even_with_legacy_automatic_template(self):
        world = self.platform.view(self.actor)
        project = world["requirements"][world["runs"][self.key]["requirement"]]["project"]
        self.grant_automatic_test_deployment()
        self.action("template_override", project=project, version=1, project_revision=0,
                    node="test_deploy_policy", text="automatic")
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            first = self.action("start_workflow", run=self.key, development_model="codex",
                                source_paths="consumer:api.py\nprovider:api.py", dependencies="consumer:provider",
                                template_version=1, template_project_revision=1)
            self.assertFalse(first.get("deploy_to_test"))
            run = self.pump()
        self.assertEqual(run["workflow"]["status"], "completed")
        self.assertFalse(self.platform.view(self.actor)["test_environments"].get(project, {}).get("releases"))
        self.assertTrue(run["completion"]["confirmation"])

    def test_template_snapshot_survives_edits_for_explicit_test_deployment(self):
        world = self.platform.view(self.actor)
        project = world["requirements"][world["runs"][self.key]["requirement"]]["project"]
        self.grant_automatic_test_deployment()
        self.action("template_override", project=project, version=1, project_revision=0,
                    node="test_deploy_policy", text="automatic")
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            options = {"run": self.key, "development_model": "codex",
                       "source_paths": "consumer:api.py\nprovider:api.py", "dependencies": "consumer:provider"}
            with self.assertRaisesRegex(PlatformError, "模板已变化"):
                self.action("start_workflow", **options, template_version=1, template_project_revision=0)
            first = self.action("start_workflow", **options, template_version=1, template_project_revision=1,
                                deploy_to_test=True)
            self.action("template_override", project=project, version=1, project_revision=1,
                        node="test_deploy_policy", text="manual")
            self.action("publish_template", project=project, version=1, node="integration_review", text="另一版")
            run = self.pump()
        self.assertTrue(first["deploy_to_test"])
        self.assertEqual(first["template"]["version"], 1)
        self.assertEqual(first["template"]["nodes"]["test_deploy_policy"]["source"], "project")
        self.assertEqual(run["workflow"]["template"], first["template"])
        self.assertTrue(all(packet["snapshot"]["template"] == first["template"] for packet in run["handoffs"]))
        world = self.platform.view(self.actor)
        self.assertEqual(world["project_templates"][project]["nodes"]["test_deploy_policy"]["effective"], "manual")
        deployment, = world["test_environments"][project]["releases"].values()
        self.assertEqual(deployment["status"], "queued")
        self.assertEqual(deployment["group"], run["commit_group"])
