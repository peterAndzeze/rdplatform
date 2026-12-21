"""Reconcile measured Spring interface dispatch with the frozen Java source graph."""
from dataclasses import dataclass
import re

from . import bean_repair as bean, spring_repair as spring
from .network_patch import _require, editable_path, valid_callers
from .source_repair import _identifier, _tokens

_NAME = spring._NAME
_OVERRIDE = re.compile(r"@Override\s+", re.ASCII)
_IMPORT = re.compile(rf"import\s+({_NAME}(?:\.{_NAME})+)\s*;\s*", re.ASCII)
_INTERFACE = re.compile(
    rf"public\s+interface\s+({_NAME})\s*{{\s*(?:public\s+)?(boolean|int)\s+"
    rf"({_NAME})\s*\(([^(){{}}]{{1,512}})\)\s*;\s*}}\s*\Z", re.ASCII
)
_SERVICE = re.compile(
    rf"(?:@Primary\s+@Service|@Service(?:\s+@Primary)?)\s+public\s+(?:final\s+)?"
    rf"class\s+({_NAME})(?:\s+implements\s+({_NAME}))?\s*\{{\s*", re.ASCII
)
_QUALIFIER = re.compile(rf'@Qualifier\(\s*"({_NAME})"\s*\)\s*', re.ASCII)
_SPRING = {
    "Primary": "org.springframework.context.annotation.Primary",
    "Service": "org.springframework.stereotype.Service",
    "Qualifier": "org.springframework.beans.factory.annotation.Qualifier",
}


@dataclass(frozen=True)
class _Unit:
    name: str
    imports: dict
    header: re.Match

    def dependency(self, short):
        return self.imports.get(short, self.name.rpartition(".")[0] + "." + short)

    def check_imports(self, names):
        _require(self.imports.keys() <= names and names & _SPRING.keys() <= self.imports.keys())
        _require(all(self.imports[k] == _SPRING[k] for k in names if k in _SPRING))


def _parse(source):
    package = bean._PACKAGE.match(source)
    _require(package and all(map(_identifier, package[1].split("."))))
    imports, pos = {}, package.end()
    while pos < len(source) and source[pos] in " \t\r\n":
        pos += 1
    while match := _IMPORT.match(source, pos):
        parts = match[1].split(".")
        _require(all(map(_identifier, parts)) and parts[-1] not in imports)
        imports[parts[-1]] = match[1]
        pos = match.end()
    header = _INTERFACE.match(source, pos) or _SERVICE.match(source, pos)
    _require(header and _identifier(header[1]) and header[1] not in imports and header[1] not in _SPRING)
    return _Unit(package[1] + "." + header[1], imports, header)


def _signature(unit):
    header = unit.header
    _require(not unit.imports and _identifier(header[3]))
    names = set()
    for arg in header[4].split(","):
        pair = arg.split()
        _require(len(pair) == 2 and pair[0] == "int" and _identifier(pair[1]) and pair[1] not in names)
        names.add(pair[1])
    _require(len(names) <= 16)
    return header[2], header[3], len(names)


def _implementation(unit, source):
    header = unit.header
    _require(header.re is _SERVICE and header[2] and _identifier(header[2]) and header[2] not in _SPRING)
    primary = "@Primary" in header[0]
    unit.check_imports({"Service", header[2]} | ({"Primary"} if primary else set()))
    start = header.end()
    if marker := _OVERRIDE.match(source, start):
        start = marker.end()
    chain = spring._method_chain(source, start)
    _tokens(chain[-1][0].body)
    return unit.dependency(header[2]), primary, chain


def origins(source):
    return spring._origins(_implementation(_parse(source), source)[2])


