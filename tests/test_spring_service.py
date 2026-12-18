"""Check the trust boundary before running an independently compiled Boot process."""
import tempfile
import unittest
from pathlib import Path

from rdplatform import spring_service as boot
from rdplatform.domain import PlatformError


class SpringSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, data in boot.starter_files().items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(data, encoding="utf8")
        self.source = self.root / boot.PATH

    def test_real_java_changes_are_required_to_fix_legacy_behavior(self):
        before = boot.starter_files()[boot.PATH]
        self.assertEqual(before, boot.damaged(*boot.repair_alternatives()))
        self.assertEqual(boot.checked_sources(self.root)[boot.PATH], before)
        for name, (original, replacement) in boot.repair_alternatives().items():
            self.assertEqual(boot.damaged(name).replace(original, replacement), boot.healthy())
            self.assertEqual(before.count(original), 1)
        self.source.write_text(boot.healthy(), encoding="utf8")
        self.assertEqual(boot.checked_sources(self.root)[boot.PATH], boot.healthy())

    def test_modified_bootstrap_and_extra_code_are_not_executed(self):
        for name in boot.starter_files():
            path = self.root / name
            good = path.read_bytes()
            path.write_bytes(good + b"// unsigned\n")
            with self.assertRaises(PlatformError):
                boot.checked_sources(self.root)
            path.write_bytes(good)
        alias = self.source.with_suffix(".bak")
        self.source.rename(alias)
        self.source.symlink_to(alias)
        with self.assertRaises(PlatformError):
            boot.checked_sources(self.root)

    def test_cannot_supply_an_arbitrary_receiver(self):
        for url in ["https://example.invalid/effects", "http://127.0.0.1:8080/other", "http://localhost:80/effects",
                    "http://127.0.0.1:3333@invalid/effects", "http://127.0.0.1:65536/effects"]:
            with self.assertRaises(PlatformError):
                boot.Service(self.root, None, url)

class SpringIntegrationTests(unittest.TestCase):
    def test_outbox_survives_sigkill_and_sql_rollback_against_real_receiver(self):
        from concurrent.futures import ThreadPoolExecutor
        from uuid import uuid4
        from rdplatform import spring_database, spring_receiver

        if not (spring_database.available() and spring_receiver.available() and boot.available()):
            self.skipTest("requires isolated MySQL, Spring Boot and MockWebServer dependencies")
        with spring_database.instance() as db, spring_receiver.Sandbox() as box, tempfile.TemporaryDirectory() as root:
            for name, data in boot.starter_files().items():
                path = Path(root) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(boot.healthy() if name == boot.PATH else data, encoding="utf8")
            endpoint = box.open()
            with boot.Service(root, db.create(), endpoint) as service:
                for fault in ("rollback", "timeout_before", "timeout_after", "duplicate", "restart"):
                    operation = str(uuid4())
                    box.arm(endpoint, operation, fault)
                    if fault == "rollback":
                        self.assertEqual(service.post(operation, 57, "rollback"), 409)
                        self.assertEqual(service.totals(operation), dict(local_count=0, local_total=0,
                                                                         acknowledged=0, pending=0, timed_out=0))
                        self.assertEqual(box.read(endpoint, operation)["attempts"], 0)
                    if fault == "restart":
                        self.assertEqual(service.post(operation, 57, "restart"), 202)
                        self.assertEqual(service.totals(operation)["pending"], 1)
                        self.assertEqual(box.read(endpoint, operation)["attempts"], 0)
                        original = service.pid
                        service.restart()
                        self.assertNotEqual(original, service.pid)
                    elif fault == "duplicate":
                        with ThreadPoolExecutor(4) as pool:
                            self.assertEqual(list(pool.map(lambda _: service.post(operation, 57, "duplicate"), range(4))), [200]*4)
                    else:
                        self.assertEqual(service.post(operation, 57), 200)
                    timed_out = int(fault.startswith("timeout"))
                    self.assertEqual(box.read(endpoint, operation), dict(external_count=1, external_total=57,
                                                                         attempts=1 + timed_out))
                    self.assertEqual(service.totals(operation), dict(local_count=1, local_total=57, acknowledged=1,
                                                                     pending=0, timed_out=timed_out))
