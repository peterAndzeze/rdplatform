"""Bounded per-method feedback on signed evidence. No intermediate Git writes."""
import json
import re
import time

from . import development, model_transport, project_probe, source_repair as java
from .domain import PlatformError
from .network_patch import _require

MAX_ROUNDS = 3
_GUIDED = ("guided", "adaptive")
_RECOVER = ("adaptive", "proxy")


def _context(source, site, rows):
    match, end, _, args, col = site
    original = source[match.end():end].strip()
    info = dict(method=match[2], returns=match[1], parameters=list(args[0]))
    bad = [i for i, r in enumerate(rows) if r["actual"][col] != r["expected"][col]]
    good = [i for i in range(len(rows)) if i not in bad]

    def show(i):
        want = rows[i]["expected"][col]
        return f"{args[i]} => {bool(want) if match[1]=='boolean' else want}"

    if match[1] == "boolean":
        info["original"] = original
        ties = java._diagnosis(source, site, rows)["failed_boundary"]
        if ties:
            expect = rows[bad[0]]["expected"][col]
            info["boundary"] = "相等时必须" + ("通过，不能使用严格比较" if expect else "拒绝，不能使用包含等号的比较")
    info["fix"] = [show(i) for i in bad[:3]]
    info["preserve"] = [show(i) for i in good[:2]]
    return info


def factor_evidence(args, goals):
    """Only report sampled divisibility, never synthesize a candidate formula."""
    pairs = list(zip(args, goals, strict=True))
    return [key for key in args[0]
            if any(not a[key] and not y and list(a.values()).count(0) == 1 for a, y in pairs)
            and len({abs(a[key]) for a, y in pairs if y and abs(a[key]) > 1}) >= 2
            and all(y == 0 if not a[key] else y % a[key] == 0 for a, y in pairs)]


def sample_factors(args, goals):
    """Non-zero samples can suggest relevant inputs, never prove a formula."""
    if len(args) < 3:
        return []
    pairs = list(zip(args, goals, strict=True))
    return [k for k in args[0]
            if len({abs(a[k]) for a, y in pairs if y and abs(a[k]) > 1}) >= 2
            and all(y == 0 if not a[k] else y % a[k] == 0 for a, y in pairs)]


def bound_evidence(args, observed, goals):
    """Find one input matching all divergences, with controls on the other side."""
    rows = list(zip(args, observed, goals, strict=True))
    matches = []
    for k in args[0]:
        pairs = {(x, a[k]) for a, x, y in rows}
        if not any(x < v for x, v in pairs) or not any(x > v for x, v in pairs):
            continue
        if any(all(y == limit(x, a[k]) for a, x, y in rows) for limit in (min, max)):
            matches.append(k)
    return matches[0] if len(matches) == 1 else None


def can_project(args, goals, names):
    seen = {}
    for a, y in zip(args, goals, strict=True):
        if seen.setdefault(tuple(a[key] for key in names), y) != y:
            return False
    return True


def _project(info, args, rows, col, names):
    """Retry with less input noise. The check still sees the complete method and all rows."""
    result = dict(method=info["method"], returns="int", parameters=names)
    def selected(a):
        return {k:a[k] for k in names}
    for label, failed in (("fix", True), ("preserve", False)):
        result[label] = [f"{selected(a)} => {r['expected'][col]}"
                         for a, r in zip(args, rows, strict=True)
                         if (r["expected"][col] != r["actual"][col]) == failed][:3]
    errors = info["feedback"]["errors"]
    result["feedback"] = dict(reason=info["feedback"]["reason"],
                              errors=[dict(e, inputs=selected(e["inputs"])) for e in errors])
    return result


