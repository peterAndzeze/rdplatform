"""An independent MockWebServer observes wire attempts and business effects separately."""
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from uuid import uuid4
import unittest

from rdplatform import spring_receiver as receiver


@unittest.skipUnless(receiver.available(), "requires a JDK and pinned MockWebServer dependencies")
class Receiver(unittest.TestCase):
    def test_timeout_retry_and_same_key_in_different_services(self):
        with receiver.Sandbox() as box:
            endpoint = box.open()
            other = box.open()
            for fault in ("timeout_before", "timeout_after", "duplicate"):
                oid = str(uuid4())
                box.arm(endpoint, oid, fault)
                body = json.dumps(dict(operation_id=oid, key=oid, amount=53)).encode()

                def send(url=endpoint, timeout=5):
                    with urlopen(Request(url, body, {"Content-Type":"application/json"}), timeout=timeout) as reply:
                        self.assertEqual(reply.status, 200)
                if fault.startswith("timeout"):
                    with self.assertRaises(TimeoutError):
                        send(timeout=.35)
                    self.assertEqual(box.read(endpoint, oid)["external_count"], int(fault=="timeout_after"))
                    send()
                    expected=2
                else:
                    with ThreadPoolExecutor(4) as pool:
                        list(pool.map(lambda i: send(), range(4)))
                    expected=4
                self.assertEqual(box.read(endpoint, oid), dict(external_count=1, external_total=53, attempts=expected))
                self.assertEqual(box.read(other, oid)["attempts"], 0)
                send(other)
                self.assertEqual(box.read(other, oid)["external_count"], 1)
                self.assertEqual(box.read(endpoint, oid)["attempts"], expected)
