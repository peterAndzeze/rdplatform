"""Business boundaries, retries and isolation for a single failed RPC component."""

import json
import unittest
from dataclasses import asdict
from types import SimpleNamespace
from contextlib import nullcontext
from unittest.mock import patch

from rdplatform import access, development, manual_completion, models, project_repair, team_memory, workflow
from rdplatform.domain import PlatformError
from tests import test_project_auto as rig


JAVA = """final class Grace {
    static int limit() { return 4; }
    static boolean visible(int age) {
        return age >= 0 && age < limit();
    }
}
"""
MODEL = dict(id=models.QWEN_ID, provider="local", base_url="http://127.0.0.1:12345/v1",
             model=models.QWEN_MODEL, runtime="managed-qwen", runtime_dir="/tmp/qwen-test",
             workspaces=["lab"], label="Qwen")
FAILURE = dict(failure_kind="project_rpc", suite="project-rpc/v1", group="CG-"+"1"*64,
               commits=[{"repo":"grace", "base":"a"*40, "commit":"b"*40}],
               digest="a"*64, repo="grace", path="Grace.java", criterion="AC-63",
               examples=[dict(inputs=[day], expected=want, actual=got)
                         for day,want,got in ((3,1,1),(4,1,0),(5,0,0),(-1,0,0))])


