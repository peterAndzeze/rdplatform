"""Local Redis Streams delivery with a durable, transaction-scoped business inbox.

Operator-side only. Run the business callback against the supplied SQLite
connection. External effects need an outbox or an idempotent downstream API.
"""
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat

from .domain import PlatformError


_LIMIT = 128_000
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"


def _require(ok, reason="消息格式或消费范围不符"):
    if not ok:
        raise PlatformError(reason, 409)


def _id(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _namespace(scope, channel, group):
    _require(_id(scope, r"[0-9a-f]{64}") and _id(channel, _NAME) and _id(group, _NAME))
    return hashlib.sha256(f"{scope}/{channel}/{group}".encode()).hexdigest()


def _encode(obj):
    _require(isinstance(obj, dict))
    try:
        data = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        _require(len(data) <= _LIMIT and json.loads(data) == obj)
    except (TypeError, ValueError, RecursionError):
        raise PlatformError("消息或处理结果必须是有界 JSON 对象", 409) from None
    return data


def _body(body):
    _require(isinstance(body, dict) and set(body) == {"id", "operation", "seq", "payload"})
    _require(all(_id(body[k], r"[a-f0-9]{32}") and body[k] != "0"*32 for k in ("id", "operation")))
    _require(type(body["seq"]) is int and 0 < body["seq"] <= 2**53-1 and isinstance(body["payload"], dict))
    return _encode(body)


def _business_only(op, name, column, db, trigger):
    # Reject accidental transaction boundaries, including executescript's implicit COMMIT.
    if op in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class Ledger:
    """A scope is stable across worker restarts and independent of the worker ID."""

    def __init__(self, db_path, scope, channel, group):
        self.path = Path(db_path).resolve()
        self.namespace = _namespace(scope, channel, group)

    def apply(self, body, callback):
        """Commit business rows, canonical result and message identity atomically."""
        message = json.loads(_body(body))
        op, seq, mid = (message[k] for k in ("operation", "seq", "id"))
        digest = hashlib.sha256(_encode(message["payload"])).hexdigest()
        scope = self.namespace
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS stream_operations(
                scope TEXT, operation TEXT, seq INTEGER, digest TEXT, result BLOB NOT NULL,
                PRIMARY KEY(scope,operation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS stream_messages(
                scope TEXT, message TEXT, operation TEXT, seq INTEGER, digest TEXT,
                PRIMARY KEY(scope,message))""")
            db.execute("""CREATE INDEX IF NOT EXISTS stream_versions ON stream_messages(scope,operation,seq)""")
            previous = db.execute("SELECT operation,seq,digest FROM stream_messages WHERE scope=? AND message=?",
                                  (scope, mid)).fetchone()
            _require(not previous or previous == (op, seq, digest), "消息标识已关联其他内容")
            record = db.execute("SELECT seq,digest,result FROM stream_operations WHERE scope=? AND operation=?",
                                (scope, op)).fetchone()
            if record:
                latest, original, result = record
                _require(seq < latest or (seq == latest and original == digest), "业务操作已执行，不能变更内容或版本")
                if seq < latest:
                    old = db.execute("SELECT digest FROM stream_messages WHERE scope=? AND operation=? AND seq=?",
                                     (scope, op, seq)).fetchone()
                    _require(not old or old[0] == digest, "旧版本消息的内容与原记录冲突")
                status = "stale" if seq < latest else "duplicate"
            else:
                _require(not previous, "业务账本缺失，请核对后再处理")
                db.set_authorizer(_business_only)
                try:
                    result = _encode(callback(db, message))
                finally:
                    db.set_authorizer(None)
                db.execute("INSERT INTO stream_operations VALUES (?,?,?,?,?)", (scope, op, seq, digest, result))
                status = "applied"
            if not previous:
                db.execute("INSERT INTO stream_messages VALUES (?,?,?,?,?)", (scope, mid, op, seq, digest))
            return status, json.loads(result)


def _reply(stream, depth=0):
    """Decode the bounded RESP2 shapes used by the inbox."""
    _require(depth <= 6)
    line = stream.readline(256)
    _require(line.endswith(b"\r\n"))
    tag, raw = line[:1], line[1:-2]
    if tag == b"+":
        return raw
    if tag == b"-":
        if raw.startswith(b"BUSYGROUP "):
            return b"BUSYGROUP"
        raise PlatformError("Redis 消费组请求失败，请检查绑定", 409)
    _require(tag in (b":", b"$", b"*") and re.fullmatch(rb"-?[0-9]{1,20}", raw))
    n = int(raw)
    if tag == b":":
        return n
    if n == -1:
        return None
    if tag == b"*":
        _require(0 <= n <= 1024)
        return [_reply(stream, depth + 1) for _ in range(n)]
    _require(0 <= n <= _LIMIT)
    block = stream.read(n + 2)
    _require(len(block) == n + 2 and block.endswith(b"\r\n"))
    return block[:-2]


_ENTRY = r"[0-9]{1,20}-[0-9]{1,20}"


class Streams:
    """Operator-configured, private Unix socket. No command or remote URL from workspaces."""

    def __init__(self, socket_path, scope, channel, group):
        self.path = Path(socket_path)
        self.stream = "rd:" + _namespace(scope, channel, group)
        self.group = group
        self._cursor = "0-0"

    def _request(self, *args, timeout=5):
        _require(args[0] in {"XGROUP", "XADD", "XREADGROUP", "XAUTOCLAIM", "XPENDING", "XACK"})
        parts = [p if isinstance(p, bytes) else str(p).encode() for p in args]
        wire = b"*%d\r\n" % len(parts) + b"".join(b"$%d\r\n" % len(p) + p + b"\r\n" for p in parts)
        info = self.path.lstat()
        _require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
                 "请使用当前用户专属的本机 Redis 套接字")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(self.path))
            client.sendall(wire)
            with client.makefile("rb") as response:
                return _reply(response)

    def prepare(self):
        answer = self._request("XGROUP", "CREATE", self.stream, self.group, "0-0", "MKSTREAM")
        _require(answer in (b"OK", b"BUSYGROUP"))

    def send(self, body):
        key = self._request("XADD", self.stream, "*", "scope", self.stream, "body", _body(body)).decode()
        _require(_id(key, _ENTRY))
        return key

    def _one(self, entries):
        _require(len(entries) == 1 and len(entries[0]) == 2)
        key, fields = entries[0]
        _require(len(fields) == 4 and fields[:3] == [b"scope", self.stream.encode(), b"body"])
        try:
            body = json.loads(fields[3])
            _require(_body(body) == fields[3] and _id(key.decode(), _ENTRY))
        except (ValueError, TypeError, RecursionError):
            raise PlatformError("消息格式或消费范围不符", 409) from None
        return key.decode(), body

    def read(self, node, block_ms=0):
        _require(_id(node, _NAME) and type(block_ms) is int and 0 <= block_ms <= 60_000)
        block = ("BLOCK", block_ms) if block_ms else ()
        rows = self._request("XREADGROUP", "GROUP", self.group, node, "COUNT", 1, *block, "STREAMS", self.stream, ">",
                             timeout=5 + block_ms/1000)
        if rows is not None:
            _require(len(rows) == 1 and rows[0][0] == self.stream.encode())
            return self._one(rows[0][1])

    def claim(self, node, idle_ms=30_000):
        _require(_id(node, _NAME) and type(idle_ms) is int and 0 <= idle_ms <= 2**53-1)
        while True:
            rows = self._request("XAUTOCLAIM", self.stream, self.group, node, idle_ms, self._cursor, "COUNT", 1)
            self._cursor = rows[0].decode()
            _require(_id(self._cursor, _ENTRY))
            if len(rows) > 2:
                _require(not rows[2], "待认领的消息已被删除，请核对消息保留策略")
            if rows[1]:
                return self._one(rows[1])
            if self._cursor == "0-0":
                return None

    def ack(self, entry_id):
        """Call only after the Ledger transaction has returned successfully."""
        _require(_id(entry_id, _ENTRY))
        return self._request("XACK", self.stream, self.group, entry_id) == 1

    def pending(self):
        return self._request("XPENDING", self.stream, self.group)[0]

    def consume(self, ledger, node, callback, *, idle_ms=None, block_ms=0):
        """Read one new entry, or recover one pending entry if idle_ms is supplied.

        Failures before commit leave the entry pending. On a lost ACK, the
        next consumer retrieves the original result without rerunning callback.
        """
        _require(isinstance(ledger, Ledger) and self.stream == "rd:" + ledger.namespace,
                 "消息与业务账本的消费范围不同")
        delivery = self.read(node, block_ms) if idle_ms is None else self.claim(node, idle_ms)
        if delivery is None:
            return None
        entry, body = delivery
        status, result = ledger.apply(body, callback)
        _require(self.ack(entry), "未能确认已落账的消息，请核对消费组")
        return entry, status, result


class DeliveryKey:
    """Authenticate the producer, operation and plan before calling a remote provider."""

    def __init__(self, scope, channel, group, secret):
        _require(isinstance(secret, bytes) and len(secret) >= 32)
        self.scope = scope
        self.stream = "rd:" + _namespace(scope, channel, group)
        self._secret = secret

    def _signature(self, envelope):
        return hmac.new(self._secret, self.stream.encode() + b"\0" + _body(envelope),
                        hashlib.sha256).hexdigest()

    def issue(self, message_id, operation, seq, data, plan):
        _require(isinstance(data, dict) and isinstance(plan, list) and plan)
        envelope = dict(id=message_id, operation=operation, seq=seq, payload=dict(data=data, plan=plan))
        envelope["payload"]["signature"] = self._signature(envelope)
        return json.loads(_body(envelope))

    def open(self, envelope):
        body = json.loads(_body(envelope))
        payload = body["payload"]
        signature = payload.pop("signature", None)
        _require(_id(signature, r"[0-9a-f]{64}") and hmac.compare_digest(signature, self._signature(body)),
                 "消息签名或消费范围不符")
        return body["operation"], body["seq"], payload["data"], payload["plan"]
