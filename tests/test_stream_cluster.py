"""Exercise Sentinel failover, transport restrictions and loss of quorum."""
from contextlib import ExitStack
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import unittest

from rdplatform.domain import PlatformError
from rdplatform.stream_inbox import _reply


SCOPE = ("a"*64, "order.cancelled", "order-workers")
BODY = dict(id="1"*32, operation="2"*32, seq=2, payload={"qty": 3})


def config(ports):
    return dict(sentinels=[["127.0.0.1", p] for p in ports[3:]],
                nodes=[["127.0.0.1", p] for p in ports[:3]], master="lab",
                password=secrets.token_hex(32), sentinel_password=secrets.token_hex(32),
                loopback=True)


class SentinelTests(unittest.TestCase):
    def test_operator_binding_rejects_plaintext_redirects_duplicate_or_missing_votes_and_empty_auth(self):
        from rdplatform.stream_cluster import SentinelStreams
        options = config(range(10000, 10006))
        a, b, c = options["sentinels"]
        for changes in ({"nodes": [["10.0.0.2", 6379], *options["nodes"][1:]]},
                        {"sentinels": [a, b, ["::1", c[1]]]},
                        {"sentinels": [a, a, b]}, {"sentinels": [a, b]},
                        {"sentinels": [a, b, options["nodes"][0]]},
                        {"sentinels": [a, b, ["localhost", c[1]]]},
                        {"nodes": [*options["nodes"][:2], [a[0], True]]},
                        {"loopback": "yes"}, {"password": ""}, {"sentinel_password": ""},
                        {"master": "bad name"}, {"replicas": 0}, {"replicas": True}):
            with self.subTest(keys=list(changes)), self.assertRaises(PlatformError):
                SentinelStreams(*SCOPE, **{**options, **changes})

    @unittest.skipUnless(os.environ.get("RD_TEST_REDIS_SERVER"), "Requires an operator-specified Redis binary")
    def test_real_sentinel_failover_preserves_pending_and_no_write_without_majority(self):
        from rdplatform.stream_cluster import SentinelStreams, ClusterUnavailable
        with Cluster() as cluster:
            client = cluster.stream(*SCOPE)
            # A brief primary restart changes run_id without changing the election epoch.
            self.assertEqual(client.primary(), cluster.primary)
            cluster.crash()
            cluster._start(cluster.primary)
            cluster.wait_replicas(2)
            cluster.wait(lambda: cluster.stream(*SCOPE).primary() == cluster.primary)
            self.assertEqual(client.primary(), cluster.primary)
            client.prepare()
            client.prepare()
            entry = client.send(BODY)
            self.assertFalse(client.acknowledged(entry, BODY))  # present but never delivered
            self.assertEqual(client.read("worker-a"), (entry, BODY))
            self.assertEqual(client.pending(), 1)
            self.assertEqual(client.primary(), cluster.primary)
            old, new = cluster.failover()
            self.assertNotEqual(old, new)
            self.assertEqual(client.primary(), new)
            self.assertEqual(client.claim("worker-b", idle_ms=0), (entry, BODY))
            self.assertFalse(client.acknowledged(entry, BODY))  # pending after failover
            self.assertTrue(client.ack(entry))
            self.assertEqual(client.pending(), 0)
            self.assertTrue(client.acknowledged(entry, BODY))
            self.assertFalse(client.acknowledged(entry, dict(BODY, id="f"*32)))
            self.assertFalse(client.acknowledged(entry, dict(BODY, payload={"qty": 3.0})))
            self.assertFalse(client.acknowledged("1-0", BODY))
            other = cluster.stream("b"*64, *SCOPE[1:])
            other.prepare()
            self.assertFalse(other.acknowledged(entry, BODY))
            with self.assertRaises(PlatformError):
                client.acknowledged("-", BODY)
            for field in ("password", "sentinel_password"):
                wrong = {**cluster.config, field: secrets.token_hex(32)}
                with self.assertRaises((ClusterUnavailable, PlatformError)) as caught:
                    SentinelStreams(*SCOPE, **wrong).primary()
                self.assertNotIn(wrong[field], str(caught.exception))
            offlist = [endpoint for endpoint in cluster.config["nodes"] if endpoint[1] != new]
            with self.assertRaises((ClusterUnavailable, PlatformError)):
                SentinelStreams(*SCOPE, **{**cluster.config, "nodes": offlist}).primary()
            cluster.stop(cluster.ports[3])
            cluster.wait(lambda: client.primary() == new)
            cluster.stop(cluster.ports[4])
            with self.assertRaises(ClusterUnavailable):
                client.send(BODY)
            self.assertEqual(cluster.command(new, "XLEN", client.stream), 1)