def _limit_context(info, source, site, bound, observed, goals):
    """When the old method returned a local, show the decision in that local's units."""
    match, end, _, args, _ = site
    original = source[match.end():end].strip()
    local = re.fullmatch(r"(int\s+(\w+)\s*=\s*[^;{}]+;)\s*return\s+\2\s*;", original)
    if not local or local[2] == bound:
        return dict(info, original=original, limit_parameter=bound)
    data = dict(method=info["method"], returns="int", preserved_declaration=local[1],
                parameters=[local[2], bound], limit_parameter=bound)
    for label, failed in (("fix", True), ("preserve", False)):
        data[label] = [f"{local[2]}={x}, {bound}={a[bound]} => {y}"
                       for a, x, y in zip(args, observed, goals, strict=True) if (x != y) == failed][:3]
    if "feedback" in info:
        data["feedback"] = {"reason": info["feedback"]["reason"]}
    return data


def _result_prefix(site, rows):
    """Isolate the already verified arithmetic when the only discrepancy is at zero."""
    match, _, tokens, args, col = site
    if (match[1] != "int" or tokens.count("return") != 1 or "if" in tokens
            or "result" in tokens or "result" in args[0]):
        return
    pairs = [(r["actual"][col], r["expected"][col]) for r in rows]
    if not (any(x < 0 for x, _ in pairs) and any(x > 0 for x, _ in pairs)
            and any(all(y == limit(x, 0) for x, y in pairs) for limit in (min, max))):
        return
    i = tokens.index("return")
    # Keep the original calculation. Only the model supplies the new return statement.
    return " ".join([*tokens[:i], "int", "result", "=", *tokens[i+1:]])


def _result_context(site, rows, note):
    match, _, _, _, col = site
    info = dict(method=match[2], returns="int", parameters=["result"])
    for label, failed in (("fix", True), ("preserve", False)):
        # Use the measured sign buckets, not sample magnitudes that may be
        # mistaken for authorized literals. This is only a model hint.
        signs = ("负数", "零", "正数")
        info[label] = sorted({signs[(x > 0) - (x < 0) + 1] + ("变为零" if failed else "保持原值")
                              for r in rows if ((x := r["actual"][col]) != r["expected"][col]) == failed})
    if note:
        info["feedback"] = dict(reason="不允许非零常量。" if note["reason"] == _HINT["literal"] else note["reason"])
    return info


def truncated(sites, pending):
    """No part of a length-limited message can establish a passing file."""
    summary, feedback = [], {}
    for path in sorted(pending):
        summary.append(dict(path=path, method=sites[path][0][2], status="blocked", reason="truncated",
                            failed=0, preserved=0, regressions=0))
        feedback[path] = dict(reason="上轮输出截断，请重新生成精简的完整方法体。", errors=[],
                              truncated=True)
    return summary, feedback


