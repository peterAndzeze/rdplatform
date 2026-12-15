"""Rollback must not wait for the on-call endpoint or for a human acknowledgement."""

import json
import tempfile
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from rdplatform import alert_delivery as alerts, alert_transport, canary, maintenance, release_evidence
from rdplatform.domain import Actor, PlatformError, now, project, seed
from rdplatform.platform import Platform


class IncidentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.platform = Platform(tmp.name, tracked_repos={})
        self.store = self.platform.store
        self.owner = Actor("值班主管", "lab", "owner", "on-call")
        self.other = Actor("另一个人", "lab", "owner", "other")
        self.reader = Actor("只读", "lab", "viewer", "reader")
        maintenance.register_bootstrap(self.store, [self.owner, self.other, self.reader])
        self.channel = SimpleNamespace(owner="on-call", fingerprint="1" * 64)
        self.channels = {("lab", "P-A"): self.channel}
        self.clock = 1000
        self.worker = alerts.Worker(self.store, self.channels, clock=lambda: self.clock)
        self.deliveries = []
        state = seed("lab")
        state["projects"]["P-A"] = project("项目", "existing", ["orders"], "P-A")
        state["requirements"]["R"] = {"project": "P-A", "active": 1}
        group = {"id": "CG-" + "a"*64, "commits": [{"repo": "orders", "commit": "a"*40}]}
        state["runs"]["r-v1"] = {"key": "r-v1", "kind": "tracked", "requirement": "R", "version": 1,
                                  "tasks": [{"repo": "orders"}], "commit_group": group}
        release = {"id": "TD-original", "status": "rolling_back", "run": "r-v1", "group": group,
                   "previous": "TD-old", "release_gate": {"canary": canary.policy()},
                   "acceptance": {"passed": True, "checks": [{"output": "private-code"}]},
                   "rollout": {"canary": canary.observe(canary.begin(), 503, 8)}}
        release["canary_sha256"] = release_evidence.canary_digest(release)
        state["test_environments"] = {"P-A": {"releases": {release["id"]: release}}}
        with self.store.transaction() as db:
            alerts.bind(db, state, "P-A", release, self.channels)
            alerts.record(state, "P-A", release)
            self.store.save(db, "lab", state)
        self.rid = release["id"]

    def snapshot(self, actor=None):
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, "lab")
            rel = state["test_environments"]["P-A"]["releases"][self.rid]
            return alerts.public(db, state, actor or self.owner, "P-A", rel)

    def terminal(self):
        with self.store.transaction() as db:
            state = self.store.load(db, "lab")
            rel = state["test_environments"]["P-A"]["releases"][self.rid]
            rel.update(status="rolled_back", finished_at=now(), rollback={"target": "TD-old", "passed": True})
            alerts.record(state, "P-A", rel)
            alerts.record(state, "P-A", rel)
            self.store.save(db, "lab", state)

    def send(self, channel, event, *, authorized=None):
        if authorized:
            self.assertTrue(authorized())
        self.assertEqual(channel, self.channel)
        self.assertNotIn("private-code", json.dumps(event))
        self.deliveries.append(deepcopy(event))
        return "2" * 64

    def test_ordered_restart_dedup_and_ambiguous_ack(self):
        def timeout(channel, payload, **kwargs):
            self.send(channel, payload)
            raise alert_transport.DeliveryError("server private secret")
        with patch.object(alert_transport, "send", timeout):
            self.assertTrue(self.worker.tick())
        self.terminal()
        view = self.snapshot()
        self.assertNotIn("secret", json.dumps(view))
        self.assertEqual([row["status"] for row in view["notifications"]], ["retrying", "pending"])
        restarted = alerts.Worker(self.store, self.channels, clock=lambda: self.clock)
        with patch.object(alert_transport, "send", self.send):
            self.assertFalse(restarted.tick())
            self.clock += 6
            self.assertTrue(restarted.tick())
            self.assertTrue(restarted.tick())
            self.assertFalse(self.worker.tick())
        self.assertEqual(self.deliveries[0], self.deliveries[1])
        self.assertEqual([event["kind"] for event in self.deliveries], ["stopped", "stopped", "rolled_back"])
        self.assertNotEqual(self.deliveries[0]["id"], self.deliveries[-1]["id"])
        view = self.snapshot()
        self.assertIsNone(view["ack"])
        self.assertEqual(view["notifications"][0]["attempts"], 2)
        self.assertTrue(all(n["receipt_sha256"] == "2"*64 for n in view["notifications"]))

    def test_no_config_drift_or_backfill_to_another_recipient(self):
        self.channels["lab", "P-A"] = SimpleNamespace(owner="on-call", fingerprint="9" * 64)
        with patch.object(alert_transport, "send") as send:
            self.assertTrue(self.worker.tick())
            self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")
            self.channels["lab", "P-A"] = self.channel
            self.assertFalse(self.worker.tick())
            send.assert_not_called()

    def test_credential_revocation_blocks_existing_jobs_even_after_restore(self):
        maintenance.register_bootstrap(self.store, [self.other, self.reader])
        maintenance.register_bootstrap(self.store, [self.owner, self.other, self.reader])
        with patch.object(alert_transport, "send") as send:
            self.assertTrue(self.worker.tick())
            self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")
            send.assert_not_called()

    def test_lost_authority_during_connect_blocks_delivery(self):
        def connect(channel, payload, *, authorized):
            maintenance.register_bootstrap(self.store, [self.other, self.reader])
            self.assertFalse(authorized())
            raise alert_transport.AuthorityChanged()
        with patch.object(alert_transport, "send", connect):
            self.assertTrue(self.worker.tick())
        self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")

    def test_retry_timestamp_is_not_rounded_to_an_earlier_second(self):
        from datetime import datetime
        self.clock += 0.52
        with patch.object(alert_transport, "send", side_effect=alert_transport.DeliveryError()):
            self.worker.tick()
        retry = self.snapshot()["notifications"][0]["retry_at"]
        self.assertEqual(datetime.fromisoformat(retry).timestamp(), self.clock + 5)

    def test_invalid_notification_settings_do_not_prevent_existing_recovery(self):
        with patch.dict("os.environ", {"AI_RD_CANARY_CHANNELS_JSON": "[{}]"}):
            with self.assertLogs("rdplatform.alert_delivery", "ERROR"):
                app = Platform(self.store.path.parent, tracked_repos={})
        self.assertIsNotNone(app.test_deployments)
        self.assertTrue(app.alerts.tick())
        self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")
        with self.store.transaction() as db:
            state = self.store.load(db, "lab")
            with self.assertRaises(PlatformError):
                alerts.bind(db, state, "P-A", {"id": "new"}, app.test_deployments.alert_channels)

    def test_claim_is_explicit_idempotent_and_bound_to_run_and_actor(self):
        def claim(actor, **kw):
            return self.platform.apply(actor, alerts.ACK, {"run": "r-v1", "release": self.rid, **kw})
        with self.assertRaises(PlatformError):
            claim(self.reader)
        with self.assertRaises(PlatformError):
            claim(self.owner, release="TD-unrelated")
        with self.assertRaises(PlatformError):
            claim(self.owner, name="forged")
        first = claim(self.owner)
        self.assertEqual(first, claim(self.owner))
        self.assertEqual(self.snapshot()["ack"]["name"], self.owner.name)
        self.assertFalse(self.snapshot(self.other)["can_ack"])
        with self.assertRaises(PlatformError):
            claim(self.other)
        self.assertEqual(self.snapshot()["notifications"][0]["status"], "pending")

    def test_expired_lease_and_late_worker_do_not_overwrite_new_receipt(self):
        restarted = alerts.Worker(self.store, self.channels, clock=lambda: self.clock)
        def stale(channel, event, **kwargs):
            self.assertFalse(restarted.tick())
            self.clock += 90
            with patch.object(alert_transport, "send", self.send):
                self.assertTrue(restarted.tick())
            self.assertEqual(self.deliveries[0], event)
            raise alert_transport.DeliveryError("old failure")
        with patch.object(alert_transport, "send", stale):
            self.assertTrue(self.worker.tick())
        self.assertEqual(self.snapshot()["notifications"][0]["status"], "delivered")
        self.assertFalse(self.worker.tick())

    def test_missing_channel_blocks_backoff_and_later_notifications_for_that_incident(self):
        with patch.object(alert_transport, "send", side_effect=alert_transport.DeliveryError()):
            self.assertTrue(self.worker.tick())
        disabled = alerts.Worker(self.store, {}, clock=lambda: self.clock)
        self.assertTrue(disabled.tick())
        self.terminal()
        self.clock += 70
        with patch.object(alert_transport, "send") as send:
            self.assertFalse(self.worker.tick())
            send.assert_not_called()
        self.assertEqual([m["status"] for m in self.snapshot()["notifications"]], ["blocked", "blocked"])

    def test_a_late_ack_does_not_overwrite_revocation(self):
        def late(channel, data, **kw):
            self.clock += 31
            self.assertTrue(alerts.Worker(self.store, {}, clock=lambda: self.clock).tick())
            return "9"*64
        with patch.object(alert_transport, "send", late):
            self.assertTrue(self.worker.tick())
        self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")

    def test_corrupted_delivery_id_is_rejected_before_send(self):
        with self.store.transaction() as db:
            state = self.store.load(db, "lab")
            state["canary_incidents"][self.rid]["messages"][0]["id"] = "0"*64
            self.store.save(db, "lab", state)
        with patch.object(alert_transport, "send") as send:
            self.assertTrue(self.worker.tick())
            send.assert_not_called()
        self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")

    def test_drifted_monitoring_evidence_is_never_dispatched(self):
        with self.store.transaction() as db:
            state = self.store.load(db, "lab")
            rel = state["test_environments"]["P-A"]["releases"][self.rid]
            rel["rollout"]["canary"]["windows"][0]["max_ms"] = 20
            self.store.save(db, "lab", state)
        with patch.object(alert_transport, "send") as send:
            self.assertTrue(self.worker.tick())
            self.assertEqual(self.snapshot()["notifications"][0]["status"], "blocked")
            send.assert_not_called()
