"""An independent HTTP provider stores business postings, not just HTTP responses."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest

from rdplatform.domain import PlatformError


SCOPE, OP = "a" * 64, "1" * 32
PAYLOAD = {"order": "101", "cancellations": [3, 2]}
PLAN = [{"kind": kind, "qty": qty} for kind, qty in
        [("refund", 3), ("release", 3), ("refund", 2), ("release", 2), ("coupon", 1)]]
ARGS = OP, 2, PAYLOAD, PLAN


class ExternalTests(unittest.TestCase):
    def setUp(self):
        from rdplatform import stream_effects
        self.effects = stream_effects
        self.api = Provider(SCOPE, delay=0.6)
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)

    def client(self, scope=SCOPE, token=None, **kwargs):
        return self.effects.Effects(self.api.url, token or self.api.token, scope, **kwargs)

    def test_failed_transport_before_and_after_effect_queries_then_retries_only_missing(self):
        self.api.faults = {0:"timeout", 1:"miss", 2:"drop"}
        result = self.client(timeout=.15).apply(*ARGS)
        self.assertTrue(result["reconciled"])
        audit = self.api.audit(OP)
        self.assertEqual(audit["rows"], result["rows"])
        self.assertEqual(audit["digest"], result["digest"])
        self.assertEqual([(r["kind"],r["qty"]) for r in audit["rows"]],
                         [("refund",3),("release",3),("refund",2),("release",2),("coupon",1)])
        self.assertEqual([r["type"] for r in audit["faults"]], ["timeout", "miss", "drop"])
        self.assertEqual(len({r["receipt"] for r in audit["rows"]}), 5)
        self.assertEqual(audit["writes"], 6)
        self.assertEqual(result["writes"], 6)
        self.assertEqual(result["retries"], 3)
        self.assertGreaterEqual(result["queries"], 5)
        self.assertEqual(self.client().apply(*ARGS)["writes"], 0)
        self.assertEqual(self.client().reconcile(*ARGS)["rows"], result["rows"])
        self.assertEqual(self.api.audit(OP)["writes"], 6)

    def test_competitor_recovers_partial_commit_while_first_client_is_still_blocked(self):
        self.api.faults = {0:"pause"}
        with ThreadPoolExecutor(4) as pool:
            first = pool.submit(self.client(timeout=5).apply, *ARGS)
            try:
                self.assertTrue(self.api.paused.wait(timeout=3))
                partial = self.api.audit(OP)
                self.assertEqual(len(partial["rows"]), 1)
                with self.assertRaises(PlatformError):
                    self.client().reconcile(*ARGS)
                second = self.client().apply(*ARGS)
                self.assertEqual(second["writes"], 4)
                self.assertEqual(second["rows"][0], partial["rows"][0])
            finally:
                self.api.resume.set()
            self.assertEqual(first.result()["rows"],second["rows"])
        self.assertEqual(len(self.api.audit(OP)["rows"]),5)

    def test_parallel_start_on_empty_operation_has_one_set_of_receipts(self):
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(lambda _: self.client(timeout=2).apply(*ARGS), range(5)))
        audit = self.api.audit(OP)
        self.assertEqual(len(audit["rows"]),5)
        for result in results:
            self.assertEqual(result["rows"],audit["rows"])

    def test_null_response_does_not_grant_permission_to_open_a_new_operation(self):
        self.api.faults["query"] = "null"
        with self.assertRaises(PlatformError):
            self.client().apply(*ARGS)
        self.assertEqual(self.api.audit(OP)["writes"],0)
        self.assertIsNone(self.api.audit(OP)["digest"])

    def test_revocation_after_one_posting_prevents_further_writes_and_reads(self):
        client = self.client()
        self.assertEqual(client.scope, SCOPE)
        with self.assertRaises(AttributeError):
            client.scope = "b"*64
        with self.assertRaises(PlatformError) as error:
            client.apply(*ARGS, authorize=lambda: not self.api.audit(OP)["rows"])
        self.assertEqual(error.exception.status, 403)
        current = self.api.audit(OP)
        self.assertEqual(current["writes"],1)
        self.assertEqual(len(current["rows"]),1)
        with self.assertRaises(PlatformError):
            client.reconcile(*ARGS, authorize=lambda: False)
        self.assertEqual(self.api.audit(OP),current)
        self.assertEqual(client.apply(*ARGS, authorize=lambda: True)["writes"],4)

    def test_authorized_distinct_scopes_do_not_share_postings(self):
        original = self.client().apply(*ARGS)
        with Provider("b"*64, db_path=self.api.path) as other:
            second = self.effects.Effects(other.url,other.token,"b"*64).apply(*ARGS)
            self.assertEqual(second["writes"],5)
            self.assertTrue(set(r["key"] for r in original["rows"]).isdisjoint(
                            r["key"] for r in second["rows"]))
            self.assertEqual(other.audit(OP)["rows"],second["rows"])
            self.assertEqual(self.api.audit(OP)["rows"],original["rows"])

    def test_durable_freeze_survives_provider_restart_and_conflicting_reuse(self):
        path = self.api.path.with_name("restart.db")
        with Provider(SCOPE, db_path=path) as service:
            first = self.effects.Effects(service.url,service.token,SCOPE).apply(*ARGS)
        with Provider(SCOPE, db_path=path) as peer:
            remote = self.effects.Effects(peer.url, peer.token, SCOPE)
            self.assertEqual(remote.apply(*ARGS)["rows"], first["rows"])
            for seq, payload, plan in [(1,PAYLOAD,PLAN), (3,PAYLOAD,PLAN),
                    (2,{"order":"202"},PLAN), (2,PAYLOAD,PLAN[:-1]),
                    (2,PAYLOAD,PLAN[:-1]+[{"kind":"coupon","qty":0}])]:
                with self.subTest(seq=seq,plan=plan), self.assertRaises(PlatformError):
                    remote.apply(OP,seq,payload,plan)
            self.assertEqual(peer.audit(OP)["writes"],5)
            self.assertEqual(peer.audit(OP)["rows"],first["rows"])

    def test_read_only_missing_or_drift_blocks_without_repairing_the_provider(self):
        with self.assertRaises(PlatformError):
            self.client().reconcile(*ARGS)
        self.assertIsNone(self.api.audit(OP)["digest"])
        self.client().apply(*ARGS)
        with closing(sqlite3.connect(self.api.path)) as db, db:
            db.execute("UPDATE postings SET qty=4 WHERE position=1")
        for action in ("apply","reconcile"):
            with self.subTest(action=action), self.assertRaises(PlatformError):
                getattr(self.client(),action)(*ARGS)
        self.assertEqual(self.api.audit(OP)["writes"],5)
        self.assertEqual(self.api.audit(OP)["rows"][1]["qty"],4)

    def test_malformed_requests_unauthorized_scope_and_redirect_are_rejected(self):
        for credentials in [dict(token="x"*64), dict(scope="b"*64)]:
            with self.subTest(options=credentials), self.assertRaises(PlatformError):
                self.client(**credentials).apply(*ARGS)
        for seq, plan in [(True, PLAN), (0,PLAN), (1,[]), (1,[{"kind":"coupon","qty":True}]),
                          (1,[{"kind":"unknown","qty":1}]), (1,[{"kind":"refund","qty":-1}])]:
            with self.subTest(plan=plan), self.assertRaises(PlatformError):
                self.client().apply(OP, seq, PAYLOAD, plan)
        self.assertEqual(self.api.audit(OP)["queries"],0)
        for url in ["http://provider.invalid", "https://user@s.example", self.api.url + "/next",
                    self.api.url+"?to=any", "http://127.0.0.1.evil.invalid", "https://bad:0"]:
            with self.subTest(url=url), self.assertRaises(PlatformError):
                self.effects.Effects(url,self.api.token,SCOPE)
        self.api.faults = {0:"redirect"}
        with self.assertRaises(PlatformError):
            self.client().apply(*ARGS)
        self.assertEqual(self.api.audit(OP)["rows"], [])

    def test_no_unbounded_retry_on_unavailable_provider(self):
        self.api.faults = {0:"unavailable"}
        with self.assertRaises(PlatformError):
            self.client(attempts=2).apply(*ARGS)
        self.assertEqual(self.api.audit(OP)["writes"],2)
        self.assertFalse(self.api.audit(OP)["rows"])

    def test_keys_stay_bound_to_position_not_quantity_but_digests_change(self):
        create = self.effects.manifest
        plan = create(SCOPE,*ARGS)
        self.assertEqual(len(set(r['key'] for r in plan['rows'])),5)
        self.assertNotIn('"order"', json.dumps(plan))
        alt = create(SCOPE, OP,2,PAYLOAD,PLAN[:-1]+[{"kind":"coupon","qty":0}])
        self.assertEqual(plan["rows"][4]["key"],alt["rows"][4]["key"])
        self.assertNotEqual(plan["digest"],alt["digest"])
        for scope, op in [("b"*64,OP), (SCOPE,"2"*32)]:
            self.assertNotEqual(plan["rows"][0]["key"], create(scope,op,*ARGS[1:])["rows"][0]["key"])


def _wire(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class Provider:
    """Loopback fixture. The authority commits postings and receipt IDs in the same SQL row."""

    def __init__(self, scope, *, faults=None, delay=1.2, db_path=None, token=None):
        self.scope = scope
        self.token = token or secrets.token_hex(32)
        self.faults = faults or {}
        self.delay = delay
        self.paused, self.resume = threading.Event(), threading.Event()
        self.home = tempfile.TemporaryDirectory() if db_path is None else None
        self.path = Path(self.home.name)/"authority.db" if self.home else db_path

    def __enter__(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plans(
                    scope TEXT, operation TEXT, body BLOB NOT NULL, PRIMARY KEY(scope,operation));
                CREATE TABLE IF NOT EXISTS postings(
                    scope TEXT, operation TEXT, position INTEGER, business_key TEXT UNIQUE,
                    kind TEXT, qty INTEGER, receipt TEXT UNIQUE, PRIMARY KEY(scope,operation,position));
                CREATE TABLE IF NOT EXISTS attempts(
                    scope TEXT, operation TEXT, verb TEXT, position INTEGER, fault TEXT);
            """)
        self.server = ThreadingHTTPServer(("127.0.0.1",0), _Handler)
        self.server.provider = self
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.05,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.resume.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        if self.home:
            self.home.cleanup()

    def _rows(self, db, op):
        query = """SELECT business_key,kind,qty,receipt FROM postings
                   WHERE scope=? AND operation=? ORDER BY position"""
        return [dict(key=k,kind=kind,qty=n,receipt=r) for k,kind,n,r in db.execute(query,(self.scope, op))]

    def _get_plan(self, db, op):
        row = db.execute("SELECT body FROM plans WHERE scope=? AND operation=?", (self.scope, op)).fetchone()
        return json.loads(row[0]) if row else None

    def audit(self, operation):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            plan = self._get_plan(db, operation)
            attempts = db.execute("SELECT verb,position,fault FROM attempts WHERE scope=? AND operation=? ORDER BY rowid",
                                  (self.scope, operation)).fetchall()
            return dict(digest=plan["digest"] if plan else None, rows=self._rows(db, operation),
                        writes=sum(verb=="write" for verb, _, _ in attempts),
                        queries=sum(verb=="query" for verb, _, _ in attempts),
                        faults=[dict(index=n,type=fault) for _, n, fault in attempts if fault])

    def _valid(self, body, op):
        if (set(body) != {"scope","operation","seq","payload","digest","rows"}
                or body["scope"] != self.scope or body["operation"] != op
                or type(body["seq"]) is not int or not 0 < body["seq"] < 2**53
                or not re.fullmatch("[0-9a-f]{64}",body["payload"])
                or not 0 < len(body["rows"]) <= 128):
            return False
        for i,row in enumerate(body["rows"]):
            key = hashlib.sha256(f"{self.scope}/{op}/{i}".encode()).hexdigest()
            if (set(row) != {"key","kind","qty"} or row["key"] != key
                    or row["kind"] not in ("refund","release","coupon") or type(row["qty"]) is not int
                    or not (row["qty"] in (0,1) if row["kind"]=="coupon" else 0<row["qty"]<2**53)):
                return False
        unsigned = {k:v for k,v in body.items() if k!="digest"}
        return hashlib.sha256(_wire(unsigned)).hexdigest()==body["digest"]

    def dispatch(self, method, op, key, idem, body):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            plan = self._get_plan(db,op)
            rows = self._rows(db,op)
            fault = None
            if method == "GET" and key is None:
                db.execute("INSERT INTO attempts VALUES(?,?,'query',NULL,NULL)", (self.scope,op))
                if not plan:
                    if self.faults.get("query")=="null":
                        return 200, None, None
                    return 404, {}, None
            elif method == "PUT" and key is None:
                if not self._valid(body,op) or idem!=body["digest"] or (plan and _wire(plan)!=_wire(body)):
                    return 409, {}, None
                if not plan:
                    db.execute("INSERT INTO plans VALUES(?,?,?)", (self.scope,op,_wire(body)))
                    plan = body
            elif method == "PUT" and key == idem and plan:
                index = next((i for i,r in enumerate(plan["rows"]) if r["key"]==key),None)
                if index is None or index > len(rows) or _wire(body)!=_wire(dict(plan["rows"][index],digest=plan["digest"])):
                    return 409, {}, None
                seen = db.execute("""SELECT 1 FROM attempts WHERE scope=? AND operation=? AND position=?
                                    AND verb='write'""",(self.scope,op,index)).fetchone()
                mode = self.faults.get(index)
                fault = mode if not seen or mode=="unavailable" else None
                db.execute("INSERT INTO attempts VALUES(?,?,'write',?,?)", (self.scope,op,index,fault))
                if fault in ("miss","redirect","unavailable"):
                    return 307 if fault=="redirect" else 503, {}, fault
                if index == len(rows):
                    db.execute("INSERT INTO postings VALUES(?,?,?,?,?,?,?)",
                               (self.scope,op,index,key,body["kind"],body["qty"],secrets.token_hex(16)))
                    rows = self._rows(db,op)
            else:
                return 409, {}, None
            return 200, dict(scope=self.scope, operation=op, digest=plan["digest"], rows=rows), fault


class _Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def _serve(self):
        p = self.server.provider
        route = re.fullmatch(r"/v1/operations/([0-9a-f]{64})/([0-9a-f]{32})(?:/([0-9a-f]{64}))?", self.path)
        if not route or route[1]!=p.scope or not hmac.compare_digest(
                self.headers.get("Authorization",""),"Bearer "+p.token):
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length",0))
            if not 0<=length<=128000:
                raise ValueError
            body = json.loads(self.rfile.read(length)) if length else {}
            status, result, fault = p.dispatch(self.command, route[2], route[3],
                                               self.headers.get("Idempotency-Key"), body)
        except (KeyError, ValueError, TypeError):
            self.send_error(400)
            return
        if fault=="pause":
            p.paused.set()
            p.resume.wait(60)
        if fault in ("timeout","miss"):
            time.sleep(p.delay)
        if fault=="drop":
            return
        try:
            data = _wire(result)
            self.send_response(status)
            if fault=="redirect":
                self.send_header("Location", p.url)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    do_GET = do_PUT = _serve
