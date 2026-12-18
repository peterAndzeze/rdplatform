"""Map reviewed AC lines to versioned, trusted probes for managed template services.

Only an installed profile supplies executable code. Requirement text, generated patches
and repository stdout are never code or verdicts in the platform process.
"""

from dataclasses import dataclass
from hashlib import sha256
import re
import sys
from unicodedata import normalize

from .domain import PlatformError
from .requirement_review import FENCE, HEADING, LIST


# This supervisor runs under the OS sandbox, in isolated Python with no site
# packages. Accept the small data-transforming subset needed by service.py.
# The repository gets no handle to the supervisor, stdout, imports or a loader.
_CANCEL_CHECK = r'''
import ast
import resource
import sys
from pathlib import Path

resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
nodes = set("""
Module Expr Assign AugAssign Name Constant Load Store FunctionDef arguments arg If IfExp
Subscript Compare Gt Lt GtE LtE Eq NotEq In NotIn Is IsNot BinOp Add Sub Return Dict
Attribute Raise Call BoolOp And Or UnaryOp Not USub keyword Tuple List Set Pass
""".split())
safe = dict(ValueError=ValueError, KeyError=KeyError, TypeError=TypeError,
            int=int, str=str, bool=bool, dict=dict, set=set, len=len, min=min, max=max)


def load(repo, entry):
    try:
        path = Path(repo, "service.py")
        if not path.is_file():
            return "missing"
        if path.stat().st_size > 32768:
            return "unsupported"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if type(node).__name__ not in nodes:
                return "unsupported"
            if isinstance(node, ast.FunctionDef):
                if node.name not in ("build_record", "cancel", "release") or node.decorator_list:
                    return "unsupported"
            if isinstance(node, (ast.Name, ast.arg)) and getattr(node, "id", getattr(node, "arg", "")).startswith("__"):
                return "unsupported"
            if isinstance(node, ast.Attribute) and node.attr not in ("add", "get", "update", "copy", "setdefault"):
                return "unsupported"
            if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Attribute) or
                    isinstance(node.func, ast.Name) and (node.func.id == "build_record" or node.func.id in safe)):
                return "unsupported"
        if not any(isinstance(n, ast.FunctionDef) and n.name == entry for n in tree.body):
            return "missing"
        scope = {"__builtins__": safe.copy()}
        exec(compile(tree, "service.py", "exec"), scope)
        return scope[entry] if callable(scope.get(entry)) else "missing"
    except Exception:
        return "invalid"


def order_check(cancel, reference, total, units, accepted, coupon, condition):
    if not callable(cancel):
        return cancel, None
    try:
        order = cancel(reference, total, units, accepted, 100)
        if (type(order) is not dict or order.get("reference") != reference or
                type(order.get("quantity")) is not int or order["quantity"] != units or
                type(order.get("remaining")) is not int or order["remaining"] != total - units):
            return "record", None
        actual = order.get("coupon")
        if actual != coupon:
            value = actual if type(actual) is str and actual in ("closed", "returned", "bound") else "unknown"
            return condition + "-" + value, None
        return "ok", order
    except Exception:
        return "invalid", None


def stock_check(release, order):
    if not callable(release):
        return release
    try:
        seen = set()
        for item, expected in ((order, units), (dict(order), 0), ({"reference": "B", "quantity": 1}, 1)):
            reference = item["reference"]
            actual = release(item, seen)
            if type(actual) is not int or actual != expected or reference not in seen:
                return "replay"
        return "ok"
    except Exception:
        return "invalid"


total, units = map(int, sys.argv[1:])
cancel = load("orders", "cancel")
partial, order = order_check(cancel, "门店-17", total, units, 100, "bound", "partial")
# Report both broken services on the first try. If orders failed, an independent
# canonical input still exercises the stock API. The overall gate cannot pass.
stock = stock_check(load("stock", "release"), order or {"reference": "门店-17", "quantity": units})
for condition, timestamp, coupon in (("equal", 100, "closed"), ("before", 99, "returned"), ("after", 101, "closed")):
    boundary, _ = order_check(cancel, condition, 2, 2, timestamp, coupon, condition)
    if boundary != "ok":
        break
print(partial, stock, boundary)
'''


@dataclass(frozen=True)
class Probe:
    repo: str
    label: str
    pattern: re.Pattern
    function: str


# Full matches keep a negation, changed quantity, or additional business rule
# from being swallowed by a generic keyword match. Only typography is normalized.
_PARTIAL = Probe("orders", "取消 {units} 件后剩 {remaining} 件并保留券绑定", re.compile(
    r"(?:门店)?(?:订单)?(?:初始|共)?([1-9][0-9]{0,5})件(?:中)?取消([1-9][0-9]{0,5})件(?:后)?(?:应|还)?(?:剩余|剩|余下)([1-9][0-9]{0,5})件(?:并|且)?"
    r"(?:保留(?:原|优惠)?券绑定|(?:优惠)?券(?:仍|继续|保持)(?:然)?绑定)"), "cancel")
