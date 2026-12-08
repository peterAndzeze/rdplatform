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


class DispatchClientProtocolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def client(self, name):
        client = dispatch_clients.Client(name, [sys.executable, "-c", WORKER_SCRIPT, name, ROOT])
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
