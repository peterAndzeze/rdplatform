"""Repair a generated optional-field validator with a bounded expected value."""

import ast
import json
import re
from hashlib import sha256
from pathlib import Path

from . import diagnostic_repair as numbered


PROTOCOL_SHA256 = sha256(numbered.PROTOCOL_SHA256.encode() + Path(__file__).read_bytes()).hexdigest()
SYSTEM = (
    "Give three single Python components for the contract. test is a boolean expression for the first case. "
    "true_value is its expected value expression, not the actual field. false_value is the second expected value. "
    "Preserve a leading minus. If a rule says None, use only None, not zero."
)
EXPRESSION_NODES = (
    ast.IfExp, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare, ast.Load, ast.Name, ast.Constant,
    ast.And, ast.Or, ast.Not, ast.UAdd, ast.USub, ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot,
)


def _mapping_input(node, mapping):
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == mapping
            and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)):
        return node.slice.value
    if (isinstance(node, ast.Call) and isinstance(member := node.func, ast.Attribute)
            and isinstance(member.value, ast.Name) and member.value.id == mapping and member.attr == "get"
            and len(node.args) == 1 and not node.keywords and isinstance(key := node.args[0], ast.Constant)
            and isinstance(key.value, str)):
        return key.value
    return None


def _available_inputs(tree, line, mapping, source):
    for parent in ast.walk(tree):
        for _, siblings in ast.iter_fields(parent):
            if not isinstance(siblings, list):
                continue
            for index, item in enumerate(siblings):
                if not isinstance(item, ast.If) or item.lineno != line:
                    continue
                available = {}
                for prior in siblings[:index]:
                    for node in ast.walk(prior):
                        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                            available.pop(node.id, None)
                    if (isinstance(prior, ast.Assign) and len(prior.targets) == 1
                            and isinstance(name := prior.targets[0], ast.Name)
                            and re.search(rf"\b{re.escape(name.id)}\b", source)
                            and (key := _mapping_input(prior.value, mapping)) is not None):
                        available[name.id] = key
                return available
    return {}


def target(requirement, regions, files):
    """Select only a uniquely inserted guard whose expected value has authorized inputs."""
    if len(regions) != 1:
        return None
    region, = regions
    if region["original"] or not numbered._python(region["path"]):
        return None
    code = files[region["path"]]
    current = region["current"]
    if code.count(current) != 1:
        return None
    try:
        tree = ast.parse(code)
        guard, = ast.parse("if True:\n" + current).body[0].body
    except (SyntaxError, ValueError):
        return None
    if not isinstance(guard, ast.If) or guard.orelse or len(guard.body) != 2:
        return None
    contains, assignment, check = guard.test, *guard.body
    if not (isinstance(contains, ast.Compare) and isinstance(contains.left, ast.Constant)
            and isinstance(key := contains.left.value, str) and len(key) <= 100 and key
            and len(contains.ops) == 1 and isinstance(contains.ops[0], ast.In)
            and isinstance(mapping := contains.comparators[0], ast.Name)
            and isinstance(assignment, ast.Assign) and len(assignment.targets) == 1
            and isinstance(observed := assignment.targets[0], ast.Name)
            and _mapping_input(assignment.value, mapping.id) == key
            and isinstance(check, ast.If) and not check.orelse and len(check.body) == 1
            and check.test.lineno == check.test.end_lineno
            and isinstance(check.body[0], ast.Raise)):
        return None
    source = requirement["source"]
    repair = requirement.get("repair", {})
    if not re.search(rf"\b{re.escape(key)}\b", source) or not re.search(r"\bexact\b", source, re.I):
        return None
    findings = list(dict.fromkeys(line for line in repair.get("output", "").splitlines()
                                 if key in line and region["path"] in line))
    if not findings:
        return None
    prefix = code[:code.index(current)].replace("\r\n", "\n").replace("\r", "\n")
    inputs = _available_inputs(tree, prefix.count("\n") + 1, mapping.id, source)
    inputs.pop(observed.id, None)
    if not inputs:
        return None
    clauses = re.split(r"(?<=[.!?。])\s+|\n+", source)
    rules = [clause.strip() for clause in clauses
             if any(re.search(rf"\b{re.escape(name)}\b", clause) for name in inputs)
             and re.search(r"\b(?:requires?|must|equals?)\b", clause, re.I)]
    if len(rules) != 2 or any(len(rule) > 400 for rule in rules):
        return None
    return {"region": region, "key": key, "observed": observed.id, "inputs": inputs, "test": check.test,
            "rules": rules, "findings": findings}


