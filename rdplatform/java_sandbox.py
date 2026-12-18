"""Run a reviewed transaction policy in a disposable, loopback-only Java/H2 lab."""

from hashlib import sha256
from itertools import product
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID

from .domain import PlatformError
from .git_workspace import SLUG


PROFILE = "java-transaction/v1"
FAULTS = ("timeout_before", "timeout_after", "duplicate", "rollback")
_H2 = "b9d8f19358ada82a4f6eb5b174c6cfe320a375b5a9cb5a4fe456d623e6e55497"
_PROBE = Path(__file__).with_name("TransactionProbe.java").read_bytes()
SCRIPT = sha256(_PROBE + bytes.fromhex(_H2) + Path(__file__).read_bytes()).hexdigest()


def render(*, retry, stable, deduplicate, atomic):
    """The 16 possible method bodies are the entire repository execution boundary."""
    if any(type(flag) is not bool for flag in (retry, stable, deduplicate, atomic)):
        raise PlatformError("Java 事务策略必须为布尔值", 400)
    steps = ["tx.commit();", "publish(request);"]
    if not atomic:
        steps.reverse()
    return f"""public final class Effect implements TransactionProbe.Handler {{
    public void apply(TransactionProbe.Request request) throws Exception {{
        try (var tx = request.begin()) {{
            if (!tx.reserve(request.{"businessKey" if deduplicate else "deliveryKey"}())) return;
            {steps[0]}
            {steps[1]}
            tx.confirm();
        }}
    }}

    private void publish(TransactionProbe.Request request) throws Exception {{
        for (int attempt = 1; ; attempt++) {{
            try {{
                request.post(request.{"businessKey()" if stable else "attemptKey(attempt)"});
                return;
            }} catch (java.net.SocketTimeoutException timeout) {{
                if (attempt >= {2 if retry else 1}) throw timeout;
            }}
        }}
    }}
}}
"""


def parse(source):
    for flags in product((False, True), repeat=4):
        policy = dict(zip(("retry", "stable", "deduplicate", "atomic"), flags))
        if source == render(**policy):
            return policy
    raise PlatformError("Effect.java 超出受管事务接口范围，拒绝编译或执行。", 400)


def _jar():
    default = Path.home() / ".m2/repository/com/h2database/h2/2.2.224/h2-2.2.224.jar"
    path = Path(os.getenv("AI_RD_H2_JAR") or default)
    try:
        if path.is_absolute() and path.is_file() and path.stat().st_size < 4_000_000:
            data = path.read_bytes()
            if sha256(data).hexdigest() == _H2:
                return data
    except OSError:
        pass
    return None


def available():
    from .rule_java import java_command
    return bool(java_command() and _jar())


_COUNTS = ("local_count", "external_count", "local_total", "external_total", "attempts",
           "rolled_back", "timed_out", "control_passed", "intermediate_local", "intermediate_external",
           "requests", "acknowledged")
_FLAGS = ("rolled_back", "timed_out", "control_passed")


def _valid(row):
    return (isinstance(row, dict) and isinstance(row.get("id"), str) and 0 < len(row["id"]) <= 80
            and isinstance(row.get("repo"), str) and SLUG.fullmatch(row["repo"])
            and row.get("function") == "apply" and row.get("fault") in FAULTS
            and type(row.get("expected")) is int and 1 <= row["expected"] <= 10**12
            and row.get("args") == [row["fault"], row["expected"]] and type(row["args"][1]) is int)


def _result(case, e):
    """Recompute the verdict from independently queried SQL and transport counters."""
    n = case["expected"]
    fault = case["fault"]
    timeout = fault.startswith("timeout")
    duplicate = fault == "duplicate"
    local, remote, attempts = e["local_count"], e["external_count"], e["attempts"]
    mid_local, mid_remote = e["intermediate_local"], e["intermediate_external"]
    operation = e["operation_id"]
    if (not isinstance(operation, str) or str(UUID(operation, version=4)) != operation
            or set(e) != {*_COUNTS, "operation_id"}
            or any(type(e[k]) is not (bool if k in _FLAGS else int) for k in _COUNTS)
            or e["timed_out"] != timeout or e["rolled_back"] != (fault == "rollback")
            or e["requests"] != (1 if timeout else 2)
            or local not in (0, 1, 2) or remote not in (0, 1, 2) or attempts not in (1, 2)
            or mid_local not in (0, 1) or mid_remote not in (0, 1)
            or e["local_total"] != n * local or e["external_total"] != n * remote
            or e["acknowledged"] != (0 if timeout and attempts == 1 else local)):
        raise ValueError("inconsistent probe counters")
    problem = ""
    if timeout:
        after = fault == "timeout_after"
        if (mid_remote != int(after) or local != (1 if attempts == 2 else mid_local)
                or not (int(after) if attempts == 1 else 1) <= remote <= int(after) + attempts - 1):
            raise ValueError("timeout not observed")
        if attempts == 1:
            problem = "调用超时，未重试"
        elif remote > 1:
            problem = "超时重试使用不同业务键"
        elif mid_local == 0:
            problem = "本地事务提交前已调用外部接口"
    elif duplicate:
        if mid_local or mid_remote or not 1 <= remote <= local == attempts:
            raise ValueError("invalid replay counts")
        if local != 1:
            problem = "同一请求重复入账"
    else:
        if mid_local or attempts != 1 + mid_remote or local != 1 or not 1 <= remote <= attempts:
            raise ValueError("invalid rollback counts")
        if mid_remote:
            problem = "事务回滚前已调用外部接口"
    if not e["control_passed"]:
        problem = "另一业务键对照失败"
    message = problem or "事务验收通过"
    return dict(id=case["id"], repo=case["repo"], passed=not problem, evidence=e,
                detail=f"Effect.java · {message} · 本地 {local} 笔，外部 {remote} 笔")


