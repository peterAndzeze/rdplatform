"""Four local JVMs, three independent service defects and real method-body proposals.

In an isolated lab, run python3 -B -m examples.orders_v9 [--revoke].
"""
import argparse
import json
from pathlib import Path
import tempfile
import time

from examples.orders_v8 import manifest
from tests import network_live as base
from tests.workspace_cleanup import cleanup_workspace

# Independent acceptance vectors. Service outputs include estimates even in manual review.
EXAMPLES = [
    ("partial", 1, 3, 120, 5, 1, 1, 2, 360),
    ("deadline", 6, 2, 200, 2, 1, 0, 0, 400),
    ("manual", 6, 2, 110, 6, 1, 0, 4, 220),
    ("expired", 7, 2, 125, 2, 0, 0, 0, 250),
    ("old", 4, 1, 100, 3, 1, 1, 2, 100),
    ("negative", -1, 2, 85, 2, 0, 0, 0, 170),
    ("zero", 0, 0, 150, 3, 0, 0, 3, 0),
    ("free", 1, 1, 0, 4, 1, 1, 3, 0),
    ("empty", -1, 0, 0, 0, 0, 0, 0, 0),
    ("full", 0, 4, 55, 4, 1, 1, 0, 220),
    ("last-auto", 5, 2, 2, 3, 1, 1, 1, 4),
    ("manual-zero", 6, 0, 0, 3, 0, 0, 3, 0),
    ("half", 3, 3, 50, 6, 1, 1, 3, 150),
    ("one-free", 0, 1, 0, 1, 1, 1, 0, 0),
    ("early", 0, 0, 0, 4, 0, 0, 4, 0),
    ("single", 2, 1, 140, 1, 1, 1, 0, 140),
]
CASES = [
    dict(id=key, inputs=[day, 6, n, unit, total], expected=[[opened], [approved, left], [approved, cents], [approved, cents]])
    for key, day, n, unit, total, opened, approved, left, cents in EXAMPLES
]
EXPECT = (
    "从下单当天至截止日可提交申请，取消件数为正且不超过总件数。截止日只转人工处理。",
    "仅从下单当天至截止日前一天自动释放库存，取消件数为正且不超过总件数。无论是否批准，试算展示取消后剩余件数。",
    "仅从下单当天至截止日前一天自动退款，取消件数为正且不超过总件数。无论是否批准，试算按本次取消件数和单价计价。",
    "仅从下单当天至截止日前一天且取消件数为正才可自动提醒，发出前须对账。无论是否批准，试算金额按单价和本次取消件数计算。",
)

SOURCES = [
    {name + ".java": (base.HEAD % name).replace("return 5;", "return 4;") + method + "}\n"}
    for name, method in zip(base.CLASSES, (
        base.METHODS[0],
        """    static boolean canRelease(int days, int limit, int cancelled, int total) {
        boolean valid = cancelled > 0 && cancelled <= total;
        return days >= 0 && days <= limit && valid;
    }
""",
        """    static boolean canRefund(int days, int limit, int cancelled, int total) {
        boolean inWindow = days >= 0 && days <= limit;
        return inWindow && cancelled > 0 && cancelled <= total;
    }
""",
        """    static boolean validAt(int days, int limit, int cancelled) {
        boolean inWindow = days >= 0 && days <= limit;
        return inWindow && cancelled > 0;
    }
"""), strict=True)
]
SOURCES[1]["StockRemainder.java"] = """final class StockRemainder {
    static int after(int total, int cancelled) {
        int available = total + cancelled;
        return available;
    }
}
"""
SOURCES[2]["SettlementQuote.java"] = """final class SettlementQuote {
    static int value(int unit, int total, int cancelled) {
        int chargeable = total - cancelled;
        return unit * chargeable;
    }
}
"""
SOURCES[3]["ReminderValue.java"] = """final class ReminderValue {
    static int value(int unit, int total, int cancelled) {
        int subtotal = unit * total;
        return subtotal;
    }
}
"""
CANDIDATES = [{k: v.replace("return 4;", "return 6;") for k, v in row.items()} for row in SOURCES]

# Exact compile hashes for the six file bodies independently checked in the local
# lab. Only the verifier sees them. These are never offered to the model.
FIXES = {
    1: {
        "Stock.java": "4505b1de6641b435f3b74c03f3cab4cada786031b57cf5372a0ed433bd4ae2e8",
        "StockRemainder.java": "293aecd92f4a6cecbf091ff56fefe6c03420c746724eb85a5ef50120b2989894",
    },
    2: {
        "Settlement.java": "e809ac351a98740344614becc0c29a6684265251c5dd01320d34baf559082c43",
        "SettlementQuote.java": "3c366b0a328761baa967a5f57e0bf49763ca7c627ffb4639a22f74faad2204d0",
    },
    3: {
        "ReminderValue.java": "146da0043a146a71d4c3b5b10c476f04299c986afc11eb6935e4f92e342e44fd",
        "Reminders.java": "7206bf37626cf57559645cee14fab3c5d57990822e1a498856f393194f3912a5",
    },
}

V9 = base.Scenario(SOURCES, CANDIDATES, FIXES, CASES, EXPECT, 4, 6,
                   {c["id"] for c in CASES if c["id"] not in {"empty", "manual-zero", "early"}},
                   "MultiOrders", repair_mode="source")


def run(*, revoke=False):
    sandbox = tempfile.TemporaryDirectory()
    started = time.monotonic()
    frozen = manifest()
    try:
        root = Path(sandbox.name)
        app, product, projects, history = base._setup(root, V9)
        # Keep the previous four-day policy through two scope-only requirement revisions.
        for scope in ("按门店当地时间核对售后申请。", "沿用门店当地时间，退款及库存复核均须附回执。"):
            history = [
                base.pair._advance(app, base.EDITORS[i], old, base._text(i, V9.old, V9) + "\n" + scope)
                for i, old in enumerate(history)
            ]
        data, board, _ = base._round(root, app, product, projects, history, revoke=revoke, scenario=V9)
        assert [r["version"] for r in data["refs"]] == [9, 5, 5, 7]
        if revoke:
            assert data["before"] == data["after"] and len(data["measurements"]) == 1
            assert board.row("orders_regranted")["phase"] == "stale"
        else:
            assert data["metrics"]["rpc_passes"] == [3, 16, 16]
            assert data["metrics"]["rounds"] == [1, 2, 2, 2]
            assert data["metrics"]["repairs"] == 3 and data["metrics"]["model_calls"] == 27
            assert len(data["measurements"]) == 3
            assert data["measurements"][1]["ticket"]["nodes"] == data["measurements"][2]["ticket"]["nodes"]
            assert set(board.row("orders_passed")["repair_projects"]) == set(projects[1:])
            for i in (1, 2, 3):
                board.capture(i, "limited_recheck", base.TESTERS[i])
                limited = board.row(base.REPOS[i] + "_limited_recheck")
                assert limited["limited"] and not limited["handoffs"]
        data["elapsed_ms"] = round((time.monotonic() - started) * 1000, 3)
        data["files"] = frozen
        assert frozen == manifest()
        print(json.dumps(data, ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revoke", action="store_true")
    run(**vars(parser.parse_args()))
