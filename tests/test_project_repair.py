"""A signed link coordinates two deliveries without combining their authority."""
from unittest import TestCase, skipUnless

from rdplatform import (access, decision_graph, project_probe, project_repair as repairs,
                        release_access, rule_code, rule_java, team_evidence)
from rdplatform.domain import PlatformError
from tests import test_product_teams as rig
from tests.test_impact_neighbors import OLD, NEW


class SingleServiceTests(TestCase):
    @skipUnless(rule_java.java_command(), "requires JDK 17+")
    def test_only_explicit_single_repository_scope_traces_direct_local_policy(self):
        source = """public final class Reminders {
    public static int cancel() { return refundDays(); }
    static int refundDays() { return 14; }
}"""
        file = dict(path="Reminders.java", repo="reminders", source=source, commit="a"*40)
        expected = {"refund": "7"}
        self.assertTrue(rule_java.inspect([file], expected)["limited"])
        result = rule_java.inspect([file], expected, single_repo=True)
        self.assertFalse(result["limited"], result)
        leaf, = result["rows"]
        self.assertEqual([h["line"] for h in leaf["chain"]], [2,3])
        self.assertEqual(leaf["method"], "Reminders.refundDays")
        self.assertTrue(rule_java.inspect([dict(file, source=source.replace("return refundDays()", "return 7"))],
                                          expected, single_repo=True)["limited"])


