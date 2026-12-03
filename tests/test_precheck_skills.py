import tempfile
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from rdplatform import delivery_trace, maintenance, models, precheck_skills
from rdplatform.domain import Actor, PlatformError, project, revision, seed
from rdplatform.store import Store


MANIFEST = {"baseline": "0" * 64, "entrypoint": "1" * 64}
MODEL = {"id": "local-qwen", "label": "Qwen", "model": models.QWEN_MODEL, "provider": "local",
         "endpoint": "http://127.0.0.1:8795/v1", "destination": "local", "transport": "managed-qwen",
         "runtime_scope": "f" * 64}


class PrecheckSkillTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "state.db")
        maintenance.initialize(self.store)
        self.owner = Actor("Owner", "research", "owner", "owner")
        self.editor = Actor("Editor", "research", "editor", "editor")
        maintenance.register_bootstrap(self.store, (self.owner, self.editor))
        self.state = seed("research")
        for project_id in ("P-1", "P-2"):
            self.state["projects"][project_id] = project(project_id, "existing", ["local"], project_id)
        self.first = self.failed_run("first", "P-1", "Decode the input file.")
        self.second = self.failed_run("second", "P-1", "Keep distinct output counters.")

    def failed_run(self, marker, project_id, source):
        identifier = "REQ-" + marker.upper()
        key = identifier.lower() + "-v1"
        digest = lambda value: sha256(value.encode()).hexdigest()
        self.state["requirements"][identifier] = {"id": identifier, "project": project_id, "title": marker,
                                                 "sample": False, "active": 1,
                                                 "revisions": [revision(1, source, "", "confirmed")]}
        base, draft = "a" * 40, digest(marker)[:40]
        output = "AssertionError: " + marker
        feedback = {"request": marker + "-failed", "repo": "local", "base": base, "suite": "fixed repository test",
                    "command_sha256": "d" * 64, "check_sha256": digest(output), "draft_commit": draft}
        receipt = {"repo": "local", "base": base, "model": MODEL["model"], "request": feedback["request"],
                   "check": {"returncode": 1, "suite": feedback["suite"], "output": output}}
        run = {"key": key, "kind": "tracked", "requirement": identifier, "version": 1, "status": "tracked_started",
               "tasks": [{"repo": "local", "base": base, "change": None}], "evidence_revision": 0,
               "workflow": {"status": "blocked", "round": 1, "development": {"model": MODEL, "paths": ["app.py"]},
                            "stages": [{"id": "development", "status": "failed", "precheck_failure": feedback,
                                        "receipt": receipt}]}}
        self.state["runs"][key] = run
        delivery_trace.models(self.state, run, self.owner, {**receipt, "precheck_failure": feedback})
        return key

    def pair(self, key, manifest=MANIFEST):
        with self.store.transaction(write=False) as db:
            source = precheck_skills.freeze_source(db, self.state, self.owner, key, manifest, max_output_tokens=1100)
        checkpoint = source["checkpoint"]

        def arm(name, protocol, gate, code):
            first = f"{key}-{name}-first"
            second = f"{key}-{name}-second"
            requests = [{"request": identifier, "purpose": purpose, "finish_reason": "stop", "output_tokens": 15,
                         "max_output_tokens": 1100} for identifier, purpose in ((first, "proposal"), (second, "review"))]
            verification = {field: checkpoint[field] for field in ("repo", "base", "draft", "command_sha256")}
            verification.update(request=first, commit=sha256(first.encode()).hexdigest()[:40], paths=["app.py"],
                                gate=gate, returncode=code, check_sha256=sha256(name.encode()).hexdigest(), input="git_archive")
            if code:
                verification["failure_kind"] = "contract"
            return {"checkpoint_digest": checkpoint["digest"], "protocol_sha256": protocol, "requests": requests,
                    "verification": verification}

        return source, {"checkpoint": checkpoint, "arms": {
            "control": arm("control", source["active"]["protocol_sha256"], "preview", 1),
            "candidate": arm("candidate", manifest["entrypoint"], "registered", 0),
        }}

    def record(self, *pairs):
        first, second = pairs or (self.pair(self.first), self.pair(self.second))
        with self.store.transaction() as db:
            return precheck_skills.record_candidate(db, self.state, self.owner, MANIFEST, "entrypoint", *first, *second)

    def decide(self, action, actor, version="v1", generation=0, manifest=MANIFEST):
        with self.store.transaction() as db:
            return action(db, self.state, actor, {"project": "P-1", "version": version, "generation": generation}, manifest)

    def test_trusted_independent_evidence_creates_review_without_activating(self):
        first, second = self.pair(self.first), self.pair(self.second)
        first[1]["raw_output"] = "private copy of output"

        pending = self.record(first, second)

        self.assertEqual((pending["id"], pending["status"]), ("v1", "review"))
        self.assertEqual(self.record(first, second), pending)
        self.assertEqual(precheck_skills.snapshot(self.state, "P-1", MANIFEST)["version"], "baseline")
        public = precheck_skills.public(self.state, self.owner, "P-1", MANIFEST)
        self.assertEqual(public["versions"]["v1"]["status"], "review")
        self.assertNotIn("private copy of output", str(self.state["precheck_skills"]))

    def test_only_a_registered_live_owner_can_approve_and_rollback_with_cas(self):
        pending = self.record()
        initial = precheck_skills.snapshot(self.state, "P-1", MANIFEST)
        for actor in (self.editor, Actor("Fixture", "research", "owner", "unregistered")):
            with self.subTest(actor=actor), self.assertRaises(PlatformError):
                self.decide(precheck_skills.approve, actor)

        enabled = self.decide(precheck_skills.approve, self.owner, version=pending["id"])
        self.assertEqual((enabled["version"], enabled["protocol_sha256"], enabled["generation"]), ("v1", MANIFEST["entrypoint"], 1))
        with self.assertRaises(PlatformError):
            precheck_skills.require_current(self.state, "P-1", initial, MANIFEST)
        self.assertEqual(precheck_skills.require_current(self.state, "P-1", enabled, MANIFEST), enabled)
        with self.assertRaises(PlatformError):
            self.decide(precheck_skills.rollback, self.owner, generation=0)

        restored = self.decide(precheck_skills.rollback, self.owner, generation=1)
        self.assertEqual((restored["version"], restored["generation"]), ("baseline", 2))
        with self.assertRaises(PlatformError):
            precheck_skills.require_current(self.state, "P-1", initial, MANIFEST)
        self.assertEqual(precheck_skills.snapshot(self.state, "P-2", MANIFEST), initial)

    def test_distinct_requirement_content_and_same_project_are_required(self):
        first = self.pair(self.first)
        copied = self.failed_run("copied", "P-1", "Decode the input file.")
        other = self.failed_run("another-project", "P-2", "Amend a separate requirement.")
        for second in (first, self.pair(copied), self.pair(other)):
            with self.subTest(second=second[0]["checkpoint"]["run"]), self.assertRaises(PlatformError):
                self.record(first, second)
        self.assertNotIn("precheck_skills", self.state)

    def test_preview_success_or_reused_model_receipts_do_not_create_review(self):
        first = self.pair(self.first)
        second = self.pair(self.second)
        second[1]["arms"]["candidate"]["verification"]["gate"] = "preview"
        with self.assertRaises(PlatformError):
            self.record(first, second)

    def test_archived_model_requests_cannot_be_replayed_as_another_project_comparison(self):
        first, second = self.pair(self.first), self.pair(self.second)
        self.record(first, second)
        other_first = self.failed_run("other-first", "P-2", "Check a second repository concept.")
        other_second = self.failed_run("other-second", "P-2", "Check another requirement for that concept.")
        third, fourth = self.pair(other_first), self.pair(other_second)
        third[1]["arms"]["candidate"]["requests"][1]["request"] = first[1]["arms"]["candidate"]["requests"][1]["request"]

        with self.assertRaises(PlatformError):
            self.record(third, fourth)

        self.assertNotIn("P-2", self.state["precheck_skills"])

    def test_registry_defends_stored_strategy_and_proof_from_caller_mutation(self):
        first, second = self.pair(self.first), self.pair(self.second)
        pending = self.record(first, second)
        first[0]["active"]["strategy"] = "modified-input"
        pending["previous"]["strategy"] = "modified-result"
        view = precheck_skills.public(self.state, self.owner, "P-1", MANIFEST)
        view["history"][0]["actor"] = "modified-view"

        result = self.decide(precheck_skills.approve, self.owner)

        self.assertEqual(result["version"], "v1")
        self.assertEqual(self.state["precheck_skills"]["P-1"]["history"][0]["actor"], self.owner.identity)

        second = self.pair(self.second)
        duplicated = first[1]["arms"]["candidate"]["requests"][1]["request"]
        second[1]["arms"]["candidate"]["requests"][1]["request"] = duplicated
        with self.assertRaises(PlatformError):
            self.record(first, second)

    def test_source_event_and_current_confirmation_are_required(self):
        first, second = self.pair(self.first), self.pair(self.second)
        self.state["delivery_improvements"][self.second]["events"].clear()
        with self.assertRaises(PlatformError):
            self.record(first, second)

        self.state["requirements"]["REQ-FIRST"]["active"] = 2
        with self.store.transaction(write=False) as db, self.assertRaises(PlatformError):
            precheck_skills.freeze_source(db, self.state, self.owner, self.first, MANIFEST, max_output_tokens=1100)

    def test_approval_rechecks_proof_source_artifact_and_original_authority(self):
        self.record()
        drifted = dict(MANIFEST, entrypoint="2" * 64)
        with self.assertRaises(PlatformError):
            self.decide(precheck_skills.approve, self.owner, manifest=drifted)

        baseline = deepcopy(self.state)
        source = self.state["precheck_skills"]["P-1"]["versions"]["v1"]["evidence"][0]["report"]
        source["arms"]["candidate"]["verification"]["check_sha256"] = "9" * 64
        with self.assertRaises(PlatformError):
            self.decide(precheck_skills.approve, self.owner)

        self.state = baseline
        with self.store.transaction() as db:
            db.execute("UPDATE workspace_members SET auth_revision = auth_revision + 1 WHERE principal = 'owner'")
        with self.assertRaises(PlatformError):
            self.decide(precheck_skills.approve, self.owner)
