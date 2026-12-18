"""Requirement-linked, isolated probes for the managed order and stock repositories."""

from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from rdplatform import business_checks, checks, managed_template
from rdplatform.domain import PlatformError
from rdplatform.tracked import TrackedDelivery


SCENARIOS = [
    "AC-01 门店订单五件取消三件，剩余两件并保留优惠券绑定",
    "AC-02 重复投递同一请求只释放三件库存",
    "AC-03 最后一件取消，券在首次受理时刻到期则关闭绑定，尚未到期则返还",
]
SOURCE = "# 验收\n" + "\n".join("- " + s for s in SCENARIOS)
ORDER = '''
def cancel(reference, total, units, accepted_at, expires_at):
    if not 0 < units <= total:
        raise ValueError("invalid")
    return {**build_record(reference, units), "remaining": total - units,
            "coupon": "bound" if units < total else ("closed" if accepted_at >= expires_at else "returned")}
'''
STOCK = '''
def release(order, seen):
    if order["reference"] in seen:
        return 0
    seen.add(order["reference"])
    return order["quantity"]
'''


def plan(source=SOURCE, repos=("orders", "stock")):
    return business_checks.compile_plan(
        {"title": "门店订单部分取消"}, {"source": source, "status": "confirmed", "number": 1}, repos)


class BusinessPlanTests(unittest.TestCase):
    def test_content_selects_checks_and_keeps_original_number_and_source(self):
        alt = SOURCE.replace("AC-01", "AC-19").replace("五件", "5件")
        policy = plan(alt)
        self.assertEqual(policy["blocked"], "")
        self.assertEqual([(c["id"], c["repo"], c["line"]) for c in policy["cases"]],
                         [("AC-19", "orders", 2), ("AC-02", "stock", 3), ("AC-03", "orders", 4)])
        self.assertEqual(policy["cases"][0]["text_sha256"], hashlib.sha256(alt.splitlines()[1].encode()).hexdigest())
        self.assertEqual(policy["script_sha256"], plan()["script_sha256"])
        self.assertNotIn("5件", str(policy))

    def test_derive_counts_from_reviewed_criteria_not_example_constants(self):
        changed = SOURCE.replace("五件", "12件").replace("三件", "4件").replace("两件", "8件")
        compiled = plan(changed)
        self.assertFalse(compiled["blocked"])
        self.assertEqual(compiled["inputs"], {"total": 12, "units": 4})
        self.assertIn("剩 8 件", compiled["cases"][0]["label"])
        self.assertTrue(plan(changed.replace("4件库存", "3件库存"))["blocked"])
        self.assertTrue(plan(changed.replace("12件", "1.2件"))["blocked"])

    def test_mixed_language_release_and_boundary(self):
        policy = plan("# 验收\n" + SCENARIOS[0] + """
AC-02 Implement stock release(order, seen). First call returns the order quantity and stores the reference in seen. Repeats return zero.
AC-03 The mandatory three coupon cases are partial (bound), full and expired (closed), full and not expired (returned). Implement as three explicit branches. At equality the coupon has already expired and must be closed. Only strictly earlier acceptance permits returned.""")
        self.assertEqual(policy["blocked"], "")
        self.assertEqual(len(policy["cases"]), 3)

    def test_incomplete_replay_only_and_extra_acceptance_are_blocked(self):
        incomplete = plan("# 验收\n" + SCENARIOS[1])
        self.assertIn("剩余件数", incomplete["blocked"])
        self.assertNotIn("{", incomplete["blocked"])
        self.assertNotIn("{", incomplete["cases"][0]["label"])
        self.assertTrue(plan(SOURCE + "\n- AC-02 库存允许重复扣减")["blocked"])

    def test_unrelated_items_and_examples_do_not_activate_by_title_or_number(self):
        self.assertIsNone(plan("# 验收\nAC-01 验证登录\nAC-02 退出\nAC-03 锁定"))
        self.assertIsNone(plan("# 旧示例\n~~~\n" + SOURCE + "\n~~~\n# 新版需求\n修改登录页"))
        self.assertIsNone(plan("\n".join("> " + text for text in SCENARIOS)))

    def test_duplicate_missing_changed_or_unsupported_criteria_never_get_partial_credit(self):
        for content in [SOURCE + "\n- AC-04 券可以转赠", SOURCE.replace("AC-02", "ac-01"),
                        SOURCE + "\n" + SCENARIOS[2].replace("03", "10"),
                        SOURCE.replace("剩余两件", "剩余三件"), SOURCE.replace("关闭绑定", "返还"),
                        SOURCE.replace("三件库存", "四件库存"), SOURCE + "\n- AC-04 print('ok')",
                        SOURCE.replace("AC-02", "AC_02"), SOURCE + "\n- 无编号的额外场景",
                        *[SOURCE.replace("- " + row, "") for row in SCENARIOS]]:
            with self.subTest(content=content):
                self.assertTrue(plan(content)["blocked"])
        self.assertTrue(plan(SOURCE, ("orders",))["blocked"])

    def test_blocked_or_modified_script_fails_before_execution(self):
        for damaged in [{"blocked": "uncovered"}, {"script_sha256": "0" * 64}, {"cases": []}]:
            with self.assertRaises(PlatformError):
                business_checks.execute(None, Path("."), {**plan(), **damaged})

    def test_relabelled_case_cannot_be_run_twice(self):
        current = plan()
        current["cases"][2]["id"] = "AC-01"
        with self.assertRaises(PlatformError):
            business_checks.execute(None, Path("."), current)

    def test_forged_or_malformed_output_cannot_pass(self):
        fake = Mock()
        for output in ('secret\nOK', '', '["ok","ok"]', '{"passed":true}'):
            fake.check_snapshot.return_value = (0, output, 1)
            with self.assertRaises(PlatformError):
                business_checks.execute(fake, Path("."), plan())
        self.assertTrue(fake.check_snapshot.call_args.kwargs["isolated"])