class RepairTests(TestCase):
    do = rig.ProductTeamTests.do
    team = rig.ProductTeamTests.team
    project = rig.ProductTeamTests.project
    form = rig.ProductTeamTests.form
    preview = rig.ProductTeamTests.preview

    def setUp(self):
        rig.ProductTeamTests.setUp(self)
        self.roles = team_evidence.ROLES
        team = self.team()["id"]
        self.origin, self.target = self.project(team), self.project(team, "提醒")
        self.employees = self.do("configure_employees")
        self.left = self.prepare(self.origin, "订单售后", "AC-04")
        self.right = self.prepare(self.target, "提醒触发", "AC-21")
        self.cases = [dict(id="limit", source_ac="AC-04", target_ac="AC-21", inputs=[7], expected=[1,1])]
        self.grant()
        self.configure()

    def configure(self):
        project_probe.configure(self.app.store.path.parent, self.owner.workspace, self.origin, self.target, self.cases)

    def grant(self, write=True):
        self.do("set_access_grant", project=self.target, kind="member", subject=self.writer.identity,
                repos=["order", "stock"], write_repos=["order"] if write else [], environments={"test":["read","test"]})

    def prepare(self, project, title, ac):
        for person in self.employees:
            self.do("set_access_grant", project=project, kind="employee", subject=access.employee_id(person),
                    repos=["order", "stock"], write_repos=["order"] if person["role"] == "业务系统开发" else [],
                    environments={"test":["read","test"]})
        rid = self.do("create_requirement", project=project, title=title, source=OLD.replace("AC-04", ac))["id"]
        self.do("confirm", requirement=rid, version=1)
        self.do("revise", requirement=rid, source=NEW.replace("AC-04", ac))
        self.base = dict(requirement=rid, version=2)
        self.do("confirm", **self.base)
        # Isolate graph authorization from the compiler; no model, test result or group is assumed.
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            key = rid.lower()+"-v2"
            task = dict(repo="order", base="b"*40)
            run = state["runs"][key] = dict(key=key, version=2, requirement=rid, tasks=[task],
                                             status="tracked_ready", kind="tracked")
            basis = rule_code._basis(state, run)
            location = dict(repo="order", commit=task["base"], method="Order.refundDays", line=2, path="Order.java")
            state.setdefault(rule_code.LEDGER, {})[key] = dict(
                status="repair", java=True, rows=[dict(location, chain=[location], kind="refund")],
                employees=rule_code._pins(state, run), basis=basis, findings=[location], expected={"refund":"7"},
                actor=access.subject(db, state, self.owner, project))
            state.setdefault(decision_graph.BINDINGS, {})[key] = dict(kind="java", basis=basis, keys=["refund"])
            self.app.store.save(db, self.owner.workspace, state)
        for index in range(4):
            form = self.form(index)
            if index == 1:
                form["fields"]["rules"] = "BR-01 退款时限为7天。"
            self.do("save_team_output", **form, reviewed=True)
        return self.base

    def card(self, base, actor=None):
        row, = self.do("preview_team_outputs", actor, **base)["repairs"]
        return row

    def act(self, action, base, actor=None, card=None):
        row = card or self.card(base, actor)
        return self.do(action, actor, **base, id=row["id"], token=row["token"])

    def start(self):
        self.act(repairs.INVITE, self.left)
        self.act(repairs.ACCEPT, self.right, self.writer)

    def check(self, expected):
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            for run in state["runs"].values():
                self.assertEqual(repairs.authorized(db, state, run), expected)
                self.assertFalse(repairs.completion_allowed(db, state, run))

    def test_each_endpoint_must_authorize_and_cannot_accept_the_other_form(self):
        left = self.card(self.left)
        self.assertEqual(left["actions"], [repairs.INVITE])
        self.assertEqual(left["target"]["criteria"], ["AC-21"])
        self.act(repairs.INVITE, self.left)
        with self.assertRaises(PlatformError):
            self.act(repairs.INVITE, self.left, card=left)
        with self.assertRaises(PlatformError):
            self.act(repairs.ACCEPT, self.left)
        with self.assertRaisesRegex(PlatformError, "独立授权"):
            self.do("start_workflow", run=left["source"]["run"])
        right = self.card(self.right, self.writer)
        self.assertIn(repairs.ACCEPT, right["actions"])
        team, = self.app.view(self.writer)["product_teams"]
        self.assertIn("协同修复待本项目确认授权", str(team["reviews"]))
        self.assertNotIn(self.left["requirement"], str(team["reviews"]))
        self.assertIsNone(right["source"])
        self.assertNotIn(self.left["requirement"], str(right))
        with self.assertRaises(PlatformError):
            self.do(repairs.ACCEPT, self.writer, **self.right, id=right["id"], token=right["token"], passed=True)
        accepted = self.act(repairs.ACCEPT, self.right, self.writer, right)
        self.assertEqual(accepted["repairs"][0]["status"], "active")
        self.check(True)
        with self.assertRaises(PlatformError):
            self.act(repairs.ACCEPT, self.right, self.writer, right)
        with self.assertRaises(PlatformError):
            self.act(repairs.VERIFY, self.right, self.writer)

    def test_regrant_does_not_revive_either_execution(self):
        self.start()
        self.grant(False)
        self.check(False)
        self.grant(True)
        self.check(False)
        self.assertEqual(self.card(self.left)["status"], "stale")
        with self.assertRaises(PlatformError):
            self.do("start_workflow", run=self.card(self.left)["source"]["run"])

    def test_collector_rotation_and_old_invitation_are_not_reusable(self):
        self.act(repairs.INVITE, self.left)
        old = self.card(self.right, self.writer)
        self.act(repairs.CANCEL, self.right, self.writer)
        self.act(repairs.INVITE, self.left)
        with self.assertRaises(PlatformError):
            self.act(repairs.ACCEPT, self.right, self.writer, old)
        self.act(repairs.ACCEPT, self.right, self.writer)
        self.check(True)
        self.configure()
        self.check(False)

    def test_editor_without_write_can_neither_accept_nor_read_the_source(self):
        self.grant(False)
        self.act(repairs.INVITE, self.left)
        row = self.card(self.right, self.writer)
        self.assertFalse(row["actions"])
        self.assertIsNone(row["source"])
        with self.assertRaises(PlatformError):
            self.act(repairs.ACCEPT, self.right, self.writer)
        with self.assertRaises(PlatformError):
            self.card(self.left, self.writer)

    def test_other_project_employee_or_operator_revocation_stops_active_work(self):
        self.start()
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            a,b = state["runs"].values()
            decision_graph.require_reviews(db, state, self.owner, b)
            b["workflow"] = dict(status="active", started_by="former")
            self.assertFalse(release_access.delivery_authorized(db, state, a))
        developer = next(e for e in self.employees if e["role"] == "业务系统开发")
        self.do("revoke_access_grant", project=self.target, kind="employee", subject=access.employee_id(developer))
        self.check(False)

    def test_existing_scope_cannot_be_changed_to_manually_supplied_code(self):
        self.start()
        key = self.card(self.left)["source"]["run"]
        with self.assertRaisesRegex(PlatformError, "联调"):
            self.do("start_workflow", run=key, deploy_to_test=True)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            with self.assertRaisesRegex(PlatformError, "联调"):
                release_access.require_test(db, state, state["runs"][key])
        with self.assertRaisesRegex(PlatformError, "本机 Qwen"):
            self.do("tracked_commit", run=key, repo="order", commit="a"*40)
        with self.assertRaisesRegex(PlatformError, "本机 Qwen"):
            self.do("switch_development_model", run=key, model="other")

    def test_no_environment_approval_does_not_bypass_project_gate(self):
        self.start()
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = next(iter(state["runs"].values()))
            decision_graph.require_reviews(db, state, self.owner, run)
            self.assertTrue(release_access.delivery_authorized(db, state, run))
            self.assertFalse(access.test_approval_required(state, self.origin))
            self.assertFalse(release_access.test_source_authorized(db, state, run, {}))
            with self.assertRaisesRegex(PlatformError, "联调"):
                release_access.request_test(state, run, self.owner, db=db)
            self.assertFalse(release_access._matches({"project_repair_pin":"old"}, {}))
            self.assertFalse(release_access._matches({}, {"project_repair_pin":"new"}))