def request(model, failure, files, sites, feedback):
    pending = feedback.keys() if feedback else sites.keys()
    targets, expressions = {}, {}
    for path in sorted(pending):
        if failure["repair_mode"] == "adaptive" and _result_prefix(sites[path], failure["examples"]):
            targets[path] = _result_context(sites[path], failure["examples"], feedback.get(path))
            continue
        info = _context(files[path], sites[path], failure["examples"])
        if failure["repair_mode"] in ("spring", "beans", "proxy"):
            if failure["repair_mode"] == "proxy":
                from .proxy_repair import origins
            else:
                from .spring_repair import origins
            info["origins"] = origins(files[path])
            if info["returns"] == "int":
                _, _, _, args, col = sites[path]
                info["zero_examples"] = sorted({
                    key for values, row in zip(args, failure["examples"], strict=True)
                    if row["expected"][col] == 0 and list(values.values()).count(0) == 1
                    for key, value in values.items() if value == 0
                })
        if feedback:
            info["feedback"] = feedback[path]
            if "boundary" in info:
                original = info.pop("original")
                info["keep"] = re.findall(r"\b[A-Za-z_]\w*\s*(?:>=?|<=?|==|!=)\s*0\b", original)
                if failure["repair_mode"] in ("spring", "beans", "proxy"):
                    # Delegate arguments already include the upstream transformations.
                    info["original"] = original
                    info["focus"] = java._diagnosis(files[path], sites[path], failure["examples"])["failed_boundary"]
                    info["constraint"] = "仅改原表达式的一处边界比较，保留其余部分，不要新增条件或算术。"
            if info["returns"] == "int":
                info["constraint"] = "只使用必要参数。题意排除的参数不可参与计算。不要引入任何新数字。"
        if info["returns"] == "int":
            _, _, _, args, col = sites[path]
            goals = [r["expected"][col] for r in failure["examples"]]
            factors = factor_evidence(args, goals)
            if failure["repair_mode"] in _GUIDED:
                observed = [r["actual"][col] for r in failure["examples"]]
                bound = bound_evidence(args, observed, goals)
                if bound:
                    info = _limit_context(info, files[path], sites[path], bound, observed, goals)
                    factors = []
                elif not factors:
                    factors = sample_factors(args, goals)
            if feedback and 2 <= len(factors) < len(args[0]) and can_project(args, goals, factors):
                info = _project(info, args, failure["examples"], col, factors)
                if (failure["repair_mode"] in _RECOVER and len(factors) == 2
                        and factors == factor_evidence(args, goals)):
                    info["evidence"] = "两个参数各自单独为零时结果为零，非零时都能整除期望值。只做算术试算，不重做资格判断。"
                    if info["feedback"]["reason"] == _HINT["literal"]:
                        info["feedback"]["reason"] = "不要新增常量。"
                    operand = "(" + "|".join(factors) + ")"
                    expressions[path] = f"^return {operand} [+*-] {operand};$"
            elif len(factors) >= 2:
                info["evidence"] = "实测中这些参数各自为零时结果为零，非零时都能整除期望值：" + ", ".join(factors)
                if failure["repair_mode"] in _GUIDED:
                    info["evidence"] = "这组输入在非零样本中均能整除期望值。请结合业务规则核实。"
                info["focus_parameters"] = factors
                info.pop("origins", None)
        targets[path] = info
    data = dict(business_rule=failure["business_rule"], skill=failure["skill"], files=targets)
    body = java._schema_request(model, data)
    body["messages"][0]["content"] = (
        "修复Java方法。method只写原方法名，body只写方法体，不要签名、注释和外围大括号。"
        "每个方法必须用return返回。只允许整数、布尔、四则中的加减乘、比较、逻辑和三元表达式。"
        "禁止调用函数或Math、复合赋值和循环。"
        "布尔判断按照业务规则重写，注意达到、不超过均包括相等情况，超过则不含相等。"
        "金额独立试算，任何不计费的参数一律不得出现在表达式中，既不加也不减。只写一行return语句。"
    )
    if failure["repair_mode"] in ("spring", "beans", "proxy"):
        body["messages"][0]["content"] += (
            "origins说明参数在上游的名字，只用叶方法形参。zero_examples列出实测中某个参数单独为零时结果为零的情况。"
            "核对各个输入对应的业务含义。资格判断与计算分开。"
        )
    if failure["repair_mode"] in _GUIDED:
        if any("limit_parameter" in t for t in targets.values()):
            body["messages"][0]["content"] += (
                "preserved_declaration是系统保留的已有局部变量定义，直接使用局部变量名。"
                "用return和三元表达式比较计算结果与边界参数，禁止使用函数。"
            )
        if feedback:
            body["messages"][0]["content"] += (
                "函数调用无法通过检查。比较并取值的写法是 条件 ? 成立时的值 : 否则的值。"
                "只用parameters中实际需要的变量。"
            )
    if any("focus_parameters" in t for t in targets.values()):
        body["messages"][0]["content"] += "对于带focus_parameters的计算，优先只用其中的参数直接计算结果，其他参数与该计算无关时不要写入。"
    if failure["repair_mode"] in _GUIDED and all("preserved_declaration" in t for t in targets.values()):
        body["messages"][0]["content"] = (
            "只修复当前整数方法的最后一行，业务中的其他判断与此计算无关。method 填原方法名。"
            "局部变量已声明。body 使用 return 条件 ? 值 : 值; 只允许 parameters 列出的标识符。"
            "用这两个变量直接比较并取值，不要调用函数，不要引入常量。逐条检查 fix 和 preserve。"
        )
    if expressions:
        body["messages"][0]["content"] += "同时满足零值和整除证据的双参数计算，只用这两个变量和一个算术运算符。"
    if failure["repair_mode"] == "adaptive" and any(_result_prefix(sites[p], failure["examples"]) for p in targets):
        # Constrain syntax only. Both orientations, all comparisons and both
        # branches remain decisions for the model. Never share a per-file schema.
        operand = "(result|0)"
        pattern = f"^return {operand} (<=|>=|==|!=|<|>) {operand} [?] {operand} : {operand};$"
        for path in targets:
            if _result_prefix(sites[path], failure["examples"]):
                expressions[path] = pattern
        if all(_result_prefix(sites[p], failure["examples"]) for p in targets):
            body["messages"][0]["content"] = (
                "只修复整数结果的边界。原计算结果保存在局部变量 result 中，已由系统声明。"
                "method 复制原方法名。body 只写一条 return 条件 ? 值 : 值; "
                "只允许局部变量 result 和整数 0，不调用函数。fix 和 preserve 是对所有实测样本按正负号的汇总。"
            )
        else:
            body["messages"][0]["content"] += (
                "参数只有 result 时，原计算已经完成，直接按样本对 result 和 0 做三元判断。"
            )
    fields = body["response_format"]["json_schema"]["schema"]["properties"]
    for path, pattern in expressions.items():
        props = fields[path]["properties"]
        fields[path] = dict(fields[path], properties={**props, "body": dict(type="string", pattern=pattern)})
    if any(note.get("truncated") for note in feedback.values()):
        body["messages"][0]["content"] += "前次超长已作废。从头输出全部指定项，每项仅一条简短 return，不嵌套、不重复。"
    return body


