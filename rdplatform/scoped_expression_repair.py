"""Repair a precisely located Python value or rejection condition from a contract finding."""

import ast
import json
import re
from hashlib import sha256
from pathlib import Path

from . import diagnostic_repair as numbered


PROTOCOL_SHA256 = sha256(numbered.PROTOCOL_SHA256.encode() + Path(__file__).read_bytes()).hexdigest()
FIELD = r"(?P<field>[A-Za-z_][A-Za-z_0-9]*)"
EXPRESSION = r"(?P<expression>[^\r\n]{1,360}?)(?=\.[ \t]+[A-Z][A-Za-z]*\b|\.?$)"
VALUE = re.compile(r"\[" + FIELD + r":[^\]\r\n]+\].*?\breplace its value with " + EXPRESSION, re.I)
GUARD = re.compile(r"\baccepted malformed " + FIELD + r"\b.*?\braise ValueError when " + EXPRESSION, re.I)
NODES = (ast.BoolOp, ast.IfExp, ast.UnaryOp, ast.BinOp, ast.Compare, ast.Call, ast.Attribute,
         ast.Name, ast.Load, ast.Constant, ast.And, ast.Or, ast.Not, ast.UAdd, ast.USub, ast.Add,
         ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.Eq, ast.NotEq, ast.Is, ast.IsNot,
         ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def supports_focus(focus):
    return VALUE.search(focus) is not None or GUARD.search(focus) is not None


def _expression(text, names):
    if len(text) > 360 or any(char in text for char in "\r\n"):
        return None
    try:
        node = ast.parse(text, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None
    for item in ast.walk(node):
        if not isinstance(item, NODES) or (isinstance(item, ast.Name) and item.id not in names):
            return None
        if isinstance(item, ast.Attribute) and not (isinstance(item.value, ast.Name)
                                                   and item.attr in {"count", "startswith", "endswith"}):
            return None
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id not in {"len", "type", "isinstance"}:
            return None
        if isinstance(item, ast.Call) and not isinstance(item.func, (ast.Attribute, ast.Name)):
            return None
    return node


def _span(lines, node, prefix):
    start = node.lineno - prefix - 1
    end = node.end_lineno - prefix - 1
    encoded = [line.encode("utf-8") for line in lines]
    return (sum(map(len, encoded[:start])) + node.col_offset,
            sum(map(len, encoded[:end])) + node.end_col_offset)


def _negation(condition):
    if isinstance(condition, ast.BoolOp) and isinstance(condition.op, ast.And):
        terms = [_negation(item) for item in condition.values]
        return ast.BoolOp(op=ast.Or(), values=terms) if all(terms) else None
    if isinstance(condition, ast.Compare) and len(condition.ops) == 1 and isinstance(condition.ops[0], ast.Is):
        return ast.Compare(left=condition.left, ops=[ast.IsNot()], comparators=condition.comparators)
    if isinstance(condition, ast.Call) and isinstance(condition.func, ast.Name) and condition.func.id == "isinstance":
        return ast.UnaryOp(op=ast.Not(), operand=condition)
    return None


def _value(region, field, expression, lines, prefix):
    dictionary = numbered._dictionary(region, "current")
    if dictionary is None or field not in dictionary[2]:
        return None
    _, mapping, _ = dictionary
    node = next(value for key, value in zip(mapping.keys, mapping.values) if key.value == field)
    if ast.dump(node) == ast.dump(expression):
        return None
    return {"span": _span(lines, node, prefix)}


def _guard(region, field, expression, lines, prefix, statement, wrapped):
    if region["original"] or not isinstance(statement, ast.If) or statement.orelse or len(statement.body) < 2:
        return None
    guard = statement.body[-1]
    if (not isinstance(test := statement.test, ast.Compare) or len(test.ops) != 1
            or not isinstance(test.ops[0], ast.In) or not isinstance(test.left, ast.Constant)
            or test.left.value != field or not isinstance(guard, ast.If) or guard.orelse or len(guard.body) != 1):
        return None
    comparison = guard.body[0]
    if not isinstance(comparison, ast.If) or comparison.orelse or len(comparison.body) != 1:
        return None
    if not isinstance(rejection := comparison.body[0], ast.Raise) or rejection.lineno != rejection.end_lineno:
        return None
    if (not isinstance(rejection.exc, ast.Call) or not isinstance(rejection.exc.func, ast.Name)
            or rejection.exc.func.id != "ValueError" or comparison.test.lineno != comparison.test.end_lineno
            or ast.dump(_negation(guard.test) or ast.Constant(None)) != ast.dump(expression)):
        return None
    indent = lines[comparison.lineno - prefix - 1][:comparison.col_offset]
    newline = "\r\n" if lines[guard.lineno - prefix - 1].endswith("\r\n") else "\n"
    return {"span": _span(lines, guard, prefix), "guard_tail": (
        f") or ({ast.get_source_segment(wrapped, comparison.test)}):{newline}"
        f"{indent}{ast.get_source_segment(wrapped, rejection)}")}


def target(requirement, regions):
    focus = requirement.get("repair", {}).get("focus", "")
    match = VALUE.search(focus)
    selector = _value if match else _guard
    match = match or GUARD.search(focus)
    if not match or not re.search(rf"\b{re.escape(match['field'])}\b", requirement["source"]):
        return None
    matches = []
    for region in regions:
        if not numbered._python(region["path"]) or not re.search(rf"(?:^|\s){re.escape(region['path'])}(?=\s|$)", focus):
            continue
        source = region["current"]
        prefix = int(source.startswith((" ", "\t")))
        wrapped = ("if True:\n" if prefix else "") + source
        try:
            tree = ast.parse(wrapped)
        except (SyntaxError, ValueError):
            continue
        statements = tree.body[0].body if prefix else tree.body
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        expression = _expression(match["expression"], names)
        if len(statements) != 1 or expression is None:
            continue
        lines = list(filter(None, numbered.PHYSICAL_LINE.findall(source)))
        if selector is _value:
            patch = _value(region, match["field"], expression, lines, prefix)
        else:
            patch = _guard(region, match["field"], expression, lines, prefix, statements[0], wrapped)
        if patch:
            matches.append({**patch, "region": region, "names": names, "contract": match["expression"],
                            "expected": ast.dump(expression), "field": match["field"]})
    return matches[0] if len(matches) == 1 else None


def prompt(target):
    messages = [
        {"role": "system", "content": "Return JSON with one string field named expression. Copy the entire Python expression from contract_expression. Preserve operators, parentheses and Python string escapes. Use only the data supplied."},
        {"role": "user", "content": json.dumps({"field": target["field"], "contract_expression": target["contract"]})},
    ]
    schema = {"type": "object", "additionalProperties": False, "required": ["expression"],
              "properties": {"expression": {"type": "string"}}}
    return messages, schema, 200


def decode(answer, target):
    packet = numbered._parse_response(answer)
    if not isinstance(packet, dict) or set(packet) != {"expression"} or not isinstance(packet["expression"], str):
        raise numbered.DiagnosticPatchError("invalid_schema", "Return exactly one field named expression")
    expression = packet["expression"].strip()
    node = _expression(expression, target["names"])
    if node is None or ast.dump(node) != target["expected"]:
        raise numbered.DiagnosticPatchError("expression_mismatch", "The proposed expression does not match the fixed contract")
    if tail := target.get("guard_tail"):
        expression = "if (" + expression + tail
    region = target["region"]
    source = region["current"].encode("utf-8")
    start, end = target["span"]
    replacement = (source[:start] + expression.encode("utf-8") + source[end:]).decode("utf-8")
    return numbered.decode(json.dumps({"edits": [{"region": region["id"], "replacement": replacement}]}), [region])
