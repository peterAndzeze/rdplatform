import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import quality_scan
from rdplatform.coordination import commit_group
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding, TrackedDelivery
from tests.workspace_cleanup import cleanup_workspace


class QualityScanTests(unittest.TestCase):
    workspace = "quality-fixture"
    key = "req-quality-v1"
    placeholder = "rd_unreviewed_" + "delivery"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, scratch)
        self.root = Path(scratch.name)
        self.git = GitWorkspace(self.root)
        self.bases = {name: self.git.ensure(self.workspace, name) for name in ("orders", "audit")}
        self.paths = {name: self.git.directory(self.workspace, name) for name in self.bases}
        self.tracked = TrackedDelivery({
            (self.workspace, name): RepoBinding(path, ()) for name, path in self.paths.items()
        }, self.root / "locks")

    def commit(self, repo, files):
        root = self.paths[repo]
        for name, contents in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents)
        self.git.git(root, "add", "--", *files)
        self.git.git(root, "commit", "-m", "Freeze a synthetic check fixture")
        return self.git.git(root, "rev-parse", "HEAD").stdout.strip()

    def snapshot(self, **commits):
        tasks = [{"repo": repo, "base": base, "change": {"commit": commits.get(repo, base)}}
                 for repo, base in self.bases.items()]
        return {"key": self.key, "tasks": tasks, "commit_group": commit_group(self.workspace, self.key, tasks)}

    def run_scan(self, snapshot, *, current=None):
        return quality_scan.scan(self.tracked, self.workspace, snapshot, is_current=current)

    def test_fixed_multi_repository_snapshot_flags_safe_coordinates_without_content(self):
        synthetic_material = "synthetic-excluded-material"
        orders = self.commit("orders", {"service.py": f"APP = 1\n# {self.placeholder}\n".encode()})
        header = "-----B" + "EGIN OPENSSH PRIVATE KEY-----"
        audit = self.commit("audit", {"config/secret.txt": f"fixture\n{header}\n{synthetic_material}\n".encode()})
        snapshot = self.snapshot(orders=orders, audit=audit)
        (self.paths["orders"] / "service.py").write_text("APP = 2\n", encoding="utf-8")
        result = self.run_scan(snapshot)
        self.assertFalse(result["passed"])
        self.assertEqual((result["policy"], result["group"], result["commits"]), (
            "issue-source-policy-v1", snapshot["commit_group"]["id"], snapshot["commit_group"]["commits"]))
        self.assertEqual({(row["repo"], row["path"], row["line"], row["rule"]) for row in result["findings"]}, {
            ("orders", "service.py", 2, "unreviewed-delivery-placeholder"),
            ("audit", "config/secret.txt", 2, "private-key-pem"),
        })
        self.assertNotIn(synthetic_material, repr(result))
        self.assertNotIn(header, repr(result))
        self.assertNotIn(self.placeholder, repr(result))

    def test_tracked_text_excluded_from_archive_is_blocking(self):
        orders = self.commit("orders", {".gitattributes": b"local.settings export-ignore\n",
                                         "local.settings": b"not visible in archiving\n"})
        result = self.run_scan(self.snapshot(orders=orders))
        self.assertFalse(result["passed"])
        self.assertIn(("orders", "local.settings", "scan-coverage"),
                      {(row["repo"], row["path"], row["rule"]) for row in result["findings"]})

    def test_invalid_text_and_file_limit_fail_closed(self):
        orders = self.commit("orders", {"bad.py": b"x = '\xff'\n", "large.ini": b"x" * 64})
        with patch.object(quality_scan, "MAX_FILE_BYTES", 32):
            result = self.run_scan(self.snapshot(orders=orders))
        self.assertFalse(result["passed"])
        self.assertEqual({(row["path"], row["rule"]) for row in result["findings"]},
                         {("bad.py", "scan-coverage"), ("large.ini", "scan-coverage")})

    def test_asset_extension_does_not_hide_checkable_content(self):
        orders = self.commit("orders", {"label.pdf": f"%PDF-1.7\n{self.placeholder}\n".encode(),
                                         "preview.png": b"\x89PNG\r\n\x1a\n\0fixture\n"})
        result = self.run_scan(self.snapshot(orders=orders))
        row, = result["findings"]
        self.assertEqual((row["path"], row["line"], row["rule"]),
                         ("label.pdf", 2, "unreviewed-delivery-placeholder"))
        self.assertEqual(next(row for row in result["checks"] if row["repo"] == "orders")["binary_files"], 1)

    def test_symlinks_are_blocking_and_never_dereferenced(self):
        target = self.root / "outside.txt"
        target.write_text(self.placeholder, encoding="utf-8")
        root = self.paths["orders"]
        (root / "link.txt").symlink_to(target)
        self.git.git(root, "add", "link.txt")
        self.git.git(root, "commit", "-m", "Freeze a symbolic-link fixture")
        orders = self.git.git(root, "rev-parse", "HEAD").stdout.strip()
        result = self.run_scan(self.snapshot(orders=orders))
        row, = result["findings"]
        self.assertFalse(result["passed"])
        self.assertEqual((row["repo"], row["path"], row["line"], row["rule"]),
                         ("orders", "link.txt", 0, "scan-coverage"))
        self.assertNotIn(self.placeholder, repr(result))

    def test_clean_snapshot_passes_and_bad_scope_or_cancellation_stops_scan(self):
        snapshot = self.snapshot()
        self.assertTrue(self.run_scan(snapshot)["passed"])
        self.assertEqual(self.run_scan(snapshot)["findings"], [])
        with self.assertRaises(PlatformError):
            self.run_scan({**snapshot, "commit_group": snapshot["commit_group"] | {"id": "CG-mismatch"}})
        with self.assertRaises(PlatformError):
            self.run_scan(snapshot, current=lambda: False)


if __name__ == "__main__":
    unittest.main()
