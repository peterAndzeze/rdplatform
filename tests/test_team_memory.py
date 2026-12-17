"""Team memory follows revisions, authority and causal direction, including across restart."""
import json
import unittest
from unittest.mock import patch

from rdplatform.coordination import commit_group
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform
from tests import test_product_teams as fixtures


class TeamMemoryTests(unittest.TestCase):
    setUp = fixtures.ProductTeamTests.setUp
    do = fixtures.ProductTeamTests.do
    team = fixtures.ProductTeamTests.team
    project = fixtures.ProductTeamTests.project
    grant = fixtures.ProductTeamTests.grant
    open_case = fixtures.ProductTeamTests.open_case
    preview = fixtures.ProductTeamTests.preview
    form = fixtures.ProductTeamTests.form
    authorize_team = fixtures.ProductTeamTests.authorize_team
    request = fixtures.ProductTeamTests.request

    def share(self, *indexes, **options):
        for index in indexes:
            payload = self.form(index)
            if index == 1:
                payload["fields"].update(rules="按未取货数量释放库存", decisions="以首次受理时间为准")
            board = self.do("save_team_output", **payload, **options)
        return board

    def another(self, title="部分取消再次申请", project=None):
        row = self.do("create_requirement", title=title, project=project or self.key,
                      source="首次部分取消后允许再次提交。\nAC-02 不超过剩余数量。")
        self.base = dict(requirement=row["id"], version=1)
        return self.base

    def test_only_shared_safe_material_is_indexed_and_history_survives_a_reopen(self):
        self.open_case()
        self.do("save_team_output", **self.form(0, status="draft"))
        self.assertEqual(self.preview()["memory"]["items"], [])
        board = self.share(0, 1)
        self.assertEqual(len(board["memory"]["items"]), 2)
        p = self.form(1)
        p["fields"].update(decisions="新的产品取舍", rules="token=never-send")
        self.do("save_team_output", **p)
        self.app = Platform(self.path, tracked_repos={})
        memory = self.preview(self.reader)["memory"]
        self.assertNotIn("never-send", str(memory))
        products = [x for x in memory["items"] if x["role"] == "product"]
        self.assertEqual({(x["revision"], x["current"]) for x in products}, {(1, False), (2, True)})
        self.assertIn("按未取货数量释放库存", str(products))
        self.assertIn("新的产品取舍", str(products))

    def test_new_version_refs_previous_valid_shared_output_without_copying_status(self):
        self.open_case()
        self.share(0, 1, 2, 3)
        self.do("confirm", **self.base)
        self.do("revise", requirement=self.base["requirement"], source="AC-02 门店订单部分取消支持返券")
        self.base["version"] = 2
        board = self.preview()
        self.assertEqual([s["status"] for s in board["stages"]], ["empty"] * 4)
        self.assertEqual([x["role"] for x in board["stages"][0]["references"]], ["intake"])
        refs = board["stages"][1]["references"]
        self.assertIn("以首次受理时间为准", str(refs))
        self.assertTrue(all(x["version"] == 1 and not x["current"] for x in refs))
        self.assertNotIn("以首次受理时间为准", str(board["stages"][1]["suggestions"]))
        saved = self.share(0, 1)["stages"][1]["history"][0]
        self.assertEqual({x["digest"] for x in saved["references"]}, {x["digest"] for x in refs})
        self.assertNotIn("fields", str(saved["references"]))

    def test_changed_rule_invalidates_pinned_downstream_only_and_review_is_mandatory(self):
        self.open_case()
        origin = self.base
        self.share(0, 1, 2, 3)
        target = self.another()
        self.share(0, 1, 2, 3)
        old = self.form(1)
        self.base = origin
        self.assertFalse(self.preview()["stages"][1]["references"])
        changed = self.form(1)
        changed["fields"]["rules"] = "仅拣货前释放库存"
        self.do("save_team_output", **changed)
        self.base = target
        self.app = Platform(self.path, tracked_repos={})
        board = self.preview()
        self.assertEqual([x["status"] for x in board["stages"]], ["shared", "stale", "stale", "stale"])
        notices = [n for n in self.app.view(self.owner)["product_teams"][0]["reviews"]
                   if n["requirement"] == target["requirement"]]
        self.assertEqual([n["role"] for n in notices], ["product", "engineering", "qa"])
        self.assertIn("仅拣货前释放库存", str(board["stages"][1]["references"]))
        self.assertIn("产品规格", board["stages"][1]["review_reason"])
        for bad in (old | {"reviewed": True}, self.form(1), self.form(1) | {"reviewed": 1},
                    self.form(1) | {"references": []}):
            with self.assertRaises(PlatformError):
                self.do("save_team_output", **bad)
        saved = self.share(1, reviewed=True)
        self.assertTrue(saved["stages"][1]["history"][-1]["reviewed"])
        for i in (2, 3):
            self.share(i, reviewed=True)
        self.assertFalse([n for n in self.preview()["memory"]["reviews"] if n["requirement"] == target["requirement"]])

    def test_unrelated_project_unauthorized_role_and_unrelated_title_never_feed_a_draft(self):
        self.open_case()
        self.share(0, 1, 2, 3)
        pid = self.app.view(self.owner)["product_teams"][0]["id"]
        second = self.project(pid, "供应商")
        self.another(project=second)
        p = self.form(0)
        p["fields"]["scope"] = "供应商范围"
        self.do("save_team_output", **p)
        self.another("楼宇巡检")
        board = self.preview()
        self.assertIn("供应商范围", str(board["memory"]))
        self.assertFalse(board["stages"][3]["references"])
        self.another()
        self.assertNotIn("供应商范围", str(self.preview()["stages"]))
        self.grant(self.reader, test=False)
        limited = self.preview(self.reader)
        self.assertNotIn("供应商范围", str(limited))
        self.assertEqual({x["role"] for x in limited["memory"]["items"]}, {"intake", "product"})
        self.assertFalse(limited["stages"][2]["references"])
        self.grant(self.reader, ("order",))
        with self.assertRaises(PlatformError):
            self.preview(self.reader)

    def test_archive_tracks_fail_then_repair_and_never_trusts_free_text_or_changed_script(self):
        self.open_case()
        self.share(0, 1, 2, 3)
        rid = self.base["requirement"]
        key = rid.lower() + "-v1"
        tasks = [dict(repo=name, base="a" * 40, change={"commit": value * 40})
                 for name, value in (("order", "b"), ("stock", "c"))]
        group = commit_group("unit-team", key, tasks)
        receipt = dict(group=group["id"], commits=group["commits"], script_sha256="d"*64, passed=True,
                       returncode=0, output="do-not-copy-logs")
        run = dict(key=key, requirement=rid, kind="tracked", version=1, tasks=tasks,
                   commit_group=group, integration={"sha256": "d"*64}, integration_review=receipt,
                   integration_validation=dict(receipt, passed=False, returncode=1))
        def put():
            with self.app.store.transaction() as db:
                state = self.app.store.load(db, "unit-team")
                state["runs"][key] = run
                self.app.store.save(db, "unit-team", state)

        def receipts():
            return [x for x in self.preview()["memory"]["items"] if x["kind"] == "receipt"]

        self.assertEqual(receipts(), [])
        put()
        put()
        self.assertEqual(len(receipts()), 2)
        self.assertIn("测试联调失败", str(receipts()))
        run["integration_validation"] = receipt
        put()
        self.assertEqual(len(receipts()), 3)
        self.assertNotIn("do-not-copy-logs", str(receipts()))
        self.assertIn("测试联调通过", str([x for x in receipts() if x["current"]]))
        self.another()
        stage = self.preview()["stages"][3]
        self.assertIn(group["id"], str(stage["references"]))
        self.assertFalse(stage["suggestions"]["checks"])
        self.assertNotIn("测试联调失败", str(stage["references"]))
        self.share(0, 1, 2, 3)
        run["integration"]["sha256"] = "e"*64
        put()
        self.assertFalse(any(x["current"] for x in receipts()))
        self.assertNotIn(group["id"], str(self.preview()["stages"][3]["references"]))
        self.assertEqual(self.preview()["stages"][3]["status"], "stale")

    def test_model_gets_only_prior_scoped_history_and_changed_input_rejects_reply(self):
        self.open_case()
        self.authorize_team()
        origin = self.base
        self.share(0, 1, 2, 3)
        target = self.another()
        self.share(0)
        def reply(model, request, *, authorize, timeout):
            with authorize():
                history = json.loads(request["messages"][1]["content"])["history"]
                self.assertIn("以首次受理时间为准", str(history))
                self.assertNotIn("验证回执", str(history))
            self.base = origin
            self.do("save_team_output", **self.form(1))
            self.base = target
            return {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            with self.assertRaises(PlatformError) as conflict:
                self.do("draft_team_output", **self.request(1))
        self.assertEqual(conflict.exception.status, 409)
        self.assertFalse(self.preview()["stages"][1]["history"])

    def test_reviewed_rules_appear_without_retyping_product_output_and_dismissal_retires_them(self):
        self.open_case()
        self.do("confirm", **self.base)
        sheet = self.do("preview_requirement_design", **self.base)
        item = next(t for t in sheet["items"] if t["kind"] == "rule")
        saved = self.do("review_requirement_item", **self.base, item=item["id"], decision="adopted",
                        expected_revision=sheet["revision"], repos=["stock"], note="按取消行释放")
        library = self.preview()["memory"]["items"]
        self.assertEqual(len(library), 1)
        self.assertEqual(library[0]["kind"], "decision")
        self.assertIn("按取消行释放", str(library[0]["fields"]))
        self.do("review_requirement_item", **self.base, item=item["id"], decision="dismissed",
                expected_revision=saved["revision"], note="改由另一需求处理")
        self.assertFalse(any(x["current"] for x in self.preview()["memory"]["items"]))
        self.another()
        self.assertNotIn("按取消行释放", str(self.preview()["stages"]))

    def test_existing_single_repo_checks_surface_before_first_post_upgrade_write(self):
        self.open_case()
        rid = self.base["requirement"]
        key = rid.lower() + "-v1"
        task = dict(repo="stock", base="a"*40, change={"commit": "b"*40})
        run = dict(key=key, requirement=rid, kind="tracked", version=1, tasks=[task],
                   validation=[dict(repo="stock", commit="b"*40, passed=True, returncode=0, output="raw-log")])
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, "unit-team")
            state["runs"][key] = run
            db.execute("UPDATE workspace SET state=? WHERE id=?", (json.dumps(state), "unit-team"))
        board = self.preview()
        items = board["memory"]["items"]
        self.assertEqual(len(items), 1)
        self.assertIn("stock 仓库检查通过", str(items))
        self.assertNotIn("联调通过", str(items))
        self.assertNotIn("raw-log", str(items))
        self.share(0)
        stored = next(x for x in self.preview()["memory"]["items"] if x["kind"] == "receipt")
        self.assertEqual(stored["digest"], items[0]["digest"])
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, "unit-team")
            state["runs"][key]["validation"][0]["commit"] = "c"*40
            self.app.store.save(db, "unit-team", state)
        self.assertFalse(any(x["kind"] == "receipt" and x["current"] for x in self.preview()["memory"]["items"]))

    def test_large_history_keeps_whole_decisions_and_never_crowds_out_the_current_source(self):
        self.open_case()
        self.authorize_team()
        self.share(0)
        p = self.form(1)
        p["fields"].update(rules="旧"*2000, decisions="保留本条已共享决策", acceptance="验"*2000)
        self.do("save_team_output", **p)
        self.another()
        p = self.form(0)
        p["fields"].update(scope="今"*1600, questions="本"*1500, changes="新"*1400)
        self.do("save_team_output", **p)
        def reply(model, request, *, authorize, timeout):
            with authorize():
                body = request["messages"][1]["content"]
                self.assertLessEqual(len(body.encode()), 24000)
                self.assertIn("保留本条已共享决策", body)
                self.assertIn("新"*1400, body)
                self.assertIn("首次部分取消后允许再次提交", body)
                # Either include a complete field or omit it; never cut off a possible exception.
                self.assertIn(body.count("旧"), (0, 2000))
                self.assertFalse("旧"*2000 in body and "验"*2000 in body)
            keys = request["response_format"]["json_schema"]["schema"]["required"]
            return {"choices": [{"finish_reason": "stop", "message": {"content":
                    json.dumps({k:"只按当前剩余数量受理" for k in keys})}}]}
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            self.do("draft_team_output", **self.request(1))

    def test_stale_review_cannot_be_bypassed_by_saving_a_draft_before_sharing(self):
        self.open_case()
        origin = self.base
        self.share(0, 1)
        target = self.another()
        self.share(0, 1)
        self.base = origin
        self.do("save_team_output", **self.form(1))
        self.base = target
        self.do("save_team_output", **self.form(1, status="draft"))
        with self.assertRaises(PlatformError):
            self.share(1)
        self.assertTrue(self.share(1, reviewed=True)["stages"][1]["history"][-1]["reviewed"])

    def test_workspace_change_signal_tracks_visible_shared_records_only(self):
        self.open_case()
        self.grant(self.reader, test=False)
        def signal(who):
            return self.app.view(who)["product_teams"][0]["memory_revision"]
        before = signal(self.reader)
        self.do("save_team_output", **self.form(0, status="draft"))
        self.assertEqual(signal(self.reader), before)
        self.share(0, 1)
        visible = signal(self.reader)
        self.assertNotEqual(visible, before)
        full = signal(self.owner)
        self.share(2, 3)
        self.assertEqual(signal(self.reader), visible)
        self.assertNotEqual(signal(self.owner), full)

    def test_engineering_history_requires_environment_authority_for_both_agents(self):
        self.open_case()
        self.authorize_team()
        self.share(0, 1)
        p = self.form(2)
        p["fields"]["compatibility"] = "测试隔离范围标记"
        self.do("save_team_output", **p)
        self.another()
        self.share(0, 1)
        dev = next(r["id"] for r in self.app.view(self.owner)["access"]["employees"] if r["role"] == "研发")
        self.do("set_access_grant", project=self.key, kind="employee", subject=dev,
                repos=["order","stock"], environments={})
        def reply(model, request, *, authorize, timeout):
            with authorize():
                body = request["messages"][1]["content"]
                self.assertNotIn("测试隔离范围标记", body)
                self.assertIn("按未取货数量释放库存", body)
            keys = request["response_format"]["json_schema"]["schema"]["required"]
            return {"choices": [{"finish_reason": "stop", "message": {"content":
                    json.dumps({k:"按订单取消数量更新库存" for k in keys})}}]}
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            self.do("draft_team_output", **self.request(2))

    def test_unversioned_skill_references_are_not_product_knowledge(self):
        self.open_case()
        self.share(0)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, "unit-team")
            state["requirements"]["REQ-SOURCE"] = {"id": "REQ-SOURCE", "project": self.key}
            state["runs"]["req-source-v1"] = {"key": "req-source-v1", "requirement": "REQ-SOURCE", "tasks": []}
            self.app.store.save(db, "unit-team", state)
        board = self.preview()
        self.assertEqual([item["requirement"] for item in board["memory"]["items"]], [self.base["requirement"]])
        self.assertNotIn("REQ-SOURCE", str(board))
