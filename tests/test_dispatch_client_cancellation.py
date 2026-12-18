import sys
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

from rdplatform import access, dispatch_clients, maintenance, workflow
from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.workspace_cleanup import cleanup_workspace


ROOT = str(Path(__file__).resolve().parents[1])
WORKER_SCRIPT = """
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[2])
from rdplatform.dispatch_clients import serve_child

directory = Path(sys.argv[3])

class Executor:
    def _run_job(self, job):
        (directory / (job.run + '.entered')).write_text(str(os.getpid()))
        deadline = time.monotonic() + 8
        while not (directory / (job.run + '.ack')).exists() and time.monotonic() < deadline:
            time.sleep(0.01)

raise SystemExit(serve_child(Executor(), sys.argv[1]))
"""


class DispatchClientCancellationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temporary)
        self.root = Path(temporary.name)
        checkout = self.root / "orders"
        checkout.mkdir()
        GitWorkspace.git(checkout, "init", "--initial-branch=main")
        GitWorkspace.git(checkout, "commit", "--allow-empty", "-m", "订单基线")
        self.base = GitWorkspace.git(checkout, "rev-parse", "HEAD").stdout.strip()
        (checkout / "orders.py").write_text("ORDER_STATES = ['paid']\n")
        GitWorkspace.git(checkout, "add", "orders.py")
        GitWorkspace.git(checkout, "commit", "-m", "可核验的订单实现")
        self.commit = GitWorkspace.git(checkout, "rev-parse", "HEAD").stdout.strip()
        self.owner = Actor("项目负责人", "managed-cancellation", "owner", "owner")
        binding = RepoBinding(checkout, (sys.executable, "-c", "import orders; assert orders.ORDER_STATES == ['paid']"))
        self.platform = Platform(self.root / "state", {(self.owner.workspace, "orders"): binding}, dispatch_workers=2)
        maintenance.register_bootstrap(self.platform.store, (self.owner,))
        self.project = self.action("create_project", name="订单", mode="existing", repos="orders")["id"]
        employee = next(row for row in self.action("configure_employees") if row["role"] == "测试")
        self.employee = access.employee_id(employee)
        self.grant_test()

    def action(self, action, **payload):
        return self.platform.apply(self.owner, action, payload)

    def grant_test(self):
        self.action("set_access_grant", project=self.project, kind="employee", subject=self.employee,
                    repos=["orders"], environments={"test": ["test"]})

    def make_test_run(self, title):
        requirement = self.action("create_requirement", project=self.project, title=title,
                                  source="# 验收\n核对支付完成后的订单状态")
        identifier = requirement["id"]
        self.action("confirm", requirement=identifier, version=1)
        key = self.action("start_delivery", requirement=identifier, version=1, baselines={"orders": self.base})["key"]
        self.action("tracked_commit", run=key, repo="orders", commit=self.commit)
        self.action("start_workflow", run=key)
        with self.platform.store.transaction() as db:
            state = self.platform.store.load(db, self.owner.workspace)
            for step in state["runs"][key]["workflow"]["stages"][:3]:
                step["status"] = "completed"
            self.platform.store.save(db, self.owner.workspace, state)
        return identifier, key

    def wait_for(self, condition, description):
        deadline = monotonic() + 3
        while not condition():
            self.assertLess(monotonic(), deadline, description)
            sleep(0.01)

    def client(self, name):
        client = dispatch_clients.Client(name, (sys.executable, "-c", WORKER_SCRIPT, name, ROOT, str(self.root)),
                                         idle_timeout=6, job_timeout=8)
        self.addCleanup(client.close)
        client.start()
        return client

    def start_tick(self, client, key):
        outcome = []

        def run():
            try:
                outcome.append(self.platform.dispatch.tick(client=client))
            except Exception as error:
                outcome.append(error)

        thread = Thread(target=run, daemon=True)
        thread.start()

        def stop():
            if thread.is_alive():
                client.close()
                thread.join(3)

        self.addCleanup(stop)
        marker = self.root / (key + ".entered")
        self.wait_for(lambda: marker.exists() and marker.stat().st_size, "managed child did not start the leased task")
        self.assertEqual(marker.read_text(), str(client.pid))
        return thread, outcome, self.platform.dispatch._client_assignments[client.identifier]

    def finish_before_ack(self, job):
        receipts = self.platform.tracked.verify(job.workspace, job.snapshot)
        self.assertTrue(self.platform.dispatch.finish(job, receipts))

    def test_superseded_process_is_reclaimed_while_other_client_finishes_without_restart(self):
        identifier, old_key = self.make_test_run("被 v2 替代的测试")
        _, live_key = self.make_test_run("可独立完成的另一测试")
        first, second = self.client("local-worker-1"), self.client("local-worker-2")
        first_pid, second_pid = first.pid, second.pid
        self.assertNotEqual(first_pid, second_pid)

        with patch.object(dispatch_clients, "LEASE_POLL_SECONDS", 0.025):
            old, old_outcome, old_job = self.start_tick(first, old_key)
            live, live_outcome, live_job = self.start_tick(second, live_key)
            self.action("revise", requirement=identifier, source="# 验收\n校验退款完成后的订单状态")
            self.action("confirm", requirement=identifier, version=2)

            old.join(2)
            self.assertFalse(old.is_alive(), "superseded job still holds a managed worker until the idle watchdog")
            self.assertEqual(old_outcome, [True])
            self.assertFalse(first.online)
            self.assertEqual(first.watchdog["stalls"], 0)
            self.assertFalse(self.platform.dispatch.finish(old_job, []))
            old_view = self.platform.view(self.owner)["runs"][old_key]
            self.assertEqual(old_view["status"], "superseded")
            self.assertNotIn("recovery", old_view["workflow"]["stages"][-1])

            self.finish_before_ack(live_job)
            # Persisting success clears the lease before the child acknowledges its pipe reply.
            sleep(0.1)
            self.assertTrue(live.is_alive())
            (self.root / (live_key + ".ack")).touch()
            live.join(3)
            self.assertEqual(live_outcome, [True])
            self.assertEqual(second.pid, second_pid)
            self.assertEqual(second.watchdog["stalls"], 0)
            self.assertEqual(self.platform.view(self.owner)["runs"][live_key]["status"], "tracked_verified")

            _, next_key = self.make_test_run("回收客户端承接新的固定提交")
            first.start()
            self.assertNotEqual(first.pid, first_pid)
            next_thread, next_outcome, next_job = self.start_tick(first, next_key)
            self.finish_before_ack(next_job)
            (self.root / (next_key + ".ack")).touch()
            next_thread.join(3)
            self.assertEqual(next_outcome, [True])
            next_view = self.platform.view(self.owner)["runs"][next_key]
            self.assertEqual(next_view["validation"][0]["commit"], self.commit)

    def test_revoke_and_regrant_does_not_revive_old_job(self):
        _, key = self.make_test_run("撤销正在执行的测试授权")
        dispatcher = self.platform.dispatch
        _, job = dispatcher.advance()
        self.assertEqual(job.run, key)
        self.assertIsNone(dispatcher._client_lease_state(job))

        self.action("revoke_access_grant", project=self.project, kind="employee", subject=self.employee)
        self.assertEqual(dispatcher._client_lease_state(job), "cancelled")
        self.assertFalse(dispatcher.finish(job, []))
        self.grant_test()
        self.assertEqual(dispatcher._client_lease_state(job), "cancelled")
        self.assertFalse(dispatcher.finish(job, []))
        self.assertNotIn("recovery", self.platform.view(self.owner)["runs"][key]["workflow"]["stages"][-1])

    def test_lease_expiry_is_not_cancellation(self):
        _, key = self.make_test_run("同一岗位的租约超时")
        dispatcher = self.platform.dispatch
        with patch.object(workflow, "time", return_value=1_800_000_000) as clock:
            _, job = dispatcher.advance()
            self.assertEqual(job.run, key)
            self.assertIsNone(dispatcher._client_lease_state(job))
            clock.return_value += workflow.LEASE_SECONDS + 1
            self.assertEqual(dispatcher._client_lease_state(job), "expired")
            dispatcher._record_interruption(job, reason="executor_stalled")
        step = self.platform.view(self.owner)["runs"][key]["workflow"]["stages"][-1]
        self.assertEqual(step["recovery"]["automatic_restarts"], 1)
