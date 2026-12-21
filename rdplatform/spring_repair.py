"""Resolve a single pure @Service delegation chain, without running Java."""
from dataclasses import dataclass
import re

from .network_patch import _integer, _require
from .source_repair import _Body, _end, _identifier, _tokens

_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
_CLASS = re.compile(
    rf"\s*(?:package\s+{_NAME}(?:\.{_NAME})*\s*;\s*)?"
    r"import\s+org\.springframework\.stereotype\.Service\s*;\s*"
    rf"@Service\s+public\s+(?:final\s+)?class\s+({_NAME})\s*\{{\s*", re.ASCII
)
_METHOD = re.compile(
    rf"(?:public|private)\s+(boolean|int)\s+({_NAME})\s*\(([^(){{}}]{{1,512}})\)\s*\{{", re.ASCII
)
_CALL = re.compile(rf"\breturn\s+(?:this\.)?({_NAME})\s*\(([^;{{}}]+)\)\s*;\s*\Z", re.ASCII)


@dataclass(frozen=True)
class _Method:
    match: re.Match
    end: int
    keys: list
    body: str


def _methods(source, pos):
    methods, entries = {}, []
    while source[pos:].strip() != "}":
        match = _METHOD.match(source, pos)
        _require(match and _identifier(match[2]) and match[2] not in methods and len(methods) < 8)
        keys = []
        for arg in match[3].split(","):
            parts = arg.split()
            _require(len(parts) == 2 and parts[0] == "int" and _identifier(parts[1]) and parts[1] not in keys)
            keys.append(parts[1])
        end = _end(source, match.end())
        body = source[match.end():end]
        _require(len(keys) <= 16 and len(body) <= 2048)
        methods[match[2]] = _Method(match, end, keys, body)
        if match[0].startswith("public"):
            entries.append(match[2])
        pos = end + 1
        while pos < len(source) and source[pos] in " \t\r\n":
            pos += 1

    _require(len(entries) == 1)
    return methods, entries[0]


def _delegate(prefix, arguments, arity):
    # Only an unconditional return preserves the expected value at the leaf.
    locals_body = _tokens(prefix + "return 0;")
    _require(not {"if", "return"}.intersection(locals_body[:-3]))
    expressions = [_tokens(expr) for expr in arguments.split(",")]
    _require(len(expressions) == arity)
    return locals_body, expressions


def _chain(source, *, minimum=2):
    # No inherited methods, injected state, overloads or implicit initialization.
    header = _CLASS.match(source)
    _require(header and _identifier(header[1]))
    return _method_chain(source, header.end(), minimum)


def _method_chain(source, start, minimum=1):
    methods, name = _methods(source, start)
    _require(len(methods) >= minimum)
    kind = methods[name].match[1]
    chain = []
    while True:
        _require(name in methods)
        method = methods.pop(name)
        _require(method.match[1] == kind)
        call = _CALL.search(method.body)
        if not call:
            _require(not methods)
            chain.append((method, None))
            return chain
        name = call[1]
        _require(name in methods)
        chain.append((method, _delegate(method.body[:call.start()], call[2], len(methods[name].keys))))


def call_chain(source):
    return [method.match[2] for method, _ in _chain(source)]


def _arguments(values, delegate, keys):
    locals_body, expressions = delegate
    scope = _Body(locals_body, values)
    scope.run("int")
    result = {}
    for key, tokens in zip(keys, expressions, strict=True):
        argument = _Body(tokens, scope.values)
        value = argument.expr(True)
        _require(not argument.peek() and _integer(value))
        result[key] = value
    return result


def locate(source, inputs, rows):
    return _replay(_chain(source), inputs, rows)


def _replay(chain, inputs, rows):
    entry, _ = chain[0]
    _require(set(entry.keys) <= inputs[0].keys())
    args = [{key: row[key] for key in entry.keys} for row in inputs]
    for (_, delegate), (callee, _) in zip(chain, chain[1:]):
        args = [_arguments(row, delegate, callee.keys) for row in args]

    leaf, _ = chain[-1]
    tokens = _tokens(leaf.body)
    actual = [_Body(tokens, row).run(leaf.match[1]) for row in args]
    columns = [i for i in range(len(rows[0]["actual"])) if actual == [r["actual"][i] for r in rows]]
    _require(len(columns) == 1)
    col, = columns
    goals = {}
    for values, row in zip(args, rows, strict=True):
        expected = row["expected"][col]
        _require(leaf.match[1] != "boolean" or expected in (0, 1))
        _require(goals.setdefault(tuple(values.values()), expected) == expected)
    return leaf.match, leaf.end, tokens, args, col


def origins(source):
    """Map a leaf parameter to its earlier names only for direct forwarding."""
    return _origins(_chain(source, minimum=1))


def _origins(chain):
    aliases = {}
    for (_, delegate), (callee, _) in zip(chain, chain[1:]):
        aliases = {
            key: [*aliases.get(tokens[0], []), tokens[0]]
            for key, tokens in zip(callee.keys, delegate[1], strict=True)
            if len(tokens) == 1 and _identifier(tokens[0])
        }
    return aliases
