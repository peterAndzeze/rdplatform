import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from tests.workspace_cleanup import cleanup_workspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding


class ServiceCatalogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, folder)
        self.root = Path(folder.name).resolve()
        self.owner = Actor("Owner", "catalog", "owner", "owner")
        self.reader = Actor("Reader", "catalog", "viewer", "reader")
        self.sources = {
            "orders": {"app.py": '# @api.post("/skip")\n@router.post("/orders/cancel")\n'
                       'def cancel():\n    bus.publish("order.cancelled", payload)\n',
                       ".github/CODEOWNERS": "* @store/order-team\n",
                       ".env": 'bus.publish("never.show")\n'},
            "stock": {"Stock.java": '@RequestMapping("/stock")\nclass Stock {\n'
                      '  @PostMapping("/return")\n  @KafkaListener(topics = "order.cancelled")\n}\n',
                      "schema.sql": "CREATE TABLE stock_return (id bigint);\n"},
            "audit": {"client.ts": 'axios.post("/stock/return", receipt);\n'},
        }
        repos = {}
        for name, files in self.sources.items():
            path = self.root / name
            path.mkdir()
            GitWorkspace.git(path, "init", "--initial-branch=main")
            for filename, body in files.items():
                target = path / filename
                target.parent.mkdir(exist_ok=True)
                target.write_text(body)
            (path / "external.py").symlink_to("../outside.py")
            GitWorkspace.git(path, "add", ".")
            GitWorkspace.git(path, "commit", "-m", "baseline")
            repos[("catalog", name)] = RepoBinding(path, (sys.executable, "-B", "check.py"))
        (self.root / "outside.py").write_text('bus.publish("private.data")')
        self.platform = Platform(self.root / "db", tracked_repos=repos)
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.reader])
        self.project = self.action("create_project", mode="existing", name="逆向履约", repos="orders,stock,audit")["id"]

    def action(self, verb, **params):
        return self.platform.apply(self.owner, verb, params)

    def scan(self, repo="orders"):
        return self.action("preview_service_catalog", project=self.project, repo=repo)

    def payload(self, row):
        return dict(project=self.project, repo=row["repo"], expected_revision=row["revision"],
                    proof=row["proof"], owner="订单组", data_scope="订单行与履约状态", environment="测试集群",
                    selected=[item["id"] for item in row["candidates"]])

    def save(self, repo):
        return self.action("review_service_catalog", **self.payload(self.scan(repo)))

    def test_frozen_tree_only_and_definition_lines(self):
        path = self.root / "orders"
        (path / "app.py").write_text('bus.publish("later.event")')
        GitWorkspace.git(path, "commit", "-am", "new head")
        row = self.scan()
        self.assertNotEqual(row["baseline"], GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(row["owner_hint"]["value"], "@store/order-team")
        self.assertEqual([(e["kind"], e["value"], e["path"], e["line"]) for e in row["candidates"]],
                         [("route", "POST /orders/cancel", "app.py", 2),
                          ("publish", "order.cancelled", "app.py", 4)])
        self.assertNotIn("later.event", json.dumps(row))
        self.assertIsNone(row["review"])

    def test_source_links_across_repos_only_after_explicit_review(self):
        self.assertFalse(self.save("orders")["links"])
        stock = self.scan("stock")
        self.assertEqual({r["value"] for r in stock["candidates"]},
                         {"POST /stock/return", "order.cancelled", "stock_return"})
        self.assertFalse(stock["links"])
        self.save("stock")
        view = self.save("audit")
        self.assertEqual({(e["upstream"], e["downstream"], e["value"]) for e in view["links"]},
                         {("orders", "stock", "order.cancelled"), ("stock", "audit", "POST /stock/return")})
        self.assertEqual(view["review"]["reviewer"], self.owner.identity)
        self.assertEqual(self.scan("audit"), view)

    def test_forgery_conflict_and_missing_bindings_do_not_overwrite(self):
        args = self.payload(self.scan())
        for bad in ({"proof": "bad"}, {"owner": ""}, {"selected": ["fake"]}, {"repo": "stock"},
                    {"expected_revision": False}, {"data_scope": []}, {"selected": args["selected"] * 2}):
            with self.assertRaises(PlatformError):
                self.action("review_service_catalog", **{**args, **bad})
        self.action("review_service_catalog", **args)
        with self.assertRaises(PlatformError) as error:
            self.action("review_service_catalog", **args)
        self.assertEqual(error.exception.status, 409)
        with patch("rdplatform.tracked_knowledge._onboarding_repository", side_effect=OSError):
            blocked = self.scan()
            self.assertIsNone(blocked["proof"])
            self.assertFalse(blocked["candidates"])
            self.assertFalse(blocked["can_review"])
            with self.assertRaises(PlatformError):
                self.action("review_service_catalog", **self.payload(blocked))
        self.assertEqual(self.scan()["revision"], 1)

    def test_access_is_rechecked_and_workspace_never_includes_private_profiles(self):
        saved = self.save("orders")
        def grant(names):
            self.action("set_access_grant", project=self.project, kind="member", subject=self.reader.identity,
                        repos=names, write_repos=[], environments={})
        grant(list(self.sources))
        args = dict(project=self.project, repo="orders")
        self.assertFalse(self.platform.apply(self.reader, "preview_service_catalog", args)["can_review"])
        with self.assertRaises(PlatformError):
            self.platform.apply(self.reader, "review_service_catalog", self.payload(saved))
        grant(["orders"])
        with self.assertRaises(PlatformError):
            self.platform.apply(self.reader, "preview_service_catalog", args)
        self.assertNotIn("order.cancelled", json.dumps(self.platform.view(self.reader)))
        with self.assertRaises(PlatformError):
            self.platform.apply(Actor("Other", "other", "owner"), "preview_service_catalog", args)

    def test_only_reviewed_exact_names_suggest_services_and_decisions_freeze_evidence(self):
        self.save("orders")
        stock = self.payload(self.scan("stock"))
        stock["selected"] = [e["id"] for e in self.scan("stock")["candidates"] if e["kind"] == "subscribe"]
        self.action("review_service_catalog", **stock)
        req = self.action("create_requirement", project=self.project, title="撤销通知",
                          source="# 验收\n- AC-03 收到 order.cancelled 后归档\n- AC-04 order.cancelled.extra 不入账\n"
                                 "- AC-05 stock_return 变更\n- AC-06 调用 /orders/cancel。")["id"]
        params = {"requirement": req, "version": 1, "impact": True}
        view = self.action("preview_requirement_design", **params)
        self.assertEqual([r["proposed_repos"] for r in view["items"]], [["orders", "stock"], [], [], ["orders"]])
        self.assertEqual(view["items"][0]["decision"], "pending")
        proof = view["catalog"]["sha256"]
        review = dict(**params, expected_revision=0, item=view["items"][0]["id"], decision="adopted",
                      repos=["orders", "stock"], catalog_sha256=proof)
        self.save("audit")
        with self.assertRaises(PlatformError):
            self.action("review_requirement_item", **review)
        updated = self.action("preview_requirement_design", **params)
        result = self.action("review_requirement_item", **{**review, "catalog_sha256": updated["catalog"]["sha256"]})
        self.assertEqual(result["catalog"]["dependencies"], ["stock:orders"])
        self.action("review_service_catalog", **{**self.payload(self.scan("orders")), "selected": []})
        frozen = self.action("preview_requirement_design", **params)
        self.assertEqual(frozen, result)
        self.assertEqual(frozen["items"][0]["references"][0]["value"], "order.cancelled")

    def test_truncated_scan_is_marked_and_no_commit_has_an_explicit_gap(self):
        with patch("rdplatform.tracked_knowledge.BASELINE_MAX_FILES", 1):
            self.assertTrue(self.scan()["limited"])
        unbound = self.action("create_project", name="暂未授权", mode="existing", repos="pending")
        row = self.action("preview_service_catalog", project=unbound["id"], repo="pending")
        self.assertTrue(row["gap"])
        self.assertIsNone(row["proof"])

    def test_duplicate_providers_and_wrong_http_method_never_select_a_dependency(self):
        from rdplatform import service_catalog
        route = {"kind": "route", "value": "POST /orders/cancel"}
        profiles = {name: {"owner": name, "baseline": "a" * 40, "facts": [route]}
                    for name in ("orders", "stock")}
        profiles["audit"] = {"owner": "audit", "baseline": "b" * 40, "facts": [{**route, "kind": "call"}]}
        self.assertFalse(list(service_catalog._links(profiles)))
        item = {"text": "AC-01 GET /orders/cancel", "decision": "pending", "proposed_repos": []}
        service_catalog.annotate({"items": [item], "repo_options": list(profiles)},
                                 {"sha256": "c" * 64, "profiles": profiles, "links": []})
        self.assertFalse(item["proposed_repos"])

    def test_reviewed_facts_bind_approved_design_and_do_not_leak_into_model_text(self):
        for name in self.sources:
            self.save(name)
        req = self.action("create_requirement", project=self.project, title="订单取消",
                          source="# 验收\n- AC-03 order.cancelled\n- AC-04 POST /stock/return")["id"]
        self.action("confirm", requirement=req, version=1)
        args = {"requirement": req, "version": 1, "impact": True}
        view = self.action("preview_requirement_design", **args)
        for item in view["items"]:
            view = self.action("review_requirement_item", **args, expected_revision=view["revision"], item=item["id"],
                               catalog_sha256=view["catalog"]["sha256"], repos=item["proposed_repos"], decision="adopted")
        self.assertEqual(view["catalog"]["dependencies"], ["audit:stock", "stock:orders"])
        draft = self.action("save_requirement_design", **args, expected_revision=view["revision"],
                            dependencies="\n".join(view["catalog"]["dependencies"]), compatibility="保留旧字段", release="分步")
        plan = draft["plan"]
        self.assertEqual(plan["catalog_sha256"], view["catalog"]["sha256"])
        self.action("approve_requirement_design", **args, expected_revision=draft["revision"], plan_sha256=plan["sha256"])
        run = self.action("start_delivery", requirement=req, version=1, design_sha256=plan["sha256"])
        self.assertEqual([task["repo"] for task in run["tasks"]], ["orders", "stock", "audit"])
        self.assertNotIn("测试集群", json.dumps(run, ensure_ascii=False))
        self.assertEqual(self.platform.view(self.owner)["projects"][self.project]["reviewed_services"], 3)