_REPLAY = Probe("stock", "同一请求首次释放 {units} 件，重放释放 0 件", re.compile(
    r"(?:重复(?:投递|提交|发送)?(?:同1|相同)?(?:取消)?请求(?:时|后)?(?:库存)?(?:仅|只)释放([1-9][0-9]{0,5})件(?:库存)?"
    r"|库存(?:按请求号去重)?首次释放([1-9][0-9]{0,5})件(?:重复投递|重复请求|重放)(?:返回|释放)0件?"
    r"|(?:implement)?stockreleaseorderseenfirstcallreturnstheorderquantityandstoresthereferenceinseen"
    r"repeatsreturn(?:zero|0))"), "release")
_EXPIRY = Probe("orders", "取消最后一件按首次受理时刻判定返券", re.compile(
    r"(?:(?:取消最后1件|最后1件取消)(?:时)?(?:优惠)?券(?:在|于)?首次受理时(?:刻|间)"
    r"(?:已|正好|恰好)?到期(?:则|时)?关闭绑定(?:尚未|未)到期(?:则)?返还"
    r"|(?:最后1件取消|取消最后1件)(?:时)?(?:按|以)首次受理时(?:刻|间)(?:判定|判断)?"
    r"(?:未过期|尚未到期)券?(?:则)?返还(?:已到期|过期)券?(?:则)?关闭绑定"
    r"|同1笔最后1件取消accepted_at=99对expires_at=100必须返回returned"
    r"accepted_at=100对expires_at=100必须返回closed"
    r"|(?:themandatorythreecouponcasesare)?partialboundfullandexpiredclosedfullandnotexpiredreturned"
    r"(?:implementasthreeexplicitbranches)?"
    r"(?:atequalitythecouponhasalreadyexpiredandmustbeclosedonlystrictlyearlieracceptancepermitsreturned)?)"), "cancel")
_PROFILE = "store-partial-cancel/v1"
_PROBES = (_PARTIAL, _REPLAY, _EXPIRY)
_SCRIPT = sha256(_CANCEL_CHECK.encode()).hexdigest()
_NUMBER = re.compile(r"^(AC-[0-9]{1,8})(?![a-z0-9_-])[\s:：-]*(.*)$", re.I)


def _lines(source):
    """Keep source locations while excluding quoted examples and fenced code."""
    inside = ""
    acceptance = False
    for line, raw in enumerate(source.splitlines(), 1):
        if match := FENCE.fullmatch(raw):
            if not inside:
                inside = match[1]
            elif match[1].startswith(inside) and not match[2].strip():
                inside = ""
            continue
        if inside or not raw.strip() or raw.lstrip().startswith(">"):
            continue
        if match := HEADING.fullmatch(raw):
            acceptance = bool(re.search(r"验收|acceptance|场景|用例", match[2], re.I))
            continue
        text = LIST.sub("", raw, count=1).strip()
        yield line, raw, text, acceptance


def compile_plan(requirement, revision, repos):
    """Return None for other domains, or a *blocked* profile for incomplete coverage."""
    lines = list(_lines(revision["source"]))
    content = " ".join(text for _, _, text, _ in lines).casefold()
    # Neither a product title nor an AC number is a sufficient opt-in. Once
    # the intended service contract is evident, missing cases must not opt out.
    has_cancel = bool(re.search(r"取消|cancel", content))
    has_release = bool(re.search(r"库存|stock|释放|release", content))
    has_coupon = bool(re.search(r"券|coupon|expires_at", content))
    partial_order = "订单部分取消" in requirement.get("title", "")
    if not (has_cancel and has_coupon and (has_release or "绑定" in content or "bound" in content)
            or partial_order and (has_release or has_coupon)):
        return None
    result = {"profile": _PROFILE, "cases": [], "blocked": "", "script_sha256": _SCRIPT}
    if not all(p.repo in repos for p in _PROBES):
        return dict(result, blocked="部分取消验收需要 orders 和 stock 两个仓库")
    found, ids = {}, set()
    inputs, released = {}, None
    for line, raw, text, required in lines:
        match = _NUMBER.fullmatch(text)
        if not match:
            if required or re.match(r"AC[-_ ]?\d", text, re.I):
                return dict(result, blocked=f"第 {line} 行缺少有效的 AC 编号")
            continue
        key = match[1].upper()
        body = normalize("NFKC", match[2]).casefold().translate(str.maketrans("零一两二三四五六七八九", "01223456789"))
        if re.search(r"[0-9][.,][0-9]", body):
            return dict(result, blocked=f"{key} 的件数须为整数")
        body = re.sub(r"[\s,.、。():;]+", "", body)
        probe = next((p for p in _PROBES if p.pattern.fullmatch(body)), None)
        if not probe:
            return dict(result, blocked=f"{key} 与已支持的业务断言不匹配，请核对第 {line} 行")
        if key in ids or probe in found:
            return dict(result, blocked=f"{key} 编号或业务断言重复，请核对第 {line} 行")
        if probe == _PARTIAL:
            total, units, remaining = map(int, probe.pattern.fullmatch(body).groups())
            if total - units != remaining:
                return dict(result, blocked=f"{key} 的总件数、取消件数和剩余件数不一致")
            inputs = {"total": total, "units": units}
        elif probe == _REPLAY:
            released = next((int(n) for n in probe.pattern.fullmatch(body).groups() if n), None)
        ids.add(key)
        found[probe] = dict(id=key, repo=probe.repo, label=probe.label, line=line,
                            text_sha256=sha256(raw.encode()).hexdigest())
    if released is not None and inputs and inputs["units"] != released:
        return dict(result, blocked="库存首次释放件数与取消件数不一致")
    result["inputs"] = inputs
    summaries = {_PARTIAL: "部分取消后核对剩余件数与券绑定", _REPLAY: "同一请求重复投递只释放一次库存",
                 _EXPIRY: _EXPIRY.label}
    for probe, case in found.items():
        case["label"] = _label(probe, inputs) if inputs else summaries[probe]
    result["cases"] = [found[p] for p in _PROBES if p in found]
    missing = [summaries[p] for p in _PROBES if p not in found]
    if missing:
        result["blocked"] = "缺少业务断言：" + "、".join(missing)
    return result


