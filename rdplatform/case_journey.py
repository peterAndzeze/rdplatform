from .cases import run_acceptance
from .domain import CASE_V2, PlatformError


def catalog():
    rules = [
        {"id": "R-01", "title": "部分取消保留绑定", "text": "部分取消保留原券绑定。", "source_line": 2},
        {"id": "R-02", "title": "最后一件取消与券有效期", "text": CASE_V2.splitlines()[2], "source_line": 3},
        {"id": "R-03", "title": "重复事件与履约边界", "text": "重复与冲突、履约约束。", "source_line": 5,
         "fixture_rule": "本地用例按操作标识去重。数量与履约条件未满足时拒绝取消。"},
        {"id": "R-04", "title": "延迟与乱序", "text": "延迟与乱序。", "source_line": 5,
         "fixture_rule": "本地用例在下游确认未齐时保留待完成状态，超时触发三方对账。"},
    ]
    references = [
        ("R-01", "取消一件 A，订单仍有商品。", ["T-01", "T-02", "T-03"]),
        ("R-02", "首次受理时间 15，券到期时间 20，取消剩余商品。", ["T-01", "T-03"]),
        ("R-02", "首次受理时间 20，等于券到期时间，取消剩余商品。", ["T-01", "T-02", "T-03"]),
        ("R-03", "重复投递同一个操作标识，再尝试用同一标识取消不同数量。", ["T-01", "T-02", "T-03"]),
        ("R-03", "取消数量超出剩余数量，或商品已履约。", ["T-01"]),
        ("R-04", "晚到的库存回执与乱序的营销事件。", ["T-01", "T-02", "T-03"]),
    ]
    scenarios = [
        {"id": case["id"], "title": case["title"], "expected": case["expected"],
         "rule": rule, "condition": condition, "tasks": [*tasks, "T-04"]}
        for case, (rule, condition, tasks) in zip(run_acceptance(), references, strict=True)
    ]
    tasks = [
        {"id": "T-01", "repo": "store-order", "title": "订单取消事件", "needs": [],
         "reason": "核对订单事件的首次受理时间并随 AC-03 复验。已有 v1 产物时沿用 PR-101。"},
        {"id": "T-02", "repo": "stock-service", "title": "库存释放与去重", "needs": ["T-01"],
         "reason": "v2 未改变库存释放规则。已有 v1 产物时沿用 PR-102，并保留回归验证。"},
        {"id": "T-03", "repo": "promotion-service", "title": "营销券处理", "needs": ["T-01"],
         "reason": "新增有效期判断与过期绑定关闭，登记 PR-103 并复验 AC-03。"},
        {"id": "T-04", "repo": None, "title": "跨仓集成验证", "needs": ["T-01", "T-02", "T-03"],
         "reason": "冻结三个仓库提交，运行 AC-01 到 AC-06，作为发布验证基线。"},
    ]
    for task in tasks:
        task["cases"] = [case["id"] for case in scenarios if task["id"] in case["tasks"]]
    return {"rules": rules, "scenarios": scenarios, "tasks": tasks}


def model_context(checkpoint, model, used_window):
    if model not in ("A", "B"):
        raise PlatformError("该模型未获准接手本案例任务", 403)
    if type(used_window) is not int or not 0 <= used_window <= 100:
        raise PlatformError("已使用窗口须为 0 到 100 的整数百分比", 400)
    budget = 960 if model == "A" else 800
    fields = [
        ("目标与验收", "T-03 营销券处理，复验 AC-03 并交给 T-04"),
        ("需求规则", f"REQ-042 v{checkpoint['requirement_version']} · {CASE_V2.splitlines()[2]}"),
        ("授权范围", f"仅 {checkpoint['repo']} 已保存的 Git 提交和营销侧案例"),
        ("仓库基线", checkpoint["base"]),
        ("分支与评审", f"{checkpoint['branch']} · {checkpoint['review']}"),
        ("固定提交", checkpoint["commit"]),
        ("下一步", checkpoint["next_step"]),
    ]
    previous = [
        ("前序模型日志", "模型 A 已建立营销评审，随后因额度限制停止。"),
        ("旧窗口附注", "重复往返记录，可回查原交付运行记录。" * 20),
    ]
    selected = list(fields)
    excluded = []
    length = sum(len(f"{key} · {value}\n") for key, value in fields)
    for key, value in previous:
        cost = len(f"{key} · {value}\n")
        if used_window >= 90 or length + cost > budget:
            excluded.append(key)
        else:
            length += cost
            selected.append((key, value))
    summary = "\n".join(f"{key} · {value}" for key, value in selected)
    return {"model": model, "used_window": used_window, "budget": budget, "characters": len(summary),
            "included": [key for key, _ in selected], "excluded": excluded, "summary": summary}
