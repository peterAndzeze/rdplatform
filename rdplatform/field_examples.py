"""Check bounded integer transforms against per-repository contract diagnostics.

No code in a receipt or model response is executed. Only use constants that
appear in approved scope and in local proposals or checked upstream arithmetic.
"""

import ast
import json
import re
from hashlib import sha256
from pathlib import Path

PREFIX = "integer-cases/v1 "


def digest():
    return sha256(Path(__file__).read_bytes() + b"\0" + Path(__file__).with_name("record_fields.py").read_bytes()).hexdigest()


def _distinct(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def _matrix(report, fields, parameter):
    if not isinstance(report, str) or not report.startswith(PREFIX) or len(report) > 600:
        return None
    try:
        data = json.loads(report[len(PREFIX):], object_pairs_hook=_distinct)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or data.keys() != {"input", "points", "fields"}
            or data["input"] != parameter or not isinstance(data["fields"], dict)
            or data["fields"].keys() != set(fields)):
        return None
    points = data["points"]
    if not isinstance(points, list) or not 5 <= len(points) <= 32:
        return None
    for column in [points, *data["fields"].values()]:
        if (not isinstance(column, list) or len(column) != len(points)
                or any(type(x) is not int or x.bit_length() > 192 for x in column)):
            return None
    if len(set(points)) != len(points) or 0 not in points or not min(points) < 0 < max(points):
        return None
    return points, data["fields"]


def _shared_units(dependencies, parameter):
    # Checked dependencies are already scoped by the frozen delivery plan.
    # Never forward file contents, import modules or use unrelated constants.
    for dependency in dependencies.values():
        for path, text in dependency["files"].items():
            if not path.endswith(".py") or len(text) > 32_000:
                continue
            try:
                module = ast.parse(text)
            except (ValueError, SyntaxError, RecursionError):
                continue
            for node in ast.walk(module):
                if (isinstance(node, ast.BinOp) and isinstance(node.op, (ast.FloorDiv, ast.Mod, ast.Mult))
                        and isinstance(node.right, ast.Constant) and type(node.right.value) is int
                        and any(isinstance(name, ast.Name) and name.id == parameter for name in ast.walk(node.left))):
                    yield node.right.value


def _operands(proposals, parameter, source, dependencies):
    constants = set()
    uses_input = False
    source = re.sub(r"原文第 [0-9]+–[0-9]+ 行", "", source)
    approved = set(re.findall(r"(?<![0-9A-Za-z_.])([1-9][0-9]{0,5})(?![0-9A-Za-z_.])", source))
    for text in proposals.values():
        if not isinstance(text, str) or not 0 < len(text) <= 512:
            return None
        try:
            tree = ast.parse(text.strip(), mode="eval")
        except (ValueError, SyntaxError, RecursionError):
            return None
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == parameter:
                uses_input = True
            if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in {"min", "max", "abs"}):
                return None
            if isinstance(node, (ast.Attribute, ast.Subscript, ast.Lambda, ast.NamedExpr, ast.comprehension)):
                return None
            if isinstance(node, ast.Constant) and type(node.value) is int and str(node.value) in approved:
                constants.add(node.value)
    constants.update(x for x in _shared_units(dependencies, parameter) if str(x) in approved)
    constants.discard(1)
    return sorted(constants) if uses_input and len(constants) <= 6 else None


def _kernels(points, name, constants):
    absolute = [abs(n) for n in points]
    yield f"abs({name})", absolute
    # Only infer discontinuous operations with a boundary and a remainder witness.
    for size in constants:
        if size not in absolute or not any(n > size and n % size for n in absolute):
            continue
        yield f"abs({name}) // {size}", [n // size for n in absolute]
        yield f"(abs({name}) + {size - 1}) // {size}", [(n + size - 1) // size for n in absolute]
        yield f"abs({name}) % {size}", [n % size for n in absolute]
        yield f"(-abs({name})) % {size}", [(-n) % size for n in absolute]


def _solutions(points, name, constants):
    for kernel, magnitudes in _kernels(points, name, constants):
        if not all(any(n * sign > 0 and v for n, v in zip(points, magnitudes)) for sign in (1, -1)):
            continue
        for factor in [1, *constants]:
            body = kernel if factor == 1 else f"{kernel} * {factor}"
            values = tuple(n * factor for n in magnitudes)
            yield values, body
            yield tuple(-n for n in values), f"-({body})"
            signed = tuple(v if n >= 0 else -v for n, v in zip(points, values))
            if body == f"abs({name})":
                yield signed, name
                yield tuple(-n for n in signed), f"-{name}"
            else:
                yield signed, f"({body} if {name} >= 0 else -({body}))"
                yield tuple(-n for n in signed), f"(-({body}) if {name} >= 0 else {body})"


def refine(*, report, fields, parameter, source, proposals, dependencies=None):
    matrix = _matrix(report, fields, parameter)
    if not matrix or set(fields) != proposals.keys() or not parameter.isidentifier():
        return proposals
    constants = _operands(proposals, parameter, source, dependencies or {})
    if constants is None:
        return proposals
    points, columns = matrix
    candidates = {}
    for values, expression in _solutions(points, parameter, constants):
        candidates.setdefault(values, []).append(expression)
    revised = proposals.copy()
    for field, expected in columns.items():
        matches = candidates.get(tuple(expected), ())
        if len(matches) == 1:
            revised[field] = matches[0]
    return revised
