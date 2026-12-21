"""A read-only Spring service can delegate across classes, never widening edit scope."""
import unittest

from rdplatform import bean_repair, network_patch, source_repair
from rdplatform.domain import PlatformError
from tests.test_network_patch import FAILURE

HEADER = """package rd.refund;
import org.springframework.stereotype.Service;

@Service
public final class """
WINDOW = "rd/refund/Window.java"
AMOUNT = "rd/refund/Amount.java"
GATE = "rd/refund/Gate.java"
BRIDGE = "rd/refund/Bridge.java"
CHARGE = "rd/refund/Charge.java"
FILES = {
    WINDOW: HEADER + """Window {
    public boolean allowed(int limit, int n, int days) {
        return decide(days, n, limit);
    }

    private boolean decide(int elapsed, int count, int last) {
        return elapsed >= 0 && elapsed < last && count > 0;
    }
}
""",
    AMOUNT: HEADER + """Amount {
    public int total(int unit, int actual, int planned) {
        return unit * planned;
    }
}
""",
}
CALLERS = {
    CHARGE: HEADER + """Charge {
    private final Amount engine;
    public Charge(Amount source) { this.engine = source; }
    public int preview(int reserved, int price, int used) {
        int doubled = price + price;
        return engine.total(doubled - price, used, reserved);
    }
}
""",
    GATE: HEADER + """Gate {
    private final Bridge bridge;
    public Gate(Bridge bridge) { this.bridge = bridge; }
    public boolean submit(int age, int ttl, int used) {
        return this.bridge.route(used, age + 1, ttl);
    }
}
""",
    BRIDGE: HEADER + """Bridge {
    private final Window window;
    public Bridge(Window window) { this.window = window; }
    public boolean route(int quantity, int offset, int expiry) {
        return window.allowed(expiry, quantity, offset - 1);
    }
}
""",
}