def validate_evidence(case, result):
    try:
        return bool(_valid(case) and type(result["passed"]) is bool
                    and result == _result(case, result["evidence"]))
    except (KeyError, TypeError, ValueError):
        return False


def _run(root, rows, driver, h2):
    slots = {}
    request = []
    with TemporaryDirectory(prefix="rd-transaction-") as dirname:
        work = Path(dirname)
        for row in rows:
            repo = row["repo"]
            if repo not in slots:
                path = Path(root) / repo / "Effect.java"
                if (path.parent.is_symlink() or path.is_symlink() or not path.is_file()
                        or path.stat().st_size > 4096):
                    raise PlatformError("缺少授权范围内的 Java 事务实现。")
                source = path.read_bytes().decode("ascii")
                policy = parse(source)
                slot = slots[repo] = len(slots)
                dst = work / f"repo{slot}"
                dst.mkdir()
                # Only strict, byte-identical templates are accepted. No repository
                # source path, classpath, processor, build script or resource is used.
                (dst / "Effect.java").write_bytes(render(**policy).encode("ascii"))
            request.append(f"{slots[repo]} {row['fault']} {row['expected']}\n")
        (work / "TransactionProbe.java").write_bytes(_PROBE)
        (work / "h2.jar").write_bytes(h2)
        env = {"HOME": dirname, "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"}
        options = ["-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2", "-XX:-UsePerfData",
                   "-Xmx256m", "-Djava.io.tmpdir=" + dirname, "-Duser.home=" + dirname]
        subprocess.run([str(Path(driver).with_name("javac")), *["-J" + opt for opt in options],
                        "-proc:none", "--release", "17", "-d", "driver", "TransactionProbe.java"],
                       cwd=work, env=env, timeout=20, check=True, capture_output=True)
        result = subprocess.run([driver, *options, "-cp", "driver:h2.jar", "TransactionProbe"],
                                input="".join(request).encode("ascii"), env=env, cwd=work,
                                capture_output=True, check=True, timeout=35)
        return result.stdout.decode("ascii")


def execute(tracked, root, plan):
    from .rule_java import java_command
    rows = plan.get("cases")
    if (plan.get("profile") != PROFILE or plan.get("script_sha256") != SCRIPT or plan.get("blocked") != ""
            or not isinstance(rows, list) or not 1 <= len(rows) <= 32 or not all(_valid(row) for row in rows)
            or len({r["id"] for r in rows}) != len(rows)
            or len({(r["repo"], r["fault"]) for r in rows}) != len(rows)):
        raise PlatformError("请核对 Java 事务验收方案、脚本指纹和金额。")
    driver, h2 = java_command(), _jar()
    if not driver or not h2:
        raise PlatformError("Java 事务验收需要本机 JDK 17+ 和指纹核对通过的 H2 2.2.224。")
    try:
        raw = _run(root, rows, driver, h2)
        results = []
        for index, (case, line) in enumerate(zip(rows, raw.splitlines(), strict=True)):
            token, operation, *values = line.split()
            if token != str(index):
                raise ValueError
            evidence = dict(zip(_COUNTS, map(int, values), strict=True))
            evidence["operation_id"] = operation
            for key in _FLAGS:
                if evidence[key] not in (0, 1):
                    raise ValueError
                evidence[key] = bool(evidence[key])
            results.append(_result(case, evidence))
        return dict(results=results)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise PlatformError("Java 事务沙箱运行失败或回执不完整，未判定通过。") from None
