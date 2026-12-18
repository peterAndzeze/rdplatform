"""Local business effects and transport acknowledgements have separate crash windows."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from rdplatform.domain import PlatformError


SCOPE = "a"*64, "order.cancelled", "orders"
EVENT = dict(id="1"*32, operation="2"*32, seq=2, payload={"qty":2})


def effect(db, body):
    db.execute("INSERT INTO releases VALUES (?)", (body["payload"]["qty"],))
    return {"released":body["payload"]["qty"]}


class InboxTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.path = Path(home.name)/"app.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE releases(qty INTEGER)")

    def total(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT coalesce(sum(qty),0) FROM releases").fetchone()[0]

    def ledger(self, *scope):
        from rdplatform.stream_inbox import Ledger
        return Ledger(self.path, *(scope or SCOPE))

    def test_restart_duplicate_new_id_old_sequence_and_conflicting_payload(self):
        proof = {"released":2}
        self.assertEqual(self.ledger().apply(EVENT, effect), ("applied", proof))
        for msg in (EVENT, dict(EVENT, id="3"*32)):
            self.assertEqual(self.ledger().apply(msg, effect), ("duplicate", proof))
        old = dict(EVENT, id="4"*32, seq=1, payload={"qty":5})
        self.assertEqual(self.ledger().apply(old, effect), ("stale", proof))
        for changed in [dict(EVENT, operation="7"*32), dict(EVENT, id="8"*32, seq=3),
                        dict(EVENT, payload={"qty":1}), dict(EVENT, id="9"*32, payload={"qty":3}),
                        dict(old, id="6"*32, payload={"qty":3}), dict(old, operation="e"*32),
                        dict(EVENT, seq=True), dict(EVENT, raw="secret")]:
            with self.subTest(changed=changed), self.assertRaises(PlatformError):
                self.ledger().apply(changed, effect)
        self.assertEqual(self.total(), 2)

    def test_rollback_on_exception_and_bad_result(self):
        def interrupted(db, body):
            effect(db, body)
            raise RuntimeError("stopped")
        with self.assertRaises(RuntimeError):
            self.ledger().apply(EVENT, interrupted)
        with self.assertRaises(PlatformError):
            self.ledger().apply(EVENT, lambda db, msg: [effect(db, msg)])
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.ledger().apply(EVENT, effect)[0], "applied")

    def test_concurrent_same_operation_and_isolated_project_group_channel(self):
        race = threading.Barrier(6)
        def apply(index):
            race.wait(timeout=10)
            return self.ledger().apply(dict(EVENT, id=f"{index:032x}"), effect)
        with ThreadPoolExecutor(6) as pool:
            results=list(pool.map(apply, range(1, 7)))
        self.assertEqual(results.count(("applied", {"released":2})), 1)
        self.assertEqual(results.count(("duplicate", {"released":2})), 5)
        self.assertEqual(self.total(), 2)
        for scope in (("b"*64, *SCOPE[1:]), (SCOPE[0], "other", SCOPE[2]), (*SCOPE[:2], "another")):
            self.assertEqual(self.ledger(*scope).apply(EVENT, effect)[0], "applied")
        self.assertEqual(self.total(), 8)

    def test_process_termination_before_and_after_commit(self):
        # A real exit inside SQLite leaves a journal for the next process.
        script = """
import json, os, sys
from rdplatform.stream_inbox import Ledger
def emit(db, body):
    db.execute("INSERT INTO releases VALUES (?)", (body['payload']['qty'],))
    if sys.argv[4]=='before':
        os._exit(81)
    return {'released':2}