def _caller(unit, source):
    header = unit.header
    _require(re.search(r"\bfinal\s+class\b", header[0]) and "@Primary" not in header[0])
    # Allow a qualifier exclusively on the single constructor argument. Keep offsets intact.
    qualifier = _QUALIFIER.search(source, header.end())
    if qualifier:
        _require(re.search(rf"\bpublic\s+{header[1]}\s*\(\s*\Z", source[header.end():qualifier.start()], re.ASCII))
        source = source[:qualifier.start()] + " " * len(qualifier[0]) + source[qualifier.end():]
    hop = bean._caller(source, header)
    _require(hop.target not in _SPRING)
    unit.check_imports({"Service", hop.target} | ({"Qualifier"} if qualifier else set()))
    return unit.dependency(hop.target), hop, qualifier[1] if qualifier else None


def _dispatch(target, route, implementations, interfaces, owners, classes):
    """Neither an observed proxy type nor a static selector suffices on its own."""
    api, primary, chain = implementations[target]
    _require(api in interfaces and api in owners)
    caller, _, qualifier = owners[api]
    alternatives = sorted(name for name, (kind, _, _) in implementations.items() if kind == api and name != target)
    _require(alternatives and isinstance(route, dict) and route.get("proxy") in ("jdk", "direct", "spring-cglib"))
    signature = interfaces.pop(api)
    _require(route == dict(caller=caller, interface=api, method=signature[1], target=target,
                           proxy=route["proxy"], alternatives=alternatives))
    if route["proxy"] == "spring-cglib":
        _require(not re.search(r"\bfinal\s+class\b", classes[target].header[0]))
    for name in [target, *alternatives]:
        method = implementations[name][2][0][0]
        _require((method.match[1], method.match[2], len(method.keys)) == signature)
    _require(sum(implementations[name][1] for name in [target, *alternatives]) <= 1)
    short = classes[target].header[1]
    bean_name = short if short[:2].isupper() and len(short) > 1 else short[0].lower() + short[1:]
    _require(qualifier == bean_name if qualifier else primary)
    return api, chain.copy()


def resolve(files, inputs, rows, callers, routes):
    """One unshared service path per output, reaching the attested implementation."""
    _require(isinstance(files, dict) and isinstance(callers, dict) and 2 <= len(files) <= 10)
    _require(isinstance(routes, dict) and routes.keys() == files.keys())
    for group in (files, callers):
        _require(all(editable_path(path) and isinstance(text, str) for path, text in group.items()))
        _require(sum(len(text.encode()) for text in group.values()) <= 8192)
    _require(valid_callers(sorted(callers), files))
    roots, names = set(), set()
    targets, classes, owners, interfaces, implementations = {}, {}, {}, {}, {}
    for path, source in {**files, **callers}.items():
        unit = _parse(source)
        key = unit.header[1].lower()
        suffix = unit.name.replace(".", "/") + ".java"
        _require(key not in names and (path == suffix or path.endswith("/" + suffix)))
        names.add(key)
        roots.add(path[:-len(suffix)])
        classes[unit.name] = unit
        if unit.header.re is _INTERFACE:
            _require(path in callers)
            interfaces[unit.name] = _signature(unit)
        elif unit.header[2]:
            implementations[unit.name] = _implementation(unit, source)
            if path in files:
                targets[path] = unit.name
        else:
            _require(path in callers)
            dependency, hop, qualifier = _caller(unit, source)
            _require(dependency not in owners)
            owners[dependency] = (unit.name, hop, qualifier)
    _require(len(roots) == 1 and targets.keys() == files.keys())
    _require({impl[0] for impl in implementations.values()} == interfaces.keys())
    result = {}
    for path, target in targets.items():
        api, chain = _dispatch(target, routes[path], implementations, interfaces, owners, classes)
        labels = [target + "." + m.match[2] for m, _ in chain]
        current = api
        while current in owners:
            _require(len(chain) < 8)
            name, hop, qualifier = owners.pop(current)
            _require(not qualifier or current == api)
            chain.insert(0, bean._connect(hop, chain[0][0]))
            labels.insert(0, name + "." + hop.entry.match[2])
            current = name
        result[path] = spring._replay(chain, inputs, rows), labels
    _require(not interfaces and not owners and len({site[-1] for site, _ in result.values()}) == len(files))
    return result
