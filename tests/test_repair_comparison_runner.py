import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import repair_comparison, repair_exploration
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding


class ComparisonOutcomeTests(unittest.TestCase):
    def test_autonomous_evaluation_waits_for_rolling_daily_budget(self):
        job = {"status": "queued"}
        ledger = {"enabled": True, "daily_limit": 1, "jobs": {"new": job, "previous": {
            "status": "completed", "started_epoch": 100_000,
        }}}
        with patch("rdplatform.repair_exploration.time", return_value=100_000 + 86_399):
            self.assertIsNone(repair_exploration._pending(ledger))
        with patch("rdplatform.repair_exploration.time", return_value=100_000 + 86_400):
            self.assertIs(repair_exploration._pending(ledger), job)

    def test_clone_copies_only_requested_native_candidate_reference_and_keeps_baseline(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory).resolve()
            source = root / "source"
            source.mkdir()
            git = GitWorkspace.git
            git(source, "init", "--quiet", "--template=", "--initial-branch=main")
            (source / "code.py").write_text("value = 1\n")
            git(source, "add", "code.py")
            git(source, "commit", "--quiet", "-m", "base")
            base = git(source, "rev-parse", "HEAD").stdout.strip()
            (source / "code.py").write_text("value = 2\n")
            git(source, "commit", "--quiet", "-am", "candidate")
            commit = git(source, "rev-parse", "HEAD").stdout.strip()
            ref = f"refs/ai-rd/demo/req-1-v1/{commit}"
            git(source, "update-ref", ref, commit)
            git(source, "update-ref", "refs/ai-rd/demo/another-run/marker", commit)
            task = {"base": base, "change": {"commit": commit, "candidate_ref": ref}}
            copy = repair_comparison._repo_copy(RepoBinding(source, ("python",)), task, root / "trial")
            self.assertEqual(git(copy.path, "rev-parse", "HEAD").stdout.strip(), base)
            self.assertEqual(git(copy.path, "rev-parse", ref).stdout.strip(), commit)
            self.assertEqual(git(copy.path, "for-each-ref", "--format=%(refname)", "refs/ai-rd/").stdout.splitlines(), [ref])
            self.assertEqual(git(source, "rev-parse", "HEAD").stdout.strip(), commit)

    def test_no_pass_from_repository_checks_or_missing_joint_receipt(self):
        run = {"status": "tracked_verified", "workflow": {"status": "completed", "repairs": [{"status": "passed"}]}}
        self.assertEqual(repair_comparison._outcome({}, run), "inconclusive")

    def test_unverified_failure_is_inconclusive_and_exhausted_patch_budget_is_failure(self):
        stages = [{"id": "development", "status": "failed", "receipt": {"patch_retry": {"error": "syntax"}}}]
        flow = {"status": "blocked", "stages": stages, "repairs": [{"status": "failed"}], "repair_skill": {"max_attempts": 2}}
        run = {"workflow": flow}
        self.assertEqual(repair_comparison._outcome({}, run), "inconclusive")
        flow["repairs"].append({"status": "failed"})
        self.assertEqual(repair_comparison._outcome({}, run), "failed")
        stages[0]["receipt"]["patch_retry"]["output"] = "ModuleNotFoundError: No module named 'test_support'"
        self.assertEqual(repair_comparison._outcome({}, run), "inconclusive")
        del stages[0]["receipt"]
        self.assertEqual(repair_comparison._outcome({}, run), "inconclusive")
