"""Constrained source editing. The model supplies the target method and Java code, never a file path."""
import json
import re

from . import development, model_transport, models, project_probe
from .domain import PlatformError
from .network_patch import BEAN_MODES, FEEDBACK_MODES, _integer, _require, _samples


def _diagnosis(source, site, rows):
    match, end, tokens, args, col = site
    bad = [i for i, r in enumerate(rows) if r["actual"][col] != r["expected"][col]]
    target = dict(method=match[2], returns=match[1], parameters=list(args[0]))
    if match[1] == "int":
        # Keep the small model from copying the defective calculation. The
        # original and all control rows remain bound to the local verifier.
        target["examples"] = [f"{args[i]} => {rows[i]['expected'][col]}" for i in bad[:3]]
        return target
    target["original"] = source[match.end():end].strip()
    want = {rows[i]["expected"][col] for i in bad}
    expected = bool(rows[bad[0]]["expected"][col])
    target["fail"] = f"{args[bad[0]]} should return {expected}"
    ties, preserved = [], []
    for a, op, b in zip(tokens, tokens[1:], tokens[2:]):
        if op not in ("<", ">", "<=", ">=") or a not in args[0]:
            continue
        if b in args[0] and len(want) == 1 and all(args[i][a] == args[i][b] for i in bad):
            ties.append(f"{a} {op} {b} 在所有失败样本中两边相等，此时方法期望 {expected}")
        # A passing inclusive boundary is useful counterevidence when
        # fixing a different comparison in the same method.
        if b == "0" and op in (">=", "<=") and any(
            args[i][a] == 0 and row["actual"][col] == row["expected"][col]
            for i, row in enumerate(rows)
        ):
            preserved.append(f"{a} {op} {b}")
    return dict(target, failed_boundary=ties, preserve=preserved)


def _request(model, failure, files, sites=None):
    sites = sites or _sites(files, failure)
    payload = dict(business_rule=failure["business_rule"], skill=failure["skill"],
                   files={p: _diagnosis(files[p], s, failure["examples"]) for p, s in sites.items()})
    return _schema_request(model, payload)


def _schema_request(model, payload):
    files = payload["files"]
    edit = dict(type="object", additionalProperties=False, required=["method", "body"],
                properties=dict(method=dict(type="string"), body=dict(type="string")))
    schema = dict(type="object", additionalProperties=False, required=sorted(files),
                  properties={path: edit for path in sorted(files)})
    prompt = (
        "你是Java程序员。根据业务描述修复各文件内指定方法。对原错误布尔逻辑修复失败的边界条件。"
        "如果相等时应为false，则排除等号！其余条件保留。整数按业务规则重写。"
        "method填方法名，body仅填Java方法体，不含外层花括号，不能包含方法签名或注释。"
    )
    return dict(model=model["model"], temperature=0, max_tokens=950,
                messages=[dict(role="system", content=prompt),
                          dict(role="user", content=json.dumps(payload, ensure_ascii=False))],
                response_format=dict(type="json_schema",
                                     json_schema=dict(name="source_edits", schema=schema, strict=True)))

# Deliberately small Java subset. Parse both the original and returned bodies
# before applying edits. Never execute source or build a list of possible fixes.
_HEADER = re.compile(
    r"\bstatic\s+(boolean|int)\s+([A-Za-z_]\w*)\s*\(([^(){}]{1,512})\)\s*\{", re.ASCII
)
_TOKEN = re.compile(r"[a-zA-Z_]\w*|0|[1-9][0-9]*|<=|>=|==|!=|&&|\|\||[!<>=+*?:;(){}-]", re.ASCII)
_PRECEDENCE = {"||": 1, "&&": 2, "==": 3, "!=": 3, ">": 4, "<": 4, ">=": 4, "<=": 4,
               "+": 5, "-": 5, "*": 6}
_RESERVED = set(("abstract assert boolean break byte case catch char class const continue default do double "
                 "else enum extends final finally float for goto if implements import instanceof int interface "
                 "long native new package private protected public return short static strictfp super switch "
                 "synchronized this throw throws transient try void volatile while true false null _").split())


def _identifier(word):
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", word)) and word not in _RESERVED


def _tokens(text):
    tokens = _TOKEN.findall(text)
    _require(0 < len(tokens) <= 224 and len(text) <= 2048)
    _require("".join(tokens) == re.sub(r"[ \n\r\t]", "", text) and "++" not in text and "--" not in text)
    return tokens


