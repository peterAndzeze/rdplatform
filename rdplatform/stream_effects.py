"""Idempotent order effects against an operator-bound business API.

No dependency on a worker's disk. The provider must freeze an operation before
any posting, and persist its own effect and receipt atomically for each key.
Only acknowledge the transport after a successful, complete read-back.
"""
from contextlib import closing
from hashlib import sha256
import http.client
import json
import re
import ssl
import time
from urllib.parse import urlsplit

from .domain import PlatformError


_LIMIT = 128_000


def _require(ok, message="外部业务回执与冻结计划不符，禁止确认消息"):
    if not ok:
        raise PlatformError(message, 409)


def _hex(value, length):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def manifest(scope, operation, seq, payload, plan):
    """Freeze the request, independent of delivery ID, worker or retry count.

    Reusing an operation with altered quantities must hit the same keys and
    conflict with the request digest. Sending raw order data is unnecessary.
    """
    _require(_hex(scope, 64) and _hex(operation, 32) and operation != "0"*32
             and type(seq) is int and 0 < seq < 2**53, "业务范围、操作号或版本不合法")
    _require(isinstance(payload, dict) and isinstance(plan, list) and 0 < len(plan) <= 128,
             "请提供业务数据与有序操作明细")
    try:
        raw = _encode(payload)
        _require(len(raw) <= _LIMIT and json.loads(raw) == payload, "业务数据过长或格式不合法")
    except (TypeError, ValueError, RecursionError):
        raise PlatformError("业务数据必须是有效 JSON 对象", 409) from None
    rows = []
    for index, item in enumerate(plan):
        _require(isinstance(item, dict) and set(item) == {"kind", "qty"}, "请核对业务明细字段")
        kind, qty = item["kind"], item["qty"]
        _require(kind in ("refund", "release", "coupon") and type(qty) is int
                 and (qty in (0, 1) if kind == "coupon" else 0 < qty < 2**53), "业务类型或数量不合法")
        key = sha256(f"{scope}/{operation}/{index}".encode()).hexdigest()
        rows.append(dict(key=key, kind=kind, qty=qty))
    result = dict(scope=scope, operation=operation, seq=seq, payload=sha256(raw).hexdigest(), rows=rows)
    return dict(result, digest=sha256(_encode(result)).hexdigest())


def _check(reply, expected, previous):
    _require(isinstance(reply, dict) and set(reply) == {"scope", "operation", "digest", "rows"})
    _require(all(reply[k] == expected[k] for k in ("scope", "operation", "digest")))
    rows = reply["rows"]
    _require(isinstance(rows, list) and len(rows) <= len(expected["rows"])
             and rows[:len(previous)] == previous)
    seen = set()
    for item, row in zip(expected["rows"], rows):
        _require(isinstance(row, dict) and _hex(row.get("receipt"), 32) and row["receipt"] != "0"*32)
        _require(type(row.get("qty")) is int and row == dict(item, receipt=row["receipt"]))
        _require(row["receipt"] not in seen)
        seen.add(row["receipt"])
    return rows


class _Transient(Exception):
    """Response unknown. Query the provider before attempting to post again."""


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