class ProposalTests(unittest.TestCase):
    def proposal(self, operator, *, source=JAVA, failure=FAILURE, model=MODEL):
        reply = dict(id="request-1", choices=[dict(finish_reason="stop",
                           message=dict(content=json.dumps(dict(operator=operator))))])
        with patch("rdplatform.model_transport.chat", return_value=reply) as chat:
            edits, info = workflow.project_patch.propose(model, failure, source, nullcontext)
        self.assertEqual(info["request"], "request-1")
        self.assertIs(chat.call_args.kwargs["authorize"], nullcontext)
        payload = json.loads(chat.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(payload["receipt_sha256"], failure["digest"])
        self.assertEqual(payload["failed_commit"], "b"*40)
        self.assertEqual(payload["criterion"], "AC-63")
        self.assertEqual(payload["examples"], failure["examples"])
        self.assertNotIn("replacement", payload)
        edit, = edits["edits"]
        self.assertEqual(edit["path"], "Grace.java")
        return source.replace(edit["old"], edit["new"])

    def test_only_comparison_token_changes_in_either_direction(self):
        inclusive = JAVA.replace("< limit", "<= limit")
        self.assertEqual(self.proposal("inclusive_upper_bound"), inclusive)
        narrow = dict(FAILURE, examples=[dict(inputs=[day], expected=want, actual=got)
                        for day,want,got in ((3,1,1),(4,0,1),(5,0,0))])
        self.assertEqual(self.proposal("strict_upper_bound", source=inclusive, failure=narrow), JAVA)

    def test_wrong_scope_noop_unrelated_or_ambiguous_predicate_never_produces_patch(self):
        for op, opts in [
            ("strict_upper_bound", {}), ("==", {}), ("<= 0 || true", {}),
            ("inclusive_upper_bound", dict(source=JAVA*2)),
            ("inclusive_upper_bound", dict(source=JAVA.replace(">= 0", ">= 5"))),
            ("inclusive_upper_bound", dict(source=JAVA.replace("return 4", "return 8"))),
            ("inclusive_upper_bound", dict(model=dict(MODEL, provider="chat", base_url="https://invalid.example"))),
            ("inclusive_upper_bound", dict(failure=dict(FAILURE, examples=[dict(inputs=[4], expected=True, actual=0)]))),
            ("inclusive_upper_bound", dict(failure=dict(FAILURE, examples=[dict(inputs=[3], expected=0, actual=1)]))),
        ]:
            with self.subTest(op=op, opts=opts), self.assertRaises(PlatformError):
                self.proposal(op, **opts)

    def test_coordinator_can_claim_work_before_dispatch_without_holding_claim_lock(self):
        dispatch = workflow.Dispatcher(None, None, None)
        class Coordinator:
            def tick(self):
                return not dispatch._claim_lock.locked()
        self.assertIsNone(dispatch.coordinator)
        dispatch.coordinator = Coordinator()
        self.assertTrue(dispatch.tick())

    def test_processing_client_identity_is_supplied_for_pause_check(self):
        dispatch = workflow.Dispatcher(None, None, None)
        seen = []

        class Coordinator:
            def tick(self, *, client_id=None):
                seen.append(client_id)
                return True

        dispatch.coordinator = Coordinator()
        self.assertTrue(dispatch.tick(client=SimpleNamespace(identifier="native-2")))
        self.assertEqual(seen, ["native-2"])


class DispatchTests(unittest.TestCase):
    def setUp(self):
        team = self.team = rig.Coordination()
        self.addCleanup(team.doCleanups)
        team.setUp()
        team.cases = [dict(id=f"probe{i}", source_ac="AC-04", target_ac="AC-21",
                           inputs=row["inputs"], expected=[row["expected"]]*2)
                      for i, row in enumerate(FAILURE["examples"])]
        team.configure()
        team.seed_checked_pair(lambda _: self.fail("no automatic execution inside fixture"))
        db = self.db = self.enterContext(team.app.store.transaction(write=False))
        state = self.state = team.app.store.load(db, team.owner.workspace)
        run = self.run_record = state["runs"][team.right["requirement"].lower()+"-v2"]
        task, = run["tasks"]
        task["change"] = dict(repo="order", base=task["base"], commit="c"*40, files=["Order.java"],
                              file_count=1, candidate_ref="refs/ai-rd/"+state["workspace"]+"/"+run["key"]+"/"+"c"*40)
        run.update(id="test-run", validation=[dict(repo="order", commit="c"*40, passed=True, returncode=0)],
                   code_revision=1, status="tracked_verified")
        definition = [dict(id=k, role=role, title=title) for k,role,title in workflow.STAGES]
        employee = access.require_employee_role(state, "业务系统开发", team.target,
                                                repos=["order"], write_repos=["order"])
        flow = run["workflow"] = dict(
            definition=definition, round=1, history=[], status="completed", code_revision=1,
            stages=[dict(row, status="completed") for row in definition],
            started_by=team.owner.identity, initiator=access.subject(db, state, team.owner, team.target),
            committer=dict(id=employee["id"], kind="employee",
                           generation=access.grant_generation(state, team.target, "employee", employee["id"])),
            development=dict(model=development.model_descriptor(MODEL), paths=["Order.java"]))
        flow["stages"][1]["assignee"] = employee
        self.flow = flow
        self.group = manual_completion._registered_group(state, run)
        self.failure = dict(FAILURE, group=self.group["id"], commits=self.group["commits"], repo="order",
                            path="Order.java", criterion="AC-21", returncode=1, script_sha256=team_memory.digest(team.cases))
        self.pair, = state[project_repair.LEDGER].values()
        self.auto = self.pair["automation"]
        groups = {s:manual_completion._registered_group(state, state["runs"][self.pair[s]["run"]])["id"]
                  for s in project_repair.SIDES}
        rows = [dict(c, actual=[obs["expected"], obs["actual"]], passed=obs["expected"] == obs["actual"])
                for c, obs in zip(team.cases, FAILURE["examples"])]
        result = dict(digest=self.failure["digest"], results=rows, passed=False)
        trial = dict(groups=groups, result=result, digest=team_memory.digest([groups, result]))
        self.auto.update(phase="probing", trials=[trial])
        self.assertTrue(workflow.remote_authorized(db, state, run))

    def queue(self, **overrides):
        result = workflow.project_patch.queue(self.db, self.state, self.run_record, dict(self.failure, **overrides))
        self.auto.update(phase="repairing", repair_side="target")
        return result

    def test_queue_once_and_block_stale_group_or_manual_retry(self):
        self.assertTrue(self.queue())
        self.assertEqual(self.flow["round"], 2)
        self.assertIsNone(self.run_record["validation"])
        repair, = self.flow["repairs"]
        self.assertEqual(repair["prior_group"], self.group)
        self.assertTrue(workflow._repair_authorized(self.db, self.state, self.run_record, repair))
        with self.assertRaises(PlatformError):
            self.queue()
        self.run_record["tasks"][0]["change"]["commit"] = "f"*40
        self.assertFalse(workflow._repair_authorized(self.db, self.state, self.run_record, repair))
        self.flow["status"] = "blocked"
        self.flow["stages"][1]["status"] = "failed"
        repair.update(status="failed", retryable=True)
        with self.assertRaises(PlatformError):
            workflow.retry(self.run_record, self.state, self.team.owner)

    def test_wrong_authorization_receipt_scope_or_model_cannot_start(self):
        for change in [dict(repo="other"), dict(path="Other.java"), dict(criterion="AC-04"),
                       dict(group=FAILURE["group"]), dict(commits=FAILURE["commits"]),
                       dict(returncode=0), dict(digest=""), dict(examples=[]), dict(notes="unscoped"),
                       dict(digest="b"*64), dict(script_sha256="f"*64)]:
            with self.subTest(change=change), self.assertRaises(PlatformError):
                self.queue(**change)
        self.flow["development"]["model"]["destination"] = "external"
        with self.assertRaises(PlatformError):
            self.queue()
        self.flow["development"]["model"]["destination"] = "local"
        self.flow["committer"]["generation"] += 1
        with self.assertRaises(PlatformError):
            self.queue()
        self.assertNotIn("repairs", self.flow)

    def test_cross_service_lease_routes_to_repair_with_previous_commit(self):
        self.queue()
        self.run_record["requirement_design"].update(compatibility="", clauses=[])
        self.run_record["requirement_design"]["tasks"][0]["items"] = []
        stage = self.flow["stages"][1]
        stage["assignee"] = self.flow["history"][0]["stages"][1]["assignee"]
        job = workflow.Dispatcher._lease(self.state, self.run_record, stage)
        self.assertEqual(job.snapshot["repair"]["failure"]["digest"], "a"*64)
        self.assertEqual(job.snapshot["repair"]["prior_group"], self.group)
        self.assertNotIn("authorization", job.snapshot["repair"])
        self.assertTrue(workflow.project_patch.is_rpc(job.snapshot["repair"]))
        child_job = workflow.StageJob(**json.loads(json.dumps(asdict(job))))
        child_state = json.loads(json.dumps(self.state))
        child_run = workflow.Dispatcher._leased_run(child_state, child_job)
        self.assertIsNotNone(child_run)
        self.assertTrue(workflow._repair_authorized(self.db, child_state, child_run, child_run["workflow"]["repairs"][0]))
        with self.assertRaises(PlatformError):
            workflow.project_patch.execute(self.team.app.development, job.workspace, job.snapshot,
                                           (), lambda: False, nullcontext)


    def test_peer_group_trial_and_active_lease_cannot_be_swapped(self):
        self.queue()
        repair, = self.flow["repairs"]
        self.run_record["requirement_design"].update(compatibility="", clauses=[])
        self.run_record["requirement_design"]["tasks"][0]["items"] = []
        stage = self.flow["stages"][1]
        stage["assignee"] = self.flow["history"][0]["stages"][1]["assignee"]
        job = workflow.Dispatcher._lease(self.state, self.run_record, stage)
        self.assertIs(workflow.Dispatcher._leased_run(self.state, job), self.run_record)
        job.snapshot["repair"]["failure"]["digest"] = "b"*64
        self.assertIsNone(workflow.Dispatcher._leased_run(self.state, job))
        peer = self.state["runs"][self.pair["source"]["run"]]
        peer["tasks"][0]["change"]["commit"] = "e"*40
        self.assertFalse(workflow._repair_authorized(self.db, self.state, self.run_record, repair))
        peer["tasks"][0]["change"]["commit"] = "c"*40
        self.auto["trials"][0]["result"]["passed"] = True
        self.assertFalse(workflow._repair_authorized(self.db, self.state, self.run_record, repair))

    def test_missing_plan_cannot_be_substituted_by_manual_pair(self):
        self.pair.pop("automation")
        with self.assertRaises(PlatformError):
            self.queue()