def _combine(op, a, b, active):
    if op in {"&&", "||"}:
        _require(type(a) is type(b) is bool)
        return (a and b) if op == "&&" else (a or b)
    if op in {"==", "!="}:
        _require(type(a) is type(b))
        return (a == b) if op == "==" else (a != b)
    _require(_integer(a) and _integer(b))
    if op in {"<", ">", "<=", ">="}:
        return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    result = {"+": a + b, "-": a - b, "*": a * b}[op]
    _require(not active or _integer(result))
    return result if active else 0


class _Body:
    """Type check all paths on each row. Respect Java short-circuit evaluation."""

    def __init__(self, tokens, arguments):
        self.tokens, self.values, self.i = tokens, arguments.copy(), 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else ""

    def take(self, required=None):
        token = self.peek()
        _require(token and (required is None or token == required))
        self.i += 1
        return token

    def expr(self, active, precedence=0, depth=0):
        _require(depth < 32)
        word = self.take()
        if word == "(":
            value = self.expr(active, 0, depth + 1)
            self.take(")")
        elif word == "!":
            value = self.expr(active, 7, depth + 1)
            _require(type(value) is bool)
            value = not value
        elif word in ("true", "false"):
            value = word == "true"
        elif word.isdigit():
            _require(len(word) <= 10 and _integer(int(word)))
            value = int(word)
        else:
            _require(word in self.values)
            value = self.values[word]
        while _PRECEDENCE.get(self.peek(), -1) >= precedence:
            op = self.take()
            use = active and not ((op == "&&" and not value) or (op == "||" and value))
            rhs = self.expr(use, _PRECEDENCE[op] + 1, depth + 1)
            value = _combine(op, value, rhs, active)
        if not precedence and self.peek() == "?":
            _require(type(value) is bool)
            self.take()
            yes = self.expr(active and value, 0, depth + 1)
            self.take(":")
            no = self.expr(active and not value, 0, depth + 1)
            _require(type(yes) is type(no))
            value = yes if value else no
        return value

    def run(self, kind):
        result = None
        while self.peek() != "return":
            op = self.take()
            if op == "if":
                self.take("(")
                cond = self.expr(result is None)
                _require(type(cond) is bool)
                self.take(")")
                braces = self.peek() == "{"
                if braces:
                    self.take()
                early = self.returned(kind, result is None and cond)
                if braces:
                    self.take("}")
                if result is None and cond:
                    result = early
            else:
                _require(op in ("int", "boolean"))
                name = self.take()
                _require(_identifier(name) and name not in self.values)
                self.take("=")
                value = self.expr(result is None)
                _require(type(value) is (int if op == "int" else bool))
                self.values[name] = value
                self.take(";")
        last = self.returned(kind, result is None)
        _require(not self.peek())
        return last if result is None else result

    def returned(self, kind, active):
        self.take("return")
        value = self.expr(active)
        self.take(";")
        _require(type(value) is (int if kind == "int" else bool))
        return int(value)


def _end(source, start):
    level = 1
    for i in range(start, len(source)):
        if source[i] == "{":
            level += 1
        if source[i] == "}":
            level -= 1
            if not level:
                return i
    _require(False)


def _locate(source, inputs, rows):
    _require(not any(c in source for c in ('"', "'", "\\", "//", "/*", "*/")))
    locations = []
    methods = set()
    for match in _HEADER.finditer(source):
        kind, name, params = match.groups()
        _require(_identifier(name) and name not in methods)
        methods.add(name)
        keys = []
        for param in params.split(","):
            parts = param.split()
            _require(len(parts) == 2 and parts[0] == "int" and _identifier(parts[1]) and parts[1] not in keys)
            keys.append(parts[1])
        if not set(keys) <= inputs[0].keys():
            continue
        end = _end(source, match.end())
        tokens = _tokens(source[match.end():end])
        args = [{k: row[k] for k in keys} for row in inputs]
        values = [_Body(tokens, row).run(kind) for row in args]
        for col in range(len(rows[0]["actual"])):
            if values == [row["actual"][col] for row in rows]:
                locations.append((match, end, tokens, args, col))
    _require(len(locations) == 1)
    return locations[0]


