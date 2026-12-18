"""Consumer trust boundary. A pending message is never authority to choose a new plan."""
from copy import deepcopy
import os
import unittest

from rdplatform.domain import PlatformError
from rdplatform import stream_inbox


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(stream_inbox, "DeliveryKey"), "missing authenticated delivery")
        self.args = ("e"*64, "order.cancelled", "workers", b"a"*32)
        self.signer = stream_inbox.DeliveryKey(*self.args)
        self.body = self.signer.issue("1"*32, "2"*32, 2, {"total":5}, [{"kind":"release","qty":2}])

    def test_modified_command_or_substituted_identity_never_reaches_provider(self):
        self.assertEqual(self.signer.open(self.body), ("2"*32,2,{"total":5},[{"kind":"release","qty":2}]))
        for field, change in (("id","3"*32),("operation","4"*32),("seq",1),("seq",True),
                              ("raw",{}),("payload",{})):
            with self.subTest(field=field), self.assertRaises(PlatformError):
                self.signer.open(dict(self.body, **{field:change}))
        for field in ("data","plan","signature"):
            bad = deepcopy(self.body)
            bad["payload"][field] = "x"
            with self.assertRaises(PlatformError):
                self.signer.open(bad)

    def test_rotated_key_and_other_project_channel_or_group_do_not_share_authority(self):
        for n, change in enumerate(("a"*64, "x", "others", b"z"*32)):
            args = list(self.args)
            args[n] = change
            with self.subTest(n=n), self.assertRaises(PlatformError):
                stream_inbox.DeliveryKey(*args).open(self.body)
        with self.assertRaises(PlatformError):
            stream_inbox.DeliveryKey(*self.args[:3], b"short")

    def test_revoked_or_cross_scope_worker_cannot_read_pending_entries(self):
        from rdplatform.stream_worker import process
        class Denied:
            scope = self.args[0]
        other = stream_inbox.Streams("/unreachable", "0"*64, *self.args[1:3])
        correct = stream_inbox.Streams("/unreachable", *self.args[:3])
        for stream, permission in ((other,True),(correct,False)):
            with self.assertRaises(PlatformError):
                process(stream, Denied(), self.signer, "b", authorize=lambda: permission)

    @unittest.skipUnless(os.environ.get("RD_TEST_REDIS_SERVER"), "Set RD_TEST_REDIS_SERVER for the isolated cluster")
    def test_revocation_after_first_post_leaves_pending_then_takeover_and_lost_ack_reconcile(self):
        from tests.test_stream_cluster import Cluster
        from tests.test_stream_effects import Provider, PLAN
        from rdplatform.stream_cluster import SentinelStreams
        from rdplatform.stream_effects import Effects
        from rdplatform.stream_worker import process

        class InterruptedAck(SentinelStreams):
            def ack(self, entry):
                confirmed = super().ack(entry)
                if confirmed:
                    raise ConnectionResetError("ACK response lost")
                return confirmed

        op = "7"*32
        with Cluster() as cluster, Provider(self.args[0], faults={1:"drop",2:"miss"}) as provider:
            s = cluster.stream(*self.args[:3])
            s.prepare()
            body = self.signer.issue("3"*32, op, 2, {"total":5}, PLAN)
            entry = s.send(body)
            api = Effects(provider.url, provider.token, provider.scope, timeout=.3)

            def still_allowed():
                return not provider.audit(op)["rows"]

            with self.assertRaises(PlatformError) as blocked:
                process(s, api, self.signer, "a", authorize=still_allowed)
            self.assertEqual(blocked.exception.status, 403)
            self.assertEqual(s.pending(), 1)
            self.assertEqual(len(provider.audit(op)["rows"]), 1)
            cluster.failover()
            worker = InterruptedAck(*self.args[:3], **cluster.config)
            result = process(worker, api, self.signer, "b", authorize=lambda: True, idle_ms=0)
            self.assertEqual(result["entry"], entry)
            self.assertEqual(result["result"]["rows"], provider.audit(op)["rows"])
            self.assertEqual(len(result["result"]["rows"]), 5)
            self.assertEqual(provider.audit(op)["writes"], 6)
            self.assertEqual(s.pending(), 0)
            duplicate = self.signer.issue("4"*32, op, 2, {"total":5}, PLAN)
            s.send(duplicate)
            again = process(s, api, self.signer, "b", authorize=lambda: True)
            self.assertEqual(again["writes"], 0)
            self.assertEqual(again["result"]["rows"], result["result"]["rows"])
            s.send(dict(duplicate, seq=3))
            with self.assertRaises(PlatformError):
                process(s, api, self.signer, "b", authorize=lambda: True)
            self.assertEqual(s.pending(), 1)
            self.assertEqual(provider.audit(op)["writes"], 6)
