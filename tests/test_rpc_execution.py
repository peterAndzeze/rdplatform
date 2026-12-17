"""Run the two built-in Java fixtures only. No checkout, build scripts or third-party dependencies."""
import hashlib
from pathlib import Path
import re
import secrets
import select
import subprocess
import tempfile
import unittest

from rdplatform import rule_java, rule_runtime


GATE = """final class Store {
    public static int cancel() {
        return Orders.refundDays();
    }
    public static int send(Channel channel) throws Exception {
        return channel.exchange();
    }
}
interface Channel { int exchange() throws Exception; }
"""
ORDERS = """final class Orders {
    static int refundDays() {
        return 7;
    }
    static int receive(Policy policy) {
        return policy.refundDays();
    }
}
interface Policy { int refundDays(); }
final class LiveRule implements Policy {
    public int refundDays() {
        return 14;
    }
}
"""


def execute(files):
    java = Path(rule_java.java_command())
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for item in files:
            (root / item["path"]).write_text(item["source"], encoding="utf-8")
        driver = Path(__file__).with_name("RpcExample.java")
        config = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      text=True, env={"HOME": folder, "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"})
        subprocess.run([java.with_name("javac"), "-proc:none", "-g", "-d", ".", "Store.java", "Orders.java", driver],
                       check=True, timeout=30, **config)
        jvm = [java, "-Xmx96m", "-XX:ActiveProcessorCount=2", "-Djava.net.preferIPv4Stack=true"]
        with subprocess.Popen([*jvm, "RpcExample"], **config) as client:
            try:
                if not select.select([client.stdout], [], [], 20)[0]:
                    raise TimeoutError("client startup")
                ready = client.stdout.readline().strip()
                if not re.fullmatch(r"127\.0\.0\.1:\d{1,5} \d{1,5}", ready):
                    raise ValueError("unexpected loopback address: " + ready)
                address, port = ready.split()
                debug = f"-agentlib:jdwp=transport=dt_socket,server=n,suspend=y,address={address},timeout=10000"
                worker = subprocess.run([*jvm, debug, "RpcExample", port], timeout=25, **config)
                output, _ = client.communicate(timeout=15)
                if client.returncode or worker.returncode:
                    raise AssertionError(output + worker.stdout)
            finally:
                if client.poll() is None:
                    client.kill()

    report = output.splitlines()
    trace, result = report.pop().split()
    chain = []
    for frame, mode in zip(report, ("entry", "rpc", "dynamic"), strict=True):
        name, method, line = frame.split()
        file, = [f for f in files if f["path"] == name]
        chain.append(dict(repo=file["repo"], commit=file["commit"], path=name, method=method, line=int(line),
                          service=file["repo"], transport=mode, span=secrets.token_hex(8),
                          parent=chain[-1]["span"] if chain else ""))
    probe = {"result": int(result)}
    return dict(trace=trace, actual=rule_runtime.observed("refund", probe), probe=probe, chain=chain)


@unittest.skipUnless(rule_java.java_command(), "requires JDK 17+")
class RpcExecution(unittest.TestCase):
    def test_virtual_method_return_overrides_correct_preview(self):
        source = ORDERS
        for expected in (14, 7):
            files = [dict(repo=repo, path=path, source=src, commit=hashlib.sha256(src.encode()).hexdigest())
                     for repo, path, src in (("store", "Store.java", GATE), ("orders", "Orders.java", source))]
            captured = execute(files)
            self.assertEqual(captured["probe"], {"result": expected})
            proof = rule_java.inspect(files, {"refund": "7"}, traces={"refund": captured})
            self.assertFalse(proof["limited"], proof)
            preview, = proof["rows"]
            actual, = proof["executed"]
            self.assertEqual((preview["method"], preview["actual"]), ("Orders.refundDays", "7"))
            self.assertEqual((actual["method"], actual["actual"]), ("LiveRule.refundDays", str(expected)))
            self.assertEqual(actual["trace"], captured["trace"])
            self.assertEqual(actual["replacement"].strip(), "return 7;")
            source = source.replace(actual["original"], actual["replacement"])