class Effects:
    """A fixed endpoint and bearer token supplied out of band, never by a message."""

    def __init__(self, url, token, scope, *, timeout=.35, attempts=4):
        _require(isinstance(url, str) and re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", url),
                 "外部接口必须配置固定服务地址")
        origin = urlsplit(url)
        try:
            self._host, self._port = origin.hostname, origin.port
        except ValueError:
            raise PlatformError("接口端口不合法", 409) from None
        self._tls = origin.scheme == "https"
        _require(self._port != 0 and (self._tls or self._host == "127.0.0.1"), "仅本机演练允许明文连接")
        _require(_hex(scope, 64) and isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{24,4096}", token),
                 "请检查外部业务接口授权")
        _require(type(attempts) is int and 1 <= attempts <= 8 and type(timeout) in (int, float)
                 and .01 <= timeout <= 30, "请检查接口超时及重试上限")
        self._token, self._scope = token, scope
        self._timeout, self._attempts = timeout, attempts

    @property
    def scope(self):
        return self._scope

    def _request(self, path, body=None, key=None, *, allow_missing=False):
        # Direct, non-redirecting connection. Never use proxy environment settings.
        transport = http.client.HTTPSConnection if self._tls else http.client.HTTPConnection
        headers = {"Authorization": "Bearer " + self._token, "Accept": "application/json"}
        if body is not None:
            headers.update({"Content-Type": "application/json", "Idempotency-Key": key})
        try:
            with closing(transport(self._host, self._port, timeout=self._timeout)) as conn:
                conn.request("GET" if body is None else "PUT", path,
                             body=None if body is None else _encode(body), headers=headers)
                with conn.getresponse() as response:
                    if response.status in (408, 429, 500, 502, 503, 504):
                        raise _Transient()
                    if response.status == 404 and allow_missing:
                        return None
                    if response.status in (401, 403):
                        raise PlatformError("外部业务授权失效，禁止继续执行", 403)
                    _require(response.status == 200 and response.headers.get_content_type() == "application/json",
                             "外部业务接口拒绝请求，请核对授权和冻结计划")
                    size = response.length
                    data = response.read(_LIMIT + 1)
                    _require(len(data) <= _LIMIT)
                    if size is not None and len(data) != size:
                        raise _Transient()
                    value = json.loads(data.decode(), object_pairs_hook=_object)
                    _require(isinstance(value, dict))
                    return value
        except ssl.SSLError:
            raise PlatformError("外部业务接口安全连接失败", 409) from None
        except (OSError, http.client.HTTPException):
            raise _Transient() from None
        except (ValueError, RecursionError):
            raise PlatformError("无法解析外部业务回执", 409) from None

    def apply(self, operation, seq, payload, plan, *, authorize=None):
        """Read first. Freeze once, fill missing postings, then reconcile."""
        return self._run(manifest(self._scope, operation, seq, payload, plan), authorize, read_only=False)

    def reconcile(self, operation, seq, payload, plan, *, authorize=None):
        """Independently query all postings. Never creates or repairs an operation."""
        return self._run(manifest(self._scope, operation, seq, payload, plan), authorize, read_only=True)

    def _run(self, expected, authorize, *, read_only):
        path = f"/v1/operations/{self._scope}/{expected['operation']}"
        stats = dict(writes=0, queries=0, retries=0)
        rows = []

        def request(*args, **kwargs):
            if authorize is not None and authorize() is not True:
                raise PlatformError("当前节点的外部业务授权已失效", 403)
            return self._request(*args, **kwargs)

        def backoff(attempt):
            if attempt + 1 >= self._attempts:
                raise PlatformError("外部业务状态未确认，请保留消息并稍后对账", 503)
            time.sleep(min(.025 * 2**attempt, .4))

        def query(*, initial=False):
            for attempt in range(self._attempts):
                stats["queries"] += 1
                try:
                    reply = request(path, allow_missing=initial)
                    if reply is None and initial:
                        # Atomic put-if-absent or return the previously frozen plan.
                        reply = request(path, expected, expected["digest"])
                    return _check(reply, expected, rows)
                except _Transient:
                    stats["retries"] += 1
                    backoff(attempt)

        if not read_only:
            rows = query(initial=True)
            while len(rows) < len(expected["rows"]):
                index = len(rows)
                item = expected["rows"][index]
                key = item["key"]
                for attempt in range(self._attempts):
                    stats["writes"] += 1
                    try:
                        reply = request(path + "/" + key, dict(item, digest=expected["digest"]), key)
                        rows = _check(reply, expected, rows)
                        _require(len(rows) > index)
                    except _Transient:
                        stats["retries"] += 1
                        rows = query()
                    if len(rows) > index:
                        break
                    backoff(attempt)
        rows = query()
        _require(len(rows) == len(expected["rows"]), "外部业务明细尚未齐全，禁止确认消息")
        return dict(digest=expected["digest"], rows=rows, reconciled=True, **stats)
