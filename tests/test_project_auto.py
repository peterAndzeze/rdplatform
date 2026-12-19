"""Delegation requires two real scoped decisions, never a browser-supplied patch or pass."""
from unittest import TestCase

from rdplatform import decision_graph, project_repair, rule_code
from rdplatform.domain import PlatformError
from tests import test_project_repair as fixture

AUTO = "automate_project_repair"


class Coordination(TestCase):
    do = fixture.RepairTests.do
    team = fixture.RepairTests.team
    project = fixture.RepairTests.project
    form = fixture.RepairTests.form
    preview = fixture.RepairTests.preview
    configure = fixture.RepairTests.configure
    grant = fixture.RepairTests.grant
    card = fixture.RepairTests.card
    act = fixture.RepairTests.act
    start = fixture.RepairTests.start
    check = fixture.RepairTests.check

    def setUp(self):
        fixture.RepairTests.setUp(self)

    def prepare(self, project, title, ac):
        base = fixture.RepairTests.prepare(self, project, title, ac)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][base["requirement"].lower()+"-v2"]
            run["requirement_design"] = dict(status="approved", sha256="c"*64, clauses=[dict(text=fixture.NEW.replace("AC-04", ac),repos=["order"])], tasks=[dict(repo="order", baseline="b"*40, requires=[])])
            basis = rule_code._basis(state, run)
            state[rule_code.LEDGER][run["key"]]["basis"] = basis
            state[decision_graph.BINDINGS][run["key"]]["basis"] = basis
            self.app.store.save(db, self.owner.workspace, state)
        for i in (2,3):
            self.do("save_team_output", **self.form(i), reviewed=True)
        return base

    def register(self):
        self.assertTrue(hasattr(self.app, "project_coordinator"), "no automatic worker")
        self.app.project_coordinator.register(self.owner.workspace, self.origin, self.target,
                                              lambda _: self.fail("must not probe without two approved candidates"))

    def test_neither_manual_approval_nor_single_delegation_starts_work(self):
        self.start()
        self.assertNotIn(AUTO, self.card(self.left)["actions"])
        self.register()
        card = self.card(self.left)
        self.assertIn(AUTO, card["actions"])
        self.assertEqual(card["automation"]["plans"]["target"],
                         [dict(repo="order", paths=["Order.java"], requires=[])])
        self.act(AUTO, self.left, card=card)
        pending = self.card(self.right)
        self.assertEqual(pending["automation"]["approved"], dict(source=True, target=False))
        self.assertEqual(pending["automation"]["phase"], "authorizing")
        self.assertNotIn(AUTO, self.card(self.right, self.writer)["actions"])
        self.assertFalse(self.app.project_coordinator.tick())
        with self.assertRaises(PlatformError):
            self.act(AUTO, self.left, card=card)
        with self.assertRaises(PlatformError):
            self.do(AUTO, **self.right, id=pending["id"], token=pending["token"], paths=["Other.java"])
        with self.assertRaisesRegex(PlatformError, "自动计划"):
            self.do("start_workflow", run=card["source"]["run"])
        self.assertFalse(any(r.get("workflow") for r in self.app.view(self.owner)["runs"].values()))

    def test_revoke_and_regrant_invalidates_pending_plan(self):
        self.register()
        self.start()
        self.act(AUTO, self.left)
        target = self.card(self.right)
        self.grant(False)
        self.grant()
        with self.assertRaises(PlatformError):
            self.act(AUTO, self.right, card=target)
        self.assertEqual(self.card(self.left)["automation"]["phase"], "stale")
        self.check(False)
        self.assertFalse(self.app.project_coordinator.tick())

    def test_unavailable_repository_rolls_back_both_dispatches(self):
        self.register()
        self.start()
        self.act(AUTO, self.left)
        with self.assertRaises(PlatformError):
            self.act(AUTO, self.right)
        self.assertEqual(self.card(self.left)["automation"]["approved"], dict(source=True, target=False))
        self.assertFalse(any(r.get("workflow") for r in self.app.view(self.owner)["runs"].values()))

    def seed_checked_pair(self, probe):
        """Isolate the coordinator from Git workers which have already checked both candidates."""
        from rdplatform import access
        self.app.project_coordinator.register(self.owner.workspace, self.origin, self.target, probe)
        self.start()
        self.act(AUTO, self.left)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            pair, = state[project_repair.LEDGER].values()
            auto = pair["automation"]
            for i,s in enumerate(("source", "target")):
                part = pair[s]
                run = state["runs"][part["run"]]
                a = access.subject(db,state,self.owner,part["project"])
                auto["owners"][s] = a
                auto["pins"][s] = project_repair._pin(db,state,self.owner,part)
                decision_graph.require_reviews(db,state,self.owner,run)
                developer = access.require_employee_role(state,"业务系统开发",part["project"])
                run.update(status="tracked_verified", workflow=dict(status="completed", started_by=self.owner.identity,
                           initiator=a, committer=dict(id=developer["id"],kind="employee",generation=access.grant_generation(
                               state,part["project"],"employee",developer["id"])), stages=[],history=[],round=1,
                           development=dict(paths=["Order.java"],model=dict(id="local-qwen",transport="managed-qwen"))))
                commit = "cd"[i]*40
                run["tasks"][0]["change"] = dict(commit=commit, files=["Order.java"],file_count=1)
                run["validation"] = [dict(repo="order",commit=commit,passed=True,returncode=0)]
            auto["phase"]="running"
            self.assertTrue(project_repair._valid(db,state,pair))
            self.app.store.save(db,self.owner.workspace,state)
        return self.app.project_coordinator

    def sample(self, t, values=(1,1)):
        return [dict(id="limit",source_ac="AC-04",target_ac="AC-21",inputs=[7],actual=list(values),
                     trace="c"*32,nonce=t["nonce"])]

    def test_trial_runs_once_and_cannot_replace_final_role_approvals(self):
        calls=[]
        def probe(t):
            calls.append(t["nonce"])
            self.assertFalse(self.app.project_coordinator.tick())
            return self.sample(t)
        worker=self.seed_checked_pair(probe)
        self.assertTrue(worker.tick())
        self.assertFalse(worker.tick())
        self.assertEqual(len(calls),1)
        card=self.card(self.left)
        self.assertEqual(card["automation"]["phase"],"review")
        self.assertTrue(card["automation"]["trials"][0]["passed"])
        self.assertEqual(card["receipts"],[])
        self.assertNotIn(project_repair.VERIFY, card["actions"])
        self.assertEqual(self.card(self.right,self.writer)["automation"]["trials"],[])
        self.check(True)

    def test_revoke_during_measurement_discards_late_result(self):
        def probe(t):
            self.grant(False)
            self.grant()
            return self.sample(t)
        worker=self.seed_checked_pair(probe)
        self.assertTrue(worker.tick())
        self.assertFalse(worker.tick())
        self.assertEqual(self.card(self.left)["automation"]["trials"],[])
        self.check(False)

    def test_ambiguous_failure_is_archived_without_any_repair(self):
        worker=self.seed_checked_pair(lambda t:self.sample(t,(0,0)))
        self.assertTrue(worker.tick())
        self.assertFalse(worker.tick())
        auto=self.card(self.left)["automation"]
        self.assertEqual(auto["phase"],"blocked")
        self.assertFalse(auto["trials"][0]["passed"])
        self.assertFalse(auto["repair_side"])
        self.check(True)

    def test_invalid_observations_are_not_actionable_or_retried(self):
        worker=self.seed_checked_pair(lambda t:[dict(self.sample(t)[0],passed=True)])
        self.assertTrue(worker.tick())
        self.assertFalse(worker.tick())
        auto=self.card(self.left)["automation"]
        self.assertEqual(auto["phase"],"blocked")
        self.assertFalse(auto["trials"])
        self.check(True)

    def test_startup_adapter_is_pinned_and_replacing_it_cannot_revive_an_old_approval(self):
        import json
        from pathlib import Path
        from hashlib import sha256
        from rdplatform import project_auto
        self.assertTrue(hasattr(project_auto.Coordinator, "configure"))
        script = Path(self.path)/"measure.py"
        script.write_text('import json, sys, os\nassert "HOME" in os.environ\nprint(json.dumps([json.load(sys.stdin)["attempt"]]))\n')
        cfg = dict(workspace=self.owner.workspace, source_project=self.origin, target_project=self.target,
                   script=str(script), sha256=sha256(script.read_bytes()).hexdigest())
        worker = self.app.project_coordinator
        worker.configure(json.dumps([cfg]))
        self.start()
        self.act(AUTO,self.left)
        worker.configure(json.dumps([cfg]))
        self.assertEqual(self.card(self.left)["automation"]["phase"], "authorizing")
        script.write_text("raise RuntimeError()")
        with self.assertRaises(ValueError):
            worker.configure(json.dumps([cfg]))
        runner = next(iter(worker.runners.values()))[2]
        self.assertEqual(runner(dict(attempt=2)), [2])
        worker.configure("[]")
        self.check(False)
        script.write_text('import json, sys, os\nassert "HOME" in os.environ\nprint(json.dumps([json.load(sys.stdin)["attempt"]]))\n')
        worker.configure(json.dumps([cfg]))
        self.assertEqual(self.card(self.left)["automation"]["phase"], "stale")
        self.check(False)

    def test_paused_client_cannot_claim_or_consume_a_trial(self):
        from rdplatform import dispatch_maintenance
        worker = self.seed_checked_pair(self.sample)
        with self.app.store.transaction() as db:
            dispatch_maintenance.configure(db, 2)
            db.execute("UPDATE local_dispatch_clients SET paused=1 WHERE id='local-worker-1'")
        self.assertFalse(worker.tick(client_id="local-worker-1"))
        self.assertEqual(self.card(self.left)["automation"]["trials"],[])
        self.assertTrue(worker.tick(client_id="local-worker-2"))

    def test_code_check_failure_is_visible_as_blocked_not_forever_running(self):
        worker = self.seed_checked_pair(self.sample)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            pair, = state[project_repair.LEDGER].values()
            state["runs"][pair["source"]["run"]]["workflow"]["status"] = "blocked"
            self.app.store.save(db, self.owner.workspace, state)
        self.assertFalse(worker.tick())
        card = self.card(self.left)
        self.assertEqual(card["automation"]["phase"], "blocked")
        self.assertTrue(card["automation"]["reason"])
        self.assertFalse(card["receipts"])

    def test_expired_measurement_lease_recovers_once_then_stops(self):
        worker = self.seed_checked_pair(self.sample)
        for _ in range(2):
            self.assertIsNotNone(worker._claim())
            self.assertFalse(worker.tick())
            with self.app.store.transaction() as db:
                state = self.app.store.load(db, self.owner.workspace)
                pair, = state[project_repair.LEDGER].values()
                pair["automation"]["until"] = 0
                self.app.store.save(db, self.owner.workspace, state)
        worker.tick()
        auto = self.card(self.left)["automation"]
        self.assertEqual(auto["phase"],"blocked")
        self.assertFalse(auto["trials"])

    def test_lease_takeover_cannot_apply_a_late_success(self):
        def probe(ticket):
            with self.app.store.transaction() as db:
                state = self.app.store.load(db, self.owner.workspace)
                pair, = state[project_repair.LEDGER].values()
                pair["automation"]["until"] = 0
                self.app.store.save(db, self.owner.workspace, state)
            self.assertIsNotNone(self.app.project_coordinator._claim())
            return self.sample(ticket)
        worker = self.seed_checked_pair(probe)
        self.assertTrue(worker.tick())
        self.assertFalse(self.card(self.left)["automation"]["trials"])
