"""Three temporary Git repositories, a fixed model response and actual isolated joint checks."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from rdplatform import access, maintenance
from rdplatform.checks import isolation_available
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import IntegrationBinding, RepoBinding
from tests.workspace_cleanup import cleanup_workspace


SOURCES = {
    "orders": '''def register(router, bus):
    @router.post("/orders/cancel")
    def cancel(count):
        bus.publish("order.cancelled", count)
        return {"remaining": 5 - count}
''',
    "store": '''def send(client):
    return client.post("/orders/cancel", 3)["remaining"]
''',
    "stock": '''def register(bus, receipts):
    bus.subscribe("order.cancelled", receipts.append)
''',
}
JOINT = '''import json, runpy, sys
from pathlib import Path
from types import SimpleNamespace

path = Path(sys.argv[1])
bundle = json.loads(path.read_text())
modules = {repo: runpy.run_path(str(path.parent / item["path"] / "api.py"))
           for repo, item in bundle["repositories"].items()}
routes, listeners, receipts = {}, {}, []
bus = SimpleNamespace(subscribe=lambda k, fn: listeners.update({k: fn}), publish=lambda k, n: listeners[k](n))
router = SimpleNamespace(post=lambda url: lambda fn: routes.setdefault(url, fn))
client = SimpleNamespace(post=lambda url, units: routes[url](units))
modules["stock"]["register"](bus, receipts)
modules["orders"]["register"](router, bus)
remaining = modules["store"]["send"](client)
print(json.dumps({"group": bundle["group"], "scenarios": [
    {"id": "AC-01", "passed": remaining == 2}, {"id": "AC-02", "passed": receipts == [3]}]}))
'''
SOURCE = """# 验收
- AC-01 POST /orders/cancel 门店订单五件取消三件，返回剩余两件
- AC-02 order.cancelled 库存只释放三件"""
DEPS = "store:orders\nstock:orders"


def spec():
    def response(name):
        ref = {"$ref": "#/components/schemas/" + name}
        return {"description": name, "content": {"application/json": {"schema": ref}}}

    result = {"type": "object", "required": ["remaining"], "properties": {"remaining": {"type": "integer"}}}
    conflict = {"type": "object", "required": ["errorCode"], "properties": {"errorCode": {"type": "string"}}}
    return {"openapi": "3.0.3", "info": {"title": "Orders", "version": "1"},
            "paths": {"/orders/cancel": {"post": {"responses": {"200": response("Result"),
                                                                  "409": response("Conflict")}}}},
            "components": {"schemas": {"Result": result, "Conflict": conflict}}}


@unittest.skipUnless(isolation_available(), "uses the macOS check sandbox")
class ContractJourneyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        root = Path(temp.name).resolve()
        repos = {}
        for name, source in SOURCES.items():
            repo = root / name
            repo.mkdir()
            GitWorkspace.git(repo, "init", "--initial-branch=main", "--template=")
            (repo / "api.py").write_text("VERSION = 1\n" + source, encoding="utf-8")
            (repo / "check.py").write_text("from api import VERSION\nassert VERSION == 2\n", encoding="utf-8")
            if name == "orders":
                (repo / "openapi.json").write_text(json.dumps(spec()), encoding="utf-8")
            if name == "store":
                (repo / "joint.py").write_text(JOINT, encoding="utf-8")
            GitWorkspace.git(repo, "add", ".")
            GitWorkspace.git(repo, "commit", "-m", "Initial services")
            repos["lab", name] = RepoBinding(repo, (sys.executable, "-B", "check.py"))
        preset = {("lab", frozenset(SOURCES)): IntegrationBinding("store", "joint.py", "门店部分取消")}
        self.owner = Actor("研发负责人", "lab", "owner", "test-owner")
        self.platform = Platform(root / "state", repos, self.propose, preset)
        maintenance.register_bootstrap(self.platform.store, [self.owner])
        self.platform.models["fixture"] = {"id": "fixture", "provider": "local", "label": "Fixture",
                                           "base_url": "http://127.0.0.1:12345/v1", "model": "fixture",
                                           "workspaces": ["lab"]}
        self.project = self.act("create_project", name="门店履约", mode="existing", repos=",".join(SOURCES))["id"]
        for repo in SOURCES:
            scan = self.act("preview_service_catalog", project=self.project, repo=repo)
            self.act("review_service_catalog", project=self.project, repo=repo, expected_revision=scan["revision"],
                     proof=scan["proof"], owner="履约组", environment="联调", data_scope="订单行",
                     selected=[row["id"] for row in scan["candidates"]])
        for employee in self.act("configure_employees"):
            self.act("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                     repos=list(SOURCES), write_repos=list(SOURCES) if employee["role"] == "业务系统开发" else [],
                     environments={"test": ["test"]} if employee["role"] == "测试" else {})
        self.req = self.act("create_requirement", project=self.project, title="门店订单部分取消", source=SOURCE)["id"]

    def act(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def propose(self, model, requirement, base, files):
        edits = [{"path": "api.py", "old": "VERSION = 1", "new": "VERSION = 2"}]
        if requirement["repository"] == "orders":
            edits.append({"path": "openapi.json", "old": '"required": ["errorCode"]',
                          "new": '"required": []' if self.version == 1 else
                                 '"required": ["errorCode"], "description": "Order conflict"'})
        return {"edits": edits}, {"request": "fixture-" + requirement["repository"]}

    def prepare(self, version):
        self.version = version
        if version > 1:
            self.act("revise", requirement=self.req, source=SOURCE.replace("返回剩余两件", "返回剩余两件，冲突时保留错误码"))
        args = {"requirement": self.req, "version": version}
        self.act("confirm", **args)
        view = self.act("preview_requirement_design", **args)
        for item in view["items"]:
            view = self.act("review_requirement_item", **args, expected_revision=view["revision"], item=item["id"],
                            catalog_sha256=view["catalog"]["sha256"], decision="adopted", repos=item["proposed_repos"])
        draft = self.act("save_requirement_design", **args, expected_revision=view["revision"], dependencies=DEPS,
                         compatibility="既有客户端可识别冲突回执", release="由外部流水线处理")
        digest = draft["plan"]["sha256"]
        self.act("approve_requirement_design", **args, expected_revision=draft["revision"], plan_sha256=digest)
        return self.act("start_delivery", **args, design_sha256=digest)["key"]

    def deliver(self, key):
        self.act("start_workflow", run=key, development_model="fixture", dependencies=DEPS,
                 source_paths="orders:api.py\norders:openapi.json\nstock:api.py\nstore:api.py")
        for _ in range(15):
            if not self.platform.dispatch.tick():
                break
        return self.platform.view(self.owner)["runs"][key]

    def test_normal_path_passes_but_409_break_blocks_completion_until_corrected_revision(self):
        key = self.prepare(1)
        preview = self.platform.view(self.owner)["runs"][key]["release_evidence"]
        self.assertEqual(len(preview["contracts"]), 4)
        self.assertTrue(all(c["passed"] is None for c in preview["contracts"]))
        failed = self.deliver(key)
        self.assertEqual(failed["workflow"]["status"], "blocked")
        evidence = failed["release_evidence"]
        self.assertFalse(evidence["passed"])
        self.assertTrue(all(s["review"] is True and s["test"] is None for s in evidence["scenarios"]))
        route, = [c for c in evidence["contracts"] if c["passed"] is False]
        self.assertIn("HTTP 409 响应.errorCode", route["reason"])
        self.assertEqual(route["impact"]["consumers"], ["store"])
        self.assertEqual(route["schema"]["references"], 2)
        self.assertFalse(failed["completion"]["confirmation"])
        with self.assertRaises(PlatformError):
            self.act("complete_delivery", run=key, version=1)
        next_key = self.prepare(2)
        impact = self.act("preview_requirement_design", requirement=self.req, version=2, impact=True)["impact"]
        previous = impact["migration"]
        self.assertEqual(previous["status"], "archived")
        rows = {item["repo"]: item for item in previous["repositories"]}
        self.assertEqual({item["state"] for item in rows.values()}, {"candidate"})
        self.assertEqual(rows["orders"]["failed_contracts"], ["POST /orders/cancel"])
        self.assertEqual(rows["store"]["failed_contracts"], ["POST /orders/cancel"])
        self.assertEqual(rows["stock"]["failed_contracts"], [])
        self.assertEqual(rows["stock"]["action"], "retest")
        fixed = self.deliver(next_key)
        self.assertEqual(fixed["workflow"]["status"], "completed")
        self.assertTrue(fixed["release_evidence"]["passed"])
        self.assertEqual(len(fixed["commit_group"]["commits"]), 3)
        for role in ("integration_review", "integration_validation"):
            self.assertEqual(fixed[role]["commits"], fixed["commit_group"]["commits"])
            self.assertEqual(fixed[role]["group"], fixed["commit_group"]["id"])
            self.assertEqual(failed["integration_review"]["script_sha256"], fixed[role]["script_sha256"])
        self.assertNotEqual(failed["commit_group"]["id"], fixed["commit_group"]["id"])
        self.assertTrue(all(row["review"] and row["test"] for row in fixed["release_evidence"]["scenarios"]))
        receipt = self.act("complete_delivery", **fixed["completion"]["confirmation"])
        self.assertEqual(receipt["group"], fixed["commit_group"])
        self.assertFalse(self.platform.view(self.owner)["test_environments"])
