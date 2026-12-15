"""A new approved revision may inherit artifacts, never approvals or check results."""

from copy import deepcopy
from unittest.mock import patch

from rdplatform import release_evidence, workflow
from rdplatform.domain import PlatformError
from tests import test_remote_pr as remote


class IterationTests(remote.RemotePublicationFixture):
    write_sources = remote.ContractPublicationTests.write_sources
    prepare_delivery = remote.ContractPublicationTests.prepare_delivery
    start_reviewed_delivery = remote.ContractPublicationTests.start_reviewed_delivery

    def first(self):
        old, release = self.queue_test_deployment()
        for _ in range(3):
            self.platform.test_deployments.tick()
        self.assertEqual(self.deployment_status(release)["status"], "passed")
        return old, release

    def revise(self, old, repo="two"):
        req = old["requirement"]
        self.op("revise", requirement=req, source="# 验收\n- AC-03 POST /orders/cancel 五件取消三件后剩余两件\n"
                "# 业务规则\n- BR-04 记录本轮调用")
        self.op("confirm", requirement=req, version=2)
        args = dict(requirement=req, version=2)
        view = self.op("preview_requirement_design", **args)
        for item in view["items"]:
            view = self.op("review_requirement_item", **args, expected_revision=view["revision"], item=item["id"],
                           catalog_sha256=view["catalog"]["sha256"], decision="adopted",
                           repos=list(self.repos) if item["kind"] == "scenario" else [repo])
        draft = self.op("save_requirement_design", **args, expected_revision=view["revision"],
                        dependencies="two:one", compatibility="保留原取消接口", release="双仓同步发布")
        digest = draft["plan"]["sha256"]
        self.op("approve_requirement_design", **args, expected_revision=draft["revision"], plan_sha256=digest)
        self.run = self.op("start_delivery", **args, design_sha256=digest)["key"]
        return self.platform.view(self.owner)["runs"][self.run]

    def start(self, **options):
        self.op("start_workflow", run=self.run, development_model=self.model, publish_pull_requests=True,
                source_paths=options.pop("source_paths", "one:check.py\ntwo:check.py"), reuse_previous=True, **options)

    def test_superseding_during_model_call_cannot_publish_or_replace_historical_status(self):
        self.launch()
        req = self.platform.view(self.owner)["runs"][self.run]["requirement"]

        def supersede(version):
            self.op("revise", requirement=req, source=f"# 验收\n- AC-03 新版取消数量验证 {version}")
            self.op("confirm", requirement=req, version=version)

        self.on_proposal = lambda: supersede(2)
        old = self.drain()
        self.assertEqual(old["status"], "superseded")
        self.assertFalse(old.get("commit_group"))
        self.assertEqual(self.external_refs(), {"one": "", "two": ""})
        self.assertFalse(self.forge.pulls)
        supersede(3)
        archived = self.platform.view(self.owner)["runs"][self.run]
        self.assertEqual(archived["previous_status"], old["previous_status"])

    def test_new_version_rechecks_retained_candidate_with_new_pr_and_new_group_then_recovers(self):
        old, first = self.first()
        planned = self.revise(old)
        self.assertNotIn("iteration_plan", planned)
        view = planned["release_evidence"].get("iteration")
        self.assertIsNotNone(view)
        self.assertEqual(view["previous_run"], old["key"])
        self.assertEqual({r["repo"]: r["action"] for r in view["repositories"]}, {"one": "reuse", "two": "change"})
        self.assertEqual(view["previous_release"], first["id"])
        self.assertEqual(self.platform.view(self.owner)["runs"][old["key"]]["status"], "superseded")
        for action in ("start_workflow", "deploy_test", "retry_workflow"):
            with self.assertRaises(PlatformError):
                self.op(action, run=old["key"])

        calls = []

        def update(model, req, base, files):
            calls.append(req["repository"])
            self.assertEqual(req["checked_dependencies"]["one"]["commit"], old["tasks"][0]["change"]["commit"])
            return {"edits": [{"path": "check.py", "old": "before", "new": "broken"}]}, {"request": "iteration-2"}

        self.platform.development.propose = update
        self.start()
        current = self.drain()
        self.assertEqual(current["workflow"]["status"], "completed", current.get("validation_error"))
        self.assertEqual(calls, ["two"])
        stage = current["workflow"]["stages"][1]["receipt"]["repositories"][0]
        self.assertEqual(stage["iteration_source"], old["key"])
        self.assertTrue(current["tasks"][0]["reused"])
        self.assertNotIn("request", stage)
        self.assertEqual(stage["check"]["returncode"], 0)
        self.assertNotEqual(current["commit_group"], old["commit_group"])
        self.assertEqual(current["tasks"][0]["change"]["commit"], old["tasks"][0]["change"]["commit"])
        self.assertNotEqual(current["tasks"][1]["change"]["commit"], old["tasks"][1]["change"]["commit"])
        self.assertNotEqual(current["tasks"][0]["change"]["candidate_ref"], old["tasks"][0]["change"]["candidate_ref"])
        self.assertEqual([len(r) for r in self.forge.pulls.values()], [2, 2])
        self.assertTrue(current["release_evidence"]["passed"])
        for role in ("integration_review", "integration_validation"):
            self.assertEqual(current[role]["group"], current["commit_group"]["id"])
        release = self.op("deploy_test", run=self.run)
        for _ in range(4):
            self.platform.test_deployments.tick()
        deployed = self.deployment_status(release)
        self.assertEqual(deployed["status"], "rolled_back", deployed.get("error"))
        self.assertEqual(deployed["rollback"]["target"], first["id"])
        self.assertEqual(set(deployed["artifact_reuse"]), {"one"})
        updated = self.platform.view(self.owner)["runs"][self.run]["release_evidence"]["iteration"]
        by_name = {r["repo"]: r for r in updated["repositories"]}
        self.assertEqual(by_name["one"]["reused_from"], first["id"])
        self.assertEqual(by_name["one"]["sha256"], deployed["artifact_reuse"]["one"]["sha256"])
        self.assertIsNone(by_name["two"]["reused_from"])

    def test_affected_upstream_forces_downstream_retest_and_prevents_unverified_reuse(self):
        old, _ = self.first()
        new = self.revise(old, "one")
        plan = new["release_evidence"].get("iteration")
        self.assertIsNotNone(plan)
        self.assertEqual([r["action"] for r in plan["repositories"]], ["change", "retest"])
        with self.assertRaises(PlatformError):
            self.start()

    def test_changed_file_scope_and_lost_healthy_pointer_block_reuse_before_any_writes(self):
        old, _ = self.first()
        self.revise(old)
        with self.assertRaises(PlatformError):
            self.start(source_paths="one:other.py\ntwo:check.py")
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            env = state["test_environments"][self.project]
            source = env["releases"][env["healthy"]]
            archived = source.pop("remote_evidence")
            self.platform.store.save(db, self.owner.workspace, state)
        with self.assertRaises(PlatformError):
            self.start()
        with self.platform.store.transaction() as db:
            source["remote_evidence"] = archived
            env["healthy"] = None
            self.platform.store.save(db, self.owner.workspace, state)
        with self.assertRaises(PlatformError):
            self.start()
        self.assertEqual([len(r) for r in self.forge.pulls.values()], [1, 1])

    def test_schema_result_cannot_disagree_across_roles_or_hide_a_break(self):
        old, _ = self.first()
        schema = {"path": "openapi.json", "checked": 2, "passed": True, "issues": []}
        for role in ("integration_review", "integration_validation"):
            old[role]["contracts"][0]["schema"] = deepcopy(schema)
        with self.platform.store.transaction(write=False) as db:
            stored = self.platform.store.load(db, self.owner.workspace)["runs"][old["key"]]
        for role in ("integration_review", "integration_validation"):
            stored[role]["contracts"] = old[role]["contracts"]
        self.assertTrue(release_evidence.eligible(stored))
        for invalid in (dict(checked=3), dict(checked=True), dict(passed=False), dict(issues=["id"])):
            candidate = deepcopy(stored)
            candidate["integration_review"]["contracts"][0]["schema"].update(invalid)
            self.assertFalse(release_evidence.eligible(candidate))

    def test_frozen_reuse_checks_initiator_and_cannot_publish_a_replacement_sha(self):
        old, _ = self.first()
        self.revise(old)
        self.start()
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            run["workflow"]["development"].pop("remote_pr", None)
            self.assertTrue(workflow.remote_authorized(db, state, run))
            with patch.object(workflow.access, "execution_allowed", return_value=False):
                self.assertFalse(workflow.remote_authorized(db, state, run))
            plan = run["iteration_plan"]
            self.assertTrue(release_evidence.matches_reuse(plan, old["commit_group"]["commits"]))
            wrong = deepcopy(old["commit_group"]["commits"])
            next(r for r in wrong if r["repo"] == "one")["commit"] = "b" * 40
            self.assertFalse(release_evidence.matches_reuse(plan, wrong))

        execute = self.platform.development.execute
        def replace_sha(*args, **kwargs):
            outcome = execute(*args, **kwargs)
            outcome["repositories"][0]["commit"] = "b" * 40
            return outcome

        with patch.object(self.platform.development, "execute", side_effect=replace_sha):
            current = self.drain()
        self.assertEqual(current["workflow"]["status"], "blocked")
        self.assertIn("复用", current["workflow"]["stages"][1]["detail"])
        self.assertEqual([len(r) for r in self.forge.pulls.values()], [1, 1])
