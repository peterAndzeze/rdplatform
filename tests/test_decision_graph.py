"""Rule changes use the same scope as role reviews. No client supplies graph edges."""
import json
from unittest import TestCase
from unittest.mock import patch

from rdplatform import decision_graph, team_evidence
from rdplatform.domain import PlatformError
from tests import test_product_teams as rig

SOURCE = """# 业务规则
## 验收标准
- AC-01 预约到店的保留时限为24小时。到店仓 order 的 service.py 中 keep，间隔为24小时时应返回1。
- AC-02 到店仓 order 的 service.py 中 keep，间隔为37小时时应返回0。
- AC-03 库存仓 stock 的 service.py 中 keep，件数为2时应返回2。"""


class GraphTests(TestCase):
    setUp = rig.ProductTeamTests.setUp
    do = rig.ProductTeamTests.do
    team = rig.ProductTeamTests.team
    project = rig.ProductTeamTests.project
    grant = rig.ProductTeamTests.grant
    preview = rig.ProductTeamTests.preview
    form = rig.ProductTeamTests.form

    def scenario(self):
        self.key = self.project(self.team()["id"])
        self.roles = team_evidence.ROLES
        self.grant(self.writer)
        self.grant(self.reader, test=False)

        def add(title, project, text=SOURCE):
            rid = self.do("create_requirement", title=title, project=project, source=text)["id"]
            self.do("confirm", requirement=rid, version=1)
            return rid

        self.peer = add("自助预约", self.key)
        add("其他需求", self.key, SOURCE.replace("预约到店", "到店取货"))
        add("隔离资料", self.project(name="酒店"))
        rid = add("前台办理", self.key)
        self.base = dict(requirement=rid, version=1)
        self.assertFalse(self.preview().get("impact"))
        self.do("revise", requirement=rid, source=SOURCE.replace("为24小时。", "为36小时。"))
        self.base["version"] = 2
        self.do("confirm", **self.base)

    def test_graph_is_project_and_environment_scoped(self):
        self.scenario()
        item, = self.preview()["impact"]["changes"]
        self.assertEqual((item["before"], item["value"]), ("24小时", "36小时"))
        self.assertEqual([p["requirement"] for p in item["related"]], [self.peer])
        self.assertEqual(item["criteria"], ["AC-01", "AC-02"])
        self.assertFalse(self.preview(self.reader).get("impact"))
        self.assertFalse(item["code"])
        self.assertEqual([r["role"] for r in self.preview()["impact"]["roles"]], list(
            r["id"] for r in self.roles))
        self.assertFalse(self.preview()["impact"]["feedback"]["reusable"])

    def test_revision_requires_review_and_rejects_an_old_form(self):
        self.scenario()
        form = self.form(0)
        with self.assertRaises(PlatformError):
            self.do("save_team_output", **form)
        self.do("save_team_output", **form, reviewed=True)
        with self.assertRaises(PlatformError):
            self.do("save_team_output", **form, reviewed=True)
        form = self.form(1, self.writer)
        form["fields"]["rules"] = "预约到店的保留时限为24小时。"
        with self.assertRaises(PlatformError):
            self.do("save_team_output", self.writer, **form, reviewed=True)
        form["fields"]["rules"] = "预约到店的保留时限为36小时。"
        updated = self.do("save_team_output", self.writer, **form, reviewed=True)
        self.assertEqual([r["status"] for r in updated["impact"]["roles"]][:2], ["reviewed"]*2)
        self.assertNotIn("membership_revision", str(updated["stages"]))
        self.grant(self.writer, test=False)
        self.grant(self.writer)
        self.assertNotEqual(self.preview()["impact"]["roles"][1]["status"], "reviewed")

    def test_method_location_requires_unique_executable_definition(self):
        code = b'# def keep(n):\n\ndef keep(n):\n    return 1\n'
        self.assertEqual(decision_graph.locations(code), {"keep": 3})
        self.assertNotIn("keep", decision_graph.locations(code + code))
        self.assertEqual(decision_graph.locations(b'broken:'), {})
        self.assertEqual(decision_graph.locations(b'\xff'), {})
        self.assertEqual(decision_graph.locations(b'class A:\n def keep(self): pass'), {})

    def test_review_reminders_are_visible_only_to_authorized_colleagues(self):
        self.scenario()
        notices = self.app.view(self.writer)["product_teams"][0]["reviews"]
        self.assertEqual({r["role"] for r in notices if r["requirement"] == self.base["requirement"]},
                         {"intake", "product", "engineering", "qa"})
        self.assertFalse(self.app.view(self.reader)["product_teams"][0]["reviews"])
        self.do("save_team_output", **self.form(0), reviewed=True)
        self.assertNotIn("intake", {r["role"] for r in self.app.view(self.owner)["product_teams"][0]["reviews"]})

    def test_repair_learning_requires_a_matching_failed_to_fixed_receipt(self):
        failed = dict(group="A", commits=["old"], plan_sha256="plan", script_sha256="test", passed=False,
                      results=[dict(repo="shop", id="AC-01", passed=False), dict(repo="pay", id="AC-02", passed=False)])
        fixed = dict(group="B", commits=["new"], plan_sha256="plan", script_sha256="test", passed=True,
                     results=[dict(repo="shop", id="AC-01", passed=True), dict(repo="pay", id="AC-02", passed=True)])
        step = dict(prior_group=dict(id="A", commits=["old"]), fixed_group=dict(id="B", commits=["new"]), status="passed")
        for receipt in (failed, fixed):
            receipt["digest"] = decision_graph.business_gates._digest(receipt)
        run = dict(workflow=dict(repairs=[step]), business_receipts=[failed,fixed])
        changed = dict(cases=[dict(id="AC-01", repo="shop", method="keep", status="passed")])
        self.assertEqual(decision_graph.regressions(run, changed), [
            dict(id="AC-01", repo="shop", method="keep", failed_group="A", group="B")])
        step["fixed_group"]["id"] = "other"
        self.assertFalse(decision_graph.regressions(run, changed))
        step["fixed_group"]["id"] = "B"
        failed["results"][0]["id"] = "AC-02"
        self.assertFalse(decision_graph.regressions(run, changed))

    def test_impact_draft_keeps_fixed_fields_and_does_not_expand_the_repair(self):
        self.scenario()
        rig.ProductTeamTests.authorize_team(self)
        stage = self.preview()["stages"][0]

        def reply(model, request, *, authorize, timeout):
            with authorize():
                content = json.loads(request["messages"][-1]["content"])
                self.assertEqual(content["decision_impact"]["changes"][0]["criteria"], ["AC-01", "AC-02"])
                self.assertNotIn("stock", json.dumps(content))
                self.assertNotIn("AC-03", json.dumps(content))
                self.assertEqual(request["response_format"]["json_schema"]["schema"]["required"], ["questions"])
                self.assertEqual(model["id"], "local-qwen")
                return {"choices": [{"message": {"content": '{"questions":"已核对 AC-01 数量边界。"}'},
                                     "finish_reason": "stop"}]}

        with patch("rdplatform.model_transport.chat", side_effect=reply):
            result = self.do("draft_team_output", **self.base, role="intake", token=stage["token"])
        for field in ("scope", "changes"):
            self.assertEqual(result["fields"][field], stage["suggestions"][field])
        self.assertIn("AC-01", result["fields"]["questions"])
        self.assertEqual(self.preview()["stages"][0]["revision"], 0)

    def test_learning_requires_a_discriminating_case_on_the_actual_method(self):
        change = dict(key="policy-hour", code=[dict(repo="shop", method="keep")],
                      cases=[dict(status="passed")], criteria=["AC-01"], before="24小时", value="36小时")
        case = dict(id="AC-01", repo="shop", function="keep", args=[36])
        self.assertTrue(decision_graph._learnable(change, [case]))
        for sample in ([24], [49], [True], [], [0, 36], ["36"]):
            self.assertFalse(decision_graph._learnable(change, [dict(case, args=sample)]))
        self.assertFalse(decision_graph._learnable(change, [dict(case, repo="other")]))
        self.assertFalse(decision_graph._learnable(dict(change, value="36天"), [case]))
        self.assertFalse(decision_graph._learnable(dict(change, cases=[dict(status="failed")]), [case]))

    def test_replacing_a_signature_cannot_revive_an_old_job(self):
        self.scenario()
        rid = self.base["requirement"]
        for i in range(4):
            form = self.form(i, self.writer)
            if i == 1:
                form["fields"]["rules"] = "预约到店的保留时限为36小时。"
            self.do("save_team_output", self.writer, **form, reviewed=True)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            stamps = state["impact_reviews"][rid + "/2"]
            state["impact_bindings"] = {"test": dict(plan="hash", anchors=[dict(repo="order", commit="old")],
                                                     reviews=dict(stamps))}
            run = dict(key="test", requirement=rid, version=2, business_policy=dict(plan_sha256="hash"),
                       tasks=[dict(repo="order", base="old")], workflow=dict(status="running"))
            self.assertTrue(decision_graph.authorized(db, state, run))
            run["tasks"][0]["base"] = "different"
            self.assertFalse(decision_graph.authorized(db, state, run))
            run["tasks"][0]["base"] = "old"
            original = state["impact_bindings"]["test"]["reviews"]
            original["qa"] = dict(stamps["qa"], digest="previous-signature")
            self.assertFalse(decision_graph.authorized(db, state, run))
            run["workflow"]["status"] = "completed"
            self.assertTrue(decision_graph.authorized(db, state, run))
            original["qa"]["authority"] = dict(original["qa"]["authority"], generation=-1)
            self.assertFalse(decision_graph.authorized(db, state, run))

    def test_known_fact_in_a_draft_does_not_reopen_it_or_hide_a_real_question(self):
        from rdplatform import team_drafting
        impact = dict(changes=[dict(subject="预约到店", topic="保留时限", condition="", value="36小时")])
        for text in ("预约到店的保留时限是否已更新为36小时？", "预约到店的保留时限是否为36小时？"):
            fields = dict(questions=text)
            team_drafting._review_note(fields, impact)
            self.assertEqual(fields["questions"], "本版原文已明确预约到店的保留时限为36小时。")
        for text in ("预约到店的保留时限是否已更新为36小时？超时如何处理？", "非会员预约到店的保留时限是否为36小时？"):
            fields = dict(questions=text)
            team_drafting._review_note(fields, impact)
            self.assertEqual(fields["questions"], text)
