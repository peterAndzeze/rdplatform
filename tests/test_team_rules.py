"""Decisions bind to exact evidence; promotion publishes only an approved target projection."""
import json
import unittest
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests import test_product_teams as fixtures

OLD = "BR-02 券状态以首次受理时间为准。"
NEW = "BR-02 券状态以支付回执时间为准。"


class RuleTests(unittest.TestCase):
    setUp = fixtures.ProductTeamTests.setUp
    def do(self, operation, actor=None, **payload):
        return self.app.apply(actor or self.owner, operation, payload)

    team = fixtures.ProductTeamTests.team
    project = fixtures.ProductTeamTests.project
    grant = fixtures.ProductTeamTests.grant
    preview = fixtures.ProductTeamTests.preview
    form = fixtures.ProductTeamTests.form
    authorize_team = fixtures.ProductTeamTests.authorize_team
    request = fixtures.ProductTeamTests.request

    def create(self, project, title, text):
        req = self.do("create_requirement", project=project, title=title, source=text)
        self.base = dict(requirement=req["id"], version=1)
        self.do("confirm", **self.base)
        return self.base

    def share(self, index, actor=None, *, reviewed=False, **fields):
        payload = self.form(index, actor)
        payload["fields"].update(fields)
        return self.do("save_team_output", actor, **payload, reviewed=reviewed)

    def setup_rules(self, old=OLD, new=NEW):
        team = self.team()["id"]
        self.src = self.project(team)
        self.dst = self.project(team, "售后")
        self.outside = self.project(name="外部产品")
        self.recipient = Actor("客服", "unit-team", "editor", "recipient")
        maintenance.register_bootstrap(self.app.store, [self.owner, self.writer, self.reader, self.recipient])
        for self.key in (self.src, self.dst):
            self.grant(self.writer)
        self.grant(self.recipient)
        self.roles = self.app.view(self.owner)["team_roles"]
        self.create(self.src, "私有订单", "# 业务规则\n"+old)
        self.share(0)
        self.share(1, rules=old)
        self.do("revise", requirement=self.base["requirement"], source="# 业务规则\n- "+new)
        self.base["version"] = 2
        self.do("confirm", **self.base)
        self.source = self.base
        self.share(0)

    def change(self, operation, actor=None, **kwargs):
        data = self.preview(actor)["governance"]
        if "promotion" not in kwargs:
            kwargs["conflict"] = data["conflicts"][0]["id"]
        return self.do(operation, actor, **self.base, token=data["token"], **kwargs)

    def decide(self, which="old"):
        return self.change("resolve_team_rule", self.writer, choice=which, reason="仅来源人员可见的裁决理由")

    def propose(self, actor=None):
        self.decide()
        self.share(1, rules=OLD, decisions="尚未披露的内部策略")
        board = self.change("propose_team_rule", actor or self.writer, target=self.dst, keyword="优惠券", scope="门店自提")
        return board["governance"]["promotions"][0]["id"]

    def approve(self):
        pid = self.propose()
        self.change("review_team_rule", promotion=pid, action="approve", note="同意受限复用")
        return pid

    def test_conflict_blocks_unreviewed_output_design_and_delivery_then_replaces_losing_rule(self):
        self.setup_rules()
        board = self.preview()
        c, = board["governance"]["conflicts"]
        self.assertEqual((c["subject"], c["old"], c["new"], c["decision"]), ("BR-02", OLD, NEW, None))
        self.assertFalse(board["stages"][1]["can_draft"])
        with self.assertRaises(PlatformError):
            self.share(1, rules=NEW)
        with self.assertRaisesRegex(PlatformError, "裁决"):
            self.do("start_delivery", **self.base)
        item = self.do("preview_requirement_design", **self.base)["items"][0]
        self.do("review_requirement_item", **self.base, item=item["id"], expected_revision=0, decision="adopted", repos=["order"])
        args = dict(**self.base, expected_revision=1, dependencies="", compatibility="保持幂等", release="人工标记")
        with self.assertRaisesRegex(PlatformError, "裁决"):
            self.do("save_requirement_design", **args)
        board = self.decide()
        self.assertIn(OLD, board["stages"][1]["suggestions"]["rules"])
        with self.assertRaises(PlatformError):
            self.share(1, rules=NEW)
        with self.assertRaises(PlatformError):
            self.share(1, rules=OLD+"\n"+NEW)
        self.share(1, rules=OLD)
        plan = self.do("save_requirement_design", **args)["plan"]
        self.assertIn(OLD, plan["clauses"][0]["text"])
        self.assertNotIn(NEW, str(plan))
        self.assertIn(NEW, self.app.view(self.owner)["requirements"][self.base["requirement"]]["revisions"][-1]["source"])
        self.decide("new")
        with self.assertRaises(PlatformError):
            self.do("approve_requirement_design", **self.base, expected_revision=2, plan_sha256=plan["sha256"])
        result = self.preview()
        self.assertEqual(len(result["governance"]["history"]), 2)
        self.assertEqual(result["stages"][1]["status"], "stale")

    def test_promoted_projection_requires_independent_approval_and_never_leaks_origin(self):
        self.setup_rules()
        pid = self.propose(self.owner)
        with self.assertRaises(PlatformError) as own:
            self.change("review_team_rule", promotion=pid, action="approve", note="不允许自批")
        self.assertEqual(own.exception.status, 403)
        second = Actor("审批人", "unit-team", "owner", "other-owner")
        maintenance.register_bootstrap(self.app.store, [self.owner, self.writer, self.reader, self.recipient, second])
        target = self.create(self.dst, "优惠券查询", "查询时点")
        self.assertNotIn(OLD, str(self.preview(self.recipient)))
        self.base = self.source
        self.change("review_team_rule", second, promotion=pid, action="approve", note="仅限指定目标")
        self.base = target
        board = self.preview(self.recipient)
        ref, = board["stages"][1]["references"]
        self.assertEqual((ref["kind"], ref["fields"]["业务规则"]), ("promotion", OLD))
        for forbidden in (self.src, self.source["requirement"], "私有订单", "内部策略", "裁决理由", NEW):
            self.assertNotIn(forbidden, str(board))
        self.create(self.dst, "短信模板", "发送节日祝福")
        self.assertFalse(self.preview(self.recipient)["stages"][1]["references"])
        self.create(self.outside, "优惠券查询", "会员系统")
        self.assertNotIn(OLD, str(self.preview()))

    def test_target_form_expires_and_review_persists_when_source_shared_again(self):
        self.setup_rules()
        self.approve()
        target = self.create(self.dst, "优惠券查单", "展示券有效期")
        for i in range(4):
            self.share(i, self.recipient)
        old = self.form(1, self.recipient)
        self.base = self.source
        self.share(1, rules=OLD, decisions="修改来源决策")
        self.assertEqual(self.preview()["governance"]["promotions"][0]["status"], "stale")
        self.app = Platform(self.path, tracked_repos={})
        self.base = target
        board = self.preview(self.recipient)
        self.assertEqual([r["role"] for r in board["memory"]["reviews"]], ["product","engineering","qa"])
        self.assertNotIn(OLD, str(board))
        with self.assertRaises(PlatformError):
            self.do("save_team_output", self.recipient, **old)
        with self.assertRaises(PlatformError):
            self.share(1, self.recipient)
        for i in (1,2,3):
            self.share(i, self.recipient, reviewed=True)
        self.assertFalse(self.preview(self.recipient)["memory"]["reviews"])

    def test_withdraw_reject_stale_approval_and_revoked_authority_cannot_reactivate(self):
        self.setup_rules()
        pid = self.propose()
        old = self.preview()["governance"]["token"]
        self.change("review_team_rule", promotion=pid, action="reject", note="适用范围过宽")
        with self.assertRaises(PlatformError):
            self.do("review_team_rule", **self.base, token=old, promotion=pid, action="approve", note="旧表单")
        prop = dict(target=self.dst, keyword="优惠券", scope="仅门店")
        pid = self.change("propose_team_rule", self.writer, **prop)["governance"]["promotions"]
        key = next(p["id"] for p in pid if p["status"] == "pending")
        self.change("review_team_rule", promotion=key, action="approve", note="通过")
        self.change("review_team_rule", promotion=key, action="withdraw", note="停止复用")
        self.assertEqual({p["status"] for p in self.preview()["governance"]["promotions"]}, {"withdrawn","rejected"})
        pub = self.change("propose_team_rule", self.writer, **prop)["governance"]["promotions"]
        latest = next(p["id"] for p in pub if p["status"]=="pending")
        self.do("revoke_access_grant", project=self.dst, kind="member", subject=self.writer.identity)
        self.assertNotIn(self.dst, str(self.preview(self.writer)["governance"]))
        self.grant(self.writer)
        with self.assertRaises(PlatformError):
            self.change("review_team_rule", promotion=latest, action="approve", note="权限变化")

    def test_stale_form_unapproved_target_sensitive_values_and_forged_rule_are_denied(self):
        self.setup_rules()
        snapshot = self.preview(self.writer)["governance"]
        args = dict(**self.base, token=snapshot["token"], conflict=snapshot["conflicts"][0]["id"], choice="new")
        for reason in (" ", "secret=do-not-store"):
            with self.assertRaises(PlatformError):
                self.do("resolve_team_rule", self.writer, **args, reason=reason)
        self.decide()
        with self.assertRaises(PlatformError):
            self.do("resolve_team_rule", self.writer, **args, reason="过期")
        with self.assertRaises(PlatformError):
            self.change("propose_team_rule", self.writer, target=self.dst, keyword="订单", scope="线上")
        self.share(1, rules=OLD)
        for bad in ({"target":self.src}, {"target":self.outside}, {"keyword":" "}, {"scope":"password=x"}, {"rule":"伪造"}):
            with self.assertRaises(PlatformError):
                self.change("propose_team_rule", self.writer, **(dict(target=self.dst, keyword="订单", scope="线上") | bad))

    def test_qwen_uses_ruling_not_abandoned_proposal(self):
        self.setup_rules()
        self.key = self.src
        self.authorize_team()
        self.decide()
        def reply(model, request, *, authorize, timeout):
            with authorize():
                data = request["messages"][1]["content"]
                self.assertNotIn(NEW, data)
                self.assertIn(OLD, data)
            keys = request["response_format"]["json_schema"]["schema"]["required"]
            return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps({k:"受理时间为准" for k in keys})}}]}
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            self.do("draft_team_output", **self.request(1))

    def test_matching_requires_an_explicit_topic_and_ignores_formatting(self):
        self.setup_rules(new="BR-02：券状态以首次受理时间为准！")
        self.assertFalse(self.preview()["governance"]["conflicts"])

    def test_natural_coupon_clock_and_numbered_clause_do_not_require_specific_order_words(self):
        self.setup_rules(old="券状态以首次受理为准，不以重试到达时间改判。",new="优惠券状态以支付回执时间为准。")
        self.assertEqual(len(self.preview()["governance"]["conflicts"]), 1)

    def test_target_disagrees_and_active_grant_loss_invalidates_its_decision(self):
        self.setup_rules()
        self.approve()
        self.create(self.dst, "优惠券查询", "# 业务规则\n"+NEW)
        self.share(0, self.recipient)
        c, = self.preview(self.recipient)["governance"]["conflicts"]
        self.assertEqual((c["origin"], c["old"]), ("已批准的跨项目规则", OLD))
        self.change("resolve_team_rule", self.recipient, choice="new", reason="仅按客服查阅时点解释")
        board = self.share(1, self.recipient, rules=NEW)
        self.assertFalse(board["governance"]["conflicts"][0]["can_propose"])
        self.assertNotIn(OLD, str(board["stages"][1]["references"]))
        self.do("revoke_access_grant", project=self.src, kind="member", subject=self.writer.identity)
        self.key = self.src
        self.grant(self.writer)
        board = self.preview(self.recipient)
        self.assertFalse(board["governance"]["conflicts"])
        self.assertEqual(board["stages"][1]["status"], "stale")
        self.assertFalse(board["stages"][1]["references"])

    def test_two_values_for_one_subject_must_be_clarified_before_deciding(self):
        self.setup_rules(new=NEW+"\n- "+OLD)
        c, = self.preview()["governance"]["conflicts"]
        self.assertFalse(c["can_decide"])
        self.assertTrue(c["ambiguous"])
        with self.assertRaises(PlatformError):
            self.decide()
        with self.assertRaises(PlatformError):
            self.do("start_delivery", **self.base)

    def test_model_never_receives_a_partial_promotion_without_its_scope(self):
        from rdplatform.team_drafting import _with_history
        projection = dict(kind="promotion", role="product", requirement="", version=0, revision=1,
                          label="跨项目规则", id="one", fields={"业务规则": OLD, "适用范围": "限"*500})
        for n in (1, 23000):
            data = json.loads(_with_history({"source": "x"*n}, {"references": [projection]}))
            if n == 1:
                self.assertTrue(data["history"])
            for row in data.get("history", []):
                self.assertEqual(row["fields"], projection["fields"])
