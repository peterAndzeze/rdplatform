"""One signed POST per attempt to the operator-bound canary alert receiver."""

import hmac
import json
import os
import re
import socket
import ssl
from concurrent.futures import Future
from contextlib import closing, suppress
from dataclasses import dataclass, field
from hashlib import sha256
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from threading import Thread, Timer
from time import monotonic
from urllib.parse import urlsplit

from .model_transport import is_local_endpoint, is_remote_endpoint


TIMEOUT = 3.0
MAX_ACK = 4096
CONFIG = "AI_RD_CANARY_CHANNELS_JSON"


class DeliveryError(Exception):
    """No verified acknowledgement was received."""


class AuthorityChanged(DeliveryError):
    """The leased notification lost authorization before the HTTP write."""


@dataclass(frozen=True)
class Channel:
    workspace: str
    project: str
    owner: str
    fingerprint: str
    url: str = field(repr=False)
    secret_env: str = field(repr=False)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复字段")
    return result


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _channels():
    rows = json.loads(os.environ.get(CONFIG, "[]"), object_pairs_hook=_unique)
    if not isinstance(rows, list):
        raise ValueError
    channels = {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"workspace", "project", "owner", "url", "secret_env"}
                or not all(isinstance(v, str) and v.strip() == v and v.isprintable() for v in row.values())
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", row["workspace"])
                or not re.fullmatch(r"P-[a-zA-Z0-9-]{1,62}", row["project"])
                or not 1 <= len(row["owner"]) <= 128
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", row["secret_env"])):
            raise ValueError
        scope = row["workspace"], row["project"]
        url = row["url"]
        target = urlsplit(url)
        if (scope in channels or len(url) > 2048 or not target.path.strip("/")
                or not (is_remote_endpoint(url) or is_local_endpoint(url) and target.hostname == "127.0.0.1")):
            raise ValueError
        key = os.environ.get(row["secret_env"], "").encode()
        if len(key) < 32 or not key.strip():
            raise ValueError
        fingerprint = hmac.digest(key, b"rdplatform/canary-channel/v1\0" + _encode(row), "sha256").hex()
        channels[scope] = Channel(**row, fingerprint=fingerprint), key
    return channels


def configured():
    """Return only scope and binding data. No key material leaves this module."""
    try:
        return {scope: channel for scope, (channel, _) in _channels().items()}
    except (ValueError, RecursionError):
        raise ValueError("灰度通知配置无效，请核对唯一项目、固定地址及签名密钥") from None


def _connect(target, deadline):
    # DNS and TLS setup can exceed a socket's per-operation timeout. The helper
    # thread may only connect, never send a delayed event after the deadline.
    ready = Future()

    def dial():
        try:
            if target.scheme == "https":
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.load_default_certs()
                conn = HTTPSConnection(target.hostname, target.port, timeout=TIMEOUT, context=context)
            else:
                conn = HTTPConnection("127.0.0.1", target.port, timeout=TIMEOUT)
            conn.connect()
            if monotonic() >= deadline:
                conn.close()
                raise TimeoutError
            ready.set_result(conn)
        except (OSError, HTTPException, ValueError):
            ready.set_exception(DeliveryError("通知连接失败"))

    Thread(target=dial, daemon=True).start()
    return ready.result(timeout=deadline - monotonic())


def _signature(key, raw):
    return "sha256=" + hmac.digest(key, raw, "sha256").hex()


def _post(channel, event, raw, key, authorized):
    target = urlsplit(channel.url)
    deadline = monotonic() + TIMEOUT
    with closing(_connect(target, deadline)) as conn:
        sock = conn.sock

        def interrupt():
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

        timer = Timer(deadline - monotonic(), interrupt)
        timer.daemon = True
        timer.start()
        try:
            # Check the operator's binding again after the potentially slow connection.
            if authorized is not None and (not callable(authorized) or authorized() is not True):
                raise AuthorityChanged("灰度通知发送授权已变化")
            if monotonic() >= deadline or configured().get((channel.workspace, channel.project)) != channel:
                raise ValueError
            conn.request("POST", target.path, body=raw, headers={
                "Content-Type": "application/json", "Idempotency-Key": event, "X-RD-Signature": _signature(key, raw)})
            with conn.getresponse() as response:
                if response.status not in (200, 201):
                    raise ValueError
                length = response.getheader("Content-Length")
                if length is not None and ("Transfer-Encoding" in response.headers
                                           or not re.fullmatch(r"[0-9]+", length)
                                           or int(length) != response.length or int(length) > MAX_ACK):
                    raise ValueError
                data = response.read(MAX_ACK + 1)
                if (monotonic() >= deadline or len(data) > MAX_ACK or response.length
                        or not hmac.compare_digest(response.getheader("X-RD-Signature", ""), _signature(key, data))):
                    raise ValueError
                return data
        finally:
            timer.cancel()


def send(channel, payload, *, authorized=None):
    """Return the digest of the exact signed acknowledgement, or fail without echoing peer data."""
    try:
        scope = channel.workspace, channel.project
        current, key = _channels()[scope]
        if (current != channel or not isinstance(payload, dict)
                or not re.fullmatch(r"[a-f0-9]{64}", payload["id"])
                or any(name in payload and payload[name] != getattr(channel, name)
                       for name in ("workspace", "project", "owner"))):
            raise ValueError
        event = payload["id"]
        data = _post(channel, event, _encode(payload), key, authorized)
        ack = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        if (not isinstance(ack, dict) or set(ack) != {"id", "accepted"}
                or ack["id"] != event or ack["accepted"] is not True):
            raise ValueError
        return sha256(data).hexdigest()
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise DeliveryError("未收到匹配的已签名灰度告警回执") from None
