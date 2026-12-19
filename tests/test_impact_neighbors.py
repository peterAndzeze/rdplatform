"""A product can reveal related work only under the intersection of current grants."""
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

from rdplatform import access, document_review, impact_neighbors, impact_rules, rule_code, team_evidence
from rdplatform.domain import Actor, PlatformError
from tests import test_product_teams as rig


OLD = """# 业务规则
BR-01 退款时限为14天。
## 验收标准
- AC-04 根据 BR-01 核对第十四天是否可办理。"""
NEW = OLD.replace("14天", "7天").replace("第十四天", "第七天")


class NeighborTests(TestCase):
    do = rig.ProductTeamTests.do
    team = rig.ProductTeamTests.team
    project = rig.ProductTeamTests.project
    grant = rig.ProductTeamTests.grant
    preview = rig.ProductTeamTests.preview
    form = rig.ProductTeamTests.form

    def setUp(self):
        rig.ProductTeamTests.setUp(self)
        self.roles = team_evidence.ROLES
        self.product = self.team()["id"]
        self.origin = self.project(self.product)
        self.target = self.project(self.product, "售后")
        self.source = self.add(self.origin, "订单取消")
        self.do("revise", requirement=self.source, source=NEW)
        self.base = dict(requirement=self.source, version=2)
        self.do("confirm", **self.base)
        self.peer = self.add(self.target, "到店退款")
        for self.key in (self.origin, self.target):
            self.grant(self.writer)

    def add(self, project, title, text=OLD):
        req = self.do("create_requirement", title=title, project=project, source=text)["id"]
        self.do("confirm", requirement=req, version=1)
        return req

    def select(self, actor=None, *, modify=None, conflicts=None):
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            if modify:
                modify(db, state)
            req = state["requirements"][self.source]
            revisions = req["revisions"]
            changes = impact_rules.changes(revisions[0]["source"], revisions[1]["source"])
            rows, pins = impact_neighbors.related(db, state, actor or self.writer, req, changes, conflicts=conflicts)
            return rows["refund"], pins

    def test_same_product_prior_value_condition_and_projection_only(self):
        self.add(self.target, "退款新规", NEW)
        self.add(self.target, "促销退款", OLD.replace("BR-01 退款", "BR-01 在促销时，退款"))
        self.add(self.target, "退款惯例", OLD.replace("退款时限为14天", "退款时限沿用原规则"))
        self.add(self.target, "冲突", OLD + "\n# 附则\n退款期限为6天。")
        self.add(self.target, "密码：禁止传播")
        self.add(self.project(name="其他产品"), "同规则其他产品")
        local = self.add(self.origin, "同项目引用", OLD.replace("退款时限为14天", "退款时限沿用原规则"))
        rows, _ = self.select(self.owner)
        self.assertEqual(rows[0], dict(requirement=self.peer, version=1, title="到店退款", line=2,
                                       project=self.target, project_name="售后", cross_project=True,
                                       criteria=["AC-04"], code=[], condition=""))
        self.assertEqual([r["requirement"] for r in rows], [self.peer, local])
        self.assertFalse(rows[1]["cross_project"])

    def test_both_projects_need_every_repository_and_test_read(self):
        for self.key in (self.target, self.origin):
            for kwargs in (dict(repos=["order"]), dict(test=False)):
                self.grant(self.writer, **kwargs)
                self.assertFalse(self.select()[0])
                self.grant(self.writer)
                self.assertEqual(len(self.select()[0]), 1)
        self.assertFalse(self.select(Actor("管理员", "other", "owner"))[0])
        for hidden in (self.target, self.origin):
            with patch.object(document_review, "visible_requirement",
                              side_effect=lambda state, actor, req: req["project"] != hidden):
                self.assertFalse(self.select()[0])

    def test_latest_revision_confirmed_and_uncontested(self):
        self.assertFalse(self.select(conflicts={(self.peer, 1): [dict(ambiguous=True)]})[0])
        self.do("revise", requirement=self.peer, source=OLD.replace("14天", "十四日"))
        self.assertFalse(self.select()[0])
        self.do("confirm", requirement=self.peer, version=2)
        rows, _ = self.select()
        self.assertEqual([(r["version"], r["requirement"]) for r in rows], [(2, self.peer)])

    def test_regrant_invalidates_form_even_if_visible_rows_return(self):
        for self.key in (self.target, self.origin):
            rows, pins = self.select()
            form = self.form(0, self.writer)
            shown, = self.preview(self.writer)["impact"]["changes"]
            self.assertEqual(shown["related"], rows)
            self.do("revoke_access_grant", project=self.key, kind="member", subject=self.writer.identity)
            self.assertFalse(self.select()[0])
            if self.key == self.target:
                self.assertNotIn(self.peer, str(self.preview(self.writer)["impact"]))
            self.grant(self.writer)
            current, fresh = self.select()
            self.assertEqual(rows, current)
            self.assertNotEqual(fresh, pins)
            with self.assertRaisesRegex(PlatformError, "授权已变化"):
                self.do("save_team_output", self.writer, **form, reviewed=True)
        updated = self.do("save_team_output", self.writer, **self.form(0, self.writer), reviewed=True)
        self.assertEqual(updated["stages"][0]["revision"], 1)
        peer = self.do("preview_team_outputs", self.writer, requirement=self.peer, version=1)
        self.assertFalse(any(stage["revision"] for stage in peer["stages"]))

    def test_document_source_deletion_restore_and_digest(self):
        for rid, number, project, text in ((self.peer, 1, self.target, OLD), (self.source, 2, self.origin, NEW)):
            doc = self.do("save_document", title="退款规则", project=project, expected_version=0,
                          blocks=[dict(type="paragraph", text=text)])
            # Bind a real document to this isolated, read-only workspace snapshot.
            link = dict(document=doc["id"], version=doc["version"], requirement=rid, number=number,
                        source_sha256=sha256(text.encode()).hexdigest())

            def bind(db, state):
                state.setdefault("document_links", {})[f"{rid}/{number}"] = link

            rows, pins = self.select(modify=bind)
            self.assertEqual(len(rows), 1)
            self.do("trash_document", document=doc["id"], proof=self.do("get_document_library")["proof"])
            self.assertFalse(self.select(modify=bind)[0])
            self.do("restore_document", document=doc["id"], proof=self.do("get_document_library")["proof"])
            restored, fresh = self.select(modify=bind)
            self.assertEqual(restored, rows)
            self.assertNotEqual(fresh, pins)
            link["source_sha256"] = "0" * 64
            self.assertFalse(self.select(modify=bind)[0])

    def test_only_trusted_java_paths_and_revision_local_checks(self):
        for person in self.app.view(self.owner)["access"]["employees"]:
            self.do("set_access_grant", project=self.target, kind="employee", subject=person["id"],
                    repos=["order", "stock"], environments={"test": ["read"]})
        location = dict(repo="order", path="src/Refund.java", method="refundDays", line=21, commit="a"*40)

        def evidence(**overrides):
            def bind(db, state):
                key = self.peer.lower() + "-v1"
                run = state["runs"][key] = dict(key=key, kind="tracked", version=1, requirement=self.peer,
                                                tasks=[dict(repo="order", base="a"*40)])
                row = dict(location, kind="refund", chain=[location], original="private")
                record = dict(java=True, status="matched", basis=rule_code._basis(state, run), rows=[row],
                              employees=rule_code._pins(state, run), actor=access.subject(db, state, self.owner, self.target))
                state.setdefault(rule_code.LEDGER, {})[key] = record | overrides
            return self.select(modify=bind, conflicts={})[0][0]["code"]

        self.assertEqual(evidence(), [dict(location, chain=[location], mode="static")])
        for changes in (dict(status="disputed"), dict(status="unknown"), dict(basis="stale"),
                        dict(employees=[]), dict(java=False), dict(limited=True)):
            self.assertFalse(evidence(**changes))
        bad = dict(location, repo="other")
        self.assertFalse(evidence(rows=[dict(bad, kind="refund", chain=[bad])]))

    def test_reverse_links_never_become_decisions_or_edit_rights(self):
        def target():
            return self.do("preview_team_outputs", self.writer, requirement=self.peer, version=1)
        peer = target()
        source, = peer["incoming"]
        self.assertEqual((source["requirement"], source["line"], source["value"]), (self.source, 2, "7天"))
        self.assertEqual(source["target_criteria"], ["AC-04"])
        self.assertFalse(peer.get("impact"))
        self.assertNotIn(self.source, str(peer["stages"]))
        self.assertTrue(all(s["revision"] == 0 for s in peer["stages"]))
        self.key = self.origin
        self.grant(self.writer, test=False)
        self.assertNotIn("incoming", target())
        self.grant(self.writer)
        self.assertEqual(target()["incoming"], [source])
        self.do("revise", requirement=self.source, source=OLD)
        self.assertNotIn("incoming", target())
