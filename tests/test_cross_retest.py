"""Run two independently passing deliveries together against their exact Git commits."""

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

PROVIDER = ("orders", "stock")
CONSUMER = ("store", "receipts")
ORDER_SOURCE = """# 验收
- AC-01 POST /orders/cancel 订单五件取消两件后剩三件
- AC-02 order.cancelled 库存释放两件"""
STORE_SOURCE = """# 验收
- AC-03 POST /orders/cancel 门店取消两件后小票显示剩三件
- AC-04 POST /orders/cancel 门店重试同一请求后小票数量不变"""
MODULES = {
    "orders": '''def register(router, bus):
    remaining = 5
    seen = set()
    @router.post("/orders/cancel")
    def cancel(key, units):
        nonlocal remaining
        if units > 0:
            remaining = 0
            seen.add(key)
            bus.publish("order.cancelled", units)
        return {"remaining": remaining}
''',
    "stock": '''def register(bus, released):
    bus.subscribe("order.cancelled", lambda units: released.append(1))
''',
    "store": '''def send(client):
    return client.post("/orders/cancel", "store-147", 1)
''',
    "receipts": '''__tablename__ = "receipts"
def display(result):
    return 0
''',
}
EDITS = {
    "orders": ("remaining = 0", "remaining -= units"),
    "stock": ("released.append(1)", "released.append(units)"),
    "store": ('"store-147", 1', '"store-147", 2'),
    "receipts": ("return 0", 'return result["remaining"]'),
}
PRELUDE = '''import json, runpy, sys
from pathlib import Path
from types import SimpleNamespace

path = Path(sys.argv[1])
manifest = json.loads(path.read_text())
modules = {name: runpy.run_path(str(path.parent / row["path"] / "api.py"))
           for name, row in manifest["repositories"].items()}

def report(rows):
    print(json.dumps({"group": manifest["group"], "scenarios": [
        {"id": key, "passed": passed} for key, passed in rows]}))
'''
WIRE_ORDERS = '''routes, listeners, released = {}, {}, []
bus = SimpleNamespace(subscribe=lambda key, fn: listeners.update({key: fn}),
                      publish=lambda key, units: listeners[key](units))
router = SimpleNamespace(post=lambda url: lambda fn: routes.setdefault(url, fn))
modules["stock"]["register"](bus, released)
modules["orders"]["register"](router, bus)
client = SimpleNamespace(post=lambda url, key, units: routes[url](key, units))
'''
CHECK_ORDERS = '''result = client.post("/orders/cancel", "store-147", 2)
report([("AC-01", result["remaining"] == 3), ("AC-02", released == [2])])
'''
# The store's own joint check uses a contract stub. The combined preset instead
# supplies the real order handler while executing the same consumer scenarios.
STUB_ORDERS = '''client = SimpleNamespace(post=lambda url, key, units: {"remaining": 5 - units})
'''
CHECK_STORE = '''def print_receipt():
    return modules["receipts"]["display"](modules["store"]["send"](client))

first, retry = print_receipt(), print_receipt()
report([("AC-03", first == 3), ("AC-04", retry == first)])
'''


