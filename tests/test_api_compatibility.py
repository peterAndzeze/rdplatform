import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import api_compatibility, service_catalog, tracked_knowledge
from rdplatform.git_workspace import GitWorkspace
from tests.workspace_cleanup import cleanup_workspace
from rdplatform.tracked import RepoBinding, TrackedDelivery


ROUTE = '@router.post("/orders/cancel")\ndef cancel():\n    bus.publish("order.cancelled", event)\n'
LISTENER = '@RequestMapping("/stock")\nclass Stock {\n    @PostMapping("/return")\n' \
           '    @KafkaListener(topics = "order.cancelled")\n}\n'


class ContractCompatibilityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, folder)
        self.root = Path(folder.name).resolve()
        self.repo = self.root / "service"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main")
        self.tracked = TrackedDelivery({("retail", "service"): RepoBinding(self.repo, ())}, self.root / "locks")
        self.files = {"routes.py": ROUTE, "Stock.java": LISTENER, "client.ts": 'axios.post("/stock/return", item);\n'}
        self.base = self.commit(**self.files)
        self.facts = service_catalog._scan(self.repo, self.base)[0]
        self.assertEqual(len(self.facts), 5)

    def git(self, *args):
        return GitWorkspace.git(self.repo, *args, local_only=True).stdout.strip()

    def commit(self, **changes):
        for filename, text in changes.items():
            path = self.repo / filename
            if text is None:
                path.unlink()
            elif isinstance(text, bytes):
                path.write_bytes(text)
            else:
                path.write_text(text)
        self.git("add", ".")
        self.git("commit", "--allow-empty", "-m", "test snapshot")
        return self.git("rev-parse", "HEAD")

    def check(self, head, **options):
        task = {"repo": "service", "base": self.base, "change": {"commit": head}, **options.pop("task", {})}
        return api_compatibility.check(self.tracked, options.pop("workspace", "retail"), task,
                                       options.pop("facts", self.facts))

    def test_only_selected_declarations_at_frozen_commits_allow_line_shifts_and_additions(self):
        head = self.commit(**{"routes.py": 'raise RuntimeError("do not execute")\n' + ROUTE +
                             '\n@router.get("/v2")\ndef get(): pass\n'})
        self.commit(**{"routes.py": None})
        result = self.check(head)
        self.assertTrue(result["passed"], result)
        self.assertEqual([row["id"] for row in result["checks"]], [f["id"] for f in self.facts])
        self.assertTrue(all(row["passed"] for row in result["checks"]))
        self.assertFalse(result["error"])
        self.assertNotIn("do not execute", json.dumps(result))
        self.assertTrue(self.check(self.git("rev-parse", "HEAD"),
                                   facts=[f for f in self.facts if f["kind"] == "call"])["passed"])

    def test_change_of_verb_prefix_topic_direction_or_removal_reports_corresponding_failures(self):
        head = self.commit(**{"routes.py": ROUTE.replace("post", "get").replace("publish", "subscribe"),
                              "Stock.java": LISTENER.replace("/stock", "/items").replace("cancelled", "paid"),
                              "client.ts": None})
        outcome = self.check(head)
        self.assertFalse(outcome["passed"])
        self.assertEqual(len(outcome["checks"]), len(self.facts))
        self.assertTrue(all(not c["passed"] and c["reason"] for c in outcome["checks"]))
        self.assertEqual({c["kind"] for c in outcome["checks"]}, api_compatibility.KINDS)

    def test_move_comment_string_dynamic_or_duplicate_cannot_mask_a_removed_declaration(self):
        for new in ('// axios.post("/stock/return", item);', '/*\naxios.post("/stock/return", item);\n*/',
                    'console.log(\'axios.post("/stock/return", item)\')', 'axios.post("/stock/return"+suffix, item)'):
            with self.subTest(new=new):
                head = self.commit(**{"client.ts": new, "other.ts": self.files["client.ts"]})
                self.assertFalse(self.check(head)["passed"])
        head = self.commit(**{"client.ts": self.files["client.ts"], "routes.py": '"""\n' + ROUTE + '"""\n'})
        self.assertFalse(self.check(head)["passed"])
        self.base = self.commit(**{"routes.py": ROUTE, "client.ts": self.files["client.ts"] * 2})
        self.facts = [f for f in service_catalog._scan(self.repo, self.base)[0] if f["path"] == "client.ts"]
        self.assertFalse(self.check(self.commit(**{"client.ts": self.files["client.ts"]}))["passed"])

    def test_prefix_examples_do_not_override_the_real_controller_mapping(self):
        for prefix in ('@RequestMapping("/stock" + VERSION)',
                       '@RequestMapping("/v2")\n/*\n@RequestMapping("/stock")\n*/'):
            with self.subTest(prefix=prefix):
                head = self.commit(**{"Stock.java": LISTENER.replace('@RequestMapping("/stock")', prefix)})
                self.assertFalse(self.check(head)["passed"])

    def test_http_handler_scope_and_static_event_literals(self):
        handler = 'def do_GET(self):\n    if path == "/orders":\n        return 200\n'
        self.base = self.commit(**{"routes.py": handler})
        self.facts = service_catalog._scan(self.repo, self.base)[0]
        self.assertTrue(self.check(self.commit(**{"routes.py": handler.replace("\n", "\r\n")}))["passed"])
        head = self.commit(**{"routes.py": handler.replace("do_GET", "do_POST")})
        self.assertFalse(self.check(head)["passed"])

    def test_symlink_unreadable_bytes_large_file_or_absent_commit_never_pass(self):
        path = self.repo / "routes.py"
        path.unlink()
        external = self.root / "outside"
        external.write_text(ROUTE)
        path.symlink_to(external)
        self.assertFalse(self.check(self.commit())["passed"])
        path.unlink()
        for blob in (b"\xff", ROUTE.encode() + b"\0", ROUTE + "#" * tracked_knowledge.MAX_FILE_BYTES):
            self.assertFalse(self.check(self.commit(**{"routes.py": blob}))["passed"])
        result = self.check("f" * len(self.base))
        self.assertFalse(result["passed"])
        self.assertTrue(result["error"])
        with patch.object(tracked_knowledge, "baseline_blobs", side_effect=OSError("nonpublic/path")):
            result = self.check(self.commit(**self.files))
            self.assertFalse(result["passed"])
            self.assertNotIn("nonpublic", json.dumps(result))

    def test_unreviewed_or_stale_facts_and_mixed_commit_ids_fail_closed(self):
        head = self.commit()
        first = self.facts[0]
        for bad in (None, [], [first, first], [dict(first, line=True)], [dict(first, id="bad")],
                    [dict(first, kind="table")], [dict(first, path="../private.ts")]):
            with self.subTest(bad=bad):
                self.assertFalse(self.check(head, facts=bad)["passed"])
        self.assertFalse(self.check(self.base)["passed"])
        self.assertFalse(self.check("a" * 64)["passed"])
        self.assertFalse(self.check(head, workspace="other")["passed"])
        self.assertFalse(self.check(head, task={"git_source": {"kind": "remote"}})["passed"])
        self.assertFalse(self.check(self.commit(), task={"base": head})["passed"])

    def test_sha256_fixed_commits_and_out_of_lineage_commit(self):
        self.repo = self.root / "service-256"
        self.repo.mkdir()
        self.git("init", "--object-format=sha256", "--initial-branch=main")
        self.tracked = TrackedDelivery({("retail", "service"): RepoBinding(self.repo, ())}, self.root / "locks")
        self.base = self.commit(**self.files)
        self.facts = service_catalog._scan(self.repo, self.base)[0]
        self.assertTrue(self.check(self.commit())["passed"])
        unrelated = self.git("commit-tree", self.git("rev-parse", "HEAD^{tree}"), "-m", "unrelated")
        self.assertFalse(self.check(unrelated)["passed"])