def prompt(requirement, plan):
    first, second = plan["rules"]
    packet = {"input_variable": ", ".join(plan["inputs"]),
              "rule_when_condition_true": first, "rule_when_condition_false": second}
    repair = requirement.get("repair", {})
    if repair.get("attempt", 1) > 1:
        packet["failure_findings"] = [line[:400] for line in plan["findings"][-3:]]
        previous = repair.get("previous_check") or {}
        if previous:
            packet["previous_check"] = numbered._limit(previous.get("diagnostic") or previous.get("error"), 500)
    fields = ("test", "true_value", "false_value")
    schema = {"type": "object", "required": fields, "additionalProperties": False,
              "properties": {field: {"type": "string"} for field in fields}}
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": json.dumps(packet, ensure_ascii=False)}], schema, 230


def _expression(expression, inputs):
    if not isinstance(expression, str) or not expression.strip() or len(expression) > 300 or "\r" in expression or "\n" in expression:
        raise numbered.DiagnosticPatchError("invalid_schema", "Return a single bounded Python expected value expression")
    try:
        tree = ast.parse(expression.strip(), mode="eval").body
    except (SyntaxError, ValueError) as error:
        raise numbered.DiagnosticPatchError("invalid_expected_value", "The expected value is not a Python expression") from error
    nodes = list(ast.walk(tree))
    used = {node.id for node in nodes if isinstance(node, ast.Name)}
    if used - inputs.keys() or any(not isinstance(node, EXPRESSION_NODES) for node in nodes):
        raise numbered.DiagnosticPatchError("invalid_expected_value", "Compute the expected value only from the supplied input variables")
    return tree


def decode(answer, plan):
    """Validate the model expressions and replace exactly one predicate."""
    response = numbered._parse_response(answer)
    if not isinstance(response, dict) or set(response) != {"test", "true_value", "false_value"}:
        raise numbered.DiagnosticPatchError("invalid_schema", "Return test, true_value and false_value expressions")
    test, when_true, when_false = (_expression(response[field], plan["inputs"])
                                   for field in ("test", "true_value", "false_value"))
    if (not isinstance(test, (ast.Compare, ast.BoolOp, ast.UnaryOp))
            or not any(isinstance(node, ast.Name) for node in ast.walk(test))
            or isinstance(test, ast.UnaryOp) and not isinstance(test.op, ast.Not)):
        raise numbered.DiagnosticPatchError("invalid_expected_value", "The test must use an input variable in a Python condition")
    value = f"({ast.unparse(ast.IfExp(test=test, body=when_true, orelse=when_false))})"
    observed = plan["observed"]
    predicate = f"type({observed}) is not type({value}) or {observed} != {value}"
    region = plan["region"]
    current = region["current"]
    lines = [line.encode("utf-8") for line in numbered.PHYSICAL_LINE.findall(current) if line]
    test = plan["test"]
    first, last = test.lineno - 2, test.end_lineno - 2
    start = sum(map(len, lines[:first])) + test.col_offset
    end = sum(map(len, lines[:last])) + test.end_col_offset
    source = current.encode("utf-8")
    replacement = (source[:start] + predicate.encode("utf-8") + source[end:]).decode("utf-8")
    return numbered.decode(json.dumps({"edits": [{"region": region["id"], "replacement": replacement}]}), [region])
