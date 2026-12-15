"""The offline verifier sees no source database, Git repository or member credentials."""
import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from rdplatform import managed_baselines, recovery_evidence
from tests import test_managed_baseline_adoption as adoption


class RecoveryEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        flow = adoption.ManagedBaselineAdoptionTests()
        cls.addClassCleanup(flow.doCleanups)
        flow.setUp()
        run, cls.deployment = flow.verified_run()
        cls.approval = flow.decide(run, flow.request(run, cls.deployment))
        cls.project, cls.key = flow.project, run["key"]
        cls.origin = flow.data / "test-environments"
        with flow.platform.store.transaction(write=False) as db:
            cls.frozen = flow.platform.store.load(db, flow.workspace)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        shutil.copytree(self.origin, self.root / "test-environments")
        self.dest = self.root / "evidence"
        self.source = (self.root / "test-environments" / self.frozen["workspace"]
                       / self.project.lower() / "versions" / self.deployment.lower())
        self.state = copy.deepcopy(self.frozen)

    def export(self):
        return recovery_evidence.export_evidence(self.root, self.state, self.project, self.dest)

    def test_only_complete_approved_archives_and_sanitized_receipt_can_travel(self):
        # Local operational files, identities and unstructured output are not recovery inputs.
        (self.source / "source" / ".credentials").write_text("LOCAL-CREDENTIAL")
        self.state["runs"][self.key]["workflow"]["diagnostic"] = "LOCAL-CREDENTIAL"
        before = copy.deepcopy(self.state)
        evidence = self.export()
        self.assertEqual(before, self.state)
        self.assertEqual((evidence["source_workspace"], evidence["project"], evidence["generation"]),
                         (self.frozen["workspace"], self.project, 1))
        self.assertEqual((evidence["group"], evidence["deployment"], evidence["run"], evidence["approval"]),
                         (self.approval["group"], self.deployment, self.key, self.approval["id"]))
        self.assertEqual(evidence["approved_at"], self.approval["decided_at"])
        self.assertEqual([row["repo"] for row in evidence["repositories"]], ["audit", "orders"])
        for row in evidence["repositories"]:
            self.assertEqual(set(row), {"repo", "base", "commit", "artifact_sha256", "tree_sha256"})
            archive = self.dest / "archives" / (row["repo"] + ".zip")
            self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), row["artifact_sha256"])
        blob = json.dumps(evidence).encode() + b"".join(f.read_bytes() for f in self.dest.rglob("*") if f.is_file())
        for secret in (b"LOCAL-CREDENTIAL", b"workspace-owner", b"baseline-approver", b"baseline-requester"):
            self.assertNotIn(secret, blob)
        shutil.rmtree(self.root / "test-environments")
        self.assertIsNone(recovery_evidence.verify_evidence(json.loads(json.dumps(evidence)), self.dest))

    def test_stale_unapproved_incomplete_and_mixed_groups_are_rejected_before_publication(self):
        for case in ("unapproved", "same-person", "generation", "source", "base", "mixed", "duplicate",
                     "old-version", "running", "invalid-check", "different-run", "approval-group", "test-queue", "preproduction-install",
                     "no-healthy", "wrong-current", "failed-acceptance", "malformed-output", "changed-archive"):
            with self.subTest(case=case):
                self.dest = self.root / case
                self.state = copy.deepcopy(self.frozen)
                project = self.state["projects"][self.project]
                run = self.state["runs"][self.key]
                ledger = self.state["managed_baselines"][self.project]
                request = ledger["requests"][self.key][0]
                env = self.state["test_environments"][self.project]
                release = env["releases"][self.deployment]
                if case == "unapproved":
                    request["status"] = "pending"
                elif case == "same-person":
                    request["decided"] = request["requested"]
                elif case == "generation":
                    request["generation"] = 1
                elif case == "source":
                    request["source_sha256"] = "1" * 64
                elif case == "base":
                    project["repos"][0]["baseline"] = "2" * 40
                elif case == "mixed":
                    run["integration_validation"]["commits"][0]["commit"] = "3" * 40
                elif case == "duplicate":
                    project["repos"].append(project["repos"][0])
                elif case == "old-version":
                    self.state["requirements"][run["requirement"]]["active"] += 1
                elif case == "running":
                    run["workflow"]["status"] = "active"
                elif case == "invalid-check":
                    run["validation"][0]["output_sha256"] = "c" * 64
                elif case == "different-run":
                    run["version"] = 2
                    self.state["requirements"][run["requirement"]]["active"] = 2
                elif case == "approval-group":
                    request["group"] = "CG-" + "5" * 64
                elif case == "test-queue":
                    env["releases"]["queued"] = {"status": "queued"}
                elif case == "preproduction-install":
                    self.state["preproduction_environments"] = {
                        self.project: {"releases": {"pending": {"status": "installing"}}}}
                elif case == "no-healthy":
                    env["healthy"] = None
                elif case == "wrong-current":
                    env["active"] = "other"
                elif case == "failed-acceptance":
                    release["acceptance"]["checks"][0]["returncode"] = 1
                    request["source_sha256"] = managed_baselines._source_digest(release)
                elif case == "malformed-output":
                    run["integration_review"]["output"] = '{"passed":true}'
                elif case == "changed-archive":
                    release["installed"][0]["artifact_sha256"] = "a" * 64
                    request["source_sha256"] = managed_baselines._source_digest(release)
                with self.assertRaises(ValueError):
                    self.export()
                self.assertFalse(self.dest.exists())

    def test_source_links_and_user_files_cannot_replace_archives_or_destination(self):
        self.dest.mkdir()
        (self.dest / "keep").write_text("local")
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual((self.dest / "keep").read_text(), "local")
        self.dest = self.root / "another"
        target = self.source / "archives" / "audit.zip"
        outside = self.root / "external.zip"
        target.rename(outside)
        target.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.dest.exists())

    def test_receiver_rejects_untrusted_fields_and_wrong_commit_group(self):
        receipt = self.export()
        for field, value in (("project", "../escape"), ("run", "/tmp/escape"), ("generation", True),
                             ("source_workspace", "another"), ("group", "CG-" + "1" * 64),
                             ("approved_at", "today"), ("executor", {"name": "local"})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                recovery_evidence.verify_evidence({**receipt, field: value}, self.dest)
        for key, value in (("repo", "../escape"), ("base", "a" * 64), ("commit", "b" * 40),
                           ("artifact_sha256", "c" * 64), ("tree_sha256", "d" * 64), ("extra", True)):
            changed = copy.deepcopy(receipt)
            changed["repositories"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                recovery_evidence.verify_evidence(changed, self.dest)

    def test_rewritten_manifest_still_requires_the_approved_source_digest(self):
        receipt = self.export()
        manifest = self.dest / "source" / "manifest.json"
        data = json.loads(manifest.read_bytes())
        receipt["source_sha256"] = "e" * 64
        data["recovery"] = receipt
        manifest.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
        with self.assertRaises(ValueError):
            recovery_evidence.verify_evidence(receipt, self.dest)

    def test_receiver_verifies_every_byte_and_rejects_extra_files_and_links(self):
        receipt = self.export()
        extra = self.dest / "source" / ".key"
        extra.write_text("private")
        with self.assertRaises(ValueError):
            recovery_evidence.verify_evidence(receipt, self.dest)
        extra.unlink()
        for name in ("archives/orders.zip", "source/manifest.json", "source/_acceptance.py",
                     "source/audit/service.py", "source/orders/check_service.py"):
            item = self.dest / name
            saved = item.read_bytes()
            item.write_bytes(saved + b" ")
            with self.subTest(name=name), self.assertRaises(ValueError):
                recovery_evidence.verify_evidence(receipt, self.dest)
            item.write_bytes(saved)
        link = self.dest / "source" / "audit"
        link.rename(self.root / "external")
        link.symlink_to(self.root / "external", target_is_directory=True)
        with self.assertRaises(ValueError):
            recovery_evidence.verify_evidence(receipt, self.dest)
