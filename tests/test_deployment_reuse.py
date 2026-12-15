"""An approved revision may reuse the bytes of an unchanged Git candidate, never its verdict."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import maintenance, promotions, release_evidence, service_catalog
from rdplatform.checks import isolation_available
from rdplatform.coordination import commit_group
from rdplatform.deployments import TestDeployments
from rdplatform.domain import Actor, PlatformError, project, seed
from rdplatform.git_workspace import GitWorkspace
from rdplatform.store import Store
from rdplatform.tracked import IntegrationBinding, RepoBinding, TrackedDelivery
from tests.workspace_cleanup import cleanup_workspace


class ArchivingDelivery(TrackedDelivery):
    """Capture actual Git archive operations, independently of the reuse receipt."""

    def _extract(self, binding, commit, archive_path, target):
        super()._extract(binding, commit, archive_path, target)
        self.archived.append((target.name, commit))


@unittest.skipUnless(isolation_available(), "requires macOS sandbox")
class DeploymentReuseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, directory)
        self.root = Path(directory.name).resolve()
        self.store = Store(self.root / "state.sqlite3")
        maintenance.initialize(self.store)
        self.owner = Actor("申请人", "lab", "owner", "requester")
        self.reviewer = Actor("审批人", "lab", "owner", "reviewer")
        maintenance.register_bootstrap(self.store, [self.owner, self.reviewer])
        self.state = seed("lab")
        self.repos = ["orders", "stock"]
        self.state["projects"]["P-A"] = project("订单", "existing", self.repos, "P-A")
        self.state["requirements"]["REQ-A"] = {"id": "REQ-A", "project": "P-A", "active": 1}
        self.state["requirement_reviews"] = {"REQ-A": {}}
        bindings = {}
        self.bases = {}
        for name in self.repos:
            path = self.root / name
            path.mkdir()
            GitWorkspace.git(path, "init", "--initial-branch=main")
            (path / "routes.py").write_text(f'@router.post("/{name}")\ndef cancel(): pass\n')
            if name == "orders":
                (path / "check.py").write_text(
                    "import json, sys\nfrom pathlib import Path\n"
                    "m = json.loads(Path(sys.argv[1]).read_text())\n"
                    "ok = Path('stock/version').read_text() == 'stable' and "
                    "('environment' not in m or Path('orders/version').read_text() != 'broken')\n"
                    "print(json.dumps({'group': m['group'], 'scenarios': [{'id':'AC-03','passed':ok}]}))\n")
            self.bases[name] = self.commit(name, "baseline")
            bindings["lab", name] = RepoBinding(path, (sys.executable, "-B", "-m", "py_compile", "routes.py"))
        self.tracked = ArchivingDelivery(bindings, self.root / "locks", {
            ("lab", frozenset(self.repos)): IntegrationBinding("orders", "check.py", "双仓核对")})
        self.tracked.archived = []
        self.worker = TestDeployments(self.store, self.tracked, self.root / "test")
        self.stock = self.commit("stock", "stable")
        self.start(1, "first")
        self.queue()
        self.tick(3)
        self.assertEqual(self.release["status"], "passed", self.release)
        self.original = self.release
        self.old_dir = self.worker._release_path("lab", "P-A", self.original)
        self.old_archive = self.old_dir / "archives" / "stock.zip"
        self.expected = {"release": self.original["id"], "group": self.original["group"]["id"],
                         "commit": self.stock, "sha256": self.original["installed"][1]["artifact_sha256"]}

    def commit(self, repo, version):
        path = self.root / repo
        (path / "version").write_text(version)
        GitWorkspace.git(path, "add", ".")
        GitWorkspace.git(path, "commit", "-m", version)
        return GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()

    def start(self, version, value, *, reuse=True):
        key = f"req-a-v{version}"
        self.state["requirements"]["REQ-A"]["active"] = version
        commits = {"orders": self.commit("orders", value), "stock": self.stock}
        tasks = [{"repo": repo, "base": self.bases[repo], "change": {"commit": commits[repo]}} for repo in self.repos]
        profiles = {r: {"baseline": b, "facts": service_catalog._scan(self.root / r, b)[0]} for r, b in self.bases.items()}
        self.state["requirement_reviews"]["REQ-A"][str(version)] = {"service_context": {"profiles": profiles}}
        design = {"catalog_sha256": service_catalog._hash(profiles), "sha256": f"approved-{version}",
                  "clauses": [{"kind": "scenario", "text": "AC-03 部分取消"}]}
        script = self.tracked.integration_config("lab", tasks)
        run = self.state["runs"][key] = {"key": key, "status": "tracked_verified", "kind": "tracked",
            "requirement": "REQ-A", "version": version, "tasks": tasks, "commit_group": commit_group("lab", key, tasks),
            "requirement_design": design, "integration": script, "release_round": 1,
            "workflow": {"round": 1, "development": {"integration": script}}}
        release_evidence.freeze(self.state, run)
        if version == 2:
            old = self.state["runs"]["req-a-v1"]
            old.update(status="superseded", previous_status="tracked_verified")
            old["workflow"]["status"] = "superseded"
            if reuse:
                run["iteration_plan"] = {"previous_run": old["key"], "previous_release": self.original["id"],
                                         "previous_group": self.original["group"]["id"],
                                         "reuse": {"stock": self.stock}}
                run["release_policy"]["iteration_sha256"] = release_evidence._digest(run["iteration_plan"])
        for role, field in (("review", "integration_review"), ("test", "integration_validation")):
            run[field] = self.tracked.integrate("lab", dict(run, release_stage=role), ())
            self.assertTrue(run[field]["passed"], run[field])
        run["validation"] = self.tracked.verify("lab", run)
        self.run_key = key
        self.tracked.archived.clear()

    def queue(self):
        with self.store.transaction() as db:
            self.release = self.worker.queue(self.state, self.state["runs"][self.run_key], self.owner, db=db)
            self.store.save(db, "lab", self.state)

    def tick(self, count):
        for _ in range(count):
            self.assertTrue(self.worker.tick())
        with self.store.transaction(write=False) as db:
            self.state = self.store.load(db, "lab")
        self.env = self.state["test_environments"]["P-A"]
        self.release = self.env["releases"][self.release["id"]]

    def test_only_the_updated_repo_is_archived_and_promotion_checks_the_new_pair(self):
        self.start(2, "next")
        self.queue()
        self.tick(3)
        self.assertEqual(self.release["status"], "passed", self.release)
        self.assertEqual([name for name, sha in self.tracked.archived], ["orders"])
        self.assertEqual(self.release.get("artifact_reuse"), {"stock": self.expected})
        new_dir = self.worker._release_path("lab", "P-A", self.release)
        copy = new_dir / "archives" / "stock.zip"
        self.assertFalse(copy.samefile(self.old_archive))
        self.assertEqual(copy.read_bytes(), self.old_archive.read_bytes())
        manifest = json.loads((new_dir / "source" / "manifest.json").read_text())
        self.assertEqual(manifest["artifact_reuse"], {"stock": self.expected})
        self.assertNotEqual(self.release["release_gate"], self.original["release_gate"])
        self.assertEqual(self.release["acceptance"]["group"], self.release["group"]["id"])
        self.assertNotEqual(self.release["acceptance"]["group"], self.original["group"]["id"])
        preprod = promotions.PreproductionDeployments(self.store, self.tracked, self.root / "pp", self.worker)
        run = self.state["runs"][self.run_key]
        with self.store.transaction() as db:
            request = preprod.request(self.state, run, self.owner, db=db)
            preprod.decide(self.state, run, {"release": request["id"]}, self.reviewer, db=db, approve=True)
            self.store.save(db, "lab", self.state)
        for _ in range(3):
            self.assertTrue(preprod.tick())
        with self.store.transaction(write=False) as db:
            record = self.store.load(db, "lab")["preproduction_environments"]["P-A"]["releases"][request["id"]]
        self.assertEqual(record["status"], "passed", record)
        self.assertEqual(record["acceptance"]["group"], self.release["group"]["id"])

    def test_reused_artifact_still_runs_new_acceptance_and_rolls_back_on_failure(self):
        self.start(2, "broken")
        self.queue()
        self.tick(4)
        self.assertEqual(self.release["status"], "rolled_back")
        self.assertEqual(self.release.get("artifact_reuse"), {"stock": self.expected})
        self.assertFalse(self.release["acceptance"]["scenarios"][0]["passed"])
        self.assertEqual(self.env["active"], self.original["id"])
        self.assertEqual(self.release["rollback"]["receipt"]["group"], self.original["group"]["id"])
        self.assertTrue(self.release["rollback"]["receipt"]["passed"])

    def test_no_implicit_reuse_when_the_commit_repeats(self):
        self.start(2, "next", reuse=False)
        self.queue()
        self.tick(3)
        self.assertEqual(self.release["status"], "passed")
        self.assertNotIn("artifact_reuse", self.release)
        self.assertEqual([name for name, sha in self.tracked.archived], self.repos)

    def test_corrupt_or_linked_source_cannot_be_copied_or_silently_rebuilt(self):
        self.start(2, "next")
        self.queue()
        self.tick(1)
        backup = self.old_dir / "stock-backup.zip"
        self.old_archive.rename(backup)
        for variant in ("changed", "symlink", "hardlink"):
            with self.subTest(variant=variant):
                if variant == "changed":
                    self.old_archive.write_bytes(b"changed")
                elif variant == "hardlink":
                    os.link(backup, self.old_archive)
                else:
                    self.old_archive.symlink_to(backup)
                fields, pointer, _ = self.worker._phase("lab", "P-A", self.env, self.release, ())
                self.assertEqual(fields["status"], "failed", fields)
                self.assertFalse(pointer)
                self.old_archive.unlink()
        backup.rename(self.old_archive)
        (self.old_dir / "source" / "orders" / "version").write_text("changed")
        self.tick(1)
        self.assertEqual(self.release["status"], "failed")
        self.assertEqual(self.env["active"], self.original["id"])

    def test_authorization_rechecks_approved_source_at_installation(self):
        self.start(2, "next")
        source = self.env["releases"][self.original["id"]]
        with patch.dict(source["acceptance"], passed=False), self.assertRaises(PlatformError):
            self.queue()
        with patch.dict(self.state["runs"][self.run_key], iteration_plan=None), self.assertRaises(PlatformError):
            self.queue()
        self.queue()
        self.tick(1)
        prior = self.env["releases"][self.original["id"]]
        old_run = self.state["runs"][prior["run"]]
        active = self.state["runs"][self.run_key]
        changes = [
            (self.env, "active", None), (self.env, "healthy", None), (prior, "status", "failed"),
            (prior["acceptance"], "passed", False), (prior, "git_sources", {"stock": {"id": "different"}}),
            (prior, "managed_repos", {"stock": {"id": "different"}}),
            (prior["group"]["commits"][1], "base", "e" * 40),
            (old_run, "requirement", "REQ-X"), (old_run, "version", 0),
            (old_run, "previous_status", "tracked_failed"),
            (active["iteration_plan"], "repositories", []),
            (active["iteration_plan"], "previous_run", "req-b-v1"),
            (active["iteration_plan"], "previous_release", "TD-elsewhere"),
            (active["iteration_plan"], "previous_group", "CG-elsewhere"),
            (active["iteration_plan"], "reuse", {"stock": "f" * 40}),
            (active["iteration_plan"], "reuse", ["stock"]),
            (prior["installed"][1], "artifact_sha256", None),
            (prior["installed"][1], "artifact_sha256", "a" * 64),
        ]
        with self.store.transaction(write=False) as db:
            for target, field, bad in changes:
                with self.subTest(field=field, bad=bad), patch.dict(target, {field: bad}):
                    self.assertTrue(self.worker._authorization_error(db, self.state, "P-A", self.release))
            self.assertIsNone(self.worker._authorization_error(db, self.state, "P-A", self.release))
