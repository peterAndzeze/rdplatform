"""Project-scoped team readiness and a read-only library independent of the selected requirement."""
import unittest

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from tests import test_product_teams as teams, test_team_rules as rules


class ProductSpaceTests(unittest.TestCase):
    setUp = teams.ProductTeamTests.setUp
    do = teams.ProductTeamTests.do
    team = teams.ProductTeamTests.team
    project = teams.ProductTeamTests.project
    grant = teams.ProductTeamTests.grant
    open_case = teams.ProductTeamTests.open_case
    form = teams.ProductTeamTests.form
    preview = teams.ProductTeamTests.preview

    def current(self, actor=None):
        return self.app.view(actor or self.owner)["product_teams"][0]

    def roster(self, actor=None):
        return {pos["id"]: pos["projects"][self.key] for pos in self.current(actor)["positions"]}

    def assign(self, role, *, repos=("order", "stock"), writes=(), test=()):
        subject = next(p["id"] for p in self.app.view(self.owner)["access"]["employees"] if p["role"] == role)
        self.do("set_access_grant", project=self.key, kind="employee", subject=subject, repos=list(repos),
                write_repos=list(writes), environments={"test": list(test)})
        return subject

    def library(self, actor=None):
        return self.do("read_product_library", actor, product=self.current()["id"], project=self.key)

    def test_empty_registration_has_staff_without_grants_or_fictitious_evidence(self):
        product = self.team()
        positions = product["positions"]
        self.assertEqual([[e["role"] for e in p["employees"]] for p in positions],
                         [["产品"], ["产品"], ["业务系统开发", "研发"], ["测试"]])
        self.assertTrue(all(e["available"] for p in positions for e in p["employees"]))
        self.assertTrue(all(not p["projects"] for p in positions))
        self.key = self.project(product["id"])
        self.assertEqual(self.current()["memory_counts"], {self.key: 0})
        self.assertEqual(self.library(), dict(product=product["id"], project=self.key, items=[]))
        for row in self.roster().values():
            self.assertTrue(row["employees"] and row["blocked"])
            self.assertFalse(row["draft_ready"] or row["execution_ready"])
        self.assertNotIn(self.key, self.app.view(self.owner)["access"]["grants"])

    def test_draft_and_execute_are_distinct_and_checked_per_employee(self):
        self.open_case()
        self.assign("产品")
        self.assign("业务系统开发", writes=("order",))
        self.assign("研发", repos=("stock",))
        self.assign("测试")
        first = self.roster()
        self.assertTrue(first["intake"]["draft_ready"] and first["product"]["execution_ready"])
        self.assertFalse(first["engineering"]["draft_ready"] or first["qa"]["draft_ready"])
        self.assign("研发")
        self.assign("测试", test=("read",))
        for role, reason in (("engineering", "写"), ("qa", "执行")):
            row = self.roster()[role]
            self.assertTrue(row["draft_ready"])
            self.assertFalse(row["execution_ready"])
            self.assertIn(reason, row["blocked"])
        dev = self.assign("业务系统开发", writes=("order", "stock"))
        self.assign("测试", test=("test",))
        for position in self.current()["positions"]:
            self.assertEqual(position["ready"], [self.key])
            row = position["projects"][self.key]
            self.assertTrue(row["draft_ready"] and row["execution_ready"])
            self.assertFalse(row["blocked"])
        self.do("revoke_access_grant", project=self.key, kind="employee", subject=dev)
        self.assertFalse(self.roster()["engineering"]["draft_ready"])
        self.assertFalse(self.current()["positions"][2]["ready"])

    def test_disabled_employee_never_counts_or_discloses_unassigned_staff(self):
        self.open_case()
        employee = self.assign("产品")
        self.assertTrue(self.roster(self.writer)["product"]["draft_ready"])
        self.assertTrue(self.preview(self.writer)["stages"][0]["can_draft"])
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            next(row for row in state["agents"] if row["role"] == "产品")["available"] = False
            self.app.store.save(db, self.owner.workspace, state)
        self.assertFalse(self.preview(self.writer)["stages"][0]["can_draft"])
        disabled = self.roster()["product"]
        self.assertFalse(disabled["draft_ready"] or disabled["employees"][0]["available"])
        self.assertIn("停用", disabled["blocked"])
        self.assertNotIn(employee, str(self.current(self.writer)["positions"]))

    def test_project_withdrawal_removes_roster_and_protected_assignments(self):
        self.open_case()
        self.assign("产品")
        self.assign("测试", test=("test",))
        second = self.project(self.current()["id"], "另一个项目")
        self.do("set_access_grant", project=second, kind="member", subject=self.writer.identity,
                repos=["order", "stock"], environments={"test": ["read"]})
        for p in self.current(self.writer)["positions"]:
            self.assertFalse(p["projects"][second]["employees"])
        self.grant(self.writer, test=False)
        self.assertTrue(self.roster(self.writer)["product"]["employees"])
        for pos in self.current(self.writer)["positions"][2:]:
            row = pos["projects"][self.key]
            self.assertFalse(row["employees"] or pos["employees"] or pos["ready"])
            self.assertIn("环境", row["blocked"])
        self.grant(self.writer, ("order",))
        self.assertNotIn(self.key, str(self.current(self.writer)))

    def test_library_matches_visible_records_and_counts_even_after_changes_in_grants(self):
        self.open_case()
        for role in range(4):
            self.do("save_team_output", **self.form(role))
        second = self.project(self.current()["id"], "另一个项目")
        self.do("create_requirement", project=second, title="不应显示的需求", source="库存预警")
        self.assertEqual(self.current()["memory_counts"], {self.key: 4, second: 0})
        items = self.library()["items"]
        self.assertEqual(items, self.preview()["memory"]["items"])
        self.assertEqual({i["project"] for i in items}, {self.key})
        with self.app.store.transaction(write=False) as db:
            old_session = maintenance.session_actor(db, self.reader)
        self.assertEqual(self.library(old_session)["items"], items)
        self.grant(self.reader, test=False)
        self.assertEqual(self.current(old_session)["memory_counts"], {self.key: 2})
        self.assertEqual({i["role"] for i in self.library(old_session)["items"]}, {"intake", "product"})
        self.grant(self.reader, ("stock",))
        with self.assertRaises(PlatformError):
            self.library(old_session)
        self.do("revoke_access_grant", project=self.key, kind="member", subject=self.reader.identity)
        with self.assertRaises(PlatformError):
            self.library(old_session)
        self.assertEqual(self.app.view(old_session)["product_teams"], [])

    def test_library_refuses_unknown_keys_cross_product_and_cross_space(self):
        self.open_case()
        product = self.current()["id"]
        other = self.project(name="另一业务线")
        for payload in ({}, {"product": product}, {"product": product, "project": other},
                        {"product": [], "project": self.key}, {"product": product, "project": [self.key]},
                        {"product": product, "project": self.key, "role": "owner"}):
            with self.subTest(payload=payload), self.assertRaises(PlatformError):
                self.do("read_product_library", **payload)
        with self.assertRaises(PlatformError):
            self.library(Actor("其他负责人", "other-space", "owner"))


