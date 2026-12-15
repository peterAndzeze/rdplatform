"""Drive the real Git fixture through the traffic gate and the existing rollback worker."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from rdplatform import promotions, release_evidence
from rdplatform.checks import isolation_available
from rdplatform.domain import PlatformError
from tests import test_service_rollout as staged


@unittest.skipUnless(isolation_available(), "requires isolation")
class CanaryReleaseTests(unittest.TestCase):
    setUp = staged.ServiceRolloutTests.setUp
    start = staged.ServiceRolloutTests.start
    commit = staged.ServiceRolloutTests.commit
    queue = staged.ServiceRolloutTests.queue
    tick = staged.ServiceRolloutTests.tick
    prepare = staged.ServiceRolloutTests.prepare
    old_serving = staged.ServiceRolloutTests.old_serving
    advance = staged.ServiceRolloutTests.advance

    def begin(self):
        self.prepare(canary=True)
        self.tick(5)
        self.old_serving()
        self.assertEqual(self.release["status"], "accepting")
        self.assertTrue(self.release["acceptance"]["passed"])
        self.assertEqual(self.release["rollout"]["canary"]["weight"], 10)
        self.assertFalse(self.worker.tick(), "idle monitor must yield to other projects")
        self.assertFalse(promotions.current_test_release(self.state, self.state["runs"][self.run_key]))

    def request(self, code=200):
        def reply(snapshot):
            return code, (snapshot["repositories"]["orders"] / "version").read_bytes()
        return self.worker.route_request("lab", "P-A", reply)

    def save(self):
        with self.store.transaction() as db:
            self.store.save(db, "lab", self.state)

    def test_forty_requests_and_final_check_before_promotion(self):
        self.begin()
        for weight, count in [(10, 2), (50, 10)]:
            results = [self.request() for _ in range(20)]
            self.assertEqual(results.count((200, b"next")), count)
            self.assertEqual(results.count((200, b"first")), 20 - count)
            self.tick(0)
            self.old_serving()
            row = self.release["rollout"]["canary"]["windows"][weight == 50]
            self.assertEqual((row["total"], row["candidate"]), (20, count))
        self.assertEqual(self.request(), (200, b"first"))
        self.advance()
        self.assertEqual(self.request(), (200, b"next"))
        self.assertEqual(self.release["status"], "passed")
        self.assertTrue(promotions.current_test_release(self.state, self.state["runs"][self.run_key]))
        copy = deepcopy(self.release)
        copy["rollout"]["canary"]["windows"][0]["candidate"] = 1
        copy["acceptance"]["rollout_sha256"] = release_evidence._digest(copy["rollout"])
        self.assertFalse(release_evidence.accepted(copy))
        del copy["rollout"]["canary"]
        copy["acceptance"]["rollout_sha256"] = release_evidence._digest(copy["rollout"])
        self.assertFalse(release_evidence.accepted(copy))

    def test_first_error_stops_growth_and_restores_old_group_before_rollback_worker(self):
        self.begin()
        self.assertEqual(self.request(503), (503, b"next"))
        self.assertEqual(self.request(), (200, b"first"))
        self.tick(0)
        self.assertEqual(self.release["status"], "rolling_back")
        record = self.release["rollout"]["canary"]
        self.assertEqual((record["weight"], record["state"]), (0, "stopped"))
        self.assertEqual(record["windows"][0]["errors"], 1)
        self.assertIn("503", record["alert"]["reason"])
        self.assertEqual(len([e for e in self.state["activity"] if "灰度告警" in e["title"]]), 1)
        self.tick(3)
        self.assertEqual(self.release["status"], "rolled_back")
        self.assertEqual(self.release["rollout"]["reverted"], ["orders", "stock"])
        self.assertEqual(self.release["rollout"]["canary"], record)
        self.assertEqual(self.release["canary_sha256"], release_evidence.canary_digest(self.release))
        self.old_serving()

    def test_no_traffic_deadline_and_worker_restart(self):
        self.begin()
        with patch("rdplatform.canary.expired", return_value=True):
            self.advance()
        self.assertEqual(self.request(), (200, b"first"))
        self.assertEqual(self.release["status"], "rolling_back")
        self.assertIn("超时", self.release["rollout"]["canary"]["alert"]["reason"])

    def test_worker_dies_after_forwarding_never_replays_unconfirmed_success(self):
        self.begin()
        def crash(snapshot):
            raise SystemExit(73)
        with self.assertRaises(SystemExit):
            self.worker.route_request("lab", "P-A", crash)
        self.advance()
        self.assertEqual(self.release["status"], "rolling_back")
        self.assertEqual(self.request(), (200, b"first"))

    def test_revocation_while_resolving_candidate_never_forwards_to_it(self):
        from rdplatform import service_rollout
        self.begin()
        verify = service_rollout.verify_ready

        def revoke(*args):
            paths = verify(*args)
            self.state["requirements"]["REQ-A"]["active"] = 3
            self.save()
            return paths

        with patch.object(service_rollout, "verify_ready", side_effect=revoke):
            self.assertEqual(self.request(), (200, b"first"))
        self.tick(0)
        self.assertEqual(self.release["status"], "rolling_back")

    def test_revocation_during_candidate_response_does_not_advance(self):
        self.begin()
        def revoke(snapshot):
            self.tick(0)
            self.state["requirements"]["REQ-A"]["active"] = 3
            self.save()
            return 200, b"next"
        self.worker.route_request("lab", "P-A", revoke)
        self.tick(0)
        self.assertEqual(self.release["status"], "rolling_back")
        self.assertEqual(self.request(), (200, b"first"))
        self.assertEqual(self.release["rollout"]["canary"]["weight"], 0)

    def test_mid_window_receipt_drift_cannot_be_promoted(self):
        self.begin()
        self.release["rollout"]["canary"]["windows"][0].update(total=10, candidate=1)
        self.save()
        self.assertEqual(self.request(), (200, b"first"))
        self.tick(0)
        self.assertEqual(self.release["status"], "rolling_back")

    def test_concurrent_requests_use_stable_without_recounting_the_pending_sample(self):
        self.begin()
        def forward(candidate):
            self.assertEqual(candidate["release"], self.release["id"])
            self.assertFalse(self.worker.tick())
            self.assertEqual(self.request(), (200, b"first"))
            return 200, b"next"
        self.assertEqual(self.worker.route_request("lab", "P-A", forward), (200, b"next"))
        self.tick(0)
        row = self.release["rollout"]["canary"]["windows"][0]
        self.assertEqual((row["total"], row["candidate"]), (1, 1))

    def test_preflight_evidence_injected_mid_window_stops_the_release(self):
        self.begin()
        self.release["remote_preflight"] = {"invalid": True}
        self.save()
        self.assertEqual(self.request(), (200, b"first"))
        self.tick(0)
        self.assertEqual(self.release["status"], "rolling_back")

    def test_remote_check_fails_after_last_window(self):
        self.begin()
        for _ in range(40):
            self.request()
        with patch.object(self.worker, "_remote_check", side_effect=PlatformError("CI 已失效")):
            self.tick(1)
        self.assertEqual(self.release["status"], "rolling_back")
        self.assertIn("CI", self.release["rollout"]["canary"]["alert"]["reason"])
        self.old_serving()

    def test_no_healthy_group_rejects_queue(self):
        self.prepare(canary=True)
        self.env.update(active=None, healthy=None, releases={})
        with self.assertRaisesRegex(PlatformError, "健康版本"):
            self.queue()