def complete(files, sites, failure, answers):
    """Keep a verified local declaration when Qwen edits only the trailing return."""
    if failure.get("repair_mode") not in _GUIDED or not isinstance(answers, dict):
        return answers
    out = dict(answers)
    for path, answer in answers.items():
        if (path not in sites or not isinstance(answer, dict) or set(answer) != {"method", "body"}
                or not isinstance(answer["body"], str) or not answer["body"].lstrip().startswith("return ")):
            continue
        match, _, _, args, col = sites[path]
        if match[1] != "int":
            continue
        if failure["repair_mode"] == "adaptive":
            prefix = _result_prefix(sites[path], failure["examples"])
            if prefix:
                out[path] = dict(answer, body=prefix + " " + answer["body"])
                continue
        observed = [r["actual"][col] for r in failure["examples"]]
        goals = [r["expected"][col] for r in failure["examples"]]
        bound = bound_evidence(args, observed, goals)
        if bound:
            info = _limit_context({"method": match[2]}, files[path], sites[path], bound, observed, goals)
            if prefix := info.get("preserved_declaration"):
                out[path] = dict(answer, body=prefix + " " + answer["body"])
    return out


def _evaluate(site, answer, rows):
    match, _, old, args, col = site
    row = dict(method=match[2], status="blocked", reason="syntax", failed=0, preserved=0, regressions=0)
    differences = []
    if not isinstance(answer, dict) or set(answer) != {"method","body"}:
        return dict(row, reason="scope"), differences
    if answer["method"] != match[2]:
        return dict(row, reason="method"), differences
    raw = answer["body"]
    if not isinstance(raw, str) or not 0 < len(raw) <= 2048:
        return row, differences
    if not re.search(r"\breturn\b", raw):
        return dict(row, reason="missing_return"), differences
    if re.search(r"\b(?!if\b|return\b)[A-Za-z_]\w*\s*\(", raw):
        return dict(row, reason="call"), differences
    try:
        tokens = java._tokens(raw)
        if any(tok.isdigit() and tok != "0" and tok not in old for tok in tokens):
            return dict(row, reason="literal"), differences
        actual = [java._Body(tokens, a).run(match[1]) for a in args]
    except PlatformError:
        return row, differences
    for example, a, value in zip(rows, args, actual, strict=True):
        target = example["expected"][col]
        good = target == example["actual"][col]
        if value != target:
            row["failed"] += 1
            row["regressions"] += int(good)
            if len(differences) < 3:
                differences.append(dict(inputs=a, observed=value, expected=target))
        elif good:
            row["preserved"] += 1
    if tokens == old:
        row["reason"] = "unchanged"
    elif row["failed"]:
        row["reason"] = "regression" if row["regressions"] else "mismatch"
    else:
        row.update(reason="ok", status="passed")
    return row, differences


