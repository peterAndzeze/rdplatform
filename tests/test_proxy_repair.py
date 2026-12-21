"""Cross-package dispatch needs both observed routing and safe source evidence."""
import unittest

from rdplatform.domain import PlatformError
from rdplatform import proxy_repair, source_repair

SRC = "src/main/java/"
AMOUNT = SRC + "billing/Amount.java"
WINDOW = SRC + "rules/Window.java"
ENTRY = SRC + "app/Preview.java"
FACADE = SRC + "app/Facade.java"
API = SRC + "api/Quote.java"
PEER = SRC + "legacy/OldAmount.java"
SERVICE = "import org.springframework.stereotype.Service;"
PRIMARY = "import org.springframework.context.annotation.Primary;"

FILES = {
    AMOUNT: f"""package billing;
import api.Quote;
{SERVICE}
{PRIMARY}
@Primary @Service public final class Amount implements Quote {{
    @Override public int quote(int quantity, int rate) {{ return cents(rate, quantity); }}
    private int cents(int price, int units) {{ return price + units; }}
}}""",
    WINDOW: f"""package rules;
import api.Rule;
{SERVICE}
@Service public class Window implements Rule {{
    public boolean test(int days, int last) {{ return days < last; }}
}}""",
}
CALLERS = {
    API: "package api; public interface Quote { int quote(int a, int b); }",
    SRC + "api/Rule.java": "package api; public interface Rule { public boolean test(int a, int b); }",
    PEER: f"""package legacy;
import api.Quote;
{SERVICE}
@Service public final class OldAmount implements Quote {{
    public int quote(int a, int b) {{ return 0; }}
}}""",
    SRC + "legacy/OldWindow.java": f"""package legacy;
import api.Rule;
{SERVICE}
@Service public final class OldWindow implements Rule {{
    public boolean test(int d, int l) {{ return false; }}
}}""",
    FACADE: f"""package app;
{SERVICE}
@Service public final class Facade {{
    private final Preview next;
    public Facade(Preview p) {{ this.next = p; }}
    public int price(int total, int returned, int cost) {{ return next.run(cost, total - returned); }}
}}""",
    ENTRY: f"""package app;
{SERVICE}
import api.Quote;
@Service public final class Preview {{
    private final Quote policy;
    public Preview(Quote delegate) {{ this.policy = delegate; }}
    public int run(int unit, int count) {{ return this.policy.quote(count, unit); }}
}}""",
    SRC + "app/Check.java": f"""package app;
{SERVICE}
import api.Rule;
import org.springframework.beans.factory.annotation.Qualifier;
@Service public final class Check {{
    private final Rule rule;
    public Check(@Qualifier("window") Rule selected) {{ this.rule = selected; }}
    public boolean allow(int started, int now, int limit) {{ return rule.test(now - started, limit); }}
}}""",
}
ROUTES = {
    AMOUNT: dict(caller="app.Preview", interface="api.Quote", method="quote",
                 target="billing.Amount", proxy="jdk", alternatives=["legacy.OldAmount"]),
    WINDOW: dict(caller="app.Check", interface="api.Rule", method="test",
                 target="rules.Window", proxy="spring-cglib", alternatives=["legacy.OldWindow"]),
}
INPUTS = [
    dict(total=5, returned=2, cost=4, started=3, now=4, limit=1),
    dict(total=3, returned=1, cost=2, started=1, now=4, limit=1),
    dict(total=8, returned=1, cost=3, started=2, now=3, limit=2),
]
ROWS = [
    dict(actual=[0,7], expected=[1,12]),
    dict(actual=[0,4], expected=[0,4]),
    dict(actual=[1,10], expected=[1,21]),
]


