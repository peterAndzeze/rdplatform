import unittest
from copy import deepcopy

from rdplatform import release_skills
from rdplatform.domain import Actor, PlatformError


def recovered():
    return {"id": "TD-original", "run": "req-real-v1", "status": "rolled_back",
            "group": {"id": "CG-new"}, "finished_at": "2026-11-30",
            "acceptance": {"group": "CG-new", "passed": False, "checks": [{"returncode": 19}]},
            "rollback": {"passed": True, "target": "TD-prev", "group": "CG-prev",
                         "receipt": {"group": "CG-prev", "passed": True, "checks": [{"returncode": 0}]}}}


class ReleaseSkillsTests(unittest.TestCase):
    def setUp(self):
        self.owner = Actor("负责人", "lab", "owner", "owner-principal")
        self.state = {"workspace": "lab", "activity": [], "agents": [],
                      "projects": {key: {"id": key, "name": key, "repos": []} for key in ("P-A", "P-B")},
                      "requirements": {"REQ-REAL": {"project": "P-A"}}, "runs": {
                          "req-real-v1": {"key": "req-real-v1", "kind": "tracked", "requirement": "REQ-REAL", "tasks": []}}}

    def test_independently_evaluated_candidate_applies_only_after_approval_and_obeys_rollback(self):
        release = recovered()
        ledger = release_skills.observe(self.state, "P-A", "test", release)
        self.assertEqual(release["triage"]["version"], "baseline")
        self.assertEqual(release["triage"]["decision"], "manual_review")
        version = ledger["versions"]["v1"]
        evaluation = ledger["evaluations"][version["evaluation"]]
        self.assertGreater(evaluation["candidate_passed"], evaluation["baseline_passed"])
        self.assertTrue(evaluation["eligible"])
        self.assertEqual(version["source"]["release"], release["id"])
        self.assertEqual(ledger["active_version"], "baseline")

        release_skills.activate(self.state, self.owner, {"project":"P-A","version":"v1"})
        outcome = release_skills.assess(ledger, "test", release)
        self.assertEqual((outcome["decision"], outcome["version"]), ("retain_restored", "v1"))
        self.assertEqual(release["triage"]["decision"], "manual_review")
        release_skills.rollback(self.state, self.owner, {"project":"P-A","version":"v1"})
        self.assertEqual(release_skills.assess(ledger, "test", release)["version"], "baseline")

    def test_wrong_group_and_unverified_rollback_are_not_learned_as_recovery(self):
        release = recovered()
        release["rollback"]["receipt"]["group"] = "CG-different"
        ledger = release_skills.observe(self.state, "P-A", "test", release)
        self.assertFalse(ledger["versions"])
        self.assertEqual(release["triage"]["decision"], "manual_review")

    def test_automatic_policy_is_project_scoped_and_later_runs_record_the_version(self):
        release_skills.set_policy(self.state, self.owner, {"project":"P-A","policy":"automatic"})
        first = recovered()
        release_skills.observe(self.state, "P-A", "test", first)
        self.assertEqual(first["triage"]["version"], "baseline")
        second = deepcopy(first)
        second.pop("triage")
        second["id"] = "TD-repeat"
        ledger = release_skills.observe(self.state, "P-A", "test", second)
        self.assertEqual(second["triage"]["version"], "v1")
        self.assertEqual(len(ledger["versions"]), 1)
        other = recovered()
        separate = release_skills.observe(self.state, "P-B", "test", other)
        self.assertEqual(separate["active_version"], "baseline")

    def test_worker_observes_persisted_receipt_once_and_replay_is_scoped(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from rdplatform import maintenance
        from rdplatform.platform import Platform

        with TemporaryDirectory() as path:
            platform = Platform(Path(path), tracked_repos={})
            release = recovered()
            env = {"releases": {release["id"]: release}}
            self.state["test_environments"] = {"P-A": env}
            with platform.store.transaction() as db:
                platform.store.save(db, "lab", self.state)
            self.assertTrue(platform.release_evolution.tick())
            self.assertFalse(platform.release_evolution.tick())

            payload = {"run": release["run"], "release": release["id"], "environment": "test"}
            editor = Actor("编辑", "lab", "editor")
            maintenance.register_bootstrap(platform.store, [self.owner, editor])
            platform.apply(self.owner, "set_access_grant", {"project": "P-A", "kind": "member",
                           "subject": editor.identity, "repos": [], "environments": {"test": ["read"]}})
            self.assertEqual(platform.apply(editor, "replay_release_skill", payload)["version"], "baseline")
            with self.assertRaises(PlatformError) as denied:
                platform.apply(editor, "activate_release_skill", {"project":"P-A","version":"v1"})
            self.assertEqual(denied.exception.status, 403)
            with self.assertRaises(PlatformError) as missing:
                platform.apply(Actor("外部", "elsewhere", "owner"), "replay_release_skill", payload)
            self.assertEqual(missing.exception.status, 404)
            platform.apply(self.owner, "activate_release_skill", {"project":"P-A","version":"v1"})
            self.assertEqual(platform.apply(editor, "replay_release_skill", payload)["decision"], "retain_restored")
            with platform.store.transaction(write=False) as db:
                saved = platform.store.load(db, "lab")["test_environments"]["P-A"]["releases"][release["id"]]
            self.assertEqual(saved["acceptance"], release["acceptance"])
            self.assertEqual(saved["rollback"], release["rollback"])
            self.assertEqual(saved["triage"]["version"], "baseline")

    def test_later_validated_version_keeps_old_rule_and_can_roll_back_to_it(self):
        accepted = recovered()
        ledger = release_skills.observe(self.state, "P-A", "test", accepted)
        release_skills.activate(self.state, self.owner, {"project":"P-A","version":"v1"})

        blocked = recovered()
        blocked.update(id="TD-unrecovered", status="rollback_failed")
        blocked["rollback"].update(passed=False, receipt={
            "group": "CG-prev", "passed": False, "checks": [{"returncode": 12}],
        })
        release_skills.observe(self.state, "P-A", "preproduction", blocked)
        self.assertEqual(blocked["triage"]["decision"], "manual_review")
        self.assertEqual(ledger["versions"]["v2"]["base_version"], "v1")
        release_skills.activate(self.state, self.owner, {"project":"P-A","version":"v2"})
        self.assertEqual(release_skills.assess(ledger, "preproduction", blocked)["decision"], "restore_healthy")
        self.assertEqual(release_skills.assess(ledger, "test", accepted)["decision"], "retain_restored")
        release_skills.rollback(self.state, self.owner, {"project":"P-A","version":"v2"})
        self.assertEqual(release_skills.assess(ledger, "test", accepted)["version"], "v1")
        self.assertEqual(release_skills.assess(ledger, "preproduction", blocked)["decision"], "manual_review")

    def test_older_evidence_can_form_a_candidate_from_the_current_baseline(self):
        restored = recovered()
        pending = recovered()
        pending.update(id="TD-failed", status="rollback_failed")
        pending["rollback"].update(passed=False, receipt={
            "group":"CG-prev", "passed":False, "checks":[{"returncode":5}],
        })
        ledger = release_skills.observe(self.state, "P-A", "test", restored)
        release_skills.observe(self.state, "P-A", "test", pending)
        original = deepcopy(pending["triage"])
        release_skills.activate(self.state, self.owner, {"project":"P-A","version":"v1"})
        self.assertEqual(ledger["versions"]["v2"]["status"], "obsolete")

        release_skills.observe(self.state, "P-A", "test", pending)
        self.assertEqual(ledger["versions"]["v3"]["base_version"], "v1")
        self.assertEqual(pending["triage"], original)

    def test_automatic_policy_uses_existing_candidate_on_new_evidence_and_respects_rollback(self):
        ledger = release_skills.observe(self.state, "P-A", "test", recovered())
        release_skills.set_policy(self.state, self.owner, {"project":"P-A","policy":"automatic"})
        self.assertEqual(ledger["active_version"], "baseline")
        again = recovered()
        again["id"] = "TD-fresh"
        release_skills.observe(self.state, "P-A", "test", again)
        self.assertEqual(ledger["active_version"], "v1")
        release_skills.rollback(self.state, self.owner, {"project":"P-A","version":"v1"})
        another = recovered()
        another["id"] = "TD-again"
        release_skills.observe(self.state, "P-A", "test", another)
        self.assertEqual(ledger["active_version"], "baseline")

    def test_replay_keeps_the_version_selected_before_automatic_activation(self):
        release = recovered()
        self.state["test_environments"] = {"P-A":{"releases":{release["id"]:release}}}
        ledger = release_skills.observe(self.state, "P-A", "test", release)
        release_skills.set_policy(self.state, self.owner, {"project":"P-A","policy":"automatic"})
        payload = {"run":release["run"],"release":release["id"],"environment":"test"}
        first = release_skills.replay(self.state, self.owner, payload)
        self.assertEqual(first["version"], "baseline")
        self.assertEqual(ledger["active_version"], "v1")
        second = release_skills.replay(self.state, self.owner, payload)
        self.assertEqual(second["version"], "v1")

    def test_a_different_deployment_of_the_same_group_can_be_recovered(self):
        release = recovered()
        release["rollback"]["group"] = "CG-new"
        release["rollback"]["receipt"]["group"] = "CG-new"
        ledger = release_skills.observe(self.state, "P-A", "preproduction", release)
        release_skills.activate(self.state, self.owner, {"project":"P-A","version":"v1"})
        self.assertEqual(release_skills.assess(ledger, "preproduction", release)["decision"], "retain_restored")
