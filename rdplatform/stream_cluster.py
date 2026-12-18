"""Operator-bound Redis Streams over a Sentinel replication group.

Resolve each operation independently. Never blindly resend XADD, XREADGROUP or XACK
on transport failure. Reconcile the operation with the business service first.
"""
from collections import Counter
from contextlib import contextmanager
import ipaddress
import re
import socket
import ssl

from .domain import PlatformError
from .stream_inbox import Streams, _ENTRY, _NAME, _body, _id, _namespace, _reply, _require


class ClusterUnavailable(OSError):
    """A write may have reached the primary even when its reply is missing."""


def _addresses(items, minimum, loopback):
    _require(isinstance(items, (tuple, list)) and minimum <= len(items) <= 9)
    result = []
    for pair in items:
        _require(isinstance(pair, (tuple, list)) and len(pair) == 2)
        host, port = pair
        _require(isinstance(host, str) and type(port) is int and 0 < port < 65536)
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            raise PlatformError("使用固定 IPv4 地址登记消息节点") from None
        _require(not ip.is_unspecified and not ip.is_multicast and str(ip) == host)
        _require(not loopback or host == "127.0.0.1", "跨主机连接必须使用 TLS")
        result.append((host, port))
    _require(len(set(result)) == len(result), "消息节点地址不能重复")
    return tuple(result)


def _call(sock, reader, *parts):
    fields = [p if isinstance(p, bytes) else str(p).encode() for p in parts]
    sock.sendall(b"*%d\r\n" % len(fields) +
                 b"".join(b"$%d\r\n" % len(p) + p + b"\r\n" for p in fields))
    return _reply(reader)


class SentinelStreams(Streams):
    """Static endpoint allowlist, authenticated majority, verified primary and WAIT.

    Supply three or more distinct Sentinel endpoints and at least two data nodes.
    Remote nodes need an IP subject alternative name. Credentials are supplied
    by the operator only and should be scoped by Redis ACL to the allowed key.
    """

    def __init__(self, scope, channel, group, *, sentinels, nodes, master, password,
                 sentinel_password, username="default", sentinel_username="default",
                 cafile=None, loopback=False, replicas=1):
        self.stream = "rd:" + _namespace(scope, channel, group)
        self.group = group
        self._cursor = "0-0"
        _require(type(loopback) is bool and not (loopback and cafile is not None))
        self._sentinels = _addresses(sentinels, 3, loopback)
        self._nodes = _addresses(nodes, 2, loopback)
        _require(set(self._nodes).isdisjoint(self._sentinels))
        _require(type(replicas) is int and 1 <= replicas < len(self._nodes))
        _require(all(_id(value, _NAME) for value in (master, username, sentinel_username)))
        _require(all(isinstance(p, str) and 0 < len(p) <= 1024 for p in (password, sentinel_password))
                 and password != sentinel_password, "请分开配置哨兵和消息节点的凭证")
        self._credentials = username, password
        self._sentinel_credentials = sentinel_username, sentinel_password
        self._master = master
        self._replicas = replicas
        self._election = None
        self._tls = None
        if not loopback:
            self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            self._tls.minimum_version = ssl.TLSVersion.TLSv1_2
            if cafile is None:
                self._tls.load_default_certs()
            else:
                self._tls.load_verify_locations(cafile=cafile)

    @contextmanager
    def _connect(self, endpoint, credentials):
        with socket.create_connection(endpoint, timeout=1.5) as conn:
            sock = self._tls.wrap_socket(conn, server_hostname=endpoint[0]) if self._tls else conn
            with sock, sock.makefile("rb") as reader:
                _require(_call(sock, reader, "AUTH", *credentials) == b"OK")
                yield sock, reader

    def _vote(self, sentinel):
        with self._connect(sentinel, self._sentinel_credentials) as conn:
            fields = _call(*conn, "SENTINEL", "MASTER", self._master)
        _require(isinstance(fields, list) and all(type(v) is bytes for v in fields))
        row = dict(zip(fields[::2], fields[1::2]))
        _require(2*len(row) == len(fields) and row.get(b"name") == self._master.encode()
                 and row.get(b"flags") == b"master")
        address = (row[b"ip"].decode("ascii"), int(row[b"port"]))
        _require(address in self._nodes and re.fullmatch(rb"[0-9a-f]{40}", row[b"runid"]))
        _require(re.fullmatch(rb"[0-9]{1,20}", row[b"config-epoch"]))
        return int(row[b"config-epoch"]), address, row[b"runid"]

    def _resolve(self):
        votes = Counter()
        for sentinel in self._sentinels:
            try:
                candidate = self._vote(sentinel)
            except (OSError, PlatformError, ValueError, KeyError):
                continue
            votes[candidate] += 1
            if votes[candidate] > len(self._sentinels)//2:
                previous = self._election
                # A fast restart can change run_id at the same address and epoch.
                # A different primary address, however, requires a newer election.
                if previous and candidate[:2] != previous and candidate[0] <= previous[0]:
                    break
                self._election = candidate[:2]
                return candidate
        raise ClusterUnavailable("无法确认消息主节点，多数哨兵未达成有效共识")

    @contextmanager
    def _primary(self):
        _, address, run_id = self._resolve()
        try:
            with self._connect(address, self._credentials) as conn:
                role = _call(*conn, "ROLE")
                _require(isinstance(role, list) and role and role[0] == b"master")
                info = _call(*conn, "INFO", "server")
                _require(isinstance(info, bytes) and b"run_id:"+run_id in info.splitlines())
                yield address, conn
        except (OSError, PlatformError) as exc:
            raise ClusterUnavailable("消息节点或副本确认异常，需重新核对处理结果") from exc

    def primary(self):
        with self._primary() as (address, _):
            return address[1]

    def acknowledged(self, entry, body):
        """Resolve an uncertain XACK after an observed delivery and verified business result.

        An empty pending list alone cannot distinguish a lost stream, a different
        group or an entry that has never been delivered. Read all three facts in
        one primary snapshot. Operators must not advance the group by hand.
        """
        _require(_id(entry, _ENTRY))
        expected = _body(body)
        with self._primary() as (_, conn):
            _require(_call(*conn, "MULTI") == b"OK")
            for command in (("XRANGE", self.stream, entry, entry, "COUNT", 1),
                            ("XPENDING", self.stream, self.group, entry, entry, 1),
                            ("XINFO", "GROUPS", self.stream)):
                _require(_call(*conn, *command) == b"QUEUED")
            snapshot = _call(*conn, "EXEC")
        _require(isinstance(snapshot, list) and len(snapshot) == 3)
        rows, pending, groups = snapshot
        if pending != [] or not rows:
            return False
        key, stored = self._one(rows)
        if key != entry or _body(stored) != expected:
            return False
        for fields in groups:
            group = dict(zip(fields[::2], fields[1::2]))
            if group.get(b"name") == self.group.encode():
                last = group[b"last-delivered-id"].decode("ascii")
                _require(_id(last, _ENTRY))
                return tuple(map(int, entry.split("-"))) <= tuple(map(int, last.split("-")))
        return False

    def _request(self, *args, timeout=5):
        _require(args[0] in {"XGROUP", "XADD", "XREADGROUP", "XAUTOCLAIM", "XPENDING", "XACK"})
        with self._primary() as (_, conn):
            conn[0].settimeout(timeout)
            result = _call(*conn, *args)
            if args[0] != "XPENDING" and result is not None and result != b"BUSYGROUP":
                # WAIT refers to the last write on this exact connection.
                replicas = _call(*conn, "WAIT", self._replicas, 2000)
                _require(type(replicas) is int and replicas >= self._replicas)
            return result