class ProxyRepairTests(unittest.TestCase):
    def solve(self, files=FILES, callers=CALLERS, routes=ROUTES, rows=ROWS):
        return proxy_repair.resolve(files, INPUTS, rows, callers, routes)

    def test_primary_and_qualifier_preserve_packages_argument_order_and_edit_offsets(self):
        result = self.solve()
        (head, _, _, args, col), chain = result[AMOUNT]
        self.assertEqual(chain, ["app.Facade.price", "app.Preview.run", "billing.Amount.quote", "billing.Amount.cents"])
        self.assertEqual((col, head[2], args[0]), (1, "cents", dict(price=4, units=3)))
        self.assertEqual(result[WINDOW][1], ["app.Check.allow", "rules.Window.test"])
        self.assertEqual(proxy_repair.origins(FILES[AMOUNT]), {"price":["rate"], "units":["quantity"]})
        update, details = source_repair._validated_edit(
            FILES[AMOUNT], result[AMOUNT][0], dict(method="cents", body="return price * units;"), ROWS)
        self.assertEqual(details["start_line"], 7)
        self.assertEqual(update.splitlines()[:6], FILES[AMOUNT].splitlines()[:6])
        self.assertIn("return price * units;", update)

    def test_unmatched_or_missing_runtime_edges_block_the_entire_group(self):
        for change in (dict(target="legacy.OldAmount"), dict(caller="app.Facade"), dict(interface="x.Quote"),
                       dict(method="test"), dict(proxy="unknown"), dict(proxy="spring-cglib"),
                       dict(alternatives=[]), dict(alternatives=["wrong.OldAmount"]),
                       dict(alternatives=["legacy.OldAmount"]*2), dict(source="untrusted")):
            with self.subTest(change=change), self.assertRaises(PlatformError):
                self.solve(routes={**ROUTES, AMOUNT:{**ROUTES[AMOUNT],**change}})
        for broken in (None, {}, {WINDOW:ROUTES[WINDOW]}, {**ROUTES, ENTRY:ROUTES[AMOUNT]}):
            with self.assertRaises(PlatformError):
                self.solve(routes=broken)

    def test_mismatched_package_imports_signature_or_selection_cannot_hide_behind_matching_outputs(self):
        for path, old, new in (
            (ENTRY, "package app", "package other"), (ENTRY, "api.Quote", "other.Quote"),
            (ENTRY, "api.Quote", "api.*"), (ENTRY, "api.Quote;", "api.Quote; import other.Quote;"),
            (AMOUNT, "@Primary ", ""), (AMOUNT, "implements Quote", "implements Wrong"),
            (PEER, "int a, int b", "int b"), (PEER, "int quote", "boolean quote"),
            (PEER, "import api.Quote", "import foreign.Quote"), (API, "int quote", "boolean quote"),
            (API, "int a, int b", "int a"), (API, "int b);", "int b); int quote(int c);"),
            (SRC + "app/Check.java", '"window"', '"oldWindow"'),
            (FACADE, "next.run", "next.other"), (FACADE, "return next", "return condition ? 1 : next"),
        ):
            source = (FILES | CALLERS)[path]
            self.assertIn(old, source)
            destination = "files" if path in FILES else "callers"
            with self.subTest(path=path, new=new), self.assertRaises(PlatformError):
                self.solve(**{destination: {**(FILES if path in FILES else CALLERS), path:source.replace(old, new)}})

    def test_missing_alternative_extra_source_and_duplicate_primary_fail_closed(self):
        for wrong in ({k:v for k,v in CALLERS.items() if k != PEER},
                      {**CALLERS, SRC+"extra/Unused.java":"package extra; public interface Unused { int f(int v); }"},
                      {**CALLERS, PEER:CALLERS[PEER].replace("@Service", PRIMARY + " @Primary @Service")}):
            with self.assertRaises(PlatformError):
                self.solve(callers=wrong)

    def test_rejects_changed_evidence_and_uncontrolled_direct_or_class_proxy(self):
        with self.assertRaises(PlatformError):
            self.solve(rows=[dict(ROWS[0], actual=[0,12]), *ROWS[1:]])
        self.solve(routes={**ROUTES, AMOUNT:dict(ROUTES[AMOUNT], proxy="direct")})
        with self.assertRaises(PlatformError):
            self.solve(files={**FILES, WINDOW:FILES[WINDOW].replace("public class", "public final class")})

    def test_an_unrelated_parameter_cannot_supply_the_injection_qualifier(self):
        key = SRC + "app/Check.java"
        invalid = CALLERS[key].replace('@Qualifier("window") ', '').replace(
            'allow(int started', 'allow(@Qualifier("window") int started')
        with self.assertRaises(PlatformError):
            self.solve(callers={**CALLERS, key:invalid})

    def test_distinct_source_roots_and_extra_read_only_dependency_are_denied(self):
        for path in ("generated/legacy/OldAmount.java", SRC+"app/OldAmount.java"):
            wrong = CALLERS.copy()
            wrong[path] = wrong.pop(PEER)
            with self.assertRaises(PlatformError):
                self.solve(callers=wrong)
        with self.assertRaises(PlatformError):
            self.solve(callers={**CALLERS, SRC+"legacy/Other.java":
                       CALLERS[PEER].replace("OldAmount", "Other")})
