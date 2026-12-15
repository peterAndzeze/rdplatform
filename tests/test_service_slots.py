"""Service candidate isolation and integrity, independent of the rollout state machine."""

import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from rdplatform import service_slots
from rdplatform.checks import isolation_available
from rdplatform.deployments import TestDeployments
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding, TrackedDelivery
from tests.workspace_cleanup import cleanup_workspace


class ServiceSlotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        root = Path(temp.name).resolve()
        self.tracked = TrackedDelivery({}, root / "locks")
        self.worker = TestDeployments(None, self.tracked, root / "test")
        self.release = {"id": "TD-1234", "group": {"id": "CG-example", "commits": []},
                        "integration": {"sha256": sha256(b"pass").hexdigest()},
                        "smoke_sha256": None, "status": "installing", "rollout": {"services": []}}
        self.args = self.worker, "lab", "P-A", self.release
        base = self.worker._release_path(*self.args[1:])
        self.bundle = base / "source"
        self.bundle.mkdir(parents=True)
        (base / "archives").mkdir()
        (self.bundle / "_acceptance.py").write_bytes(b"pass")
        for repo, deps in [("orders", ["stock"]), ("stock", [])]:
            source = root / repo
            source.mkdir()
            GitWorkspace.git(source, "init", "--initial-branch=main")
            (source / "data").write_text(repo)
            (source / "probe.py").write_text(
                "import os, json\nfrom pathlib import Path\n"
                "m = json.loads(Path(os.environ['AI_RD_REPO_MANIFEST']).read_text())\n"
                "assert m['group'] == 'CG-example'\n"
                "assert set(m['repositories']) == {'stock', Path('data').read_text()}\n"
                "assert (Path('..') / m['repositories']['stock']['path'] / 'data').read_text() == 'stock'\n"
                "try: Path('data').write_text('changed')\n"
                "except PermissionError: pass\n"
                "else: raise RuntimeError('candidate was writable')\n")
            GitWorkspace.git(source, "add", ".")
            GitWorkspace.git(source, "commit", "-m", repo)
            commit = GitWorkspace.git(source, "rev-parse", "HEAD").stdout.strip()
            binding = RepoBinding(source, (sys.executable, "-B", "probe.py"), f"核验 {repo}")
            self.tracked.repos["lab", repo] = binding
            self.release["group"]["commits"].append({"repo": repo, "commit": commit, "base": commit})
            self.release["rollout"]["services"].append({"repo": repo, "commit": commit, "requires": deps,
                "status": "pending", "check_sha256": service_slots.check_digest(binding)})
            self.tracked._extract(binding, commit, base / "archives" / (repo + ".zip"), self.bundle / repo)
        self.orders, self.stock = self.release["rollout"]["services"]
        self.release["rollout"]["services"].reverse()
        (self.bundle / "manifest.json").write_text(json.dumps(self.worker._manifest(self.release)))
        self.release["installed"] = self.worker._version_rows(base, self.release)

    def install(self, service):
        return service_slots.install(*self.args, service, ())

    def verify(self, service):
        return service_slots.verify(*self.args, service)

    @unittest.skipUnless(isolation_available(), "requires macOS sandbox")
    def test_actual_sandbox_reads_only_ready_dependencies_then_rechecks_after_restart(self):
        with self.assertRaises(PlatformError):
            self.install(self.orders)
        self.assertIs(type(self.install(self.stock)), int)
        self.stock["status"] = "ready"
        upstream = self.verify(self.stock)
        self.assertNotEqual(upstream, self.bundle / "stock")
        self.assertFalse((upstream / "data").samefile(self.bundle / "stock/data"))
        self.assertGreaterEqual(self.install(self.orders), 0)
        client = self.verify(self.orders)
        self.assertEqual((client / "data").read_text(), "orders")
        with patch.object(self.tracked, "check_snapshot", wraps=self.tracked.check_snapshot) as check:
            self.install(self.orders)
            check.assert_called_once()
            self.assertTrue(check.call_args.kwargs["isolated"])
        self.assertEqual(self.verify(self.orders), client)
        service_slots.remove(*self.args, self.orders)
        service_slots.remove(*self.args, self.orders)
        self.assertFalse(client.exists())
        self.assertEqual(self.verify(self.stock), upstream)
        service_slots.remove(*self.args, self.stock)
        self.assertFalse(upstream.exists())
        self.assertEqual(self.worker._check_bundle(*self.args[1:]), self.bundle)

    def test_frozen_command_and_suite_must_match_before_running(self):
        binding = self.tracked.repos["lab", "stock"]
        with patch.object(self.tracked, "check_snapshot") as check:
            for other in (replace(binding, suite="另一套"), replace(binding, test_command=("other",))):
                self.tracked.repos["lab", "stock"] = other
                with self.assertRaises(PlatformError):
                    self.install(self.stock)
            with self.assertRaises(PlatformError):
                service_slots.check_digest(replace(binding, test_command=()))
            check.assert_not_called()

    def test_failed_check_has_no_runnable_copy_and_does_not_return_logs(self):
        with patch.object(self.tracked, "check_snapshot", return_value=(1, "private-operator-output", 21)):
            with self.assertRaises(PlatformError) as failure:
                self.install(self.stock)
            self.assertNotIn("private-operator-output", str(failure.exception))
        with self.assertRaises(PlatformError):
            self.verify(self.stock)

    def test_changed_candidate_is_never_healed_in_place_or_used_as_a_dependency(self):
        with patch.object(self.tracked, "check_snapshot", return_value=(0, "", 9)) as check:
            self.assertEqual(self.install(self.stock), 9)
            self.stock["status"] = "ready"
            (self.verify(self.stock) / "data").write_text("changed")
            for action in (lambda: self.install(self.stock), lambda: self.verify(self.stock),
                           lambda: self.install(self.orders)):
                with self.assertRaises(PlatformError):
                    action()
            check.assert_called_once()
        self.assertEqual((self.bundle / "stock/data").read_text(), "stock")

    def test_legacy_bundle_mutation_and_mixed_commits_stop_install(self):
        with patch.object(self.tracked, "check_snapshot") as check:
            with self.assertRaises(PlatformError):
                self.install(dict(self.stock, commit=self.orders["commit"]))
            (self.bundle / "orders/data").write_text("broken")
            with self.assertRaises(PlatformError):
                self.install(self.stock)
            check.assert_not_called()

    def test_successful_slot_is_readable_but_cannot_be_withdrawn_or_relabelled(self):
        with patch.object(self.tracked, "check_snapshot", return_value=(0, "", 1)):
            self.install(self.stock)
        self.release["status"] = "passed"
        path = self.verify(self.stock)
        with self.assertRaises(PlatformError):
            service_slots.remove(*self.args, self.stock)
        replacement = deepcopy(self.release)
        replacement["id"] = "TD-4321"
        replacement["status"] = "installing"
        with patch.object(self.worker, "_check_bundle", return_value=self.bundle), \
             patch.object(self.tracked, "check_snapshot", return_value=(0, "", 1)):
            other = self.args[:3] + (replacement, self.stock)
            service_slots.install(*other, ())
            new = service_slots.verify(*other)
            stash = path.parent.with_name("previous")
            new.parent.rename(stash)
            path.parent.rename(new.parent)
            with self.assertRaises(PlatformError):
                service_slots.verify(*other)
            with self.assertRaises(PlatformError):
                service_slots.remove(*other)
            self.assertTrue(new.exists())

    def test_cleanup_rejects_symbolic_links_and_shared_files(self):
        with patch.object(self.tracked, "check_snapshot", return_value=(0, "", 1)):
            self.install(self.stock)
        path = self.verify(self.stock)
        moved = path.parent.with_name("moved")
        path.parent.rename(moved)
        path.parent.symlink_to(moved, target_is_directory=True)
        for action in (lambda: self.verify(self.stock), lambda: service_slots.remove(*self.args, self.stock)):
            with self.assertRaises(PlatformError):
                action()
        self.assertTrue((moved / path.name / "data").is_file())
        path.parent.unlink()
        moved.rename(path.parent)
        data = path / "data"
        data.unlink()
        os.link(self.bundle / "stock/data", data)
        with self.assertRaises(PlatformError):
            self.verify(self.stock)
        self.assertEqual((self.bundle / "stock/data").read_text(), "stock")
