"""Bounded, read-only evidence from Python comparisons and Java calls in pinned Git objects."""
import ast
from collections import Counter
import re

from . import team_evidence, tracked_knowledge
from .domain import PlatformError


CLOCKS = {"accepted_at", "paid_at"}
EXPIRY = {"expires_at", "coupon_expires_at", "voucher_expires_at"}
CONTEXT = re.compile(r"coupon|voucher|返券|优惠券|券状态", re.I)
MAX_FINDINGS = 64


def _literal_keys(tree):
    # A single module constant, never a shadowed parameter or reassigned local.
    bindings = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bindings[node.id] += 1
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, ast.alias):
            bindings[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
    return {stmt.targets[0].id: stmt.value.value for stmt in tree.body
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
            and bindings[stmt.targets[0].id] == 1 and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str) and stmt.value.value in CLOCKS}


def _key(node, constants):
    if isinstance(node, ast.Subscript):
        if isinstance(node.slice, ast.Constant):
            return node.slice
        if isinstance(node.slice, ast.Name) and node.slice.id in constants:
            return ast.copy_location(ast.Constant(value=constants[node.slice.id]), node.slice)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)):
        return node.args[0]
    return None


def locations(source):
    """Compare keys at the same decision point. Comments, docstrings and fixtures aren't proof."""
    tree = ast.parse(source)
    constants = _literal_keys(tree)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    lines = source.split("\n")
    results = []
    for test in ast.walk(tree):
        if not isinstance(test, ast.Compare) or len(test.ops) != 1 or not isinstance(
                test.ops[0], (ast.Gt, ast.GtE, ast.Lt, ast.LtE)):
            continue
        left, right = _key(test.left, constants), _key(test.comparators[0], constants)
        if not left or not right or not isinstance(left.value, str) or not isinstance(right.value, str):
            continue
        reverse = right.value in CLOCKS
        field, expiry = (right, left) if reverse else (left, right)
        if field.value not in CLOCKS or expiry.value not in EXPIRY or field.lineno != field.end_lineno:
            continue
        scope, node, branch = [], test, None
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope.append(node.name)
            if isinstance(node, (ast.IfExp, ast.If)) and node.test is test:
                branch = node
        if not scope or any(name.startswith("test_") for name in scope):
            continue
        effects = {n.value for n in ast.walk(branch) if isinstance(n, ast.Constant)
                   and isinstance(n.value, str)} if branch else set()
        if not (CONTEXT.search(" ".join([*scope, expiry.value])) or {"closed", "returned"} <= effects):
            continue
        line = lines[field.lineno-1].rstrip("\r")
        # AST column offsets are UTF-8 byte offsets, not Unicode string indices.
        token = line.encode()[field.col_offset:field.end_col_offset].decode()
        alias = constants.get(token) == field.value
        if (not alias and token not in {repr(field.value), '"'+field.value+'"'} or len(line) > 500
                or team_evidence._SENSITIVE.search(line)):
            continue
        column = len(line.encode()[:field.col_offset].decode()) + (0 if alias else 1)
        results.append(dict(line=field.lineno, column=column, original=line, actual=field.value,
                            scope=".".join(reversed(scope)), expiry=expiry.value,
                            operator=type(test.ops[0]).__name__, reverse=reverse, alias=token if alias else ""))
    return results


def replace_field(row, target):
    if target not in CLOCKS:
        raise ValueError
    start = row["column"]
    if row["alias"]:
        return row["original"][:start] + '"' + target + '"' + row["original"][start + len(row["alias"]):]
    return row["original"][:start] + target + row["original"][start + len(row["actual"]):]


def corrected(before, after, expected):
    if isinstance(expected, dict):
        def java_anchors(rows):
            def identity(h):
                return (h["repo"], h["path"], h["method"], h["anchor"], h.get("service"), h.get("transport"))
            return Counter((row["kind"], identity(row), tuple(map(identity, row["chain"]))) for row in rows)
        # Lines can move and commit IDs must change. A different overload, caller,
        # path or rule at either end cannot stand in for the original condition.
        return (bool(expected) and {r.get("kind") for r in after} == set(expected)
                and all(r.get("chain") and r["actual"] == expected[r["kind"]] for r in after)
                and java_anchors(before) == java_anchors(after))

    def anchors(rows):
        return Counter(tuple(row.get(k) for k in ("repo", "path", "scope", "expiry", "operator", "reverse"))
                       for row in rows)
    return bool(before and anchors(before) == anchors(after) and all(r["actual"] == expected for r in after))


def inspect(tracked, workspace, run, *, candidate=False, policies=None, traces=None):
    rows, checked, limited = [], 0, False
    java, java_bytes, has_java = [], 0, False
    python_limited = False
    for task in run["tasks"]:
        if candidate:
            binding = tracked_knowledge._fixed(tracked, workspace, run, task)
            commit = task["change"]["commit"]
        else:
            binding = tracked.binding_for_task(workspace, task)
            tracked.require_source(binding, task)
            commit = task["base"]
        try:
            files, partial = tracked_knowledge._baseline_files(binding.path, commit, ["coupon", "order", "voucher", "inventory", "refund"])
            limited |= partial
            selected = []
            for path, oid, size in files:
                name = path.rsplit("/", 1)[-1]
                if {"test", "tests", "testFixtures"}.intersection(path.split("/")[:-1]):
                    continue
                if policies and name.endswith(".java") and not name.endswith(("Test.java", "Tests.java")):
                    has_java = True
                    java_bytes += size
                    if (java_bytes > tracked_knowledge.BASELINE_MAX_BYTES or not path.isprintable()
                            or team_evidence._SENSITIVE.search(path)):
                        limited = True
                        continue
                elif (not name.endswith(".py") or name.startswith("test_") or not path.isprintable()
                      or team_evidence._SENSITIVE.search(path)):
                    continue
                selected.append((path, oid, size))
            for path, blob in tracked_knowledge.baseline_blobs(binding.path, selected):
                if path.endswith(".java"):
                    try:
                        java.append(dict(repo=task["repo"], path=path, commit=commit, source=blob.decode()))
                    except UnicodeError:
                        limited = True
                    continue
                try:
                    code = blob.decode()
                    if "expires_at" not in code:
                        checked += 1
                        continue
                    matches = locations(code)
                except (SyntaxError, RecursionError, UnicodeError, ValueError):
                    python_limited = True
                    continue
                checked += 1
                for row in matches:
                    if len(rows) == MAX_FINDINGS:
                        raise PlatformError("可核对的位置过多，请缩小本次交付范围", 409)
                    rows.append(dict(row, repo=task["repo"], path=path, commit=commit))
        except tracked_knowledge.READ_ERRORS as error:
            raise PlatformError("无法读取已固定的 Git 证据，请核对仓库来源与提交", 409) from error
    if has_java:
        from . import rule_java
        if limited:
            return dict(java=True, rows=[], checked=len(java), limited=True, reason="Git 源码超出核对范围或编码不可读")
        values = {k: p["value"] for k, p in policies.items()}
        if not traces and len(run["tasks"]) == 1 and run["tasks"][0]["repo"] == java[0]["repo"]:
            result = rule_java.inspect(java, values, single_repo=True)
        else:
            result = rule_java.inspect(java, values, traces=traces) if traces else rule_java.inspect(java, values)
        if len(result["rows"]) > MAX_FINDINGS:
            raise PlatformError("可核对的位置过多，请缩小本次交付范围", 409)
        return dict(result, java=True, checked=len(java))
    return dict(rows=rows, checked=checked, limited=limited or python_limited)
