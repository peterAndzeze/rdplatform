"""Managed Git delivery end to end. Only the local model transport is simulated."""

import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from rdplatform import access, maintenance, manual_completion, models
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.test_business_checks import SOURCE, STOCK


BAD_ORDER = '''
def cancel(reference, total, units, accepted_at, expires_at):
    remaining = total - units
    if remaining > 0:
        coupon = "bound"
    elif accepted_at <= expires_at:
        coupon = "returned"
    else:
        coupon = "closed"
    return {**build_record(reference, units), "remaining": remaining, "coupon": coupon}
'''
MISSING_RELEASE = '''
def cancel(reference, total, units, accepted_at, expires_at):
    return build_record(reference, units)
'''


@unittest.skipUnless(sys.platform == "darwin", "managed Git checks require macOS isolation")
class BusinessDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.owner = Actor("负责人", "lab", "owner", "owner-user")
        self.app = Platform(temp.name, tracked_repos={})
        maintenance.register_bootstrap(self.app.store, (self.owner,))
        self.app.models["local-qwen"] = dict(
            id="local-qwen", label="Qwen fixture", model=models.QWEN_MODEL, provider="local",
            base_url="http://127.0.0.1:12345/v1", workspaces=["lab"], runtime="managed-qwen",
            runtime_dir=temp.name)
        self.project = self.op("create_project", name="门店", mode="new", repos="orders,stock")["id"]
        req = self.op("create_requirement", project=self.project, title="门店订单部分取消", source=SOURCE)
        self.op("confirm", requirement=req["id"], version=1)
        for employee in self.op("configure_employees"):
            developer = employee["role"] == "业务系统开发"
            if developer:
                self.developer = access.employee_id(employee)
            repos = ["orders", "stock"]
            self.op("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                    repos=repos, write_repos=repos if developer else [],
                    environments={"test": ["test"]} if employee["role"] == "测试" else {})
        self.key = self.op("start_delivery", requirement=req["id"], version=1)["key"]
        self.initial = {"orders": BAD_ORDER, "stock": MISSING_RELEASE}
        self.calls = []
        self.revoke_during_repair = False
        transport = patch("rdplatform.model_transport.chat", side_effect=self.chat)
        transport.start()
        self.addCleanup(transport.stop)
        self.op("start_workflow", run=self.key, development_model="local-qwen",
                source_paths="orders:service.py\nstock:service.py", dependencies="stock:orders")

    def op(self, operation, **payload):
        return self.app.apply(self.owner, operation, payload)

    def chat(self, model, body, *, authorize=None, timeout=None):
        self.assertEqual(model["id"], "local-qwen")
        schema = body["response_format"]["json_schema"]["schema"]
        field, = schema["required"]
        if field == "edits":
            data = json.loads(body["messages"][-1]["content"])
            repo = data["requirement"]["repository"]
            marker = 'return {"reference": reference, "quantity": quantity}'
            result = {"edits": [dict(path="service.py", old=marker, new=marker + "\n" + self.initial[repo])]}
        else:
            self.assertIn(field, {"operator", "replacement"})
            with authorize():
                self.assertEqual(body["model"], models.QWEN_MODEL)
            if self.revoke_during_repair:
                self.op("revoke_access_grant", project=self.project, kind="employee", subject=self.developer)
            result = {"operator": "<"} if field == "operator" else {"replacement": STOCK.strip()}
        self.calls.append(field)
        return {"id": f"fixture-{len(self.calls)}", "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(result)}}]}

    def view(self):
        return self.app.view(self.owner)["runs"][self.key]

    def pump(self, pause=False):
        for _ in range(15):
            if not self.app.dispatch.tick():
                break
            if pause and self.view().get("business_gate", {}).get("history"):
                break
        return self.view()

    def assert_blocked(self, run):
        self.assertIsNone(run["completion"]["confirmation"])
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            stored = state["runs"][self.key]
            group = manual_completion._registered_group(state, stored)
            form = manual_completion._form(db, state, stored, self.owner, self.project, group)
        with self.assertRaises(PlatformError):
            self.op("complete_delivery", **form)
        self.assertIsNone(self.view()["completion"]["current"])

    def test_template_pass_does_not_hide_missing_release_or_inclusive_boundary(self):
        first = self.pump(pause=True)
        self.assertEqual(self.calls, ["edits", "edits"], first["workflow"]["stages"])
        self.assert_blocked(first)
        failed, = first["business_gate"]["history"]
        self.assertEqual(failed["group"], first["commit_group"]["id"])
        self.assertFalse(failed["passed"])
        for stage in ("review", "test"):
            self.assertTrue(failed["template"][stage]["passed"])
        self.assertEqual([r["id"] for r in failed["results"] if not r["passed"]], ["AC-02", "AC-03"])
        final = self.pump()
        self.assertEqual(final["workflow"]["status"], "completed", final["workflow"]["stages"])
        self.assertCountEqual(self.calls[2:], ["operator", "replacement"])
        self.assertEqual(final["business_gate"]["status"], "passed")
        old, passed = final["business_gate"]["history"]
        self.assertEqual(old, failed)
        self.assertTrue(passed["passed"])
        self.assertEqual(passed["group"], final["commit_group"]["id"])
        self.assertNotEqual(passed["group"], failed["group"])
        self.assertEqual([r["passed"] for r in passed["results"]], [True] * 3)
        self.assertEqual(final["version"], 1)
        confirmation = final["completion"]["confirmation"]
        self.assertEqual(confirmation["group"], passed["group"])
        record = self.op("complete_delivery", **confirmation)
        self.assertEqual(record["group"], final["commit_group"])

    def test_valid_stock_commit_is_reused_and_retested(self):
        self.initial["stock"] = STOCK
        failed = self.pump(pause=True)
        final = self.pump()
        self.assertEqual(final["workflow"]["status"], "completed", final["workflow"]["stages"])
        self.assertEqual(self.calls, ["edits", "edits", "operator"])
        self.assertEqual(final["business_gate"]["status"], "passed")
        prior, fixed = [{r["repo"]: r["commit"] for r in run["commit_group"]["commits"]}
                        for run in (failed, final)]
        self.assertEqual(prior["stock"], fixed["stock"])
        self.assertNotEqual(prior["orders"], fixed["orders"])

    def test_revocation_during_repair_prevents_replacement_group_and_completion(self):
        self.initial["stock"] = STOCK
        failed = self.pump(pause=True)
        self.revoke_during_repair = True
        with patch("rdplatform.tracked.TrackedDelivery.commit_candidate") as commit:
            stopped = self.pump()
            commit.assert_not_called()
        self.assertEqual(stopped["workflow"]["status"], "blocked", stopped["workflow"]["stages"])
        self.assertEqual(self.calls, ["edits", "edits", "operator"])
        self.assertEqual(stopped["commit_group"], failed["commit_group"])
        self.assertEqual(stopped["business_gate"]["history"], failed["business_gate"]["history"])
        self.assert_blocked(stopped)
        with self.assertRaises(PlatformError):
            self.op("retry_workflow", run=self.key)
