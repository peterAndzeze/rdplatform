"""Bounded static Java evidence on an already authorized set of Git blobs."""

from base64 import b64encode
from collections import defaultdict, deque
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile

from .team_evidence import _SENSITIVE


_VALUES = {"refund": r"[1-9][0-9]{0,4}", "stock": "orderQty|cancelledQty", "coupon": "paidAt|acceptedAt"}
_ENTRIES = {"cancel", "cancelOrder", "partialCancel", "partiallyCancel", "cancelItems", "cancelPartially"}


def java_command():
    """Avoid old macOS system launchers and JREs without the compiler API."""
    homes = []
    if os.getenv("JAVA_HOME"):
        homes.append(Path(os.environ["JAVA_HOME"]))
    if sys.platform == "darwin":
        homes.extend(sorted(Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home"), reverse=True))
    binary = shutil.which("java")
    if binary:
        homes.append(Path(binary).resolve().parent.parent)
    for home in homes:
        java = home / "bin/java"
        if not home.is_absolute() or not (home / "bin/javac").is_file() or not os.access(java, os.X_OK):
            continue
        try:
            version = re.search(r'^JAVA_VERSION="(\d+)', (home / "release").read_text(), re.M)
        except OSError:
            continue
        if version and int(version[1]) >= 17:
            return str(java)
    return None


def _limited(reason, rows=None):
    return dict(rows=rows or [], limited=True, reason=reason)


def inspect(files, expected, *, traces=None, single_repo=False):
    """Only emit a decision reachable through resolved calls from an order cancellation entry point."""
    if not expected or any(k not in _VALUES or not re.fullmatch(_VALUES[k], str(v)) for k, v in expected.items()):
        return _limited("Java 规则值缺失或超出支持范围，请人工复核。")
    if not 1 <= len(files) <= 96:
        return _limited("Java 文件为空或超出单次核对上限。")
    data = bytearray()
    for item in files:
        filename = PurePosixPath(item["path"]).name
        source = item["source"].encode("utf-8")
        if not re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$]{0,149}\.java", filename):
            return _limited("Java 源文件名称不支持，请人工复核。")
        if len(source) > 192_000 or len(data) + len(source)*4//3 > 2_000_000:
            return _limited("Java 源码超出单次核对上限。")
        data.extend(filename.encode("ascii") + b"\t" + b64encode(source) + b"\n")
    java = java_command()
    if not java:
        return _limited("未找到本机 JDK 17 或更高版本，请配置 JAVA_HOME 后重试。")
    try:
        with tempfile.TemporaryDirectory(prefix="rd-java-") as root:
            # Only our own parser is launched. The inspected sources are never written to disk.
            shutil.copyfile(Path(__file__).with_name("RuleTrace.java"), Path(root) / "RuleTrace.java")
            result = subprocess.run(
                [java, "-Xmx192m", "-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2", "-XX:-UsePerfData",
                 "-Dfile.encoding=UTF-8", "-Djava.io.tmpdir=" + root, "--source", "17", "RuleTrace.java",
                 *(["runtime"] if traces else [])],
                input=bytes(data), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=root, timeout=25, env={"HOME": root, "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"})
        if result.returncode == 2:
            return _limited("Java 编译分析未通过，请核对授权仓库、缺失依赖、重载歧义及语法。")
        if result.returncode:
            return _limited("本机 JDK 静态分析失败，请核对 JDK 版本与源码规模。")
        return _trace(files, expected, result.stdout.decode("utf-8"), traces, single_repo=single_repo)
    except subprocess.TimeoutExpired:
        return _limited("本机 JDK 静态分析超时，请缩小核对范围。")
    except (OSError, KeyError, IndexError, ValueError):
        if traces:
            return _limited("运行回执与 Java 源码不一致，请核对服务版本、提交、调用方法及代码行。")
        return _limited("本机 Java 分析结果不完整，请核对 JDK 和解析器。")


def _trace(files, expected, report, traces=None, *, single_repo=False):
    local = single_repo and not traces and len({item["repo"] for item in files}) == 1
    sites, targets = defaultdict(list), defaultdict(set)
    methods, decisions = {}, {}
    calls = defaultdict(list)
    incoming = set()
    for record in report.splitlines():
        tag, *args = record.split("\t")
        if tag == "method":
            index, signature, public = args
            if signature in methods:
                return _limited("Java 方法签名不唯一，请人工复核。")
            methods[signature] = files[int(index)], public == "true"
        elif tag == "site":
            caller, callee, line, mode = args
            sites[caller, int(line)].append((callee, mode))
        elif tag == "target":
            caller, line, signature = args
            targets[caller, int(line)].add(signature)
        elif tag in {"edge", "excluded"}:
            caller, callee, line = args
            incoming.add(callee)
            if tag == "edge":
                calls[caller].append((callee, int(line)))
        elif tag == "decision":
            signature, kind, operator, line, col, actual = args
            if kind in expected and re.fullmatch(_VALUES[kind], actual):
                decisions[signature] = kind, operator, int(line), int(col), actual
        else:
            return _limited("本机 Java 分析结果无法识别。")

    # Resolve the upstream entry first, even when the delegated cancel method is also public.
    queue = deque()
    for signature, (_, public) in methods.items():
        name = signature.partition("(")[0].rsplit(".", 1)[-1]
        if public and name in _ENTRIES and signature not in incoming:
            queue.append((signature, []))
    visited, rows = set(), []
    while queue:
        signature, chain = queue.popleft()
        if signature in visited or len(chain) >= 16:
            continue
        visited.add(signature)
        item, _ = methods[signature]
        ref = dict(repo=item["repo"], path=item["path"], commit=item["commit"],
                   method=signature.partition("(")[0], anchor=signature)
        for callee, line in calls[signature]:
            if callee in methods:
                queue.append((callee, [*chain, dict(ref, line=line)]))
        if signature not in decisions or not chain:
            continue
        if not local and not any(h["repo"] != item["repo"] for h in chain):
            continue
        kind, operator, line, column, actual = decisions[signature]
        original = item["source"].replace("\r\n", "\n").replace("\r", "\n").split("\n")[line-1]
        end = column + len(actual)
        if original[column:end] != actual or _SENSITIVE.search(original) or len(original) > 500:
            continue
        replacement = original[:column] + str(expected[kind]) + original[end:]
        leaf = dict(ref, line=line)
        rows.append(dict(leaf, anchor=signature + "#" + operator, kind=kind, actual=actual,
                         original=original, replacement=replacement, chain=[*chain, leaf]))
    if set(expected) != {row["kind"] for row in rows}:
        return _limited("未找到完整的 Java 跨仓调用链或可核验的规则返回值。", rows)
    result = dict(rows=rows, limited=False, reason="")
    if traces:
        result["executed"] = _executed(traces, methods, sites, targets, decisions, expected)
    return result

def _executed(traces, methods, sites, targets, decisions, expected):
    """Join signed spans to the compiler's source positions, including virtual targets."""
    index = defaultdict(list)
    for signature, (file, _) in methods.items():
        index[file["repo"], file["commit"], file["path"], signature.partition("(")[0]].append(signature)

    rows = []
    for kind, trace in traces.items():
        chain = []
        transports = [step["transport"] for step in trace["chain"]]
        if "consume" in transports and (transports.count("consume") != 1
                                        or "dynamic" not in transports[transports.index("consume")+1:]):
            raise ValueError("missing consumer dispatch")
        for step in trace["chain"]:
            via = step["transport"]
            if chain:
                last = chain[-1]
                cross = last["service"] != step["service"]
                if via not in ({"rpc", "consume"} if cross else {"local", "dynamic"}):
                    raise ValueError("runtime transport")
                origin = last["anchor"], last["line"]
                if via == "consume":
                    # The signed channel joins two processes. Require a unique
                    # boundary invocation, not an ordinary in-tree direct call.
                    if len(sites[origin]) != 1 or sites[origin][0][0] in methods:
                        raise ValueError("publisher site")
            elif via != "entry":
                raise ValueError("missing entry")
            key = tuple(step[k] for k in ("repo","commit","path","method"))
            choices = []
            for signature in index[key]:
                decision = decisions.get(signature)
                if not sites[signature, step["line"]] and not (decision and decision[2] == step["line"]):
                    continue
                if via == "entry" and not methods[signature][1]:
                    continue
                if via == "local" and (signature, "bound") not in sites[origin]:
                    continue
                if via == "dynamic" and signature not in targets[origin]:
                    continue
                choices.append(signature)
            if len(choices) != 1 or not sites[choices[0], step["line"]] and step != trace["chain"][-1]:
                raise ValueError("runtime site")
            chain.append(dict(step, anchor=choices[0]))
        leaf = chain[-1]
        signature = leaf["anchor"]
        file = methods[signature][0]
        policy, operator, line, column, actual = decisions[signature]
        if (policy, line, actual) != (kind, leaf["line"], trace["actual"]):
            raise ValueError("runtime decision")
        original = file["source"].replace("\r\n","\n").replace("\r","\n").split("\n")[line-1]
        end = column + len(actual)
        if len(original)>500 or _SENSITIVE.search(original) or original[column:end] != actual:
            raise ValueError("runtime source")
        replacement = original[:column] + expected[kind] + original[end:]
        rows.append(dict(leaf, kind=kind, trace=trace["trace"], anchor=signature+"#"+operator,
                         original=original, actual=actual, replacement=replacement, chain=chain))
    return rows