class PublishedLibraryTests(unittest.TestCase):
    setUp = rules.RuleTests.setUp
    team = rules.RuleTests.team
    project = rules.RuleTests.project
    grant = rules.RuleTests.grant
    do = rules.RuleTests.do
    form = rules.RuleTests.form
    preview = rules.RuleTests.preview
    create = rules.RuleTests.create
    share = rules.RuleTests.share
    setup_rules = rules.RuleTests.setup_rules
    change = rules.RuleTests.change
    decide = rules.RuleTests.decide
    propose = rules.RuleTests.propose

    def test_target_without_requirement_sees_only_an_active_approved_projection(self):
        self.setup_rules()
        product = self.preview()["product"]
        args = dict(product=product, project=self.dst)
        pid = self.propose()
        self.assertEqual(self.do("read_product_library", self.recipient, **args)["items"], [])
        self.change("review_team_rule", promotion=pid, action="approve", note="允许目标项目复用")
        result = self.do("read_product_library", self.recipient, **args)
        projected, = result["items"]
        self.assertEqual((projected["kind"], projected["project"]), ("promotion", self.dst))
        self.assertEqual(projected["fields"]["业务规则"], rules.OLD)
        self.assertEqual(self.app.view(self.recipient)["product_teams"][0]["memory_counts"], {self.dst: 1})
        for private in (self.src, self.source["requirement"], "仅来源人员可见", "尚未披露"):
            self.assertNotIn(private, str(result))
        self.assertNotIn(pid, str(self.do("read_product_library", product=product, project=self.src)))
        self.do("revoke_access_grant", project=self.src, kind="member", subject=self.writer.identity)
        self.assertEqual(self.do("read_product_library", self.recipient, **args)["items"], [])
        self.assertEqual(self.app.view(self.recipient)["product_teams"][0]["memory_counts"], {self.dst: 0})