def _resolve_beans(files, inputs, failure):
    args = files, inputs, failure["examples"], failure["bean_callers"]
    if failure["repair_mode"] == "proxy":
        from . import proxy_repair
        return proxy_repair.resolve(*args, failure["routes"])
    from . import bean_repair
    return bean_repair.resolve(*args)


def _sites(files, failure):
    inputs = _samples(failure)
    _require(sorted(files) == failure["paths"] and sum(len(s.encode()) for s in files.values()) <= 8192)
    locate = _locate
    if failure.get("repair_mode") == "spring":
        from .spring_repair import locate
    if failure.get("repair_mode") in BEAN_MODES:
        resolved = _resolve_beans(files, inputs, failure)
        _require(resolved.keys() == files.keys())
        sites = {p: resolved[p][0] for p in sorted(files)}
    else:
        sites = {p: locate(files[p], inputs, failure["examples"]) for p in sorted(files)}
    _require(len({site[-1] for site in sites.values()}) == len(sites))
    return sites


def _validated_edit(source, site, answer, examples):
    match, end, original, args, col = site
    _require(isinstance(answer, dict) and set(answer) == {"method", "body"} and answer["method"] == match[2])
    raw = answer["body"]
    _require(isinstance(raw, str) and 0 < len(raw) <= 2048)
    body = raw.strip(" \t\r\n")
    tokens = _tokens(body)
    _require(tokens != original)
    # Prevent fitting the observed examples with new magic numbers.
    _require(all(not token.isdigit() or token == "0" or token in original for token in tokens))
    for row, values in zip(examples, args, strict=True):
        _require(_Body(tokens, values).run(match[1]) == row["expected"][col])
    start = match.end()
    indentation = re.match(r"[ \t]*", source[source.rfind("\n", 0, start) + 1:])[0]
    updated = source[:start] + "\n" + indentation + "    " + body + "\n" + indentation + source[end:]
    return updated, dict(method=match[2], start_line=1 + source.count("\n", 0, match.start()),
                         end_line=1 + source.count("\n", 0, end))


def propose(model, failure, files, authorize):
    if not (models.is_local(model) and model.get("runtime") == "managed-qwen"
            and model.get("id") == models.QWEN_ID and model.get("model") == models.QWEN_MODEL
            and callable(authorize)):
        raise PlatformError("源码返修仅允许受管本机 Qwen", 403)
    rule = failure["business_rule"]
    _require(isinstance(rule, str) and 0 < len(rule.strip()) <= 1200)
    sites = _sites(files, failure)
    if "repair_mode" in failure:
        _require(failure["repair_mode"] in FEEDBACK_MODES)
        from . import repair_feedback
        return repair_feedback.propose(model, failure, files, authorize, sites)
    body = _request(model, failure, files, sites)
    reply = model_transport.chat(model, body, authorize=authorize, timeout=125)
    _, receipt = development._local_repair_response(reply)
    try:
        answers = json.loads(reply["choices"][0]["message"]["content"], object_pairs_hook=project_probe._unique)
    except (ValueError, PlatformError) as error:
        raise development.RepairPatchError("源码提案的响应格式有误", model_receipt=receipt) from error
    return _assemble(failure, files, sites, answers, receipt)


def _assemble(failure, files, sites, answers, receipt):
    try:
        _require(isinstance(answers, dict) and answers.keys() == sites.keys())
        edits, spans = [], []
        if failure.get("repair_mode") in BEAN_MODES:
            resolved = _resolve_beans(files, _samples(failure), failure)
        for path, site in sites.items():
            updated, details = _validated_edit(files[path], site, answers[path], failure["examples"])
            edits.append(dict(path=path, old=files[path], new=updated))
            if failure.get("repair_mode") == "spring":
                from .spring_repair import call_chain
                details["chain"] = call_chain(files[path])
            elif failure.get("repair_mode") in BEAN_MODES:
                details["chain"] = resolved[path][1]
                if failure["repair_mode"] == "proxy":
                    details["route"] = failure["routes"][path]
            spans.append(dict(path=path, **details))
    except (PlatformError, ValueError) as error:
        raise development.RepairPatchError("源码提案的方法、语法或回放结果不符合授权回执，已停止整仓返修",
                                           model_receipt=receipt) from error
    return {"edits": edits}, dict(receipt, source_edits=spans)
