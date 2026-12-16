"""Static service discovery and delivery must agree on the same immutable evidence."""

import tempfile
import unittest
from pathlib import Path

from rdplatform import api_compatibility, maintenance, service_catalog
from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.workspace_cleanup import cleanup_workspace


GO = '''package checkout
func routes(r *gin.Engine) {
    http.HandleFunc("POST /orders/{id}/cancel", cancel)
    r.GET("/orders/:id", show)
    r.POST("/orders", create)
    bus.Publish("order.cancelled", event)
    _, err := http.NewRequest("POST", "/stock/release", data)
}
'''
JAVA = '''@RequestMapping(value = "/stock")
class Inventory {
    @RequestMapping(value = "/release", method = RequestMethod.POST)
    void release() {}
    @RequestMapping(method=RequestMethod.PATCH, path="/reserve")
    void reserve() {}
    @GetMapping("/remaining")
    int remaining() { return 1; }
    @KafkaListener(topics = "order.cancelled")
    void listen() {}
}
'''


class LegacyAdapterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        root = Path(temp.name).resolve()
        repos = {}
        self.owner = Actor("负责人", "lab", "owner", "owner")
        self.base = {}
        self.paths = {}
        for name, files in {
            "orders": {"api.go": GO, "api_test.go": GO, "vendor/r.go": GO},
            "stock": {"Inventory.java": JAVA},
        }.items():
            repo = self.paths[name] = root / name
            repo.mkdir()
            GitWorkspace.git(repo, "init", "--initial-branch=main", "--template=")
            self.base[name] = self.commit(name, files)
            repos["lab", name] = RepoBinding(repo, ())
        self.platform = Platform(root / "state", tracked_repos=repos)
        maintenance.register_bootstrap(self.platform.store, [self.owner])
        self.project = self.action("create_project", mode="existing", name="履约", repos="orders,stock")["id"]

    def commit(self, name, files):
        repo = self.paths[name]
        for filename, body in files.items():
            target = repo / filename
            target.parent.mkdir(exist_ok=True)
            target.write_text(body, encoding="utf-8")
        GitWorkspace.git(repo, "add", ".")
        GitWorkspace.git(repo, "commit", "-m", "Static service declarations")
        return GitWorkspace.git(repo, "rev-parse", "HEAD").stdout.strip()

    def action(self, verb, **args):
        return self.platform.apply(self.owner, verb, args)

    def review(self, repo):
        scan = self.action("preview_service_catalog", project=self.project, repo=repo)
        return self.action("review_service_catalog", project=self.project, repo=repo, owner="履约组",
                           environment="测试", data_scope="订单", proof=scan["proof"],
                           expected_revision=scan["revision"], selected=[row["id"] for row in scan["candidates"]])

    def check(self, name, head, view):
        task = {"repo": name, "base": self.base[name], "change": {"commit": head}}
        return api_compatibility.check(self.platform.tracked, "lab", task, view["review"]["facts"])

    def test_go_and_spring_join_at_reviewed_commits_and_ignore_worktree(self):
        (self.paths["orders"] / "api.go").write_text("panic(1)")
        orders = self.review("orders")
        self.assertEqual([(f["kind"], f["value"], f["line"]) for f in orders["review"]["facts"]], [
            ("route", "POST /orders/{id}/cancel", 3), ("route", "GET /orders/:id", 4),
            ("route", "POST /orders", 5), ("publish", "order.cancelled", 6),
            ("call", "POST /stock/release", 7)])
        stock = self.review("stock")
        self.assertEqual([f["value"] for f in stock["review"]["facts"]],
                         ["POST /stock/release", "PATCH /stock/reserve", "GET /stock/remaining", "order.cancelled"])
        self.assertCountEqual([(r["upstream"], r["downstream"], r["value"]) for r in stock["links"]],
                              [("orders", "stock", "order.cancelled"), ("stock", "orders", "POST /stock/release")])
        for name, filename, original, view in (("orders", "api.go", GO, orders),
                                                ("stock", "Inventory.java", JAVA, stock)):
            shifted = self.commit(name, {filename: "// unchanged\n" + original})
            changed = self.commit(name, {filename: original.replace("POST", "GET").replace("r.GET(", "r.DELETE(")
                                   .replace("r.POST(", "r.PATCH(").replace("order.cancelled", "other.topic")})
            (self.paths[name] / filename).write_text(original, encoding="utf-8")
            self.assertTrue(self.check(name, shifted, view)["passed"])
            result = self.check(name, changed, view)
            self.assertFalse(result["passed"])
            self.assertTrue(any(c["kind"] == "route" and not c["passed"] for c in result["checks"]))
            self.assertTrue(any(c["kind"] in ("publish", "subscribe") and not c["passed"] for c in result["checks"]))

    def test_dynamic_prefix_or_fake_declaration_cannot_preserve_removed_contract(self):
        orders, stock = self.review("orders"), self.review("stock")
        head = self.commit("orders", {"api.go": '/*\n'+GO+'\n*/\nconst example = `\n'+GO+'\n`\n'})
        self.assertFalse(self.check("orders", head, orders)["passed"])
        head = self.commit("stock", {"Inventory.java": JAVA.replace('"/stock"', '"/stock" + VERSION')})
        self.assertFalse(self.check("stock", head, stock)["passed"])

    def test_only_explicit_literal_calls_and_event_directions(self):
        source = '''mux.Handle("DELETE /items/{id}", handler)
engine.PATCH("/v1/orders/:id", patch)
req, err := http.NewRequestWithContext(ctx, http.MethodPost, "/stock/release", body)
client.Get("/stock")
http.Post("/items", mime, data)
broker.Subscribe("order.cancelled", fn)
nc.QueueSubscribe("order.changed", "group", fn)
nc.Emit("order.settled", data)
'''
        self.assertEqual([(k, v) for k, v, _ in service_catalog._facts("api.go", source)], [
            ("route", "DELETE /items/{id}"), ("route", "PATCH /v1/orders/:id"),
            ("call", "POST /stock/release"), ("call", "GET /stock"), ("call", "POST /items"),
            ("subscribe", "order.cancelled"), ("subscribe", "order.changed"), ("publish", "order.settled")])

    def test_examples_dynamic_patterns_and_unscoped_paths_are_not_evidence(self):
        source = '''api := r.Group("/v1")
api.GET("/subpath", h)
http.HandleFunc("/any", h)
http.HandleFunc("POST /orders" + path, h)
r.POST("/orders" + prefix, h)
client.Post("/orders" + id, mime, data)
http.NewRequest(verb, "/orders", body)
http.NewRequest("POST", "/orders"+prefix, body)
nc.Publish("order.created"+version, data)
nc.Publish(topic, data)
_ = "nc.Subscribe(\\"order.cancelled\\", fn)"
// r.POST("/ghost", h)
/*
r.POST("/ghost", h)
*/
'''
        self.assertFalse(list(service_catalog._facts("api.go", source)))
        controllers = JAVA + 'public class Health {\n    @GetMapping("/health")\n}\n'
        self.assertEqual(list(service_catalog._facts("Inventory.java", controllers))[-1][1], "GET /health")
        for prefix in ('@RequestMapping(ROOT)', '@RequestMapping("/orders" + TENANT)'):
            self.assertFalse(list(service_catalog._facts("Api.java", prefix+'\n@GetMapping("/x")')))
