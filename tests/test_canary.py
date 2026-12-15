"""Weights, failure cutoffs and persisted evidence for a test canary."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from rdplatform import canary


class CanaryTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(canary, "now", return_value="2026-12-15T01:00:00+00:00")
        self.now = clock.start()
        self.addCleanup(clock.stop)

    @staticmethod
    def healthy(count):
        data = canary.begin()
        for _ in range(count):
            data = canary.observe(data, 200, 20)
        return data

    def test_exact_weights_resume_and_old_receipts_are_immutable(self):
        canary.policy()["weights"].append(99)
        self.assertEqual(canary.policy()["weights"], [10, 50])
        data = canary.begin()
        for index in range(40):
            self.assertTrue(canary.valid(data))
            self.assertEqual(data["weight"], 10 if index < 20 else 50)
            routed = canary.choose(data)
            self.assertEqual(routed, index % (10 if index < 20 else 2) == 0)
            old = deepcopy(data)
            # A failure from the control group is not a candidate failure.
            result = canary.observe(data, 299 if routed else 503, 1000 if routed else 1001)
            self.assertEqual(old, data)
            data = json.loads(json.dumps(result))
        self.assertTrue(canary.valid(data))
        self.assertEqual((data["state"], data["weight"]), ("passed", 100))
        self.assertEqual([(w["candidate"], w["total"], w["errors"], w["max_ms"]) for w in data["windows"]],
                         [(2, 20, 0, 1000), (10, 20, 0, 1000)])
        self.assertTrue(all(w["closed_at"] for w in data["windows"]))
        self.assertFalse(canary.choose(data))
        stopped = canary.stop(data, "最终复核未通过")
        self.assertEqual(data["state"], "passed")
        self.assertTrue(canary.valid(stopped))
        self.assertEqual(stopped["weight"], 0)
        self.assertEqual(stopped, canary.stop(stopped, "重复通知"))

    def test_first_candidate_error_or_slow_response_closes_either_window(self):
        for count in (0, 10, 20, 38):
            for code, ms, errors in ((199, 1, 1), (300, 20, 1), (504, 2010, 1), (200, 1001, 0)):
                with self.subTest(count=count, status=code, elapsed=ms):
                    failed = canary.observe(self.healthy(count), code, ms)
                    self.assertTrue(canary.valid(failed))
                    self.assertEqual((failed["state"], failed["weight"]), ("stopped", 0))
                    window = failed["windows"][-1]
                    self.assertEqual(window["total"], count % 20 + 1)
                    self.assertEqual(window["errors"], errors)
                    self.assertEqual(window["closed_at"], failed["alert"]["at"])
                    self.assertIn(str(code if errors else ms), failed["alert"]["reason"])
                    self.assertFalse(canary.choose(failed))
                    with self.assertRaises(ValueError):
                        canary.observe(failed, 200, 1)

    def test_window_timeout_never_counts_a_late_response(self):
        data = self.healthy(19)
        self.now.return_value = "2026-12-15T01:04:59+00:00"
        self.assertFalse(canary.expired(data))
        stage = canary.observe(data, 200, 1)
        self.now.return_value = "2026-12-15T01:05:00+00:00"
        self.assertFalse(canary.expired(stage))
        self.assertTrue(canary.expired(data))
        self.assertFalse(canary.choose(data))
        stopped = canary.observe(data, 200, 1)
        self.assertTrue(canary.valid(stopped))
        self.assertEqual(stopped["windows"][0]["total"], 19)
        self.assertIn("超时", stopped["alert"]["reason"])
        self.now.return_value = "2026-12-15T01:09:59+00:00"
        self.assertTrue(canary.expired(stage))
        self.assertFalse(canary.choose(stage))
        self.now.return_value = "2026-12-15T01:04:58+00:00"
        self.assertTrue(canary.expired(stage))
        self.assertFalse(canary.choose(stage))
        self.assertTrue(canary.valid(canary.observe(stage, 200, 2)))

    def test_invalid_input_never_counts_as_an_observation(self):
        data = canary.begin()
        for code, ms in ((True, 0), (99, 0), (600, 0), ("200", 0), (200, False), (200, -1), (200, 3.0)):
            with self.assertRaises(ValueError):
                canary.observe(data, code, ms)
        self.assertEqual(data, canary.begin())

    def test_impossible_or_coerced_receipts_fail_validation(self):
        passed = self.healthy(40)
        for field, value in (("errors", False), ("candidate", 2.0), ("candidate", 3), ("total", 19),
                             ("weight", 50), ("max_ms", 1001), ("errors", 1), ("started_at", "2026"),
                             ("closed_at", "2026-12-15T01:05:00+00:00"), ("extra", 1)):
            with self.subTest(field=field):
                copy = deepcopy(passed)
                copy["windows"][0][field] = value
                self.assertFalse(canary.valid(copy))
        failed = canary.observe(canary.begin(), 500, 15)
        initial = canary.begin()
        for broken in (None, {}, [], dict.fromkeys(("state", "windows")),
                       passed | {"weight": 100.0}, passed | {"windows": passed["windows"][:1]},
                       failed | {"alert": {}}, failed | {"state": "observing"}, initial | {"windows": [None]},
                       initial | {"weight": 50}, initial | {"windows": [{**initial["windows"][0], "max_ms": 1}]}):
            self.assertFalse(canary.valid(broken))
            self.assertFalse(canary.choose(broken))
