import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from rdplatform import server, supervisor_lock


CRASHABLE_OWNER = """
import sys
from pathlib import Path
from rdplatform.supervisor_lock import claim

with claim(sys.argv[1]):
    Path(sys.argv[2]).touch()
    sys.stdin.read()
"""


class SupervisorLockTests(unittest.TestCase):
    def test_canonical_alias_cannot_claim_existing_supervisor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            alias = root / "alias"
            with supervisor_lock.claim(data_dir):
                try:
                    alias.symlink_to(data_dir, target_is_directory=True)
                except OSError as error:
                    if os.name != "nt":
                        raise
                    self.skipTest(str(error))
                with self.assertRaisesRegex(supervisor_lock.SupervisorUnavailable, "已有.*运行"):
                    with supervisor_lock.claim(alias):
                        self.fail("A canonical alias obtained a second supervisor lock")

    def test_server_uses_locked_directory_after_alias_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original, replacement, alias = (root / name for name in ("original", "replacement", "active"))
            original.mkdir()
            replacement.mkdir()
            try:
                alias.symlink_to(original, target_is_directory=True)
            except OSError as error:
                if os.name != "nt":
                    raise
                self.skipTest(str(error))
            claim = supervisor_lock.claim

            @contextmanager
            def rotate_after_claim(data_dir):
                with claim(data_dir) as locked:
                    alias.unlink()
                    alias.symlink_to(replacement, target_is_directory=True)
                    yield locked

            with patch.object(supervisor_lock, "claim", rotate_after_claim), patch.object(server, "_run") as run:
                with patch.object(sys, "argv", ["rdplatform.server", "--data-dir", str(alias)]):
                    server.main()
            self.assertEqual(run.call_args.args[0].data_dir, original)

    def test_claims_on_different_directories_and_reuses_the_stable_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "first"
            lock = data_dir / supervisor_lock.LOCK_NAME
            with supervisor_lock.claim(data_dir), supervisor_lock.claim(root / "second"):
                original = lock.stat()
            with supervisor_lock.claim(data_dir):
                self.assertTrue(os.path.samestat(original, lock.stat()))

    def test_rejects_symlink_at_lock_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "unrelated"
            target.write_bytes(b"unchanged")
            lock = root / supervisor_lock.LOCK_NAME
            try:
                lock.symlink_to(target)
            except OSError as error:
                if os.name != "nt":
                    raise
                self.skipTest(str(error))
            with self.assertRaises(supervisor_lock.SupervisorUnavailable):
                with supervisor_lock.claim(root):
                    self.fail("A symlink was accepted as the supervisor lock")
            self.assertEqual(target.read_bytes(), b"unchanged")
            self.assertTrue(lock.is_symlink())

    def test_kernel_releases_claim_after_holder_crashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            ready = root / "ready"
            with subprocess.Popen((sys.executable, "-B", "-c", CRASHABLE_OWNER, str(data_dir), str(ready)),
                                  stdin=subprocess.PIPE) as child:
                try:
                    deadline = time.monotonic() + 8
                    while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(ready.exists(), "The child did not obtain the lock")
                    with self.assertRaises(supervisor_lock.SupervisorUnavailable):
                        with supervisor_lock.claim(data_dir):
                            self.fail("A live child and its parent claimed the same directory")
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=8)
            with supervisor_lock.claim(data_dir):
                self.assertTrue((data_dir / supervisor_lock.LOCK_NAME).is_file())