@unittest.skipUnless(checks.isolation_available(), "requires the platform's isolated Python runner")
class BusinessExecutionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "snapshot"
        self.tracked = TrackedDelivery({}, self.root.parent / "locks")
        for repo in ("orders", "stock"):
            (self.root / repo).mkdir(parents=True)

    def probe(self, orders=ORDER, stock=STOCK, source=SOURCE):
        for name, extra in [("orders", orders), ("stock", stock)]:
            base = managed_template.STARTER_FILES["service.py"]
            (self.root / name / "service.py").write_text(base + extra, encoding="utf-8")
        policy = plan(source)
        before = deepcopy(policy)
        result = business_checks.execute(self.tracked, self.root, policy)
        self.assertEqual(before, policy)
        self.assertEqual([r["id"] for r in result["results"]], ["AC-01", "AC-02", "AC-03"])
        return [r["detail"] for r in result["results"] if not r["passed"]]

    def test_run_with_non_default_counts_rejects_hardcoded_implementation(self):
        changed = SOURCE.replace("五件", "12件").replace("三件", "4件").replace("两件", "8件")
        self.assertEqual(self.probe(source=changed), [])
        fixed = STOCK.replace('return order["quantity"]', 'return 3 if order["quantity"] > 1 else 1')
        self.assertEqual(self.probe(stock=fixed), [])
        self.assertEqual(len(self.probe(stock=fixed, source=changed)), 1)

    def test_good_group_then_missing_release_and_equality_failure(self):
        self.assertEqual(self.probe(), [])
        failures = self.probe(ORDER.replace(">=", ">"), ORDER)
        self.assertEqual(len(failures), 2)
        self.assertIn("release(order, seen)", failures[0])
        self.assertIn("closed", failures[1])
        self.assertIn("returned", failures[1])

    def test_later_and_earlier_acceptance_checked_independently(self):
        for comparison in ["==", "!="]:
            failures = self.probe(ORDER.replace(">=", comparison))
            self.assertEqual(len(failures), 1)
            self.assertIn("coupon", failures[0])

    def test_wrong_quantity_and_broken_duplicate_are_rejected(self):
        failures = self.probe(ORDER.replace("total - units", "False"), STOCK.replace("return 0", "return False"))
        self.assertIn("remaining", failures[0])
        self.assertIn("release", failures[1])
        self.assertTrue(self.probe(stock=STOCK.replace("seen.add", "seen.discard")))

    def test_runner_rejects_import_side_effect_and_does_not_echo_candidate_text(self):
        failures = self.probe(stock=STOCK + '\nprint("secret")\nimport os\nos._exit(0)\n')
        self.assertEqual(len(failures), 1)
        self.assertNotIn("secret", failures[0])
        self.assertIn("stock", failures[0])
