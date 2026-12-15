"""Recovery accounting follows only committed, authorized GitHub reads."""
import unittest
from unittest.mock import patch

from rdplatform import access, github_subscriptions, remote_pr
from rdplatform.coordination import commit_group
from rdplatform.platform import Platform
from tests import test_github_subscriptions as fixtures


class SubscriptionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.GithubSubscriptionTests()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()

    def stats(self):
        return github_subscriptions.recovery(self.fx.stored(), self.fx.key)

    def stop(self):
        self.fx.platform.apply(self.fx.owner, "set_github_subscription", {"run": self.fx.key, "enabled": False})

    def test_old_records_do_not_invent_observations(self):
        fx = self.fx
        self.assertIsNone(self.stats())
        fx.enable()
        self.assertNotIn("recovery", fx.subscription())
        with fx.platform.store.transaction() as db:
            state = fx.platform.store.load(db, fx.owner.workspace)
            row = state["github_subscriptions"][fx.key]
            row.pop("recovery", None)
            row.update(status="retrying", failures=2, last_checked=990, last_success=940)
            fx.platform.store.save(db, fx.owner.workspace, state)
        self.assertEqual(self.stats(), {"polls": 0, "failures": 0, "recoveries": 0, "last_failure": None,
                                        "last_recovery": None, "last_gap_seconds": None, "history": []})
        self.assertTrue(fx.tick())
        self.assertEqual((self.stats()["polls"], self.stats()["recoveries"]), (1, 0))

    def test_restart_repeated_failures_and_backfill_open_one_gap(self):
        fx = self.fx
        fx.enable()
        self.assertTrue(fx.tick())
        self.assertEqual(fx.archive(), [(1, "failure")])
        self.assertEqual(self.stats()["failures"], 0, "CI failure is a successful subscription read")
        fx.remote_error = True
        fx.timestamp = first = fx.subscription()["next_poll"]
        self.assertTrue(fx.tick())
        fx.timestamp = fx.subscription()["next_poll"]
        fx.remote_error = False
        fx.latest_attempt = 2
        with patch.object(remote_pr, "_request", side_effect=fx.remote), patch.object(
                remote_pr, "subscription_ci", side_effect=remote_pr.CIUnavailable("private", 502)):
            self.assertTrue(fx.platform.github_subscriptions.tick())
        self.assertEqual(self.stats()["last_failure"], fx.timestamp)
        self.assertEqual(self.stats()["history"][:2], [
            {"at": fx.timestamp, "status": "retrying", "repositories": 1},
            {"at": first, "status": "retrying", "repositories": 0}])
        fx.platform = Platform(fx.directory, tracked_repos={})
        self.assertFalse(fx.tick())
        fx.timestamp = recovered = fx.subscription()["next_poll"] + 5.25
        self.assertTrue(fx.tick())
        fx.timestamp = fx.subscription()["next_poll"]
        self.assertTrue(fx.tick())
        self.assertEqual(fx.archive(), [(1, "failure"), (2, "success")])
        stats = self.stats()
        self.assertEqual((stats["polls"], stats["failures"], stats["recoveries"]), (5, 2, 1))
        self.assertEqual((stats["last_recovery"], stats["last_gap_seconds"]), (recovered, recovered - first))
        self.assertEqual(fx.subscription()["failures"], 0)
        self.assertNotIn("private", str(stats))

    def test_credential_cooldown_is_not_an_attempt_or_recovery(self):
        fx = self.fx
        fx.enable()
        fx._enable_other_workspace("later")
        worker = fx.platform.github_subscriptions
        with patch.object(remote_pr, "_request", side_effect=remote_pr.SubscriptionRateLimited(1160)) as read:
            self.assertTrue(worker.tick())
            self.assertTrue(worker.tick())
            read.assert_called_once()
        self.assertEqual((self.stats()["polls"], self.stats()["failures"]), (1, 1))
        with fx.platform.store.transaction(write=False) as db:
            waiting = github_subscriptions.recovery(fx.platform.store.load(db, "later"), fx.key)
        self.assertEqual((waiting["polls"], waiting["failures"], waiting["recoveries"]), (0, 0, 0))
        self.assertEqual(waiting["history"], [{"at": fx.timestamp, "status": "cooldown", "repositories": 0}])

    def test_stop_preserves_bounded_history_while_new_group_starts_fresh(self):
        fx = self.fx
        fx.enable()
        for _ in range(10):
            self.assertTrue(fx.tick())
            fx.timestamp = fx.subscription()["next_poll"]
        self.stop()
        self.stop()
        stats = self.stats()
        self.assertEqual(stats["polls"], 10)
        self.assertEqual(len(stats["history"]), 8)
        self.assertEqual(stats["history"][0], {"at": fx.timestamp, "status": "stopped", "repositories": 0})
        self.assertTrue(all(item["status"] == "active" for item in stats["history"][1:]))
        self.assertEqual([h["at"] for h in stats["history"]], sorted((h["at"] for h in stats["history"]), reverse=True))
        fx.enable()
        self.assertEqual(self.stats()["polls"], 10)
        with fx.platform.store.transaction() as db:
            state = fx.platform.store.load(db, fx.owner.workspace)
            run = state["runs"][fx.key]
            commit = "c" * 40
            run["tasks"][0]["change"]["commit"] = commit
            group = commit_group(fx.owner.workspace, fx.key, run["tasks"])
            run["commit_group"] = run["remote_delivery"]["group"] = group
            run["remote_delivery"]["repositories"][0].update(pull=6, branch=f"ci/example/{fx.key}/{commit}", commit=commit)
            fx.platform.store.save(db, fx.owner.workspace, state)
        fx.enable()
        self.assertEqual((self.stats()["polls"], self.stats()["history"]), (0, []))

    def test_revocation_during_poll_discards_result_and_reauthorization_starts_new_gap(self):
        fx = self.fx
        fx.enable()
        fx.remote_error = True
        self.assertTrue(fx.tick())
        fx.timestamp = fx.subscription()["next_poll"]
        fx.remote_error = False

        def revoke(config, path, **kwargs):
            data = fx.remote(config, path, **kwargs)
            if path.startswith("/actions/"):
                with fx.platform.store.transaction() as db:
                    state = fx.platform.store.load(db, fx.owner.workspace)
                    access.matrix(state)["generations"]["project"] = {"member": {fx.owner.identity: 1}}
                    fx.platform.store.save(db, fx.owner.workspace, state)
            return data

        with patch.object(remote_pr, "_request", side_effect=revoke):
            self.assertTrue(fx.platform.github_subscriptions.tick())
        self.assertEqual(fx.archive(), [])
        stats = self.stats()
        self.assertEqual((stats["polls"], stats["failures"], stats["recoveries"]), (1, 1, 0))
        self.assertEqual(stats["history"][0]["status"], "stopped")
        fx.enable()
        self.assertTrue(fx.tick())
        self.assertEqual((self.stats()["polls"], self.stats()["recoveries"]), (2, 0))
