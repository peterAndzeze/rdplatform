import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from rdplatform import dispatch_clients
from rdplatform.workflow import StageJob


ROOT = str(Path(__file__).resolve().parents[1])
WORKER_SCRIPT = """
import os, subprocess, sys, threading
from pathlib import Path

sys.path.insert(0, sys.argv[2])
from rdplatform.dispatch_clients import serve_child

class TestExecutor:
    def _run_job(self, job):
        marker = Path(job.snapshot["marker"])
        if job.stage == "exit":
            os._exit(21)
        if job.stage == "stdio":
            script = "import os, stat; print(stat.S_ISCHR(os.fstat(0).st_mode) and os.read(0, 1) == b'')"
            nested = subprocess.check_output([sys.executable, "-c", script], text=True, timeout=5)
            marker.write_text(nested.strip())
            return
        if job.stage == "lock":
            import fcntl
            with marker.with_suffix(".lock").open("wb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                marker.write_text("locked")
                threading.Event().wait(8)
            return
        marker.write_text(f"{os.getpid()} {job.lease}")
        if job.stage == "report-progress":
            from rdplatform.dispatch_clients import report_progress
            for _ in range(10):
                report_progress()
                threading.Event().wait(0.04)
        if job.stage == "wait":
            threading.Event().wait(8)

raise SystemExit(serve_child(TestExecutor(), sys.argv[1]))
"""
SUPERVISOR_SCRIPT = """
import sys

sys.path.insert(0, sys.argv[1])
from rdplatform.dispatch_clients import Client
from rdplatform.workflow import StageJob

client = Client("local-worker-test", [sys.executable, "-c", sys.argv[3], "local-worker-test", sys.argv[1]])
client.start()
client.run(StageJob("fixture", "req-fixture-v1", 1, "lease", 0, {"marker": sys.argv[2]}, "lock"))
"""
WATCHDOG_SCRIPT = """
import json, os, sys, time
from pathlib import Path

name = sys.argv[1]

def send(message):
    print(json.dumps(message), flush=True)

send({"op": "ready", "client": name, "pid": os.getpid(), "nonce": os.environ["AI_RD_DISPATCH_CLIENT_NONCE"]})
if name in {"no-input", "partial-input"}:
    if name == "partial-input":
        sys.stdin.buffer.read(1)
        Path(sys.argv[3]).write_text("received")
    time.sleep(8)
    raise SystemExit(0)

for line in sys.stdin:
    job = json.loads(line)["job"]
    lease, stage = job["lease"], job["stage"]
    Path(job["snapshot"]["marker"]).write_text(str(os.getpid()))
    if stage == "hang":
        time.sleep(8)
    if stage in {"continuous", "wrong-lease"}:
        for _ in range(100):
            send({"op": "progress", "lease": "unrelated" if stage == "wrong-lease" else lease})
            time.sleep(0.04)
    send({"op": "done", "lease": lease})
"""


class DispatchClientProtocolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def client(self, name, *, script=WORKER_SCRIPT, script_args=(), **options):
        command = [sys.executable, "-c", script, name, ROOT, *script_args]
        client = dispatch_clients.Client(name, command, **options)
        self.addCleanup(client.close)
        client.start()
        return client

    def job(self, lease, stage="test"):
        return StageJob("fixture", "req-fixture-v1", 1, lease, 0,
                        {"marker": str(self.directory / lease)}, stage)

    def wait_for_marker(self, marker):
        deadline = time.monotonic() + 8
        while not marker.exists() or not marker.stat().st_size:
            self.assertLess(time.monotonic(), deadline, "test worker did not enter its job")
            time.sleep(0.01)

    def test_two_clients_acknowledge_their_jobs_from_distinct_processes(self):
        first, second = self.client("first"), self.client("second")
        self.assertNotEqual(first.pid, second.pid)
        for client, lease in [(first, "a"), (second, "b")]:
            client.run(self.job(lease))
            self.assertEqual((self.directory / lease).read_text(), f"{client.pid} {lease}")

    def test_child_restart_replaces_the_process_after_interrupted_job(self):
        client = self.client("first")
        pid = client.pid
        with self.assertRaises(dispatch_clients.ClientInterrupted):
            client.run(self.job("dead", "exit"))
        self.assertFalse(client.online)
        client.start()
        self.assertNotEqual(pid, client.pid)
        client.run(self.job("later"))
        self.assertEqual((self.directory / "later").read_text(), f"{client.pid} later")

    def test_close_interrupts_a_waiting_exchange(self):
        client = self.client("first")
        interrupted = Event()

        def run():
            try:
                client.run(self.job("active", "wait"))
            except dispatch_clients.ClientInterrupted:
                interrupted.set()

        waiter = Thread(target=run, daemon=True)
        waiter.start()
        self.wait_for_marker(self.directory / "active")
        client.close()
        self.assertTrue(interrupted.wait(3))
        waiter.join(timeout=3)
        self.assertFalse(waiter.is_alive())
        with self.assertRaises(dispatch_clients.ClientInterrupted):
            client.start()

    def test_stdout_reply_protocol_does_not_share_stdin_with_job_children(self):
        client = self.client("first")
        client.run(self.job("stdin", "stdio"))
        self.assertEqual((self.directory / "stdin").read_text(), "True")

    def test_startup_without_handshake_is_bounded(self):
        client = dispatch_clients.Client("first", [sys.executable, "-c", "import time; time.sleep(90)"])
        self.addCleanup(client.close)
        started = time.monotonic()
        with patch.object(dispatch_clients, "STARTUP_TIMEOUT", 0.15):
            with self.assertRaises(dispatch_clients.ClientInterrupted):
                client.start()
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(client.online)

    def test_online_child_that_stops_progress_is_retired_and_replaced(self):
        client = self.client("watchdog", script=WATCHDOG_SCRIPT, idle_timeout=0.25, job_timeout=2)
        first = client.pid
        with self.assertRaises(dispatch_clients.ClientStalled) as error:
            client.run(self.job("stall", "hang"))
        self.assertEqual(error.exception.reason, "progress_timeout")
        self.assertEqual((self.directory / "stall").read_text(), str(first))
        self.assertFalse(client.online)

        client.start()
        self.assertNotEqual(client.pid, first)
        client.run(self.job("resumed"))
        self.assertEqual((self.directory / "resumed").read_text(), str(client.pid))

    def test_matching_progress_extends_idle_within_the_hard_job_deadline(self):
        client = self.client("watchdog", idle_timeout=0.25, job_timeout=2)
        first = client.pid
        client.run(self.job("healthy", "report-progress"))
        self.assertEqual(client.pid, first)
        self.assertEqual((self.directory / "healthy").read_text(), f"{first} healthy")

    def test_continuous_progress_cannot_extend_the_hard_job_deadline(self):
        client = self.client("watchdog", script=WATCHDOG_SCRIPT, idle_timeout=0.25, job_timeout=0.7)
        with self.assertRaises(dispatch_clients.ClientStalled) as error:
            client.run(self.job("runaway", "continuous"))
        self.assertEqual(error.exception.reason, "job_timeout")
        self.assertFalse(client.online)

    def test_progress_with_an_unrelated_lease_cannot_keep_the_client_alive(self):
        client = self.client("watchdog", script=WATCHDOG_SCRIPT, idle_timeout=0.25, job_timeout=2)
        started = time.monotonic()
        with self.assertRaises(dispatch_clients.ClientInterrupted):
            client.run(self.job("wrong-progress", "wrong-lease"))
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertFalse(client.online)

    def test_loss_of_durable_lease_retires_the_current_client(self):
        client = self.client("watchdog", script=WATCHDOG_SCRIPT, idle_timeout=3, job_timeout=5)
        first = client.pid
        marker = self.directory / "leased"
        with self.assertRaises(dispatch_clients.ClientStalled) as error:
            client.run(self.job("leased", "hang"), lease_expired=marker.exists)
        self.assertEqual(error.exception.reason, "lease_timeout")
        self.assertEqual(marker.read_text(), str(first))
        self.assertFalse(client.online)

    def test_watchdog_also_bounds_writing_a_job_when_the_child_does_not_read(self):
        client = self.client("no-input", script=WATCHDOG_SCRIPT, idle_timeout=0.25, job_timeout=0.7)
        large_job = StageJob("fixture", "req-fixture-v1", 1, "large", 0, {"source": "x" * (1 << 20)}, "test")
        started = time.monotonic()
        with self.assertRaises(dispatch_clients.ClientStalled) as error:
            client.run(large_job)
        self.assertEqual(error.exception.reason, "send_timeout")
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(client.online)

    def test_blocked_job_write_retires_client_when_the_durable_lease_expires(self):
        marker = self.directory / "lease-expired-while-writing"
        client = self.client("partial-input", script=WATCHDOG_SCRIPT, script_args=(str(marker),),
                             idle_timeout=1, job_timeout=2)
        job = StageJob("fixture", "req-fixture-v1", 1, "send-lease", 0, {"source": "x" * (1 << 20)}, "test")

        with patch("rdplatform.dispatch_clients.LEASE_POLL_SECONDS", 0.025):
            with self.assertRaises(dispatch_clients.ClientStalled) as error:
                client.run(job, lease_expired=marker.exists)

        self.assertEqual(marker.read_text(), "received")
        self.assertEqual(error.exception.reason, "lease_timeout")
        self.assertEqual(client.watchdog["stalls"], 1)
        self.assertFalse(client.online)

    def test_close_interrupts_a_blocked_job_write(self):
        marker = self.directory / "started-reading"
        client = self.client("partial-input", script=WATCHDOG_SCRIPT, script_args=(str(marker),))
        large_job = StageJob("fixture", "req-fixture-v1", 1, "large", 0, {"source": "x" * (1 << 20)}, "test")
        interrupted = Event()

        def run():
            try:
                client.run(large_job)
            except dispatch_clients.ClientInterrupted:
                interrupted.set()

        waiter = Thread(target=run, daemon=True)
        waiter.start()
        self.wait_for_marker(marker)
        self.assertTrue(waiter.is_alive())

        started = time.monotonic()
        client.close()
        self.assertTrue(interrupted.wait(3))
        waiter.join(timeout=3)
        self.assertFalse(waiter.is_alive())
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(client.online)

    @unittest.skipUnless(os.name == "posix", "requires a POSIX advisory file lock")
    def test_busy_child_releases_its_file_lock_if_supervisor_dies(self):
        import fcntl

        marker = self.directory / "worker"
        parent = subprocess.Popen([sys.executable, "-c", SUPERVISOR_SCRIPT, ROOT, str(marker), WORKER_SCRIPT],
                                  stdin=subprocess.DEVNULL)
        try:
            self.wait_for_marker(marker)
            parent.kill()
            parent.wait(timeout=3)
            deadline = time.monotonic() + 3
            with marker.with_suffix(".lock").open("rb") as handle:
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        self.assertLess(time.monotonic(), deadline, "worker retained the lock after supervisor loss")
                        time.sleep(0.025)
                    else:
                        break
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=3)


if __name__ == "__main__":
    unittest.main()
