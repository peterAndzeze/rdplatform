"""Trace only Java symbols resolved by the local JDK, without invoking the submitted classes."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rdplatform import rule_java


CLOCK = {"refund": "7", "stock": "cancelledQty", "coupon": "acceptedAt"}
STORE = """package demo;
public final class StorePolicy {
    public static boolean cancel(int orderQty, int cancelledQty, long acceptedAt, long paidAt, long expiresAt) {
        return OrderService.cancel(orderQty, cancelledQty, acceptedAt, paidAt, expiresAt);
    }
    public static int refundDays() {
        return 14;
    }
}
"""
ORDER = """package demo;
public final class OrderService {
    public static boolean cancel(int orderQty, int cancelledQty, long acceptedAt, long paidAt, long expiresAt) {
        int days = StorePolicy.refundDays();
        int units = Inventory.release(orderQty, cancelledQty);
        return returnCoupon(acceptedAt, paidAt, expiresAt);
    }
    static boolean returnCoupon(long acceptedAt, long paidAt, long expiresAt) {
        return paidAt < expiresAt;
    }
}
"""
STOCK = """package demo;
public final class Inventory {
    static int release(int orderQty, int cancelledQty) {
        return orderQty;
    }
    static long release(long orderQty, long cancelledQty) {
        return cancelledQty;
    }
}
"""


def fixtures(store=STORE, orders=ORDER, stock=STOCK):
    return [dict(repo=repo, path="src/demo/" + name + ".java", commit=k*40, source=source)
            for repo, name, k, source in [("store","StorePolicy","a",store), ("orders","OrderService","b",orders),
                                          ("stock","Inventory","c",stock)]]


class JavaLimits(unittest.TestCase):
    def test_missing_jdk_is_not_a_pass(self):
        with patch.object(rule_java, "java_command", return_value=None):
            result = rule_java.inspect(fixtures(), CLOCK)
        self.assertTrue(result["limited"])
        self.assertIn("JDK", result["reason"])
        self.assertEqual(result["rows"], [])

    def test_bounds_before_launch(self):
        with patch.object(rule_java, "java_command", side_effect=AssertionError):
            result = rule_java.inspect(fixtures(stock=" " * 220000), CLOCK)
        self.assertTrue(result["limited"])
        self.assertEqual(result["rows"], [])


@unittest.skipUnless(rule_java.java_command(), "requires a local JDK 17+")
class JavaTrace(unittest.TestCase):
    def test_callers_and_resolved_overload_with_real_line_numbers(self):
        evidence = rule_java.inspect(fixtures(), CLOCK)
        self.assertFalse(evidence["limited"], evidence)
        rows = {r["kind"]:r for r in evidence["rows"]}
        self.assertEqual(set(rows), set(CLOCK))
        self.assertEqual([rows[k]["actual"] for k in CLOCK], ["14","orderQty","paidAt"])
        for row in rows.values():
            self.assertEqual(row["chain"][-1]["line"], row["line"])
            self.assertEqual(row["chain"][0]["method"], "demo.StorePolicy.cancel")
            self.assertEqual(row["chain"][1]["method"], "demo.OrderService.cancel")
            self.assertEqual(row["chain"][0]["commit"], "a"*40)
        stock = rows["stock"]
        self.assertEqual((stock["path"], stock["line"]), ("src/demo/Inventory.java",4))
        self.assertEqual([(h["repo"],h["line"]) for h in stock["chain"]],
                         [("store",4),("orders",5),("stock",4)])
        self.assertIn("Inventory.release(int,int)", stock["anchor"])
        self.assertEqual(stock["replacement"].strip(), "return cancelledQty;")
        self.assertEqual(rows["refund"]["replacement"].strip(), "return 7;")
        self.assertEqual(rows["coupon"]["replacement"].strip(), "return acceptedAt < expiresAt;")

    def test_changed_lines_keep_chain_identity(self):
        evidence = rule_java.inspect(fixtures(
            store=STORE.replace("14;", "7;"), orders=ORDER.replace("paidAt <", "acceptedAt <"),
            stock=STOCK.replace("return orderQty;", "\n        /* 订单 🥤 */\treturn cancelledQty;")), CLOCK)
        self.assertFalse(evidence["limited"], evidence)
        self.assertEqual({r["kind"]:r["actual"] for r in evidence["rows"]}, CLOCK)
        self.assertTrue(all(r["original"]==r["replacement"] for r in evidence["rows"]))

    def test_comments_string_contents_and_uncalled_methods_do_not_make_edges(self):
        original = "int units = Inventory.release(orderQty, cancelledQty);"
        changed = 'String log = "Inventory.release(orderQty, cancelledQty)"; // '+original
        evidence = rule_java.inspect(fixtures(orders=ORDER.replace(original, changed)), CLOCK)
        self.assertFalse(any(row["kind"]=="stock" for row in evidence["rows"]))
        self.assertTrue(evidence["limited"])

    def test_guarded_decision_keeps_real_call_and_only_edits_its_operand(self):
        source = ORDER.replace("return returnCoupon", """if (cancelledQty == orderQty) return returnCoupon"""
                               ).replace("paidAt, expiresAt);", "paidAt, expiresAt);\n        return false;")
        source = source.replace("return paidAt < expiresAt;", "/* paidAt */ return expiresAt > (paidAt);")
        result = rule_java.inspect(fixtures(orders=source), {"coupon": "acceptedAt"})
        self.assertFalse(result["limited"], result)
        row, = result["rows"]
        self.assertEqual(row["replacement"].strip(), "/* paidAt */ return expiresAt > (acceptedAt);")

    def test_swapped_arguments_or_discarded_value_do_not_prove_the_rule(self):
        source = (ORDER.replace("acceptedAt, paidAt, expiresAt);", "paidAt, acceptedAt, expiresAt);")
                  .replace("orderQty, cancelledQty);", "cancelledQty, orderQty);")
                  .replace("int days = ", ""))
        result = rule_java.inspect(fixtures(orders=source), CLOCK)
        self.assertEqual(result["rows"], [])
        self.assertTrue(result["limited"])

    def test_disabled_call_and_sensitive_or_inclusive_decision_are_excluded(self):
        source = (ORDER.replace("int units =", "if (false) { int units =")
                  .replace("cancelledQty);", "cancelledQty); }")
                  .replace("paidAt <", "paidAt <="))
        store = STORE.replace("return 14;", "return 14; // password=test")
        result = rule_java.inspect(fixtures(store=store, orders=source), CLOCK)
        self.assertTrue(result["limited"])
        self.assertEqual(result["rows"], [])
        self.assertNotIn("password", str(result))

    def test_missing_repository_and_ambiguous_overloads_fail_closed(self):
        for files in (fixtures()[:-1], fixtures(stock=STOCK.replace("int orderQty, int cancelledQty",
                                                          "int orderQty, long cancelledQty").replace(
                                                              "long orderQty, long cancelledQty",
                                                              "long orderQty, int cancelledQty"))):
            result = rule_java.inspect(files, CLOCK)
            self.assertTrue(result["limited"])
            self.assertEqual(result["rows"], [])

    def test_type_annotation_contents_are_not_exported_in_method_signatures(self):
        note = "@java.lang.annotation.Target(java.lang.annotation.ElementType.TYPE_USE) @interface Note {String value();}"
        source = STORE.replace("public final class", note + "\npublic final class").replace(
            "int orderQty", '@Note("private fixture") int orderQty')
        result = rule_java.inspect(fixtures(store=source), CLOCK)
        self.assertFalse(result["limited"])
        self.assertNotIn("private fixture", str(result))

    def test_never_execute_static_initializers(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root)/"unexpected"
            block = 'static { try { new java.io.File("'+str(marker)+'").createNewFile(); } catch(Exception e) {} }'
            result = rule_java.inspect(fixtures(store=STORE.replace("public static boolean",block+"\npublic static boolean")), CLOCK)
            self.assertFalse(result["limited"],result)
            self.assertFalse(marker.exists())