_HINT = {
    "missing_return": "缺少return。直接返回计算结果，不调用函数。",
    "call": "不允许调用函数，使用条件表达式处理边界。",
    "literal": "禁止引入数值1等新常量，保留原有零值比较条件。",
    "syntax": "语法或算术不可验证，只写单个return语句。",
    "unchanged": "旧方法未修正，须纠正实测错误。",
    "regression": "破坏了原通过样本，须同时满足原通过和失败输入。",
    "mismatch": "结果错误，按期望重新计算。",
}


def diagnose(files, sites, rows, answers, pending):
    """Inspect every file even when a peer fails. Only summaries leave the worker."""
    _require(isinstance(answers, dict) and answers.keys() == set(pending))
    summary, feedback = [], {}
    for path in sorted(pending):
        row, errors = _evaluate(sites[path], answers[path], rows)
        summary.append(dict(path=path, **row))
        if row["status"] == "blocked":
            note = dict(reason=_HINT.get(row["reason"], "范围错误"), errors=errors)
            if row["reason"] in ("mismatch", "regression") and sites[path][0][1] == "int":
                note["rejected"] = answers[path]["body"][:360]
            feedback[path] = note
    return summary, feedback


def propose(model, failure, files, authorize, sites):
    answers, feedback, rounds, calls = {}, {}, [], []
    rows = failure["examples"]
    receipt = {}
    for attempt in range(1, MAX_ROUNDS + 1):
        body = request(model, failure, files, sites, feedback)
        start = time.monotonic()
        reply = model_transport.chat(model, body, authorize=authorize, timeout=125)
        elapsed = round((time.monotonic() - start) * 1000)
        try:
            _, call = development._local_repair_response(reply)
        except development.RepairPatchError as exc:
            call = exc.model_receipt or {}
            if failure["repair_mode"] in _RECOVER and call.get("finish_reason") == "length":
                calls.append(dict(call, elapsed_ms=elapsed))
                summary, feedback = truncated(sites, feedback or sites)
                rounds.append(dict(round=attempt, files=summary))
                if attempt < MAX_ROUNDS:
                    continue
                exc.model_receipt = dict(call, repair_rounds=rounds, repair_calls=calls)
                raise
            exc.model_receipt = dict(call, repair_rounds=rounds, repair_calls=calls + [dict(call, elapsed_ms=elapsed)])
            raise
        calls.append(dict(call, elapsed_ms=elapsed))
        receipt = dict(call, repair_calls=calls, repair_rounds=rounds)
        try:
            current = json.loads(reply["choices"][0]["message"]["content"], object_pairs_hook=project_probe._unique)
            current = complete(files, sites, failure, current)
            summary, feedback = diagnose(files, sites, rows, current, feedback or sites)
        except (PlatformError, ValueError, RecursionError) as exc:
            raise development.RepairPatchError("文件范围或响应格式不符，已终止整仓返修", model_receipt=receipt) from exc
        rounds.append(dict(round=attempt, files=summary))
        if any(row["reason"] in {"method", "scope"} for row in summary):
            break
        answers.update(current)
        if not feedback:
            # Final acceptance still passes through the original independent
            # source validator for ALL files, including earlier successful ones.
            return java._assemble(failure, files, sites, answers, receipt)
    raise development.RepairPatchError("逐文件校验未通过，整仓未提交，请复核失败回执", model_receipt=receipt)
