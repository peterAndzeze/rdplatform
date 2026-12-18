"""Prove that the reviewed cancellation clock, not the time of a retry, controls the replay fixture."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from rdplatform import spring_database, spring_receiver, spring_service
from tests.assistance_project import source


class CouponWindow(TestCase):
    def test_restart_uses_original_eligibility_and_refuses_exact_expiry(self):
        if not (spring_database.available() and spring_receiver.available() and spring_service.available()):
            self.skipTest("requires isolated MySQL, Spring Boot and MockWebServer dependencies")
        with spring_database.instance() as db, spring_receiver.Sandbox() as box, TemporaryDirectory() as root:
            files = spring_service.starter_files() | {
                spring_service.PATH: source("coupon", spring_service.healthy())}
            pins = {k: sha256(v.encode()).hexdigest() for k, v in files.items()}
            for name, content in files.items():
                path = Path(root) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf8")
            account, endpoint = db.create(), box.open()
            with spring_service.Service(root, account, endpoint, versions=[pins]) as service:
                eligible, expired = str(uuid4()), str(uuid4())
                for key in (eligible, expired):
                    self.assertEqual(service.post(key, 1, "restart"), 202)
                    self.assertEqual(box.read(endpoint, key)["external_count"], 0)
                # Independent negative control at the exact deadline, recorded before recovery.
                account.query(f"UPDATE ledger SET cancelled_at=expires_at WHERE operation_id='{expired}';")
                for _ in range(2):
                    previous = service.pid
                    service.restart()
                    self.assertNotEqual(previous, service.pid)
                    self.assertEqual(service.totals(eligible)["pending"], 0)
                    self.assertEqual(box.read(endpoint, eligible), dict(external_count=1, external_total=1, attempts=1))
                    self.assertEqual(service.totals(expired)["acknowledged"], 0)
                    self.assertEqual(box.read(endpoint, expired), dict(external_count=0, external_total=0, attempts=0))
