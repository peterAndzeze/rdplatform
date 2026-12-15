import unittest
from examples.contract_release.receipt_api import BATCH_LIMIT, router


class ReceiptContract(unittest.TestCase):
    def test_old_client(self):
        self.assertEqual(router.get("/api/receipts", limit=1), [{"id": 1}])
        self.assertIn(BATCH_LIMIT, range(1, 11))
        for limit in (True, 0, 1.1, BATCH_LIMIT + 1):
            with self.assertRaises(ValueError):
                router.get("/api/receipts", limit=limit)