def _label(probe, inputs):
    return probe.label.format(units=inputs["units"], remaining=inputs["total"] - inputs["units"])


def _detail(probe, token, inputs):
    if token == "ok":
        return _label(probe, inputs) + "通过"
    path = f"{probe.repo}/service.py"
    if token == "missing":
        return (f"{path} 缺少 release(order, seen)。首次释放 {inputs['units']} 件，同一请求重放返回 0 件。" if probe == _REPLAY
                else f"{path} 缺少 cancel(reference, total, units, accepted_at, expires_at)")
    if token in ("invalid", "unsupported"):
        reason = "含不支持的代码结构" if token == "unsupported" else "执行异常，请核对参数及返回结构"
        return f"{path} {probe.function} {reason}"
    if probe == _REPLAY and token == "replay":
        return f"{path} release 必须按 reference 更新 seen，首次返回 quantity，重放返回整数 0"
    if probe != _REPLAY and token == "record":
        return f"{path} cancel 须保留 reference，quantity 为取消件数，remaining 为剩余件数"
    condition, _, actual = token.partition("-")
    if actual in ("bound", "closed", "returned", "unknown"):
        for name, label, expected in (
            ("partial", f"{inputs['total']} 件取消 {inputs['units']} 件", "bound"), ("equal", "最后一件首次受理恰好到期（100 = 100）", "closed"),
            ("before", "最后一件首次受理早于到期（99 < 100）", "returned"),
            ("after", "最后一件首次受理晚于到期（101 > 100）", "closed"),
        ):
            if condition == name and actual != expected and probe == (_PARTIAL if name == "partial" else _EXPIRY):
                return f"{path} cancel {label}，coupon 应为 {expected}，实际 {actual}"
    raise PlatformError("业务验收回执格式无效")


def execute(tracked, root, plan):
    """Run a frozen profile against an already verified group snapshot."""
    from .tracked import RepoBinding

    cases, inputs = plan.get("cases"), plan.get("inputs")
    if (plan.get("blocked") != "" or plan.get("profile") != _PROFILE or plan.get("script_sha256") != _SCRIPT
            or not isinstance(inputs, dict) or set(inputs) != {"total", "units"}
            or not all(type(v) is int for v in inputs.values()) or not 0 < inputs["units"] < inputs["total"] <= 999999
            or not isinstance(cases, list) or len(cases) != len(_PROBES)
            or any(not isinstance(case, dict) or case.get("repo") != probe.repo or case.get("label") != _label(probe, inputs)
                   or not isinstance(case.get("id"), str) or not re.fullmatch(r"AC-[0-9]{1,8}", case["id"])
                   for case, probe in zip(cases, _PROBES))
            or len({case["id"] for case in cases}) != len(cases)):
        raise PlatformError("业务验收方案缺少覆盖或已变更")
    binding = RepoBinding(root, (sys.executable, "-I", "-S", "-B", "-c", _CANCEL_CHECK,
                                 str(inputs["total"]), str(inputs["units"])), "部分取消业务验收")
    code, output, _ = tracked.check_snapshot(binding, root, (), isolated=True)
    if code != 0 or not re.fullmatch(r"[a-z-]+ [a-z-]+ [a-z-]+\n", output):
        raise PlatformError("业务验收隔离执行失败或回执格式无效")
    return {"results": [dict(id=case["id"], repo=probe.repo, passed=token == "ok", detail=_detail(probe, token, inputs))
                        for probe, case, token in zip(_PROBES, plan["cases"], output.split(), strict=True)]}
