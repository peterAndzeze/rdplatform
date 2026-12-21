"""Bind strict, same-package @Service constructor calls to authorized Java leaves."""
from dataclasses import dataclass
import re

from . import spring_repair as spring
from .network_patch import _require, editable_path, valid_callers
from .source_repair import _identifier

_NAME = spring._NAME
_PACKAGE = re.compile(rf"\s*package\s+({_NAME}(?:\.{_NAME})*)\s*;", re.ASCII)
_INJECTION = re.compile(
    rf"private\s+final\s+({_NAME})\s+({_NAME})\s*;\s*"
    rf"public\s+({_NAME})\s*\(\s*({_NAME})\s+({_NAME})\s*\)\s*"
    rf"\{{\s*this\.({_NAME})\s*=\s*({_NAME})\s*;\s*\}}\s*", re.ASCII
)
_RETURN = re.compile(
    rf"\breturn\s+(?:this\.)?({_NAME})\.({_NAME})\s*\(([^;{{}}]+)\)\s*;\s*\Z", re.ASCII
)


@dataclass(frozen=True)
class _Hop:
    entry: spring._Method
    target: str
    call: re.Match
    field: str


def _caller(source, header):
    injected = _INJECTION.match(source, header.end())
    _require(injected and all(map(_identifier, injected.groups())))
    target, field, constructor, kind, param, assigned, value = injected.groups()
    _require(constructor == header[1] and target == kind and field == assigned and param == value)
    methods, name = spring._methods(source, injected.end())
    _require(len(methods) == 1)
    entry = methods[name]
    call = _RETURN.search(entry.body)
    _require(call and call[1] == field and field not in entry.keys)
    return _Hop(entry, target, call, field)


def _connect(hop, callee):
    _require(hop.call[2] == callee.match[2] and hop.entry.match[1] == callee.match[1])
    delegate = spring._delegate(hop.entry.body[:hop.call.start()], hop.call[3], len(callee.keys))
    # An implicit receiver must not resolve to a local variable or argument.
    _require(hop.field not in delegate[0])
    return hop.entry, delegate


def resolve(files, inputs, rows, callers):
    """Require disjoint paths, one producer per consumer and no unvisited beans."""
    _require(isinstance(files, dict) and isinstance(callers, dict) and 2 <= len(files) <= 10)
    for group in (files, callers):
        _require(all(editable_path(path) and isinstance(text, str) for path, text in group.items()))
        _require(sum(len(text.encode()) for text in group.values()) <= 8192)
    _require(valid_callers(sorted(callers), files))
    classes, leaves, hops, owners = {}, {}, {}, {}
    packages = set()
    for path, source in {**files, **callers}.items():
        package, header = _PACKAGE.match(source), spring._CLASS.match(source)
        _require(package and all(map(_identifier, package[1].split("."))))
        _require(header and _identifier(header[1]) and re.search(r"\bfinal\s+class\b", header[0], re.ASCII))
        name = header[1]
        folder, _, filename = path.rpartition("/")
        packages.add((package[1], folder))
        _require(filename == name + ".java" and name not in classes)
        classes[name] = path
        if path in files:
            leaves[name] = spring._chain(source, minimum=1)
        else:
            hop = _caller(source, header)
            _require(hop.target not in owners)
            hops[name] = hop
            owners[hop.target] = name

    # Reject both filesystem case aliases and default Spring bean-name collisions.
    _require(len({name.lower() for name in classes}) == len(classes))
    _require(len(packages) == 1 and owners.keys() <= classes.keys())
    # Traverse backwards from the fixed write list. A missing edge, cycle,
    # shared target or disconnected component must never reach model transport.
    result = {}
    for name, tail in leaves.items():
        _require(name in owners)
        chain = tail.copy()
        labels = [name + "." + method.match[2] for method, _ in tail]
        current = name
        while current in owners:
            current = owners[current]
            _require(current in hops and len(chain) < 8)
            hop = hops.pop(current)
            chain.insert(0, _connect(hop, chain[0][0]))
            labels.insert(0, current + "." + hop.entry.match[2])
        result[classes[name]] = (spring._replay(chain, inputs, rows), labels)
    _require(not hops and len({site[-1] for site, _ in result.values()}) == len(files))
    return result
