import sys
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from rdplatform import precheck_compatibility
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding, TrackedDelivery


SCRIPT = b"from pathlib import Path\nvalue = Path('app.txt').read_text()\nprint(value)\nraise SystemExit(value == 'regression')\n"
SCRIPT_PATH = "tests/compatibility.py"
HASH = "d" * 64


class PrecheckCompatibilityTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "--initial-branch=main")
        (self.repo / "app.txt").write_text("compatible")
        (self.repo / "tests").mkdir()
        (self.repo / SCRIPT_PATH).write_bytes(SCRIPT)
        (self.repo / "tests" / "oversize.py").write_bytes(b"#" * 65537)
        (self.repo / "tests" / "nonutf8.py").write_bytes(b"\xff")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "base")
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.binding = RepoBinding(self.repo, (sys.executable, "-B", "-c", "pass"), protected_paths=("tests/",),
                                   precheck_compatibility=(sys.executable, SCRIPT_PATH))
        self.tracked = TrackedDelivery({}, root / "locks")
        self.clone = root / "clone"
        self.git(root, "clone", "-q", "--no-hardlinks", str(self.repo), str(self.clone))
        (self.clone / "app.txt").write_text("regression")
        (self.clone / SCRIPT_PATH).write_text("print('mutable lookalike')")
        self.git(self.clone, "add", ".")
        self.git(self.clone, "commit", "-qm", "candidate")
        self.commit = self.git(self.clone, "rev-parse", "HEAD")
        self.ref = f"refs/ai-rd/space/req-fixture-v1/{self.commit}"
        self.git(self.clone, "update-ref", self.ref, self.commit)
        (self.clone / "app.txt").write_text("dirty worktree must not be checked")
        self.checkpoint = {"workspace": "space", "run": "req-fixture-v1", "repo": "receipt", "base": self.base,
                           "draft": "1" * len(self.base), "command_sha256": HASH, "digest": HASH}
        self.verification = {**{key: self.checkpoint[key] for key in ("repo", "base", "draft", "command_sha256")},
                             "commit": self.commit, "input": "git_archive", "gate": "registered", "returncode": 0}

    @staticmethod
    def git(path, *args):
        return GitWorkspace.git(path, *args).stdout.strip()

    def test_plan_uses_protected_committed_bytes_and_explicit_interpreter(self):
        (self.repo / SCRIPT_PATH).write_text("print('uncommitted')")
        binding = replace(self.binding, precheck_compatibility=("/usr/bin/python3", SCRIPT_PATH))
        frozen = precheck_compatibility.plan(self.tracked, binding, self.checkpoint)
        self.assertEqual(frozen, {"command": ("/usr/bin/python3", "-B", "-c", SCRIPT.decode()),
                                  "sha256": "bc99277b637fa0295388060640d8971ef43f03cc6891406742103f39cbd7f6d8"})
        self.assertIsNone(precheck_compatibility.plan(self.tracked, replace(self.binding, precheck_compatibility=()), self.checkpoint))

    def test_plan_rejects_unsafe_unprotected_nonregular_and_nontext_scripts(self):
        cases = [replace(self.binding, precheck_compatibility=("python3", SCRIPT_PATH)),
                 replace(self.binding, protected_paths=("tests-other/",)),
                 replace(self.binding, remote=object())]
        for script in ("tests/../app.py", "tests//compatibility.py", "tests/./compatibility.py", "tests\\compatibility.py",
                       "/tests/compatibility.py", "tests/oversize.py", "tests/nonutf8.py"):
            cases.append(replace(self.binding, precheck_compatibility=(sys.executable, script)))
        for binding in cases:
            with self.subTest(binding=binding), self.assertRaises(PlatformError):
                precheck_compatibility.plan(self.tracked, binding, self.checkpoint)
        (self.repo / "tests" / "linked.py").symlink_to("compatibility.py")
        self.git(self.repo, "add", "tests/linked.py")
        self.git(self.repo, "commit", "-qm", "forbidden symlink")
        later = {**self.checkpoint, "base": self.git(self.repo, "rev-parse", "HEAD")}
        linked = replace(self.binding, precheck_compatibility=(sys.executable, "tests/linked.py"))
        with self.assertRaises(PlatformError):
            precheck_compatibility.plan(self.tracked, linked, later)

    def test_fixed_script_runs_on_actual_base_and_registered_archives_even_if_candidate_failed(self):
        frozen = precheck_compatibility.plan(self.tracked, self.binding, self.checkpoint)
        active_checks = []
        calls = []

        def current():
            active_checks.append(len(calls))
            return True

        def isolated(command, target, scratch):
            self.assertTrue(target.is_dir())
            self.assertTrue(scratch.is_dir())
            self.assertEqual(command, frozen["command"])
            calls.append((target / "app.txt").read_text())
            return command

        before = self.git(self.clone, "show-ref")
        with patch("rdplatform.tracked.isolated_command", side_effect=isolated):
            proof = precheck_compatibility.run(self.binding, self.clone, self.checkpoint, self.verification, frozen, current, ())
        self.assertEqual(active_checks, [0, 1, 1, 2])
        self.assertEqual(calls, ["compatible", "regression"])
        self.assertEqual(proof, {"plan_sha256": frozen["sha256"], "checkpoint_digest": HASH,
                                 "base": {"commit": self.base, "returncode": 0,
                                          "output_sha256": sha256(b"compatible\n").hexdigest()},
                                 "candidate": {"commit": self.commit, "returncode": 1,
                                               "output_sha256": sha256(b"regression\n").hexdigest()}})
        self.assertFalse(precheck_compatibility.passed(proof))
        self.assertEqual(self.git(self.clone, "show-ref"), before)
        self.assertEqual((self.clone / "app.txt").read_text(), "dirty worktree must not be checked")

    def test_run_rejects_live_repository_unregistered_candidate_and_changed_command(self):
        frozen = precheck_compatibility.plan(self.tracked, self.binding, self.checkpoint)
        with self.assertRaises(PlatformError):
            precheck_compatibility.run(self.binding, self.repo, self.checkpoint, self.verification, frozen, lambda: True, ())
        with self.assertRaises(PlatformError):
            precheck_compatibility.run(self.binding, self.clone, self.checkpoint, self.verification,
                                       {**frozen, "command": (sys.executable, "-B", "-c", "pass")}, lambda: True, ())
        self.git(self.clone, "update-ref", "-d", self.ref)
        with self.assertRaises(PlatformError):
            precheck_compatibility.run(self.binding, self.clone, self.checkpoint, self.verification, frozen, lambda: True, ())

    def test_after_first_check_revalidation_can_prevent_running_candidate(self):
        frozen = precheck_compatibility.plan(self.tracked, self.binding, self.checkpoint)
        authorizations = iter((True, False))
        with patch("rdplatform.tracked.isolated_command", side_effect=lambda command, *_: command) as isolated:
            with self.assertRaises(PlatformError):
                precheck_compatibility.run(self.binding, self.clone, self.checkpoint, self.verification, frozen,
                                           lambda: next(authorizations), ())
        self.assertEqual(isolated.call_count, 1)

    def test_proof_is_bound_to_the_command_checkpoint_and_both_git_commits(self):
        source = {"compatibility_sha256": "a" * 64, "checkpoint": self.checkpoint}
        proof = {"plan_sha256": "a" * 64, "checkpoint_digest": HASH,
                 "base": {"commit": self.base, "returncode": 0, "output_sha256": "b" * 64},
                 "candidate": {"commit": self.commit, "returncode": 0, "output_sha256": "c" * 64}}
        self.assertEqual(precheck_compatibility.validated(source, proof, self.verification), proof)
        self.assertTrue(precheck_compatibility.passed(proof))
        cases = [None, {**proof, "plan_sha256": "e" * 64}, {**proof, "checkpoint_digest": "f" * 64},
                 {**proof, "extra": True}, {**proof, "candidate": {**proof["candidate"], "commit": self.base}},
                 {**proof, "base": {**proof["base"], "returncode": False}},
                 {**proof, "base": {**proof["base"], "output_sha256": "xyz"}}]
        for bad in cases:
            with self.subTest(proof=bad), self.assertRaises(PlatformError):
                precheck_compatibility.validated(source, bad, self.verification)
        with self.assertRaises(PlatformError):
            precheck_compatibility.validated(source, proof, {**self.verification, "gate": "preview"})
        failure = deepcopy(proof)
        failure["base"]["returncode"] = 124
        self.assertEqual(precheck_compatibility.validated(source, failure, self.verification), failure)
        self.assertFalse(precheck_compatibility.passed(failure))

    def test_unconfigured_source_cannot_carry_compatibility_evidence(self):
        self.assertIsNone(precheck_compatibility.validated({"checkpoint": self.checkpoint}, None, self.verification))
        self.assertFalse(precheck_compatibility.passed(None))
        with self.assertRaises(PlatformError):
            precheck_compatibility.validated({"checkpoint": self.checkpoint}, {}, self.verification)

    def test_invalid_plans_and_sources_fail_as_domain_errors(self):
        with self.assertRaises(PlatformError):
            precheck_compatibility.plan(self.tracked, self.binding, None)
        with self.assertRaises(PlatformError):
            precheck_compatibility.validated(None, None, None)
