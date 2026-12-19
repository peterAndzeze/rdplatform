import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import connect
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import access, maintenance, workflow
from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.workspace_cleanup import cleanup_workspace


class DispatchClientMonitorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temporary)
        root = Path(temporary.name)
        checkout = root / "orders"
        checkout.mkdir()
        GitWorkspace.git(checkout, "init", "--initial-branch=main")
        GitWorkspace.git(checkout, "commit", "--allow-empty", "-m", "订单校验基线")
        self.owner = Actor("负责人", "dispatch-monitor", "owner", "owner")
        self.viewer = Actor("审阅员", self.owner.workspace, "viewer", "viewer")
        self.platform = Platform(root / "state", {(self.owner.workspace, "orders"): RepoBinding(checkout, ())},
                                 dispatch_workers=2)
        maintenance.register_bootstrap(self.platform.store, (self.owner, self.viewer))
        self.project = self.action("create_project", name="订单", mode="existing", repos="orders")["id"]
        self.action("set_access_grant", project=self.project, kind="member", subject=self.viewer.identity,
                    repos=["orders"], environments={"test": ["read"]})
        self.clock = 1_800_000_000
        timer = patch.object(workflow, "time", side_effect=lambda: self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def action(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def new_run(self, title, *, project=None):
        requirement = self.action("create_requirement", project=project or self.project, title=title,
                                  source="# 验收\n校验订单状态")
        self.action("confirm", requirement=requirement["id"], version=1)
        run = self.action("start_delivery", requirement=requirement["id"], version=1)["key"]
        self.action("start_workflow", run=run)
        return run

    def timestamp(self, age):
        return datetime.fromtimestamp(self.clock - age, UTC).isoformat()

    def set_pending_stage(self, key, status, *, index=0, timestamp=None, **fields):
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            flow = state["runs"][key]["workflow"]
            for step in flow["stages"][:index]:
                step["status"] = "completed"
            flow.pop("started_at", None)
            step = flow["stages"][index]
            step.pop("queued_at", None)
            if timestamp is not None:
                step["queued_at"] = timestamp
            step.update(status=status, **fields)
            self.platform.store.save(db, self.owner.workspace, state)

    def set_process_clients(self):
        self.platform.dispatch.clients = (SimpleNamespace(online=True), SimpleNamespace(online=False))

    def test_counts_only_visible_queued_work_and_respects_delay_threshold(self):
        self.set_process_clients()
        stale = self.new_run("已达告警时长")
        recent = self.new_run("尚未达到告警时长")
        leased = self.new_run("已由测试员工领取")
        evidence = self.new_run("等待开发证据")
        ci = self.new_run("等待 CI 结果")
        hidden_project = self.action("create_project", name="内部订单", mode="existing", repos="orders")["id"]
        hidden = self.new_run("内部待领取任务", project=hidden_project)
        self.set_pending_stage(stale, "queued", timestamp=self.timestamp(30))
        self.set_pending_stage(recent, "waiting_retry", timestamp=self.timestamp(29))
        self.set_pending_stage(leased, "testing", index=3, timestamp=self.timestamp(60),
                               lease={"until": self.clock + 10}, recovery={"state": "recovering"})
        self.set_pending_stage(evidence, "waiting_evidence", index=1, timestamp=self.timestamp(60))
        self.set_pending_stage(ci, "waiting_ci", index=2, timestamp=self.timestamp(60))
        self.set_pending_stage(hidden, "queued", timestamp=self.timestamp(60))

        view = self.platform.view(self.viewer)
        self.assertNotIn(hidden, view["runs"])
        self.assertEqual(view["native_dispatch"], {
            "workers": 2, "local_model_slots": 1, "mode": "process", "clients": {"configured": 2, "online": 1},
            "queue": {"waiting": 2, "delayed": 1, "delay_seconds": 30},
        })
        self.assertEqual(self.platform.view(self.owner)["native_dispatch"]["queue"],
                         {"waiting": 3, "delayed": 2, "delay_seconds": 30})

        self.clock += 1
        self.assertEqual(self.platform.view(self.viewer)["native_dispatch"]["queue"],
                         {"waiting": 2, "delayed": 2, "delay_seconds": 30})

    def test_legacy_timestamps_and_thread_capacity_are_compatible(self):
        for title, queued_at in (("无时间戳", None), ("无效时间戳", "2026-28-77"), ("旧字段类型", 123)):
            self.set_pending_stage(self.new_run(title), "queued", timestamp=queued_at)

        self.assertEqual(self.platform.view(self.viewer)["native_dispatch"], {"workers": 2, "local_model_slots": 1})
        self.set_process_clients()
        self.assertEqual(self.platform.view(self.viewer)["native_dispatch"]["queue"],
                         {"waiting": 3, "delayed": 0, "delay_seconds": 30})

    def test_watchdog_logs_delayed_backlog_once_without_changing_state(self):
        run = self.new_run("等待执行的订单交付")
        self.set_pending_stage(run, "queued", timestamp=self.timestamp(30))
        samples = iter((False, False, True))
        stop = SimpleNamespace(wait=lambda _: next(samples))
        store = self.platform.store
        with store.transaction(write=False) as db:
            before = store.load(db, self.owner.workspace)

        with self.assertLogs(workflow.LOGGER, level="WARNING") as logged:
            self.platform.dispatch._watch_queue(stop)

        self.assertEqual([record.args for record in logged.records], [(1, 30)])
        with store.transaction(write=False) as db:
            self.assertEqual(store.load(db, self.owner.workspace), before)

    def test_executor_proof_tracks_lease_claim_without_exposing_token(self):
        run = self.new_run("固定测试快照")
        test_employee = next(row for row in self.action("configure_employees") if row["role"] == "测试")
        self.action("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(test_employee),
                    repos=["orders"], environments={"test": ["test"]})
        self.set_pending_stage(run, "queued", index=3)

        executor = {"id": "dispatch-2", "transport": "process"}
        _, job = self.platform.dispatch.advance(executor=executor)
        self.assertEqual((job.run, job.stage), (run, "test"))
        stage = self.platform.view(self.viewer)["runs"][run]["workflow"]["stages"][-1]
        self.assertEqual(stage["executor"], executor)
        self.assertNotIn("lease", stage)

        self.clock += workflow.LEASE_SECONDS + 1
        _, thread_job = self.platform.dispatch.advance()
        self.assertEqual((thread_job.run, thread_job.stage), (run, "test"))
        self.assertNotEqual(thread_job.lease, job.lease)
        stage = self.platform.view(self.viewer)["runs"][run]["workflow"]["stages"][-1]
        self.assertNotIn("executor", stage)
        self.assertNotIn("lease", stage)

    def test_lease_poll_does_not_wait_on_exclusive_database_lock(self):
        store = self.platform.store
        holder = connect(store.path)
        self.addCleanup(holder.close)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            job = workflow.StageJob(self.owner.workspace, "blocked", 1, "lease", 0, {}, "test")
            started = monotonic()
            self.assertFalse(self.platform.dispatch._client_lease_expired(job))
            self.assertLess(monotonic() - started, 1)
        finally:
            holder.rollback()

    def test_retired_expired_lease_can_record_interruption_but_cannot_write_test_result(self):
        run = self.new_run("租约失效后的同范围恢复")
        employee = next(row for row in self.action("configure_employees") if row["role"] == "测试")
        self.action("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(employee),
                    repos=["orders"], environments={"test": ["test"]})
        self.set_pending_stage(run, "queued", index=3)
        executor = {"id": "dispatch-1", "transport": "process"}
        _, job = self.platform.dispatch.advance(executor=executor)
        self.clock += workflow.LEASE_SECONDS + 1

        self.assertTrue(self.platform.dispatch._client_lease_expired(job))
        self.assertFalse(self.platform.dispatch.finish(job, []))
        self.platform.dispatch._record_interruption(job, reason="executor_stalled")
        step = self.platform.view(self.viewer)["runs"][run]["workflow"]["stages"][-1]
        self.assertEqual(step["recovery"]["reason"], "executor_stalled")
        self.assertEqual(step["recovery"]["automatic_restarts"], 1)
        self.assertFalse(self.platform.dispatch.finish(job, []))