@unittest.skipUnless(isolation_available(), "uses the macOS check sandbox")
class CrossRetestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        root = Path(temp.name).resolve()
        repos = {}
        for name, source in MODULES.items():
            repo = root / name
            repo.mkdir()
            GitWorkspace.git(repo, "init", "--initial-branch=main", "--template=")
            (repo / "api.py").write_text(source, encoding="utf-8")
            if name == "orders":
                (repo / "joint.py").write_text(PRELUDE + WIRE_ORDERS + CHECK_ORDERS, encoding="utf-8")
            if name == "store":
                (repo / "joint.py").write_text(PRELUDE + STUB_ORDERS + CHECK_STORE, encoding="utf-8")
                (repo / "retest.py").write_text(PRELUDE + WIRE_ORDERS + CHECK_STORE, encoding="utf-8")
            GitWorkspace.git(repo, "add", ".")
            GitWorkspace.git(repo, "commit", "-m", "Register " + name)
            repos["lab", name] = RepoBinding(repo, (sys.executable, "-B", "-c", "import api"))
        presets = {
            ("lab", frozenset(PROVIDER)): IntegrationBinding("orders", "joint.py", "订单与库存"),
            ("lab", frozenset(CONSUMER)): IntegrationBinding("store", "joint.py", "门店与小票"),
            ("lab", frozenset(MODULES)): IntegrationBinding("store", "retest.py", "订单变更与门店重试"),
        }
        self.owner = Actor("研发负责人", "lab", "owner", "test-owner")
        self.platform = Platform(root / "state", repos, self.propose, presets)
        maintenance.register_bootstrap(self.platform.store, [self.owner])
        self.platform.models["fixture"] = {"id": "fixture", "provider": "local", "label": "Fixture",
                                           "base_url": "http://127.0.0.1:12345/v1", "model": "fixture",
                                           "workspaces": ["lab"]}
        self.provider = self.create("订单履约", PROVIDER)
        self.consumer = self.create("门店收银", CONSUMER)
        for employee in self.act("configure_employees"):
            identifier = access.employee_id(employee)
            if employee["role"] == "测试":
                self.tester = identifier
            for project, names in ((self.provider, PROVIDER), (self.consumer, CONSUMER)):
                self.act("set_access_grant", project=project, kind="employee", subject=identifier,
                         repos=list(names), write_repos=list(names) if employee["role"] == "业务系统开发" else [],
                         environments={"test": ["test"]} if employee["role"] == "测试" else {})
        link, = self.act("preview_service_map", project=self.provider)["rows"]
        self.act("review_service_map", project=self.provider, id=link["id"], proof=link["proof"],
                 status="confirmed", note="收银重试调用订单取消接口")
        self.provider_req = self.act("create_requirement", project=self.provider, title="订单部分取消",
                                     source=ORDER_SOURCE)["id"]
        self.consumer_req = self.act("create_requirement", project=self.consumer, title="门店重复取消小票",
                                     source=STORE_SOURCE)["id"]
        self.consumer_run = self._deliver(self.consumer_req, 1, CONSUMER)

    def act(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def create(self, name, repos):
        project = self.act("create_project", name=name, mode="existing", repos=",".join(repos))["id"]
        for repo in repos:
            self.review(project, repo)
        return project

    def review(self, project, repo):
        scan = self.act("preview_service_catalog", project=project, repo=repo)
        return self.act("review_service_catalog", project=project, repo=repo, expected_revision=scan["revision"],
                        proof=scan["proof"], owner="交易组", environment="联调", data_scope="订单行",
                        selected=[row["id"] for row in scan["candidates"]])

    @staticmethod
    def propose(model, requirement, base, files):
        repo = requirement["repository"]
        old, new = EDITS[repo]
        edits = [{"path": "api.py", "old": old, "new": new}]
        if repo == "orders" and requirement["version"] == 2:
            edits.append({"path": "api.py", "old": "if units > 0:", "new": "if units > 0 and key not in seen:"})
        return {"edits": edits}, {"request": "fixture-" + repo}

    def deliver(self, version):
        if version == 2:
            self.act("revise", requirement=self.provider_req,
                     source=ORDER_SOURCE.replace("后剩三件", "后剩三件，重试同一请求不重复扣减"))
        return self._deliver(self.provider_req, version, PROVIDER)

    def _deliver(self, requirement, version, repos):
        dependencies = f"{repos[1]}:{repos[0]}"
        args = {"requirement": requirement, "version": version}
        self.act("confirm", **args)
        view = self.act("preview_requirement_design", **args)
        for item in view["items"]:
            view = self.act("review_requirement_item", **args, expected_revision=view["revision"], item=item["id"],
                            catalog_sha256=view["catalog"]["sha256"], decision="adopted", repos=list(repos))
        draft = self.act("save_requirement_design", **args, expected_revision=view["revision"], dependencies=dependencies,
                         compatibility="重复取消不应改变小票数量", release="外部流水线")
        digest = draft["plan"]["sha256"]
        self.act("approve_requirement_design", **args, expected_revision=draft["revision"], plan_sha256=digest)
        key = self.act("start_delivery", **args, design_sha256=digest)["key"]
        self.act("start_workflow", run=key, development_model="fixture", dependencies=dependencies,
                 source_paths="\n".join(repo + ":api.py" for repo in repos))
        for _ in range(12):
            if not self.platform.dispatch.tick():
                break
        run = self.platform.view(self.owner)["runs"][key]
        self.assertEqual(run["workflow"]["status"], "completed")
        self.assertTrue(run["release_evidence"]["passed"])
        self.assertEqual(len(run["commit_group"]["commits"]), 2)
        return key

    def retest(self, action, key, row=None):
        payload = {"id": row["id"], "proof": row["proof"]} if row else {}
        target, = self.act(action, run=key, **payload)["rows"]
        return target

    def test_four_pinned_commits_detect_retry_regression_then_pass_on_corrected_provider(self):
        broken = self.deliver(1)
        initial = self.platform.view(self.owner)["runs"]
        downstream = initial[self.consumer_run]["commit_group"]
        # A checkout can contain unsaved edits. Neither those nor the stub from
        # the store-only run may stand in for the server-approved baseline driver.
        driver = self.platform.tracked.repos["lab", "store"].path / "retest.py"
        driver.write_text('raise AssertionError("read the worktree")\n', encoding="utf-8")
        first = self.retest("preview_cross_retest", broken)
        self.assertEqual((first["status"], first["action"]), ("ready", "create"))
        self.assertEqual(first["project"], self.consumer)
        self.assertEqual(first["run"], self.consumer_run)
        self.assertEqual(first["group"], downstream["id"])
        self.assertEqual(first["suite"], "订单变更与门店重试")
        self.assertEqual(first["scenarios"], ["AC-03", "AC-04"])
        self.assertEqual([link["value"] for link in first["links"]], ["POST /orders/cancel"])

        def commits(rows):
            return {row["repo"]: row["commit"] for row in rows}

        self.assertEqual(commits(first["source_commits"]), commits(initial[broken]["commit_group"]["commits"]))
        self.assertEqual(commits(first["target_commits"]), commits(downstream["commits"]))
        queued = self.retest("create_cross_retest", broken, first)
        self.assertEqual((queued["status"], queued["action"]), ("queued", "execute"))
        self.assertIsNone(queued["receipt"])
        failed = self.retest("execute_cross_retest", broken, queued)
        self.assertEqual(failed["status"], "failed")
        self.assertFalse(failed["receipt"]["passed"])
        self.assertIn("AC-04", failed["receipt"]["error"])
        self.assertEqual(failed["receipt"]["scenarios"], [
            {"id": "AC-03", "passed": True}, {"id": "AC-04", "passed": False}])
        self.assertNotIn("output", failed["receipt"])
        blocked = self.platform.view(self.owner)["runs"][broken]["completion"]
        self.assertIsNone(blocked["confirmation"])
        self.assertIn("跨项目", blocked["reason"])
        with self.assertRaisesRegex(PlatformError, "跨项目"):
            self.act("complete_delivery", **initial[broken]["completion"]["confirmation"])
        for run_key in (broken, self.consumer_run):
            current = self.platform.view(self.owner)["runs"][run_key]
            for field in ("commit_group", "integration_review", "integration_validation", "release_evidence"):
                self.assertEqual(current[field], initial[run_key][field])

        fixed = self.deliver(2)
        next_row = self.retest("preview_cross_retest", fixed)
        self.assertEqual(next_row["status"], "ready")
        self.assertIsNone(next_row["receipt"])
        self.assertEqual(commits(next_row["target_commits"]), commits(downstream["commits"]))
        self.assertNotEqual(commits(next_row["source_commits"])["orders"], commits(first["source_commits"])["orders"])
        waiting = self.retest("create_cross_retest", fixed, next_row)
        passed = self.retest("execute_cross_retest", fixed, waiting)
        self.assertEqual(passed["status"], "passed")
        self.assertTrue(passed["receipt"]["passed"])
        self.assertNotEqual(failed["receipt"]["group"], passed["receipt"]["group"])
        self.assertEqual(passed["receipt"]["scenarios"], [
            {"id": "AC-03", "passed": True}, {"id": "AC-04", "passed": True}])
        self.assertEqual(self.retest("preview_cross_retest", fixed)["receipt"], passed["receipt"])
        archived = self.retest("preview_cross_retest", broken)
        self.assertEqual(archived["receipt"], failed["receipt"])
        self.assertFalse(archived["action"])
        completion = self.platform.view(self.owner)["runs"][fixed]["completion"]
        marked = self.act("complete_delivery", **completion["confirmation"])
        self.assertEqual(marked["group"]["id"], self.platform.view(self.owner)["runs"][fixed]["commit_group"]["id"])
        self.assertFalse(self.platform.view(self.owner)["test_environments"])
