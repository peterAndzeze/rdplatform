"""Independent v8, original v7 driver and immutable source checks. Only isolated lab."""
from copy import deepcopy
from pathlib import Path
import hashlib, json, sys, tempfile, time
from tests import network_live as base
from tests.multi_live import V7
from tests.workspace_cleanup import cleanup_workspace

# Run python3 -B -m examples.orders_v8 from the repository root.
# Customer may open a case through day four. Automated execution stops before day four.
EXAMPLES = [
    ("partial", 1, 3, 120, 5, 1, 1, 2, 360),
    ("deadline", 4, 2, 200, 2, 1, 0, 0, 400),
    ("manual", 4, 2, 110, 6, 1, 0, 4, 220),
    ("expired", 5, 2, 125, 2, 0, 0, 0, 250),
    ("old", 2, 1, 100, 3, 1, 1, 2, 100),
    ("negative", -1, 2, 85, 2, 0, 0, 0, 170),
    ("zero", 0, 0, 150, 3, 0, 0, 3, 0),
    ("free", 1, 1, 0, 4, 1, 1, 3, 0),
    ("empty", -1, 0, 0, 0, 0, 0, 0, 0),
    ("full", 0, 4, 55, 4, 1, 1, 0, 220),
    ("last-auto", 3, 2, 2, 3, 1, 1, 1, 4),
    ("manual-zero", 4, 0, 0, 3, 0, 0, 3, 0),
]
CASES = [
    dict(id=key, inputs=[day, 4, n, unit, total], expected=[[opened], [approved, left], [approved, cents], [approved, cents]])
    for key, day, n, unit, total, opened, approved, left, cents in EXAMPLES
]
EXPECT = (
    "取消数量须为正且不超过购买数量。最后一天仍接受售后申请，仅转人工，之后不再受理。",
    "仅在截止日之前、取消资格和数量有效时自动释放库存。未获批也展示试算剩余件数。重投不重复释放。",
    "仅在截止日之前、取消资格和数量有效时自动退款。试算金额按本次取消数量计算，重投不重复退款。",
    "仅在截止日之前且取消数量有效时自动提醒，库存和退款核对通过才可发送。仍应按本次取消数量展示试算金额。")
SOURCES = deepcopy(V7.candidates)
for i in (1, 2):
    file = base.FILES[i]
    SOURCES[i][file] = SOURCES[i][file].replace("days < limit", "days <= limit")
SOURCES[3]["Reminders.java"] = SOURCES[3]["Reminders.java"].replace(
    "days >= 0 && days <= limit && cancelled > 0", "days >= 0 && days < limit || cancelled > 0")
SOURCES[3]["ReminderValue.java"] = SOURCES[3]["ReminderValue.java"].replace("unit * cancelled", "unit + cancelled")
CANDIDATES = [{k: v.replace("return 2;", "return 4;") for k, v in row.items()} for row in SOURCES]
# Only used for independent compiler whitelist and post-run verification. Never given to Qwen.
FIXES = {k: deepcopy(CANDIDATES[k]) for k in (1, 2, 3)}
for i in (1, 2):
    file = base.FILES[i]
    FIXES[i][file] = FIXES[i][file].replace("days <= limit", "days < limit")
FIXES[1]["StockRemainder.java"] = FIXES[1]["StockRemainder.java"].replace("total + cancelled", "total - cancelled")
FIXES[2]["SettlementQuote.java"] = FIXES[2]["SettlementQuote.java"].replace("unit * total", "unit * cancelled")
FIXES[3]["Reminders.java"] = FIXES[3]["Reminders.java"].replace("days < limit || cancelled", "days < limit && cancelled")
FIXES[3]["ReminderValue.java"] = FIXES[3]["ReminderValue.java"].replace("unit + cancelled", "unit * cancelled")
V8 = base.Scenario(SOURCES, CANDIDATES, FIXES, CASES, EXPECT, 2, 4,
                 {c["id"] for c in CASES if c["id"] not in {"empty", "manual-zero"}}, "MultiOrders")


def manifest():
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for directory in ["rdplatform", "web", "tests"]
            for p in Path(directory).rglob("*") if p.is_file() and "__pycache__" not in str(p)}


def run():
    sandbox = tempfile.TemporaryDirectory()
    started = time.monotonic()
    frozen = manifest()
    try:
        root = Path(sandbox.name)
        app, product, projects, history = base._setup(root, V8)
        # Preserve the previous two-day limit in the last confirmed version and specify local calendar scope.
        refs = [base.pair._advance(app, base.EDITORS[i], old, base._text(i, V8.old, V8) + "\n按门店当地时间核对售后申请。")
              for i, old in enumerate(history)]
        data, board, grant = base._round(root, app, product, projects, refs, scenario=V8)
        assert [r['version'] for r in data['refs']] == [8, 4, 4, 6]
        assert data["metrics"]["rpc_passes"] == [2, 12, 12]
        assert data["metrics"]["rounds"] == [1, 2, 2, 2]
        assert data['metrics']['repairs'] == 3 and data['metrics']['model_calls'] == 27
        assert (len(data['measurements']) == 3
                and data['measurements'][1]['ticket']['nodes'] == data['measurements'][2]['ticket']['nodes'])
        assert set(board.row("orders_passed")['repair_projects']) == set(projects[1:])
        for i in (1, 2, 3):
            board.capture(i, "limited_recheck", base.TESTERS[i])
            limited = board.row(base.REPOS[i] + "_limited_recheck")
            assert limited['limited'] and not limited["handoffs"]
        data["elapsed_ms"] = round((time.monotonic()-started)*1000, 3)
        data["files"] = frozen
        assert frozen == manifest()
        print(json.dumps(data, ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    run()
