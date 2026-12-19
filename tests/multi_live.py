"""v7 rehearsal. Separate stock and settlement faults under one authorized plan.

Run python3 -B -m tests.multi_live [--revoke] in an isolated lab with managed Qwen.
"""
from . import network_live as base

# Test oracle authored separately from the implementations compiled from Git.
CASES = [dict(id=key, inputs=[day, 2, n, unit, total],
              expected=[[ok], [ok, remaining], [ok, quote], [ok, quote]])
         for key, day, n, unit, total, ok, remaining, quote in (
             ("partial", 1, 3, 120, 5, 1, 2, 360),
             ("deadline", 2, 2, 200, 2, 1, 0, 400),
             ("both", 2, 2, 110, 6, 1, 4, 220),
             ("expired", 4, 2, 125, 2, 0, 0, 250),
             ("old", 3, 1, 100, 3, 0, 2, 100),
             ("negative", -1, 2, 85, 2, 0, 0, 170),
             ("zero", 0, 0, 150, 3, 0, 3, 0),
             ("free", 1, 1, 0, 4, 1, 3, 0),
             ("empty", 1, 0, 120, 0, 0, 0, 0),
             ("full", 0, 4, 55, 4, 1, 0, 220),
         )]
EXPECT = (base.EXPECT[0],
          "订单同意后释放本次取消件数。展示模拟取消后的剩余件数，含未获批试算，重试不得重复释放。",
          "订单同意后仅退本次取消商品的金额。未获批也保留试算，重复请求不得重复退款。",
          "在时限内核对提醒资格与本次试算金额，只有库存与结算对账一致才发出提醒。")
SOURCES = [
    {base.FILES[i]: (base.HEAD % name).replace("return 5;", "return 3;")+method+"}\n"}
    for i, (name, method) in enumerate(zip(base.CLASSES, (
        base.METHODS[0],
        """    static boolean canRelease(int days, int limit, int cancelled, int total) {
        return days >= 0 && days < limit && cancelled > 0 && cancelled <= total;
    }
""",
        """    static boolean canRefund(int days, int limit, int cancelled, int total) {
        return days >= 0 && days < limit && cancelled > 0 && cancelled <= total;
    }
""", base.METHODS[3].replace("days < limit", "days <= limit")
    ), strict=True))
]
SOURCES[1]["StockRemainder.java"] = """final class StockRemainder {
    static int after(int total, int cancelled) {
        return total + cancelled;
    }
}
"""
SOURCES[2]["SettlementQuote.java"] = """final class SettlementQuote {
    static int value(int unit, int total, int cancelled) {
        return unit * total;
    }
}
"""
SOURCES[3][base.VALUE] = base.FIXED[base.VALUE]
CANDIDATES = [{k:v.replace("return 3;", "return 2;") for k,v in row.items()} for row in SOURCES]
# Whitelist the exact classes that may be compiled. Neither this whitelist nor
# the scripts are inputs to the model. Enforcement also runs per Git repository.
FIXES = {
    1: {"Stock.java":CANDIDATES[1]["Stock.java"].replace("days < limit", "days <= limit"),
        "StockRemainder.java":SOURCES[1]["StockRemainder.java"].replace("total + cancelled","total - cancelled")},
    2: {"Settlement.java":CANDIDATES[2]["Settlement.java"].replace("days < limit","days <= limit"),
        "SettlementQuote.java":SOURCES[2]["SettlementQuote.java"].replace("unit * total","unit * cancelled")},
}
V7 = base.Scenario(SOURCES, CANDIDATES, FIXES, CASES, EXPECT, 3, 2,
                   {c["id"] for c in CASES if c["id"] != "empty"}, "MultiOrders")

if __name__ == "__main__":
    base.main(V7)