Ledger(sys.argv[1],*json.loads(sys.argv[2])).apply(json.loads(sys.argv[3]),emit)
os._exit(82)
"""
        args = [sys.executable, "-B", "-c", script, str(self.path), json.dumps(SCOPE), json.dumps(EVENT)]
        for phase, code, total in [("before", 81, 0), ("after", 82, 2)]:
            trial = subprocess.run([*args, phase], cwd=Path(__file__).resolve().parents[1], timeout=15)
            self.assertEqual(trial.returncode, code)
            self.assertEqual(self.total(), total)
        self.assertEqual(self.ledger().apply(EVENT, effect), ("duplicate", {"released":2}))
        self.assertEqual(self.total(), 2)

    def test_invalid_scope_and_shared_socket_are_rejected_before_connecting(self):
        from rdplatform.stream_inbox import Streams
        for scope in (("z"*64, *SCOPE[1:]), (SCOPE[0], "order/other", SCOPE[2]), (*SCOPE[:2], "extra\\r\\n")):
            with self.assertRaises(PlatformError):
                self.ledger(*scope)
            with self.assertRaises(PlatformError):
                Streams(str(self.path), *scope)
        with self.assertRaises(PlatformError):
            Streams(str(self.path), *SCOPE).prepare()

    def test_callback_cannot_commit_partial_work(self):
        def early(db, body):
            effect(db, body)
            db.commit()
            return {}
        with self.assertRaises(sqlite3.DatabaseError):
            self.ledger().apply(EVENT, early)
        self.assertEqual(self.total(), 0)

    @unittest.skipUnless(os.environ.get("RD_TEST_REDIS_SERVER"), "Requires an operator-specified local Redis binary")
    def test_real_redis_pending_reclaim_fresh_connection_ack_and_scope(self):
        from rdplatform import stream_inbox

        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            path = Path(folder)/"redis.sock"
            process = subprocess.Popen([str(Path(os.environ["RD_TEST_REDIS_SERVER"]).resolve()), "--port", "0",
                                        "--unixsocket", str(path), "--unixsocketperm", "700", "--save", ""],
                                       cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(200):
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                        if probe.connect_ex(str(path)) == 0:
                            break
                    self.assertIsNone(process.poll())
                    time.sleep(.025)
                else:
                    self.fail("Redis did not open its private socket")
                first = stream_inbox.Streams(str(path), *SCOPE)
                first.prepare()
                first.prepare()
                key = first.send(EVENT)
                self.assertEqual(first.read("consumer-a", block_ms=200), (key, EVENT))
                self.assertEqual(first.pending(), 1)
                self.assertIsNone(first.read("consumer-b", block_ms=0))
                self.assertEqual(self.ledger().apply(EVENT, effect)[0], "applied")
                for scope in (("b"*64, *SCOPE[1:]), (SCOPE[0], "else", SCOPE[2]), (*SCOPE[:2], "else")):
                    other = stream_inbox.Streams(str(path), *scope)
                    other.prepare()
                    self.assertIsNone(other.claim("consumer-a", idle_ms=0))
                    self.assertFalse(other.ack(key))
                restarted = stream_inbox.Streams(str(path), *SCOPE)
                self.assertEqual(restarted.claim("consumer-b", idle_ms=0), (key, EVENT))
                self.assertEqual(self.ledger().apply(EVENT, effect)[0], "duplicate")
                self.assertTrue(restarted.ack(key))
                self.assertFalse(restarted.ack(key))
                self.assertEqual(restarted.pending(), 0)
                self.assertEqual(self.total(), 2)
                next_id = first.send(dict(EVENT, operation="7"*32, id="8"*32))
                with self.assertRaises(PlatformError):
                    first.consume(self.ledger("b"*64, *SCOPE[1:]), "consumer-a", effect)
                self.assertEqual(first.pending(), 0)
                with self.assertRaises(PlatformError):
                    first.consume(self.ledger(), "consumer-a", lambda db, msg: [effect(db, msg)])
                self.assertEqual(first.pending(), 1)
                self.assertEqual(self.total(), 2)
                result = restarted.consume(self.ledger(), "consumer-b", effect, idle_ms=0)
                self.assertEqual(result, (next_id, "applied", {"released":2}))
                self.assertEqual(first.pending(), 0)
                self.assertIsNone(first.consume(self.ledger(), "consumer-a", effect))
                self.assertEqual(self.total(), 4)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
