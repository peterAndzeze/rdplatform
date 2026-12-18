"""Timing is accounting, independent of generated content and workflow outcomes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from rdplatform import maintenance, model_transport
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from tests.delivery_timing import measure, _server_metrics
from tests.workspace_cleanup import cleanup_workspace


class TimingTests(TestCase):
    def test_real_actions_preserve_output_and_account_for_wall_time(self):
        before = Platform.apply, model_transport._request, GitWorkspace.git
        with TemporaryDirectory() as root, measure() as timing:
            path = Path(root)
            Platform(path, tracked_repos={})
            Platform(path, tracked_repos={})
            self.assertIn(b"git version", GitWorkspace.git(path, "version", binary=True).stdout)
        self.assertEqual(before, (Platform.apply, model_transport._request, GitWorkspace.git))
        self.assertGreater(timing["stage_ms"]["open"], 0)
        self.assertGreater(timing["stage_ms"]["restart"], 0)
        self.assertGreater(timing["stage_ms"]["git"], 0)
        self.assertAlmostEqual(timing["elapsed_ms"], sum(timing["stage_ms"].values()), delta=0.01)
        self.assertNotIn(root, json.dumps(timing))

    def test_nested_actions_account_once_and_restore_on_error(self):
        before = Platform.apply
        person = Actor("负责人", "lab", "owner", "local-reviewer")
        root = TemporaryDirectory()
        self.addCleanup(cleanup_workspace, root)
        with self.assertRaises(PlatformError), measure() as timing:
            app = Platform(Path(root.name), tracked_repos={})
            maintenance.register_bootstrap(app.store, (person,))
            app.apply(person, "create_project", dict(name="临时项目", mode="new", repos="alpha,beta"))
            app.apply(person, "answer_assistance", dict(run="missing", answer="不应记录"))
        self.assertIs(before, Platform.apply)
        created = next(c for c in timing["calls"] if c["operation"] == "create_project")
        self.assertGreater(created["elapsed_ms"], created["self_ms"])
        self.assertEqual(timing["counts"]["answer_assistance"], 1)
        self.assertAlmostEqual(timing["elapsed_ms"], sum(timing["stage_ms"].values()), delta=0.01)
        self.assertNotIn("不应记录", json.dumps(timing, ensure_ascii=False))

    def test_metrics_only_include_explicit_backend_values(self):
        self.assertEqual(_server_metrics({}), {})
        self.assertEqual(_server_metrics(dict(timings=dict(prompt_ms=4, predicted_ms=2, content="private"),
                                              usage=dict(total_tokens=5))),
                         {"prompt_ms": 4, "predicted_ms": 2, "total_tokens": 5})
        self.assertEqual(_server_metrics(dict(timings=dict(queue_ms=0, predicted_ms=True))), {"queue_ms": 0})
