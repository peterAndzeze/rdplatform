"""The observer may miss the entire retry window. First-attempt evidence must survive."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.request import Request, urlopen
from uuid import uuid4

from rdplatform import spring_database, spring_receiver, spring_sandbox, spring_service
from rdplatform.domain import PlatformError


@skipUnless(spring_sandbox.available(), "requires MySQL, JDK, Spring Boot and MockWebServer")
class DelayedObservation(TestCase):
    def test_both_timeout_boundaries_survive_the_observer_missing_attempt_one(self):
        with spring_database.instance() as db, spring_receiver.Sandbox() as box, TemporaryDirectory() as root:
            files = spring_service.starter_files() | {spring_service.PATH: spring_service.healthy()}
            for name, data in files.items():
                src = Path(root) / name
                src.parent.mkdir(parents=True, exist_ok=True)
                src.write_text(data, encoding="utf8")
            account, url = db.create(), box.open()
            with spring_service.Service(root, account, url) as app:
                totals = app.totals
                for fault, first_effects in (("timeout_before", 0), ("timeout_after", 1)):
                    with self.subTest(fault=fault):
                        key = str(uuid4())

                        def after_retry(operation):
                            # Delay just the reader: the original Java client and server run uninterrupted.
                            if operation == key:
                                deadline = monotonic() + 10
                                while box.read(url, key)["attempts"] < 2 and monotonic() < deadline:
                                    sleep(.01)
                                self.assertEqual(box.read(url, key)["attempts"], 2)
                            return totals(operation)

                        case = dict(id="AC-01", repo="refund", expected=1200, fault=fault)
                        with patch.object(app, "totals", after_retry):
                            row = spring_sandbox._trial(case, app, box, url, key, lambda: None)
                        self.assertTrue(row["passed"])
                        self.assertTrue(spring_sandbox.validate_evidence(case, row))
                        e = row["evidence"]
                        self.assertEqual((e["intermediate_local"], e["intermediate_pending"],
                                          e["intermediate_external"]), (1, 1, first_effects))
                        self.assertEqual(box.first(url, key), dict(attempts=1, external_count=first_effects,
                                                                  external_total=first_effects * 1200,
                                                                  local_count=1, local_total=1200, pending=1))
                        self.assertEqual(totals(key), dict(local_count=1, local_total=1200,
                                                          acknowledged=1, pending=0, timed_out=1))
                        self.assertEqual(box.read(url, key), dict(attempts=2, external_count=1, external_total=1200))
                # A missing observation must not be synthesized from the requested fault.
                with self.assertRaises(PlatformError):
                    box.first(url, str(uuid4()))

                # Contrary ordering: write the external effect first, then create the database entry.
                # Both final ledgers will agree, but the original local receipt must still be missing.
                key = str(uuid4())
                box.arm(url, key, "timeout_after", account=account)
                body = json.dumps(dict(operation_id=key, key=key, amount=1200)).encode()
                with self.assertRaises(TimeoutError):
                    urlopen(Request(url, body, {"Content-Type": "application/json"}), timeout=.5)
                self.assertEqual(box.read(url, key)["external_count"], 1)
                self.assertEqual(app.post(key, 1200), 200)
                self.assertEqual(totals(key)["local_count"], 1)
                self.assertEqual(box.read(url, key)["external_count"], 1)
                first = box.first(url, key)
                self.assertEqual((first["local_count"], first["pending"], first["external_count"]), (0, 0, 1))
                # Dedicated receiver credentials must not be able to create a missing record.
                with self.assertRaises(PlatformError):
                    account.observer().query("UPDATE outbox SET acknowledged=1")

                # Preparing the observer can take time. A revoked job cannot start the first write.
                key = str(uuid4())

                def revoked():
                    raise PlatformError("revoked", 403)

                with self.assertRaisesRegex(PlatformError, "revoked"):
                    spring_sandbox._trial(case, app, box, url, key, revoked)
                self.assertEqual(totals(key)["local_count"], 0)
                self.assertEqual(box.read(url, key)["attempts"], 0)

                # Revoking while reading the final ledger must fence the independent control request.
                key = str(uuid4())
                still_authorized = True

                def final_read(operation):
                    nonlocal still_authorized
                    result = totals(operation)
                    if operation == key:
                        still_authorized = False
                    return result

                def check_grant():
                    if not still_authorized:
                        revoked()

                with patch.object(app, "totals", final_read), patch.object(app, "post", wraps=app.post) as posts:
                    with self.assertRaisesRegex(PlatformError, "revoked"):
                        spring_sandbox._trial(case, app, box, url, key, check_grant)
                    self.assertEqual(posts.call_count, 1)
                    self.assertEqual(posts.call_args.args[0], key)
                self.assertEqual(totals(key)["local_count"], 1)
                self.assertEqual(box.read(url, key)["external_count"], 1)
