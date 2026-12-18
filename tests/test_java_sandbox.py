"""Real loopback + JDBC probes. No response, SQL outcome or JDK is substituted."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdplatform import java_sandbox as probe
from rdplatform.domain import PlatformError


def scenario(repo, n, fault, amount):
    return dict(id=f"AC-{n:02d}-{fault}", repo=repo, function="apply", fault=fault,
                args=[fault, amount], expected=amount, label="操作仅入账一次", effect=repo,
                criterion=f"AC-{n:02d}", line=n, text_sha256="a"*64)


def plan(rows):
    return dict(profile=probe.PROFILE, blocked="", cases=rows, script_sha256=probe.SCRIPT)


def implementation(**changes):
    return probe.render(**({"retry": True, "stable": True, "atomic": True, "deduplicate": True} | changes))


class SourceBoundary(unittest.TestCase):
    def test_only_exact_effect_source_may_be_compiled(self):
        source = implementation(atomic=False)
        self.assertEqual(probe.parse(source), dict(retry=True, stable=True, deduplicate=True, atomic=False))
        for text in ["", source+"// comment", source.replace("apply(", "publishAll("), None]:
            with self.assertRaises(PlatformError):
                probe.parse(text)
        with self.assertRaises(PlatformError):
            implementation(retry=1)

    def test_bad_artifacts_or_scope_fail_before_launch(self):
        with TemporaryDirectory() as dirname:
            root = Path(dirname)
            (root/"orders").mkdir()
            source = root/"orders"/"Effect.java"
            source.write_text(implementation())
            rows = [scenario("orders", 1, fault, 100) for fault in probe.FAULTS]
            for override in [{"script_sha256": "0"*64}, {"profile": "another"}, {"blocked": "revision"},
                             {"cases": []}, {"cases": [dict(rows[0], repo=".."), *rows[1:]]},
                             {"cases": [dict(rows[0], expected=True), *rows[1:]]}]:
                with self.assertRaises(PlatformError):
                    probe.execute(None, root, plan(rows) | override)
            source.rename(root/"other")
            source.symlink_to(root/"other")
            with self.assertRaises(PlatformError):
                probe.execute(None, root, plan(rows))


@unittest.skipUnless(probe.available(), "requires JDK 17+ and pinned local H2")
class JavaAcceptance(unittest.TestCase):
    def test_loopback_effects_are_accounted_for_on_retry_and_on_independent_request(self):
        with TemporaryDirectory() as dirname:
            root = Path(dirname)
            rows = []
            for i, (repo, changes) in enumerate([("refund", {}), ("stock", {"retry": False}),
                     ("points", {"stable": False}), ("reward", {"atomic": False}),
                     ("ticket", {"deduplicate": False})], 1):
                (root/repo).mkdir()
                (root/repo/"Effect.java").write_text(implementation(**changes))
                rows.extend(scenario(repo, i, fault, 100 * i) for fault in probe.FAULTS)
            result = probe.execute(None, root, plan(rows))["results"]
            self.assertEqual(len(result), 20)
            for case, item in zip(rows, result):
                self.assertTrue(probe.validate_evidence(case, item))
                self.assertTrue(item["evidence"]["control_passed"])
            index = {(row["repo"], row["fault"]): item for row, item in zip(rows, result)}
            operations = {}
            for row, item in zip(rows, result):
                oid = item["evidence"]["operation_id"]
                self.assertEqual(operations.setdefault(row["fault"], oid), oid)
            self.assertEqual(len(set(operations.values())), 4)
            for fault in probe.FAULTS:
                item = index["refund", fault]
                self.assertTrue(item["passed"], item)
                e = item["evidence"]
                self.assertEqual((e["local_count"], e["external_count"], e["local_total"], e["external_total"]),
                                 (1, 1, 100, 100))
                self.assertEqual(e["attempts"], 2 if fault.startswith("timeout") else 1)
                self.assertEqual(e["timed_out"], fault.startswith("timeout"))
                self.assertEqual(e["rolled_back"], fault == "rollback")
                self.assertEqual(e["intermediate_external"], int(fault == "timeout_after"))
                for changes in [dict(local_count=True), dict(external_count=2), dict(local_total=99),
                                dict(attempts=0), dict(control_passed=False), dict(intermediate_external=5),
                                dict(operation_id="unverified") ]:
                    self.assertFalse(probe.validate_evidence({}, item))
                    self.assertFalse(probe.validate_evidence(scenario("refund", 1, fault, 100),
                                                             dict(item, evidence=e | changes)))
            for repo, fault, field, value in [("stock", "timeout_before", "external_count", 0),
                                             ("points", "timeout_after", "external_count", 2),
                                             ("reward", "rollback", "intermediate_external", 1),
                                             ("ticket", "duplicate", "local_count", 2)]:
                item = index[repo, fault]
                self.assertFalse(item["passed"])
                self.assertEqual(item["evidence"][field], value)
                self.assertFalse(probe.validate_evidence(next(c for c in rows if c["id"] == item["id"]),
                                                         dict(item, passed=True)))
