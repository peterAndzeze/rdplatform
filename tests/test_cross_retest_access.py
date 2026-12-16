"""Exercise authorization changes against real pinned four-repository groups."""

import json
import unittest
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.checks import isolation_available
from rdplatform.domain import Actor, PlatformError
from rdplatform.tracked import IntegrationBinding
from tests import test_cross_retest as fixture


@unittest.skipUnless(isolation_available(), "uses the macOS check sandbox")
class CrossRetestAccessTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.CrossRetestTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.platform = f.platform
        self.key = f.deliver(1)
        self.editor = Actor("门店测试负责人", "lab", "editor", "joint-editor")
        maintenance.register_bootstrap(self.platform.store, [f.owner, self.editor])
        self.grant(f.provider, fixture.PROVIDER)

    def grant(self, project, repos, permissions=("read", "test")):
        self.f.act("set_access_grant", project=project, kind="member", subject=self.editor.identity,
                   repos=list(repos), environments={"test": list(permissions)})

    def preview(self, actor=None):
        return self.platform.apply(actor or self.f.owner, "preview_cross_retest", {"run": self.key})

    def action(self, name, row, actor=None, **extra):
        payload = {"run": self.key, "id": row["id"], "proof": row["proof"], **extra}
        return self.platform.apply(actor or self.f.owner, name + "_cross_retest", payload)["rows"][0]

    def queue(self):
        return self.action("create", self.preview()["rows"][0])

    def change_employee(self):
        f = self.f
        f.act("revoke_access_grant", project=f.consumer, kind="employee", subject=f.tester)
        self.assertFalse(self.preview()["rows"][0]["action"])
        f.act("set_access_grant", project=f.consumer, kind="employee", subject=f.tester,
              repos=list(fixture.CONSUMER), environments={"test": ["test"]})

    def test_both_project_and_environment_permissions_before_lookup_and_after_regrant(self):
        f = self.f
        self.assertFalse(self.preview(self.editor)["rows"])
        self.grant(f.consumer, ["store"])
        self.assertFalse(self.preview(self.editor)["rows"])
        self.grant(f.consumer, fixture.CONSUMER, [])
        self.assertFalse(self.preview(self.editor)["rows"])
        self.grant(f.consumer, fixture.CONSUMER, ["read"])
        self.assertIsNone(self.preview(self.editor)["rows"][0]["proof"])
        self.grant(f.consumer, fixture.CONSUMER)
        row = self.preview(self.editor)["rows"][0]
        with self.assertRaises(PlatformError):
            self.action("create", row, f.owner)
        task = self.action("create", row, self.editor)
        f.act("revoke_access_grant", project=f.consumer, kind="member", subject=self.editor.identity)
        self.assertNotIn("门店收银", json.dumps(self.preview(self.editor), ensure_ascii=False))
        self.assertNotIn(task["task"], json.dumps(self.platform.view(self.editor)))
        self.grant(f.consumer, fixture.CONSUMER)
        with self.assertRaises(PlatformError):
            self.action("execute", task, self.editor)
        self.assertEqual(self.preview()["rows"][0]["action"], "create")
        self.assertNotEqual(task["task"], self.queue()["task"])

    def test_employee_changed_during_script_cannot_write_or_replay_old_task(self):
        task = self.queue()
        original = self.platform.tracked.check_snapshot
        confirmation = self.platform.view(self.f.owner)["runs"][self.key]["completion"]["confirmation"]

        def change(*args, **kwargs):
            with self.assertRaisesRegex(PlatformError, "正在测试"):
                self.f.act("complete_delivery", **confirmation)
            with self.assertRaisesRegex(PlatformError, "正在进行"):
                self.action("execute", task)
            result = original(*args, **kwargs)
            self.change_employee()
            return result

        with patch.object(self.platform.tracked, "check_snapshot", side_effect=change):
            with self.assertRaisesRegex(PlatformError, "已变化"):
                self.action("execute", task)
        row = self.preview()["rows"][0]
        self.assertIsNone(row["receipt"])
        self.assertEqual(row["action"], "create")
        with self.assertRaises(PlatformError):
            self.action("execute", task)
        self.assertNotEqual(task["task"], self.queue()["task"])

    def test_missing_preset_and_untrusted_payload_or_changed_script_are_rejected(self):
        registry = self.platform.tracked.integrations
        key = ("lab", frozenset(fixture.MODULES))
        original = registry.pop(key)
        row = self.preview()["rows"][0]
        self.assertEqual(row["status"], "unavailable")
        self.assertFalse(row["action"])
        self.assertIn("脚本", row["reason"])
        registry[key] = IntegrationBinding("orders", "joint.py", "wrong driver")
        self.assertFalse(self.preview()["rows"][0]["action"])
        registry[key] = original
        fresh = self.preview()["rows"][0]
        with self.assertRaises(PlatformError):
            self.action("create", fresh, script="joint.py")
        task = self.action("create", fresh)
        with self.assertRaises(PlatformError):
            self.action("create", fresh)
        registry[key] = IntegrationBinding("store", "joint.py", "changed driver")
        with self.assertRaises(PlatformError):
            self.action("execute", task)
        self.assertEqual(self.preview()["rows"][0]["action"], "create")

    def test_rechecked_service_or_withdrawn_link_invalidates_local_task(self):
        f = self.f
        task = self.queue()
        row, = f.act("preview_service_map", project=f.provider)["rows"]
        f.act("review_service_map", project=f.provider, id=row["id"], proof=row["proof"],
              status="pending", note="核实服务归属")
        self.assertFalse(self.preview()["rows"])
        row, = f.act("preview_service_map", project=f.provider)["rows"]
        f.act("review_service_map", project=f.provider, id=row["id"], proof=row["proof"],
              status="confirmed", note="已核实")
        with self.assertRaises(PlatformError):
            self.action("execute", task)
        new = self.queue()
        f.review(f.consumer, "store")
        self.assertFalse(self.preview()["rows"])
        with self.assertRaises(PlatformError):
            self.action("execute", new)

    def test_failed_retries_are_deduplicated_and_bad_group_cannot_clear_the_gate(self):
        task = self.queue()
        failed = self.action("execute", task)
        with self.assertRaises(PlatformError):
            self.action("execute", task)
        output = 'private console log\n{"group":"old","scenarios":[{"id":"AC-03","passed":true}]}'
        with patch.object(self.platform.tracked, "check_snapshot", return_value=(0, output, 5)):
            bad = self.action("execute", failed)
        self.assertEqual(bad["status"], "failed")
        self.assertEqual(bad["history"], [failed["receipt"]])
        self.assertFalse(bad["receipt"]["scenarios"])
        self.assertNotIn("private console", json.dumps(bad))
        self.change_employee()
        replaced = self.queue()
        self.assertEqual(replaced["history"], [bad["receipt"], failed["receipt"]])
        self.assertIsNone(replaced["receipt"])
        self.assertIsNone(self.platform.view(self.f.owner)["runs"][self.key]["completion"]["confirmation"])

    def test_consumer_revision_keeps_old_failure_readonly_and_ac_number_alone_cannot_clear_it(self):
        f = self.f
        failed = self.action("execute", self.queue())
        self.assertTrue(self.platform.view(f.owner)["runs"][self.key]["completion"]["cross_retest_blocked"])
        f.act("revise", requirement=f.consumer_req,
              source=fixture.STORE_SOURCE.replace("重试同一请求后小票数量不变", "核对调用日志"))
        f._deliver(f.consumer_req, 2, fixture.CONSUMER)
        new, history = self.preview()["rows"]
        self.assertEqual(history["receipt"], failed["receipt"])
        self.assertFalse(history["action"] or history["proof"])
        self.assertNotEqual(history["cases"], new["cases"])
        self.assertEqual(new["scenarios"], history["scenarios"])
        self.assertNotEqual(new["group"], history["group"])
        with self.assertRaises(PlatformError):
            self.action("execute", failed)
        task = self.action("create", new)
        actual = self.platform.tracked.integrate

        def passing_stub(*args, **kwargs):
            result = actual(*args, **kwargs)
            result["output"] = json.dumps({"group": result["group"], "scenarios": [
                {"id": case, "passed": True} for case in new["scenarios"]]})
            return result

        with patch.object(self.platform.tracked, "integrate", side_effect=passing_stub):
            self.assertEqual(self.action("execute", task)["status"], "passed")
        self.assertIsNone(self.platform.view(f.owner)["runs"][self.key]["completion"]["confirmation"])
        self.grant(f.consumer, ["store"])
        self.assertEqual(self.preview(self.editor)["rows"], [])
