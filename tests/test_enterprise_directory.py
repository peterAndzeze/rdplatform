import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from rdplatform import access, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.enterprise_directory import Directory, reconcile
from rdplatform.platform import Platform


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.p = Platform(self.enterContext(tempfile.TemporaryDirectory()), tracked_repos={})
        self.store = self.p.store
        self.owner = Actor("本地管理员", "store-demo", "owner", "root")
        maintenance.register_bootstrap(self.store, [self.owner])
        self.person = dict(sub="employee-uuid-123", name="调岗人员", department="平台组",
                           position="开发", group="dev", active=True)
        self.grant = dict(project="P-01", repos=["store-order"], write_repos=["store-order"],
                          environments={"test": ["test"]})
        self.groups = {"dev": {"role": "editor", "grants": [self.grant]},
                       "lead": {"role": "owner", "grants": []},
                       "qa": {"role": "viewer", "grants": []}}
        self.directory = Directory("store-demo", "https://sso.example", "企业", self.groups,
                                   owner_subjects=["pinned-lead"])

    def sync(self, version, *people):
        return self.directory.sync(self.store, {"version": version, "members": list(people)})

    def login(self):
        return self.directory.login(self.store, self.person["sub"])

    def frozen(self, actor):
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, actor.workspace)
            return access.subject(db, state, actor, "P-01")

    def denied(self, actor, identity):
        with self.assertRaises(PlatformError) as old:
            self.p.view(actor)
        self.assertEqual(old.exception.status, 401)
        with self.store.transaction(write=False) as db:
            current = self.store.load(db, actor.workspace)
            self.assertFalse(access.execution_allowed(db, current, identity, "P-01", repos=["store-order"]))

    def test_transfer_changes_membership_even_for_same_role_and_identical_grant(self):
        self.sync(1, self.person)
        actor = self.login()
        self.assertEqual(actor.role, "editor")
        self.assertNotIn("directory", self.p.view(actor)["maintenance"])
        self.assertEqual(self.p.view(actor)["access"]["effective"]["P-01"]["write_repos"], ["store-order"])
        identity = self.frozen(actor)
        self.sync(2, self.person | {"position": "研发"})
        self.denied(actor, identity)
        self.assertEqual(self.login().identity, actor.identity)
        self.sync(3, self.person)
        self.denied(actor, identity)
        self.sync(4, self.person | {"group": "qa"})
        self.assertFalse(self.p.view(self.login())["projects"])
        self.assertEqual(self.p.view(self.owner)["maintenance"]["directory"]["changes"]["transferred"], 1)

    def test_leaver_removed_or_inactive_cannot_resume_after_rehire(self):
        self.sync(1, self.person)
        actor = self.login()
        frozen = self.frozen(actor)
        self.sync(2)
        self.denied(actor, frozen)
        with self.assertRaises(PlatformError):
            self.login()
        with self.assertRaises(PlatformError):
            self.p.apply(self.owner, "set_member_status", {"member": actor.identity, "status": "active"})
        self.sync(3, self.person)
        self.denied(actor, frozen)
        self.assertEqual(self.login().identity, actor.identity)
        self.sync(4, self.person | {"active": False})
        with self.assertRaises(PlatformError):
            self.login()
        self.assertEqual(self.p.view(self.owner)["maintenance"]["directory"]["disabled"], 1)

    def test_emergency_block_survives_refresh_and_reauthorization_cannot_revive_old_session(self):
        self.sync(1, self.person)
        actor = self.login()
        frozen = self.frozen(actor)
        params = dict(subject=actor.identity, project="P-01")
        self.p.apply(self.owner, "revoke_access_grant", params | {"kind": "member"})
        self.denied(actor, frozen)
        self.sync(2, self.person)
        self.assertFalse(self.p.view(self.login())["projects"])
        for action, data in [("set_member_role", dict(member=actor.identity, role="owner")),
                             ("set_access_grant", params | {"kind": "member"})]:
            with self.assertRaises(PlatformError):
                self.p.apply(self.owner, action, data)
        self.p.apply(self.owner, "restore_directory_grant", params)
        self.denied(actor, frozen)
        self.assertIn("P-01", self.p.view(self.login())["projects"])
        self.p.apply(self.owner, "set_member_status", dict(member=actor.identity, status="disabled"))
        self.sync(3, self.person)
        with self.assertRaises(PlatformError):
            self.login()

    def test_replay_is_idempotent_out_of_order_or_partial_snapshots_are_atomic(self):
        self.sync(2, self.person)
        actor = self.login()
        original = self.frozen(actor)
        self.sync(2, self.person)
        self.sync(3, self.person | {"name": "同事"})
        self.assertEqual(self.frozen(actor), original)
        self.assertEqual(self.p.view(actor)["actor"]["name"], "同事")
        for version, people in [(1, []), (3, []), (4, [self.person, self.person]),
                                (4, [self.person | {"role": "owner"}]), (4, [dict(self.person, active=1)])]:
            with self.assertRaises(PlatformError):
                self.sync(version, *people)
        meta = self.p.view(self.owner)["maintenance"]
        self.assertEqual(meta["directory"]["version"], 3)
        self.assertEqual(len(meta["directory"]["history"]), 2)
        self.assertNotIn(self.person["sub"], json.dumps(meta))

    def test_owner_requires_pinned_subject_unknown_group_has_no_access(self):
        self.sync(1, self.person | {"group": "lead"})
        with self.assertRaises(PlatformError):
            self.login()
        self.sync(2, self.person | {"group": "unknown"})
        with self.assertRaises(PlatformError):
            self.login()
        self.sync(3, self.person | {"sub": "pinned-lead", "group": "lead"})
        actor = self.directory.login(self.store, "pinned-lead")
        self.assertEqual(actor.role, "owner")
        self.assertFalse(self.p.view(actor)["actor"]["model_approval_eligible"])
        maintenance.register_bootstrap(self.store, [self.owner])
        self.assertEqual(self.p.view(actor)["actor"]["role"], "owner")
        with self.assertRaises(ValueError):
            maintenance.register_bootstrap(self.store, [actor])
        with self.assertRaises(PlatformError):
            self.directory.login(self.store, "not-present")

    def test_one_concurrent_version_wins_and_workspace_isolation(self):
        def update(department):
            try:
                self.sync(1, self.person | {"department": department})
                return 200
            except PlatformError as error:
                return error.status
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(update, ["店务", "供应链"])), [200, 409])
        other = Directory("isolated", "https://sso.example", "其他", {"qa": self.groups["qa"]})
        with self.assertRaises(PlatformError):
            other.login(self.store, self.person["sub"])
        with self.assertRaises(PlatformError):
            Directory("store-demo", "https://different.example", "其他", self.groups).login(self.store, self.person["sub"])

    def test_directory_owner_promotion_cannot_bypass_active_emergency_block(self):
        person = dict(self.person, sub="pinned-lead")
        self.sync(1, person)
        actor = self.directory.login(self.store, person["sub"])
        grant = dict(subject=actor.identity, project="P-01")
        self.p.apply(self.owner, "revoke_access_grant", grant | {"kind": "member"})
        self.sync(2, dict(person, group="lead"))
        with self.assertRaises(PlatformError):
            self.directory.login(self.store, person["sub"])
        self.sync(3, person)
        self.p.apply(self.owner, "restore_directory_grant", grant)
        self.sync(4, dict(person, group="lead"))
        self.assertEqual(self.directory.login(self.store, person["sub"]).role, "owner")

    def test_config_drift_disables_existing_jobs_until_new_snapshot(self):
        self.sync(1, self.person)
        actor = self.login()
        frozen = self.frozen(actor)
        reconcile(self.store, None)
        self.denied(actor, frozen)
        with self.assertRaises(PlatformError):
            self.login()
        with self.assertRaises(PlatformError) as old:
            self.sync(2, self.person)
        self.assertEqual(old.exception.status, 409)
        self.directory = Directory("store-demo", "https://sso.example", "企业", self.groups,
                                   owner_subjects=["pinned-lead"])
        reconcile(self.store, self.directory)
        with self.assertRaises(PlatformError):
            self.sync(1, self.person)
        self.sync(2, self.person)
        self.denied(actor, frozen)
        self.assertEqual(self.login().identity, actor.identity)

    def test_restart_with_same_policy_fences_previous_writer_without_changing_grants(self):
        reconcile(self.store, self.directory)
        snapshot = self.sync(1, self.person)
        actor = self.login()
        frozen = self.frozen(actor)
        current = Directory("store-demo", "https://sso.example", "企业", self.groups,
                            owner_subjects=["pinned-lead"])
        reconcile(self.store, current)
        for version in (1, 2):
            with self.assertRaises(PlatformError) as stale:
                self.sync(version, self.person)
            self.assertEqual(stale.exception.status, 409)
        with self.assertRaises(PlatformError):
            self.login()
        self.assertEqual(current.sync(self.store, dict(version=1, members=[self.person])), snapshot)
        self.assertEqual(self.frozen(current.login(self.store, self.person["sub"])), frozen)
        current.sync(self.store, dict(version=2, members=[]))
        self.denied(actor, frozen)

    def test_new_policy_cannot_be_overwritten_by_a_late_higher_version(self):
        reconcile(self.store, self.directory)
        self.sync(1, self.person)
        actor = self.login()
        frozen = self.frozen(actor)
        current = Directory("store-demo", "https://sso.example", "企业", {"dev": self.groups["qa"]})
        reconcile(self.store, current)
        self.denied(actor, frozen)
        with self.assertRaises(PlatformError):
            current.sync(self.store, dict(version=1, members=[self.person]))
        with self.assertRaises(PlatformError):
            self.sync(99, self.person)
        current.sync(self.store, dict(version=2, members=[self.person]))
        with self.assertRaises(PlatformError):
            self.sync(100, self.person)
        self.assertEqual(current.version(self.store), 2)
        self.assertEqual(current.login(self.store, self.person["sub"]).role, "viewer")
        self.denied(actor, frozen)