class Cluster:
    """Run three throwaway local Redis nodes and three Sentinels without touching existing services."""

    def __init__(self, executable=None):
        self.binary = Path(executable or os.environ["RD_TEST_REDIS_SERVER"]).resolve(strict=True)
        self.processes = {}
        with ExitStack() as held:
            sockets = [held.enter_context(socket.socket()) for _ in range(6)]
            for item in sockets:
                item.bind(("127.0.0.1", 0))
            self.ports = [item.getsockname()[1] for item in sockets]
        self.primary = self.ports[0]
        self.config = config(self.ports)
        self.stack = ExitStack()

    def __enter__(self):
        try:
            self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
            for port in self.ports[:3]:
                self._start(port)
            self.wait_replicas(2)
            for port in self.ports[3:]:
                self._start(port)
                self.command(port, "SENTINEL", "DEBUG", "info-period", "500", "publish-period", "400")
            self.wait(lambda: all(self.healthy(port) for port in self.ports[3:]))
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *args):
        self.stack.close()

    def _start(self, port):
        home = self.root / str(port)
        home.mkdir(exist_ok=True)
        path = home / "redis.conf"
        password = self.config["password"]
        sentinel_password = self.config["sentinel_password"]
        lines = ["bind 127.0.0.1", f"port {port}", 'save ""', 'logfile "server.log"']
        flags = []
        if port in self.ports[3:]:
            flags = ["--sentinel"]
            lines += [f"requirepass {sentinel_password}", f"sentinel sentinel-pass {sentinel_password}",
                      f"sentinel monitor lab 127.0.0.1 {self.primary} 2",
                      f"sentinel auth-pass lab {password}", "sentinel down-after-milliseconds lab 1500",
                      "sentinel failover-timeout lab 6000", "sentinel parallel-syncs lab 2"]
        else:
            lines += [f"requirepass {password}", f"masterauth {password}", "appendonly yes",
                      "appendfsync always", "repl-diskless-sync-delay 0"]
            if port != self.primary:
                lines.append(f"replicaof 127.0.0.1 {self.primary}")
        path.write_text("\n".join(lines)+"\n")
        path.chmod(0o600)
        self.processes[port] = subprocess.Popen([str(self.binary), str(path), *flags], cwd=home,
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.stack.callback(self.stop, port)
        self.wait(lambda: self.command(port, "PING") == b"PONG")

    def stop(self, port):
        process = self.processes.pop(port, None)
        if process is not None:
            process.kill()
            process.wait(timeout=5)

    def wait(self, ready):
        deadline = time.monotonic()+24
        while time.monotonic() < deadline:
            if any(p.poll() is not None for p in self.processes.values()):
                raise RuntimeError("local Redis or Sentinel exited")
            try:
                if ready():
                    return
            except OSError:
                pass
            time.sleep(.05)
        raise TimeoutError("local Sentinel group did not converge")

    def command(self, port, *args):
        password = self.config["password" if port in self.ports[:3] else "sentinel_password"]
        with socket.create_connection(("127.0.0.1", port), timeout=2) as conn, conn.makefile("rb") as reader:
            conn.sendall(f"AUTH {password}\r\n".encode())
            if _reply(reader) != b"OK":
                raise RuntimeError("local Redis rejected authentication")
            conn.sendall((" ".join(args)+"\r\n").encode())
            return _reply(reader)

    def healthy(self, port):
        reply = self.command(port, "SENTINEL", "MASTER", "lab")
        row = dict(zip(reply[::2], reply[1::2]))
        return (row[b"flags"] == b"master" and int(row[b"port"]) == self.primary
                and int(row[b"num-other-sentinels"]) == int(row[b"num-slaves"]) == 2)

    def wait_replicas(self, count):
        self.wait(lambda: len(self.command(self.primary, "ROLE")[2]) >= count)

    def stream(self, *scope):
        from rdplatform.stream_cluster import SentinelStreams
        return SentinelStreams(*scope, **self.config)

    def crash(self):
        self.stop(self.primary)

    def recover(self):
        old = self.primary
        streams = self.stream(*SCOPE)
        self.wait(lambda: streams.primary() != old)
        self.primary = streams.primary()
        self.wait_replicas(1)
        return old, self.primary

    def failover(self):
        self.crash()
        return self.recover()