class BeanRepairTest(unittest.TestCase):
    def setUp(self):
        self.inputs = network_patch._samples(FAILURE)
        self.rows = FAILURE["examples"]

    def solve(self, callers=CALLERS, files=FILES):
        return bean_repair.resolve(files, self.inputs, self.rows, callers)

    def test_resolves_constructor_types_and_replays_reordered_and_transformed_arguments(self):
        resolved = self.solve()
        self.assertEqual(set(resolved), {WINDOW, AMOUNT})
        site, chain = resolved[WINDOW]
        self.assertEqual(chain, ["Gate.submit", "Bridge.route", "Window.allowed", "Window.decide"])
        self.assertEqual(site[3][3], dict(elapsed=8, count=2, last=8))
        self.assertEqual(site[4], 0)
        fix = dict(method="decide", body="return elapsed >= 0 && elapsed <= last && count > 0;")
        updated, _ = source_repair._validated_edit(FILES[WINDOW], site, fix, self.rows)
        self.assertEqual(updated, FILES[WINDOW].replace("elapsed < last", "elapsed <= last"))
        with self.assertRaises(PlatformError):
            source_repair._validated_edit(FILES[WINDOW], site, dict(fix, method="submit"), self.rows)

    def test_direct_public_leaf_remains_bound_to_actual_output_and_body(self):
        site, chain = self.solve()[AMOUNT]
        self.assertEqual(chain, ["Charge.preview", "Amount.total"])
        self.assertEqual(site[3][0], dict(unit=90, actual=1, planned=2))
        self.assertEqual(site[4], 1)
        fix = dict(method="total", body="return unit * actual;")
        updated, _ = source_repair._validated_edit(FILES[AMOUNT], site, fix, self.rows)
        self.assertEqual(updated, FILES[AMOUNT].replace("unit * planned", "unit * actual"))
        for body in ("return unit * used;", "return engine.total(unit,actual,planned);", "return 0;"):
            with self.subTest(body=body), self.assertRaises(PlatformError):
                source_repair._validated_edit(FILES[AMOUNT], site, dict(fix, body=body), self.rows)

    def test_rejects_open_or_non_unique_graph_and_invalid_file_ownership(self):
        duplicate = CALLERS[CHARGE].replace("Charge", "Second")
        cycle = CALLERS[GATE].replace("Bridge", "Gate").replace("route(", "submit(")
        for callers in (None, {}, {GATE: CALLERS[GATE]}, {**CALLERS, AMOUNT: FILES[AMOUNT]},
                        {**CALLERS, "rd/refund/Second.java": duplicate},
                        {**CALLERS, "other/Charge.java": CALLERS[CHARGE]},
                        {**CALLERS, "test/Charge.java": CALLERS[CHARGE]},
                        {**CALLERS, GATE: cycle},
                        {**CALLERS, GATE: CALLERS[GATE].replace("Bridge", "Missing")},
                        {**CALLERS, GATE: CALLERS[GATE].replace("class Gate", "class Other")}):
            with self.subTest(callers=list(callers or {})), self.assertRaises(PlatformError):
                self.solve(callers)
        for extra in ({WINDOW: FILES[WINDOW]}, {**FILES, "rd/refund/Other.java": FILES[WINDOW].replace("Window", "Other")}):
            with self.assertRaises(PlatformError):
                self.solve(files=extra)

    def test_rejects_constructor_spoofing_shadowing_conditional_calls_and_side_effects(self):
        for old, new in (
            ("package rd.refund", "package rd.other"), ("@Service", "@Component"),
            ("class Charge", "class Charge extends Parent"),
            ("private final", "private"), ("private final", "@Autowired private final"),
            ("public Charge", "public Charge() {} public Charge"), ("Amount source", "Object source"),
            ("this.engine", "this.error"), ("= source;", "= null;"),
            ("= source;", "= source; save();"), ("= source;", "= source; /* hidden */"),
            ("engine.total", "other.total"), ("engine.total", "engine.privateTotal"),
            ("engine.total", "this.this.engine.total"), ("engine.total", "this.alt.engine.total"),
            ("engine.total", "this.engine.total(1, 2, 3); return engine.total"),
            ("engine.total", "engine.total(1, 2, 3) > 0 ? 0 : engine.total"),
            ("engine.total", "engine.total(1, 2, 3) + this.engine.total"),
            ("engine.total", "super.total"), ("engine.total", "engine.next().total"),
            ("engine.total", "new Amount().total"), ("engine.total", "engine.total(0,0,0) + engine.total"),
            ("int doubled", "int engine = 0; int doubled"), ("int reserved", "int engine"),
            ("return engine", "if (used == 0) return 0; return engine"),
            ("return engine", "audit(); return engine"), ("price + price", "price++ + price"),
            ("doubled - price", "doubled"), ("price + price", "2147483647 + price"),
            ("int preview", "boolean preview"), ("used, reserved", "used"),
            ("used, reserved", "used > 0, reserved"), ("used, reserved", "used, reserved + 1"),
        ):
            with self.subTest(old=old, new=new), self.assertRaises(PlatformError):
                self.solve({**CALLERS, CHARGE: CALLERS[CHARGE].replace(old, new)})

    def test_rejects_overridable_target_wrong_signature_and_duplicate_replayed_outputs(self):
        for old, new in (
            ("public final class", "public class"), ("class Amount", "class Other"),
            ("public int total", "private int total"), ("public int total", "public static int total"),
            ("public int total", "public int total(int x) { return x; } public int total"),
            ("unit * planned", "helper(unit, planned)"), ("unit * planned", "unit * actual"),
            ("org.springframework.stereotype.Service", "fake.Service"),
        ):
            with self.subTest(old=old, new=new), self.assertRaises(PlatformError):
                self.solve(files={**FILES, AMOUNT: FILES[AMOUNT].replace(old, new)})
        rows = [dict(row, actual=[row["actual"][0]] * 2) for row in self.rows]
        with self.assertRaises(PlatformError):
            bean_repair.resolve(FILES, self.inputs, rows, CALLERS)

    def test_rejects_leftover_cycle_and_non_unique_service_ids(self):
        loop = CALLERS[CHARGE].replace("Charge", "Loop").replace("Amount", "Loop").replace(".total", ".preview")
        conflict = CALLERS[CHARGE].replace("Charge", "charge")
        # Both names would be registered as 'charge' by Spring.
        ambiguous = CALLERS.copy()
        ambiguous[CHARGE] = CALLERS[CHARGE].replace("Amount", "charge").replace(
            "engine.total(doubled - price, used, reserved)", "engine.preview(reserved, price, used)")
        ambiguous["rd/refund/charge.java"] = conflict
        for callers in ({**CALLERS, "rd/refund/Loop.java": loop}, ambiguous):
            with self.assertRaises(PlatformError):
                self.solve(callers)

    def test_depth_limit_counts_class_hops_and_private_methods_together(self):
        callers = CALLERS.copy()
        target = "Gate"
        for i in range(5):
            name = "Tier" + str(i)
            callers["rd/refund/" + name + ".java"] = HEADER + f"""{name} {{
    private final {target} next;
    public {name}({target} arg) {{ this.next = arg; }}
    public boolean submit(int age, int ttl, int used) {{ return next.submit(age, ttl, used); }}
}}
"""
            target = name
            if i == 3:
                self.assertEqual(len(self.solve(callers)[WINDOW][1]), 8)
        with self.assertRaises(PlatformError):
            self.solve(callers)

    def test_only_leaves_can_enter_model_schema_and_final_edits(self):
        from contextlib import nullcontext
        import json
        from unittest.mock import patch

        from tests.test_project_patch import MODEL
        issue = dict(FAILURE, paths=sorted(FILES), bean_paths=sorted(CALLERS), repair_mode="beans",
                     business_rule="截止日有效，金额按实际用量试算。")
        answers = {
            AMOUNT: dict(method="total", body="return unit * actual;"),
            WINDOW: dict(method="decide", body="return elapsed >= 0 && elapsed <= last && count > 0;"),
        }
        reply = dict(id="beans-1", choices=[dict(finish_reason="stop", message=dict(content=json.dumps(answers)))])
        with patch("rdplatform.model_transport.chat", return_value=reply) as transport:
            for request, callers in (
                (dict(issue, repair_mode="spring"), CALLERS), (dict(issue, bean_callers=CALLERS), CALLERS),
                (issue, None), (issue, {GATE: CALLERS[GATE]}), (dict(issue, bean_paths=sorted(FILES)), FILES),
                (issue, {**CALLERS, GATE: CALLERS[GATE].replace("this.bridge", "other.bridge")}),
            ):
                with self.assertRaises(PlatformError):
                    network_patch.propose(MODEL, request, FILES, nullcontext, bean_callers=callers)
            transport.assert_not_called()
            edits, receipt = network_patch.propose(MODEL, issue, FILES, nullcontext, bean_callers=CALLERS)
        body = transport.call_args.args[1]
        self.assertEqual(body["response_format"]["json_schema"]["schema"]["required"], sorted(FILES))
        self.assertEqual(set(json.loads(body["messages"][-1]["content"])["files"]), set(FILES))
        for path in CALLERS:
            self.assertNotIn(path, json.dumps(body))
        self.assertEqual([edit["path"] for edit in edits["edits"]], sorted(FILES))
        self.assertEqual([s["chain"] for s in receipt["source_edits"]], [
            ["Charge.preview", "Amount.total"],
            ["Gate.submit", "Bridge.route", "Window.allowed", "Window.decide"],
        ])
