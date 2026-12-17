"""Check publisher and handler sites plus each virtual target against javac."""
import unittest

from rdplatform import rule_java


STORE = """final class Gateway {
    public static int cancel() {
        return Orders.refundDays();
    }
    public static void submit(Queue queue) {
        queue.offer();
    }
}
interface Queue { void offer(); }
"""
ORDERS = """final class Orders {
    static int refundDays() {
        return 7;
    }
    static int handle(Router router) {
        return route(router);
    }
    static int route(Router router) {
        return router.evaluate();
    }
}
interface Router { int evaluate(); }
interface Policy<T> { int refundDays(T key); }
interface StorePolicy extends Policy<String> {}
final class Decorator implements Router {
    StorePolicy policy;
    public int evaluate() {
        return policy.refundDays("store");
    }
}
final class Live implements StorePolicy {
    public int refundDays(String key) { return 14; }
    public int refundDays(long key) { return 14; }
}
final class Other implements Policy<String> {
    public int refundDays(String key) { return 14; }
}
"""


def inspect(source=ORDERS, change=None):
    files = [dict(repo="store", path="Gateway.java", source=STORE, commit="a"*40),
             dict(repo="orders", path="Orders.java", source=source, commit="b"*40)]
    chain = []
    for via, method, line in [("entry","Gateway.submit",6), ("consume","Orders.handle",6),
                              ("local","Orders.route",9), ("dynamic","Decorator.evaluate",18),
                              ("dynamic","Live.refundDays",22)]:
        repo = files[1 if chain else 0]
        chain.append(dict(repo=repo["repo"], commit=repo["commit"], path=repo["path"], service=repo["repo"],
                          transport=via, method=method, line=line))
    if change:
        i, values = change
        chain[i].update(values)
    traces = {"refund": dict(trace="1"*32, actual="14", chain=chain)}
    return rule_java.inspect(files, {"refund":"7"}, traces=traces)


@unittest.skipUnless(rule_java.java_command(), "requires a local JDK 17+")
class AsyncJava(unittest.TestCase):
    def test_interface_decorator_to_generic_override(self):
        result = inspect()
        self.assertFalse(result["limited"], result)
        row, = result["executed"]
        self.assertEqual([s["transport"] for s in row["chain"]], ["entry","consume","local","dynamic","dynamic"])
        self.assertEqual((row["anchor"],row["actual"]), ("Live.refundDays(java.lang.String)#return","14"))
        self.assertNotIn("message",row)

    def test_sibling_port_and_overload_cannot_claim_the_same_call(self):
        for target in [dict(method="Other.refundDays",line=26), dict(line=23)]:
            with self.subTest(target=target):
                self.assertTrue(inspect(change=(-1,target))["limited"])

    def test_intermediate_interface_redeclaration_keeps_erased_base_target(self):
        # The invoked declaration is Policy<T>. The leaf overrides both interfaces.
        source = ORDERS.replace("StorePolicy policy;", "Policy<String> policy;").replace(
            "extends Policy<String> {}", "extends Policy<String> { int refundDays(String key); }")
        result = inspect(source)
        self.assertFalse(result["limited"], result)
        self.assertEqual(result["executed"][0]["method"], "Live.refundDays")

    def test_explicit_super_call_does_not_dispatch_virtually(self):
        source = ORDERS.replace("Decorator implements", "Decorator extends Base implements").replace(
            "return policy.refundDays", "return super.refundDays")
        source += "class Base { int refundDays(String key) { return 14; } }\n"
        leaf = dict(method="Base.refundDays", line=28)
        self.assertTrue(inspect(source, (-1,leaf))["limited"])
        checked = inspect(source, (-1,dict(leaf,transport="local")))
        self.assertFalse(checked["limited"], checked)

    def test_no_consumer_shortcut_or_fake_publisher(self):
        for change in [(0,dict(method="Gateway.cancel",line=3)), (1,dict(service="store")),
                       (2,dict(transport="consume")), (3,dict(transport="unknown"))]:
            with self.subTest(change=change):
                self.assertTrue(inspect(change=change)["limited"])
