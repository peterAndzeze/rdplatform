from collections import Counter

from .scenario_services.runtime import DEFAULT


class StoreOrder:
    """Local, in-memory fixture for the approved business rules."""

    def __init__(self, services):
        self.services = services
        self.remaining = {"A": 2, "B": 1}
        self.fulfilled = set()
        self.orders = {}
        self.stock_seen = set()
        self.promotion_seen = set()
        self.inventory_released = 0
        self.coupon = "bound"
        self.coupon_returns = 0

    def cancel(self, operation, items, accepted_at=10):
        return self.services["store-order"](
            self.remaining, self.fulfilled, self.orders, operation, items, accepted_at, 20
        )

    def consume(self, service, operation):
        event = self.orders.get(operation)
        if event is None:
            return
        if service == "stock":
            self.inventory_released += self.services["stock-service"](event, operation, self.stock_seen)
        elif service == "promotion":
            outcome = self.services["promotion-service"](event, operation, self.promotion_seen)
            if outcome is not None:
                self.coupon = outcome
                self.coupon_returns += int(outcome == "returned")

    def status(self, operation, timed_out=False):
        if operation in self.stock_seen and operation in self.promotion_seen:
            return "complete"
        return "reconcile" if timed_out else "pending"

    def observed(self):
        return {
            "inventory_released": self.inventory_released,
            "remaining": sum(self.remaining.values()),
            "coupon": self.coupon,
            "coupon_returns": self.coupon_returns,
        }


def _complete(order, op):
    order.consume("stock", op)
    order.consume("promotion", op)


def _results(services):
    first = StoreOrder(services)
    first.cancel("1", {"A": 1})
    _complete(first, "1")

    def all_remaining(valid):
        order = StoreOrder(services)
        order.cancel("1", {"A": 1})
        _complete(order, "1")
        order.cancel("2", {"A": 1, "B": 1}, 15 if valid else 20)
        _complete(order, "2")
        return order

    duplicate = StoreOrder(services)
    duplicate.cancel("1", {"A": 1})
    _complete(duplicate, "1")
    duplicate.cancel("2", {"A": 1, "B": 1}, 15)
    repeated = duplicate.cancel("2", {"A": 1, "B": 1}, 25)
    _complete(duplicate, "2")
    conflict = duplicate.cancel("2", {"A": 1})
    _complete(duplicate, "2")

    refused = StoreOrder(services)
    refused.fulfilled.add("B")
    quantity = refused.cancel("1", {"A": 3})
    fulfilled = refused.cancel("2", {"B": 1})

    out_of_order = StoreOrder(services)
    out_of_order.cancel("1", {"A": 1})
    out_of_order.cancel("2", {"A": 1, "B": 1})
    out_of_order.consume("promotion", "2")
    before = out_of_order.status("2")
    timed_out = out_of_order.status("2", timed_out=True)
    _complete(out_of_order, "1")
    _complete(out_of_order, "2")

    def spec(released, remaining, coupon, returns):
        return {"inventory_released": released, "remaining": remaining,
                "coupon": coupon, "coupon_returns": returns}

    return [
        ("部分取消保留优惠券", first.observed(), spec(1, 2, "bound", 0)),
        ("取消剩余商品并返券", all_remaining(True).observed(), spec(3, 0, "returned", 1)),
        ("过期券关闭绑定", all_remaining(False).observed(), spec(3, 0, "expired", 0)),
        ("重复事件与冲突处理", {**duplicate.observed(), "repeat": repeated, "conflict": conflict},
         {**spec(3, 0, "returned", 1), "repeat": "duplicate", "conflict": "conflict"}),
        ("数量或履约条件校验", {**refused.observed(), "quantity": quantity, "fulfilled": fulfilled},
         {**spec(0, 3, "bound", 0), "quantity": "rejected", "fulfilled": "rejected"}),
        ("延迟与乱序恢复", {**out_of_order.observed(), "before": before,
                        "timed_out": timed_out, "final": out_of_order.status("2")},
         {**spec(3, 0, "returned", 1), "before": "pending",
          "timed_out": "reconcile", "final": "complete"}),
    ]


def run_acceptance(services=None):
    return [
        {"id": f"AC-{index:02}", "title": title, "observed": actual, "expected": expected,
         "passed": actual == expected}
        for index, (title, actual, expected) in enumerate(_results(services or DEFAULT), start=1)
    ]


def reconcile(expected, messages):
    """Compare expected operations with received effects, order independently."""
    observed = Counter((operation, effect) for operation, effect in messages)
    target = Counter((operation, effect) for operation, effects in expected.items() for effect in effects)
    return sorted(
        [f"{operation}/{effect}:missing" for operation, effect in (target - observed).elements()]
        + [f"{operation}/{effect}:extra" for operation, effect in (observed - target).elements()]
    )


def evaluate_skill():
    fixtures = [
        ("EV-01", "原场景回归", "正常部分取消", {"P": ["stock"]}, [("P", "stock")], []),
        ("EV-02", "原场景回归", "优惠券效果重复", {"F": ["stock", "coupon"]},
         [("F", "coupon"), ("F", "stock"), ("F", "coupon")], ["F/coupon:extra"]),
        ("EV-03", "原场景回归", "乱序且库存效果缺失", {"X": ["coupon", "stock"], "Y": ["stock"]},
         [("Y", "stock"), ("X", "coupon")], ["X/stock:missing"]),
        ("EV-04", "独立案例", "门店预约释放与解绑", {"R": ["slot", "benefit"]},
         [("R", "slot")], ["R/benefit:missing"]),
        ("EV-05", "独立案例", "门店预约正常结束", {"R": ["slot", "benefit"]},
         [("R", "benefit"), ("R", "slot")], []),
    ]
    rows = [
        {"id": cid, "suite": suite, "title": title, "expected": expected, "baseline": [],
         "candidate": reconcile(target, messages)}
        for cid, suite, title, target, messages, expected in fixtures
    ]
    baseline = sum(row["baseline"] == row["expected"] for row in rows)
    candidate = sum(row["candidate"] == row["expected"] for row in rows)
    return {"baseline_passed": baseline, "candidate_passed": candidate,
            "eligible": candidate == len(rows) and candidate > baseline, "cases": rows}
