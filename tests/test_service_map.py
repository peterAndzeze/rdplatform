"""Project boundaries, frozen declarations and human decisions for shared services."""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.workspace_cleanup import cleanup_workspace


class ServiceMapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        root = Path(temp.name).resolve()
        self.owner = Actor("空间管理员", "retail", "owner", "lead")
        self.second = Actor("第二负责人", "retail", "owner", "other-lead")
        self.reader = Actor("门店研发", "retail", "viewer", "reader")
        self.sources = {
            "orders": ("routes.py", '@router.post("/orders/cancel")\ndef cancel():\n    bus.publish("order.cancelled", change)\n'),
            "store": ("api.ts", 'axios.post("/orders/cancel", request);\naxios.get("/orders/cancel");\n'
                                'axios.post("/orders/cancel", retry);\n'),
            "accounts": ("app.py", 'print("accounts")\n'),
            "stock": ("Stock.java", '@KafkaListener(topics = "order.cancelled")\n'),
            "other": ("other.py", '@router.post("/orders/cancel")\ndef test(): pass\n'),
        }
        bindings = {}
        for name, (filename, code) in self.sources.items():
            repo = root / name
            repo.mkdir()
            GitWorkspace.git(repo, "init", "--initial-branch=main", "--template=")
            (repo / filename).write_text(code, encoding="utf-8")
            GitWorkspace.git(repo, "add", ".")
            GitWorkspace.git(repo, "commit", "-m", "Register fixed baseline")
            bindings["retail", name] = RepoBinding(repo, ())
        self.platform = Platform(root / "state", tracked_repos=bindings)
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.second, self.reader])
        self.order = self.create("订单中心", "orders")
        self.store = self.create("门店收银", "store,accounts")
        self.stock = self.create("库存服务", "stock")
        self.check(self.order, "orders")
        self.check(self.store, "store")
        self.check(self.stock, "stock")

    def act(self, action, actor=None, **params):
        return self.platform.apply(actor or self.owner, action, params)

    def create(self, name, repos):
        return self.act("create_project", name=name, mode="existing", repos=repos)["id"]

    def check(self, project, repo, *, clear=False):
        view = self.act("preview_service_catalog", project=project, repo=repo)
        self.assertTrue(view["candidates"])
        return self.act("review_service_catalog", project=project, repo=repo, expected_revision=view["revision"],
                        proof=view["proof"], owner={"orders": "交易组", "stock": "库存组"}.get(repo, "门店组"),
                        environment="内部验证", data_scope="订单号与行项目", selected=[] if clear else
                        [r["id"] for r in view["candidates"]])

    def grant(self, project, *repos):
        self.act("set_access_grant", project=project, kind="member", subject=self.reader.identity,
                 repos=list(repos), write_repos=[], environments={})

    def view(self, project=None, actor=None, **params):
        return self.act("preview_service_map", actor, project=project or self.order, **params)

    def row(self, kind="http", **params):
        return next(r for r in self.view(**params)["rows"] if r["kind"] == kind)

    def review(self, row, status="confirmed", note="门店取消走订单接口", actor=None, project=None):
        return self.act("review_service_map", actor, project=project or self.order, id=row["id"],
                        proof=row["proof"], status=status, note=note)

    def approve(self):
        req = self.act("create_requirement", project=self.store, title="门店部分取消与重试",
                       source="# 验收\n- AC-03 POST /orders/cancel 重复提交不重复扣减")["id"]
        args = dict(requirement=req, version=1)
        self.act("confirm", **args)
        view = self.act("preview_requirement_design", **args)
        item, = view["items"]
        decided = self.act("review_requirement_item", **args, item=item["id"], decision="adopted", repos=["store", "accounts"],
                           expected_revision=view["revision"], catalog_sha256=view["catalog"]["sha256"])
        draft = self.act("save_requirement_design", **args, dependencies="", compatibility="响应向后兼容",
                         release="外部流水线", expected_revision=decided["revision"])
        self.act("approve_requirement_design", **args, expected_revision=draft["revision"],
                 plan_sha256=draft["plan"]["sha256"])
        return req

    def test_opposite_sides_cannot_race_or_inject_external_tasks_into_the_frozen_design(self):
        req = self.approve()
        run = self.act("start_delivery", requirement=req, version=1)["key"]
        before = self.platform.view(self.owner)["runs"][run]
        left = self.row()
        right = self.row(actor=self.second, project=self.store)

        def decide(entry):
            actor, project, row = entry
            try:
                self.review(row, actor=actor, project=project)
                return 200
            except PlatformError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(decide, [(self.owner, self.order, left), (self.second, self.store, right)]))
        self.assertCountEqual(codes, [200, 409])
        self.assertEqual(self.row()["revision"], 1)
        after = self.platform.view(self.owner)["runs"][run]
        for key in ("tasks", "requirement_design", "release_evidence"):
            self.assertEqual(after[key], before[key])
        self.assertEqual({t["repo"] for t in after["tasks"]}, {"store", "accounts"})
        self.assertEqual(self.row()["status"], "confirmed")

    def test_matching_is_directional_deduplicated_and_requires_both_reviews(self):
        view = self.view()
        self.assertEqual(len(view["rows"]), 2)
        row = self.row()
        self.assertEqual(row["value"], "POST /orders/cancel")
        self.assertEqual(row["provider"]["project"], self.order)
        self.assertEqual(row["consumer"]["project"], self.store)
        self.assertEqual(row["consumer"]["line"], 1)
        self.assertEqual(row["consumer"]["path"], "api.ts")
        self.assertFalse(row["ambiguous"])
        self.assertEqual(self.row("event")["consumer"]["repo"], "stock")
        self.assertEqual(self.row(project=self.store)["id"], row["id"])
        self.check(self.order, "orders", clear=True)
        self.assertEqual(self.view()["rows"], [])
        with self.assertRaises(PlatformError):
            self.review(row)

    def test_visibility_filters_before_count_and_ambiguity_and_rechecks_each_read(self):
        self.grant(self.order, "orders")
        self.grant(self.store, "store")
        self.assertEqual(self.view(actor=self.reader)["rows"], [])
        self.grant(self.store, "store", "accounts")
        limited = self.view(actor=self.reader)
        self.assertFalse(limited["can_review"])
        self.assertEqual(len(limited["rows"]), 1)
        other = self.create("未授权交易中心", "other")
        self.check(other, "other")
        self.assertTrue(self.row()["ambiguous"])
        self.assertEqual(self.view(actor=self.reader), limited)
        with self.assertRaises(PlatformError):
            self.review(self.row(), actor=self.reader)
        self.review(self.row(), note="仅限此次核对的备注")
        self.grant(self.store, "store")
        self.assertEqual(self.view(actor=self.reader)["rows"], [])
        for dump in (self.platform.view(self.reader), self.view(actor=self.reader)):
            self.assertNotIn("仅限此次核对的备注", json.dumps(dump, ensure_ascii=False))
        with self.assertRaises(PlatformError):
            self.view(self.store, actor=self.reader)
        with self.assertRaises(PlatformError):
            self.view(actor=Actor("另一空间", "other", "owner", "lead"))

    def test_evidence_replacement_rejects_stale_decision_keeps_history_and_allows_recheck(self):
        old = self.row()
        self.review(old)
        current = self.row()
        self.assertEqual(current["status"], "confirmed")
        self.assertEqual(self.row(project=self.store)["status"], "confirmed")
        with self.assertRaises(PlatformError) as stale:
            self.review(old)
        self.assertEqual(stale.exception.status, 409)
        self.check(self.store, "store")
        revised = self.row()
        self.assertEqual(revised["id"], current["id"])
        self.assertEqual(revised["status"], "stale")
        with self.assertRaises(PlatformError):
            self.review(current, "pending")
        self.review(revised, "dismissed", "同名的旧客户端已下线")
        self.assertEqual(self.row()["status"], "dismissed")
        self.review(self.row(), "pending", "请复查")
        final = self.row()
        self.assertEqual(final["status"], "pending")
        self.assertEqual([h["status"] for h in final["history"]], ["dismissed", "confirmed"])
        self.assertNotIn("同名的旧客户端已下线", json.dumps(self.platform.view(self.owner), ensure_ascii=False))

    def test_decision_is_bound_to_actor_and_authorization_epoch(self):
        old = self.row()
        with self.assertRaises(PlatformError):
            self.review(old, actor=self.second)
        self.act("set_member_role", self.second, member=self.owner.identity, role="viewer")
        with self.assertRaises(PlatformError):
            self.review(old)
        self.act("set_member_role", self.second, member=self.owner.identity, role="owner")
        with self.assertRaises(PlatformError):
            self.review(old)
        self.review(self.row())

    def test_validation_and_pagination(self):
        with patch("rdplatform.service_map.PAGE_SIZE", 1):
            a, b = self.view(), self.view(page=2)
            self.assertTrue(a["has_more"])
            self.assertFalse(b["has_more"])
            self.assertNotEqual(a["rows"][0]["id"], b["rows"][0]["id"])
            self.assertEqual(self.view(focus=b["rows"][0]["value"]), b)
            self.review(b["rows"][0])
        for invalid in [False, 0, -1, "1", [], 1.5]:
            with self.assertRaises(PlatformError):
                self.view(page=invalid)
        row = next(r for r in self.view()["rows"] if r["status"] == "pending")
        for status, note in [("pending", "不可撤回"), ("confirmed", ""), ("bad", "无效"), ([], "类型错误"),
                             ("confirmed", "a"*201), ("confirmed", "a\0b")]:
            with self.assertRaises(PlatformError):
                self.review(row, status, note)
        self.assertEqual(self.row(kind=row["kind"])["status"], "pending")

    def test_scenario_links_use_current_frozen_approved_design_and_do_not_change_it(self):
        req = self.approve()
        args = {"requirement": req, "version": 1}
        original = self.act("preview_requirement_design", **args)["plan"]
        row = self.row()
        self.assertEqual([s["id"] for s in row["scenarios"]], ["AC-03"])
        self.assertFalse(self.row("event")["scenarios"])
        self.review(row)
        self.assertEqual(original, self.act("preview_requirement_design", **args)["plan"])
        self.check(self.store, "store")
        self.assertEqual(self.row()["scenarios"], [])
