"""Exercise real Git objects and Java symbol resolution with isolated reviewers and fixture RPC spans."""
import unittest
from copy import deepcopy

from rdplatform import decision_graph, java_impact, manual_completion, rule_java, team_evidence
from rdplatform.domain import PlatformError
from tests import test_rule_runtime as rpc
from tests import test_product_teams as teams


class LocationTests(unittest.TestCase):
    def test_an_unpinned_caller_invalidates_the_route_and_private_data_never_escapes(self):
        commits = {"order": "b"*40, "stock": "a"*40}
        hops = rpc.capture(dict(commits=commits))["coupon"]["chain"]
        leaf = dict(hops[-1], chain=hops, kind="coupon", original="hidden", trace="private")
        receipt = dict(java=True, source="capture", rows=[leaf], static=[leaf])
        paths = java_impact.paths(receipt, "coupon", commits)
        self.assertEqual([p["mode"] for p in paths], ["runtime", "static"])
        self.assertEqual(paths[0]["chain"][0]["method"], "Gateway.send")
        for excluded in ("span", "trace", "private", "hidden", "parent", "original"):
            self.assertNotIn(excluded, str(paths))
        for field, value in (("repo", "untracked"), ("line", False), ("commit", "c"*40)):
            forged = deepcopy(receipt)
            forged["rows"][0]["chain"][0][field] = value
            self.assertEqual(java_impact.paths(forged, "coupon", commits), [])
        self.assertFalse(java_impact.paths(receipt, "stock", commits))
        self.assertFalse(java_impact.paths(receipt, "coupon", commits, True))
        self.assertFalse(java_impact.paths(dict(receipt, limited=True), "coupon", commits))

    def test_hidden_or_overruled_fact_is_not_a_change(self):
        old = "# 业务规则\nBR-01 退款时限为14天。\n- AC-01 按 BR-01 核对退款。"
        new = dict(number=2, source=old.replace("14天", "7天"))
        req = dict(revisions=[dict(source=old), new])
        for decision in (None, {"choice": "old"}, {"choice": "new"}):
            changes = decision_graph._adopted(req, new, [dict(lines=[2], decision=decision)])
            self.assertEqual(bool(changes), decision == {"choice": "new"})


@unittest.skipUnless(rule_java.java_command(), "JDK 17+")
class DeliveryTests(unittest.TestCase):
    setUp = rpc.RuntimeReview.setUp
    do = rpc.RuntimeReview.do
    team = rpc.RuntimeReview.team
    grant = rpc.RuntimeReview.grant
    project = rpc.RuntimeReview.project
    authorize_team = rpc.RuntimeReview.authorize_team
    preview = rpc.RuntimeReview.preview
    commit = rpc.RuntimeReview.commit
    start = rpc.RuntimeReview.start
    setup_project = rpc.RuntimeReview.setup_project
    scan = rpc.RuntimeReview.scan
    publish = rpc.RuntimeReview.publish
    form = teams.ProductTeamTests.form

    def change(self):
        self.start()
        self.roles = team_evidence.ROLES
        old = "# 业务规则\nBR-02 券状态以支付回执时间为准。\n# 验收标准\n- AC-02 按 BR-02 核实返券资格。"
        for version, source in ((2, old), (3, old.replace("支付回执", "首次受理"))):
            self.do("revise", requirement=self.base["requirement"], source=source)
            self.base["version"] = version
            self.do("confirm", **self.base)
        self.run = self.do("start_delivery", **self.base)["key"]
        view = self.preview()
        self.assertTrue(view["impact"]["java"])
        self.assertEqual(view["impact"]["changes"][0]["cases"][0]["status"], "linked")
        self.ticket = view["implementation"]["runtime"]["challenge"]
        self.args = dict(**self.base, token=view["implementation"]["token"])

    def share(self, index):
        form = self.form(index)
        if index == 1:
            form["fields"]["rules"] = "BR-02 券状态以首次受理时间为准。"
        self.do("save_team_output", **form, reviewed=True)

    def test_static_green_does_not_close_runtime_or_case_review(self):
        self.change()
        with self.assertRaises(PlatformError):
            self.do("tracked_commit", run=self.run, repo="order", commit="1"*40)
        self.publish()
        disputed = self.scan()
        change, = self.preview()["impact"]["changes"]
        self.assertEqual([p["method"] for p in change["code"]], ["Effective.returnCoupon", "Coupons.returnCoupon"])
        self.assertEqual(change["cases"][0]["line"], 4)
        self.assertFalse(change["corrections"])
        self.assertNotIn("paidAt <", str(change))
        self.do("resolve_runtime_rule", **self.base, token=disputed["token"], reason="按受理时间修复")
        with self.assertRaisesRegex(PlatformError, "复核"):
            self.do("tracked_commit", run=self.run, repo="order", commit="1"*40)
        for index in range(4):
            self.share(index)
        for repo, source in (("order", rpc.GATE+"\n"), ("stock", rpc.COUPON.replace("paidAt <", "acceptedAt <"))):
            self.do("tracked_commit", run=self.run, repo=repo, commit=self.commit(repo, source))
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            self.assertTrue(decision_graph.authorized(db, state, run))
            group = manual_completion._registered_group(state, run)
            check = dict(group=group["id"], commits=group["commits"], script_sha256="1"*64, passed=True, returncode=0)
            run.update(commit_group=group, integration=dict(sha256="1"*64),
                       integration_review=check, integration_validation=dict(check))
            self.app.store.save(db, self.owner.workspace, state)
        board = self.preview()
        self.ticket = board["implementation"]["runtime"]["challenge"]
        self.publish(rpc.capture(self.ticket, True))
        self.do("retest_rule_code", **self.base, token=board["implementation"]["token"])
        review = self.preview()["impact"]
        self.assertTrue(review["feedback"]["verified"])
        self.assertFalse(review["feedback"]["scenario_receipts"])
        self.assertEqual(review["changes"][0]["cases"][0]["status"], "linked")
        self.assertEqual(review["status"], "review")
        self.share(2)
        self.share(3)
        self.assertEqual(self.preview()["impact"]["status"], "verified")
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            self.assertTrue(decision_graph.java_closed(db, state, run))
            run["integration_validation"]["group"] = "another"
            self.assertFalse(decision_graph.java_closed(db, state, run))
        self.runtime.configure(self.data_dir, self.owner.workspace, self.key, rpc.SERVICES)
        graph = self.preview()["impact"]
        self.assertFalse(graph["changes"][0]["code"])
        self.assertFalse(graph["feedback"]["verified"])
