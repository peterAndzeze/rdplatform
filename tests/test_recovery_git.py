"""Exercise the offline transfer boundary using real managed repositories."""

import tempfile
import unittest
from pathlib import Path

from rdplatform import managed_template, recovery_git
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import TrackedDelivery


class RecoveryGitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.file = self.root / "repo.bundle"
        self.target = self.root / "restored"
        self.key = GitWorkspace.managed_key("P-ABCDEF12", "orders")

    def git(self, *args, path=None):
        return GitWorkspace.git(path or self.source, *args, local_only=True).stdout.strip()

    def prepare(self, algorithm="sha1"):
        self.git("init", "--initial-branch=main", "--object-format=" + algorithm)
        for name, body in {**managed_template.STARTER_FILES, "contract.txt": f"{self.key}\n项目基线\n"}.items():
            (self.source / name).write_text(body, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "original")
        self.base = self.git("rev-parse", "HEAD")
        self.git("switch", "-c", "approved")
        for version in ("v1", "v2"):
            (self.source / "version").write_text(version, encoding="utf-8")
            self.git("add", "version")
            self.git("commit", "-m", version)
        self.commit = self.git("rev-parse", "HEAD")
        self.pin = "refs/ai-rd-baselines/" + self.commit
        self.git("update-ref", self.pin, self.commit)
        self.git("switch", "-c", "not-approved")
        (self.source / "other").write_text("unrelated", encoding="utf-8")
        self.git("add", "other")
        self.git("commit", "-m", "unapproved")
        self.unrelated = self.git("rev-parse", "HEAD")

    def test_only_approved_history_transferred_and_binding_works_after_source_disappears(self):
        self.prepare()
        self.git("pack-refs", "--all")
        self.git("config", "remote.origin.url", "https://example.invalid/secret")
        (self.source / "version").write_text("dirty", encoding="utf-8")
        hooks = self.source / ".git/hooks"
        hooks.mkdir(exist_ok=True)
        hook = hooks / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch '{self.root}/ran'\n", encoding="utf-8")
        hook.chmod(0o700)
        recovery_git.export_repository(self.source, self.file, self.commit)
        self.assertEqual(self.git("bundle", "list-heads", str(self.file)), f"{self.commit} {self.pin}")
        self.source.rename(self.root / "offline")
        git = GitWorkspace(self.root / "new")
        target = git.directory("delivery", self.key)
        recovery_git.restore_repository(self.file, target, self.commit)
        self.assertEqual(set(self.git("show-ref", path=target).splitlines()),
                         {f"{self.commit} {self.pin}", f"{self.base} refs/heads/main"})
        self.assertEqual(self.git("rev-parse", "HEAD", path=target), self.base)
        self.assertEqual(self.git("status", "--porcelain", path=target), "")
        self.assertEqual(self.git("show", self.pin + ":version", path=target), "v2")
        self.assertFalse((self.root / "ran").exists())
        self.assertFalse((target / ".git/hooks/post-checkout").exists())
        self.assertEqual(self.git("remote", path=target), "")
        self.assertNotEqual(GitWorkspace.git(target, "cat-file", "-e", self.unrelated, check=False).returncode, 0)
        tracked = TrackedDelivery({}, self.root / "locks", managed_git=git)
        task = dict(repo="orders", base=self.commit, managed_repo=self.key)
        self.assertTrue(tracked.binding_for_task("delivery", task).test_command)

    def test_sha256_managed_pin_round_trip(self):
        self.prepare("sha256")
        recovery_git.export_repository(self.source, self.file, self.commit)
        recovery_git.restore_repository(self.file, self.target, self.commit)
        self.assertEqual(self.git("rev-parse", self.pin, path=self.target), self.commit)
        self.assertEqual(self.git("rev-parse", "HEAD", path=self.target), self.base)

    def test_missing_symbolic_mismatched_or_moved_pins_and_non_root_main_rejected(self):
        self.prepare()
        self.git("update-ref", "-d", self.pin)
        operations = [
            (),
            ("symbolic-ref", self.pin, "refs/heads/approved"),
            ("update-ref", "--no-deref", self.pin, self.unrelated),
            ("update-ref", self.pin, self.commit),
        ]
        for i, operation in enumerate(operations):
            with self.subTest(variant=i):
                if operation:
                    self.git(*operation)
                if i == 3:
                    self.git("update-ref", "refs/heads/main", self.unrelated)
                with self.assertRaises(ValueError):
                    recovery_git.export_repository(self.source, self.file, self.commit)
                self.assertFalse(self.file.exists())

    def test_extra_ref_more_objects_and_damaged_pack_never_leave_a_destination(self):
        self.prepare()
        self.git("bundle", "create", str(self.file), self.pin, "refs/heads/not-approved")
        original = self.file.read_bytes()
        extra = f"{self.unrelated} refs/heads/not-approved\n".encode()
        self.assertIn(extra, original)
        single = original.replace(extra, b"")
        for data in [original, single, single[:-7], single.replace(self.pin.encode(), b"refs/heads/approved")]:
            with self.subTest(length=len(data)):
                self.file.write_bytes(data)
                with self.assertRaises(ValueError):
                    recovery_git.restore_repository(self.file, self.target, self.commit)
                self.assertFalse(self.target.exists())

    def test_valid_pack_cannot_hide_header_suffix_or_recover_with_damaged_checksum(self):
        self.prepare()
        recovery_git.export_repository(self.source, self.file, self.commit)
        original = self.file.read_bytes()
        hidden = original.replace(self.pin.encode(), self.pin.encode() + b"\0other")
        for data in (hidden, original[:-1], original + b"other"):
            with self.subTest(length=len(data)):
                self.file.write_bytes(data)
                with self.assertRaises(ValueError):
                    recovery_git.restore_repository(self.file, self.target, self.commit)
                self.assertFalse(self.target.exists())

    def test_merged_or_initial_commit_is_not_an_approved_iteration(self):
        self.prepare()
        self.git("switch", "approved")
        self.git("merge", "--no-ff", "not-approved", "-m", "merge")
        for commit in (self.base, self.git("rev-parse", "HEAD")):
            with self.subTest(commit=commit):
                pin = "refs/ai-rd-baselines/" + commit
                self.git("update-ref", pin, commit)
                with self.assertRaises(ValueError):
                    recovery_git.export_repository(self.source, self.file, commit)
                self.assertFalse(self.file.exists())

    def test_never_overwrites_existing_output_or_follows_bundle_symlink(self):
        self.prepare()
        recovery_git.export_repository(self.source, self.file, self.commit)
        with self.assertRaises(ValueError):
            recovery_git.export_repository(self.source, self.file, self.commit)
        symlink = self.root / "link"
        symlink.symlink_to(self.file)
        with self.assertRaises(ValueError):
            recovery_git.restore_repository(symlink, self.target, self.commit)
        self.target.mkdir()
        marker = self.target / "keep"
        marker.write_text("intact", encoding="utf-8")
        with self.assertRaises(ValueError):
            recovery_git.restore_repository(self.file, self.target, self.commit)
        self.assertEqual(marker.read_text(), "intact")
        self.assertEqual(len(list(self.target.iterdir())), 1)

    def test_reject_incomplete_id_and_symbolic_source_metadata(self):
        self.prepare()
        for commit in (self.commit[:12], "HEAD", None, self.commit.upper(), self.commit + "0" * 24):
            with self.subTest(commit=commit), self.assertRaises(ValueError):
                recovery_git.export_repository(self.source, self.file, commit)
        metadata = self.source / ".git"
        metadata.rename(self.root / "external")
        metadata.symlink_to(self.root / "external")
        with self.assertRaises(ValueError):
            recovery_git.export_repository(self.source, self.file, self.commit)
        self.assertFalse(self.file.exists())
