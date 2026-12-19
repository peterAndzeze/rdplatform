"""Measure a frozen four-service submission using only known lab Java files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
import re
import secrets
import select
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from rdplatform import rule_java
from tests.project_probe_live import _blob

CONCURRENCY = 32
BATCHES = 8
COPIES = 8


def _stop(process):
    if process.poll() is None:
        process.kill()
    process.wait(timeout=8)
    process.stdout.close()


@contextmanager
def _services(files, driver):
    assert driver in ('NetworkOrders', 'MultiOrders')
    java = Path(rule_java.java_command())
    secret = secrets.token_hex(32)
    with TemporaryDirectory() as folder, ExitStack() as stack:
        for name,text in files.items():
            (Path(folder)/name).write_text(text, encoding="utf-8")
        cfg = dict(cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.DEVNULL, text=True,
                   env={"HOME":folder, "PATH":"/usr/bin:/bin", "LANG":"en_US.UTF-8", "RPC_SESSION":secret})
        rpc = Path(__file__).with_name("NetworkRpc.java")
        subprocess.run([java.with_name("javac"), "-proc:none", "-d", ".", *files, rpc, rpc.with_name(driver+".java")],
                       timeout=40, check=True, **cfg)
        ports = []
        for repo in ("orders", "stock", "settlement", "reminders"):
            child = subprocess.Popen([java, "-Xmx48m", "-XX:ActiveProcessorCount=2", "-cp", ".",
                                      driver, repo], **cfg)
            stack.callback(_stop, child)
            if not select.select([child.stdout], [], [], 15)[0]:
                raise TimeoutError("service startup")
            port = child.stdout.readline().strip()
            if not re.fullmatch(r"[1-9][0-9]{0,4}", port):
                raise RuntimeError("no loopback service port")
            ports.append(int(port))

        def call(index, request):
            with socket.create_connection(("127.0.0.1", ports[index]), timeout=12) as stream:
                stream.sendall(f"{secret} {request}\n".encode("ascii"))
                with stream.makefile("rb") as reply:
                    return reply.readline(256).decode("ascii").strip()

        yield call


def _exercise(call, cases, multi):
    keys = [[secrets.token_hex(16) for _ in cases] for _ in range(BATCHES)]
    assert len({key for batch in keys for key in batch}) == BATCHES * len(cases)

    def invoke(trial):
        key, row, serial = trial
        items = []
        for idx in range(4):
            upstream = [result[0] for result in items]
            if multi and idx == 3:
                upstream = [v for item in items for v in item]
            if idx == 2:
                upstream = upstream[:1]
            payload = ",".join(map(str, row["inputs"] + (upstream+[0]*5)[:5 if multi else 3]))
            if serial == 0:
                assert call(idx, f"{key} {payload} drop") == ""
            response = call(idx, f"{key} {payload} normal")
            items.append([int(v) for v in response.split(",")])
        return key, items

    observations = {}
    vectors = {key:case["inputs"] for batch in keys for key,case in zip(batch,cases,strict=True)}
    jobs = [(key,row,n) for batch in keys for key,row in zip(batch, cases, strict=True)
            for n in range(COPIES)]
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        for key,actual in pool.map(invoke, jobs):
            assert observations.setdefault(key, actual) == actual
    assert len(observations) == len(keys)*len(cases)
    distinct = len(observations)
    answers = [observations[key] for key in keys[0]]
    for batch in keys[1:]:
        assert answers == [observations[key] for key in batch]
    stats = []
    for index in range(4):
        # A duplicate business identifier must never accept a changed quantity.
        assert call(index, f"{keys[0][0]} 1,3,1,1,1,1,1,1 normal") == "conflict"
        count, runs, seen, dropped, conflicts, units, amount = map(int, call(index, "stats").split(","))
        assert count == runs == distinct and seen == distinct*(COPIES+1)+1
        assert dropped == distinct and conflicts == 1
        expected_units = 0 if index == 2 else sum(row[index][0] for row in observations.values())
        expected_amount = sum(row[index][-1] for row in observations.values()) if index >= 2 else 0
        if multi:
            effects = [multi_effect(row, vectors[key], index) for key,row in observations.items()]
            expected_units,expected_amount = map(sum,zip(*effects))
        assert (units,amount) == (expected_units,expected_amount)
        stats.append(dict(keys=count, executions=runs, attempts=seen, lost_ack=dropped, conflicts=conflicts,
                          units=units, amount=amount))
    return keys[0], answers, stats


def multi_effect(row, inputs, index):
    count,total = inputs[2],inputs[4]
    (accepted,), (release,remaining), (refund,value), (planned,quote) = row
    if index==0:
        return accepted,0
    if index==1:
        return release*count,0
    if index==2:
        return 0,refund*value
    ready = accepted and release and refund and remaining==total-count and quote==value
    return (planned if ready else 0),quote


def measure(ticket, root, projects, records, *, repos, sources, initial, corrected, frozen, driver):
    """Read the ticket and Git objects. The RPC client never sends expected answers."""
    started = monotonic()
    cases = ticket["cases"]
    assert cases == [dict(id=c["id"], inputs=c["inputs"]) for c in frozen]
    assert [n["project"] for n in ticket["nodes"]] == projects
    files = {}
    for i,node in enumerate(ticket["nodes"]):
        repo = repos[i]
        assert list(node["commits"]) == [repo]
        group = {p:_blob(root/repo, node["commits"][repo], p) for p in sources[i]}
        if group != initial[i] and group != corrected.get(i):
            raise ValueError("unknown Git source for local JVM verification")
        files.update(group)
    with _services(files, driver) as call:
        keys, rows, counters = _exercise(call, cases, driver=="MultiOrders")
    values = [dict(id=case["id"], inputs=case["inputs"], actual=row, nonce=ticket["nonce"], trace=key)
              for case,row,key in zip(cases, rows, keys, strict=True)]
    hashes = {k:sha256(v.encode()).hexdigest() for k,v in files.items()}
    records.append(dict(ticket=ticket, values=values, counters=dict(zip(repos, counters, strict=True)), hashes=hashes,
                        concurrency=CONCURRENCY, elapsed_ms=round((monotonic()-started)*1000, 3)))
    return values
