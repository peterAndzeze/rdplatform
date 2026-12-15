"""Single-issuer OpenID Connect authorization-code login with pinned RS256 keys."""

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from concurrent.futures import Future
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus, urlencode, urlsplit

from .domain import PlatformError
from .model_transport import is_local_endpoint, is_remote_endpoint


_FLOW_SECONDS = 300
_EXCHANGE_TIMEOUT = 8
_MAX_RESPONSE = 65536
_REQUIRED = {"issuer", "authorization_endpoint", "token_endpoint", "client_id", "public_keys"}


def _encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if _encode(raw) != value:
        raise ValueError
    return raw


def _object(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    def invalid_number(_):
        raise ValueError

    result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_number)
    if not isinstance(result, dict):
        raise ValueError
    return result


def _openssl(*args, data):
    return subprocess.run(
        ["/usr/bin/openssl", *args], input=data, timeout=4, capture_output=True,
        check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ).stdout


def _key(path):
    if not isinstance(path, str) or not Path(path).is_absolute() or not Path(path).is_file():
        raise ValueError
    with open(path, "rb") as pem:
        material = pem.read(16385)
    if len(material) > 16384 or not material.startswith(b"-----BEGIN PUBLIC KEY-----"):
        raise ValueError
    info = _openssl("rsa", "-pubin", "-text", "-noout", data=material)
    match = re.match(rb"(?:RSA )?Public-Key: \((\d+) bit\)", info)
    if not match or not 2048 <= int(match[1]) <= 8192:
        raise ValueError
    return material, (int(match[1]) + 7) // 8


def _verify(key, content, signature):
    material, size = key
    if len(signature) != size:
        raise ValueError
    # Use the pinned bytes from startup, never an IdP-supplied path or key. The
    # signed claims travel on stdin, not in process arguments or scratch files.
    with tempfile.TemporaryDirectory() as directory:
        public, sig = Path(directory) / "public.pem", Path(directory) / "signature"
        public.write_bytes(material)
        sig.write_bytes(signature)
        _openssl("dgst", "-sha256", "-verify", str(public), "-sigopt", "rsa_padding_mode:pkcs1",
                 "-signature", str(sig), data=content)


def _endpoint(url, loopback):
    return (isinstance(url, str) and len(url) <= 2048 and
            (is_remote_endpoint(url) or loopback and is_local_endpoint(url) and urlsplit(url).hostname == "127.0.0.1"))


def _credential(env):
    if not isinstance(env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", env):
        raise ValueError
    value = os.environ.get(env, "")
    if not value.strip() or len(value) > 4096 or not value.isprintable():
        raise ValueError
    return value


def _connect(target, deadline):
    # A blocked DNS lookup can outlive the request. The helper has no code,
    # verifier or client secret and cannot perform a late token exchange.
    ready = Future()

    def dial():
        try:
            if target.scheme == "https":
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.load_default_certs()
                conn = http.client.HTTPSConnection(target.hostname, target.port, timeout=_EXCHANGE_TIMEOUT, context=context)
            else:
                conn = http.client.HTTPConnection(target.hostname, target.port, timeout=_EXCHANGE_TIMEOUT)
            conn.connect()
            if time.monotonic() >= deadline:
                conn.close()
                raise TimeoutError
            ready.set_result(conn)
        except (OSError, http.client.HTTPException, ValueError):
            ready.set_exception(ConnectionError())

    threading.Thread(target=dial, daemon=True).start()
    return ready.result(timeout=deadline - time.monotonic())


def _token_reply(response):
    if response.status != 200 or response.headers.get_content_type() != "application/json":
        raise ValueError
    lengths = response.headers.get_all("Content-Length", [])
    if lengths and (len(lengths) != 1 or "Transfer-Encoding" in response.headers
                    or not re.fullmatch(r"[0-9]+", lengths[0])
                    or response.length != int(lengths[0]) or response.length > _MAX_RESPONSE):
        raise ValueError
    data = response.read(_MAX_RESPONSE + 1)
    if response.length or len(data) > _MAX_RESPONSE:
        raise ValueError
    return _object(data)


@dataclass(frozen=True, repr=False)
class _Flow:
    redirect: str
    cookie: str
    nonce: str
    verifier: str
    deadline: float
    started: float


class Client:
    """Return only the verified issuer-local subject. Roles belong to the directory."""

    @classmethod
    def from_config(cls, config):
        try:
            return cls(config)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            raise ValueError("请核对企业登录的发行方、端点、客户端和 RSA 公钥配置") from None

    def __init__(self, config):
        if (not isinstance(config, dict) or not _REQUIRED <= set(config)
                or set(config) - _REQUIRED - {"client_secret_env", "allow_loopback_http"}):
            raise ValueError
        loopback = config.get("allow_loopback_http", False)
        if type(loopback) is not bool or not all(_endpoint(config[k], loopback) for k in
                                                 ("issuer", "authorization_endpoint", "token_endpoint")):
            raise ValueError
        self.issuer = config["issuer"]
        self.client_id = config["client_id"]
        if not re.fullmatch(r"[!-~]{1,255}", self.client_id):
            raise ValueError
        self.authorization_endpoint = config["authorization_endpoint"]
        self.token_endpoint = urlsplit(config["token_endpoint"])
        self._secret_env = config.get("client_secret_env")
        if "client_secret_env" in config:
            _credential(self._secret_env)
        keys = config["public_keys"]
        if (not isinstance(keys, dict) or not 1 <= len(keys) <= 8
                or not all(re.fullmatch(r"[!-~]{1,255}", kid) for kid in keys)):
            raise ValueError
        self._keys = {kid: _key(path) for kid, path in keys.items()}
        self._lock = threading.Lock()
        self._pending = {}

    def start(self, redirect_uri):
        if (not isinstance(redirect_uri, str)
                or not _endpoint(redirect_uri.replace("http://localhost:", "http://127.0.0.1:", 1), True)):
            raise PlatformError("企业登录回调地址无效", 400)
        state, cookie, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
        current = time.monotonic()
        with self._lock:
            self._pending = {s: f for s, f in self._pending.items() if f.deadline > current}
            if len(self._pending) >= 512:
                raise PlatformError("待处理的登录过多，请稍后重试", 429)
            self._pending[state] = _Flow(redirect_uri, cookie, nonce, verifier, current + _FLOW_SECONDS, time.time())
        query = urlencode({"response_type": "code", "client_id": self.client_id, "scope": "openid",
                           "redirect_uri": redirect_uri, "state": state, "nonce": nonce,
                           "code_challenge_method": "S256", "code_challenge": _encode(hashlib.sha256(verifier.encode()).digest())})
        return self.authorization_endpoint + "?" + query, cookie

    def finish(self, query, cookie, redirect_uri):
        try:
            if not isinstance(query, dict) or not all(isinstance(v, list) and len(v) == 1 for v in query.values()):
                raise ValueError
            with self._lock:
                flow = self._pending.pop(query["state"][0], None)
            if (not flow or flow.deadline <= time.monotonic() or flow.redirect != redirect_uri
                    or not secrets.compare_digest(flow.cookie, cookie)
                    or "error" in query or "iss" in query and query["iss"] != [self.issuer]):
                raise ValueError
            code = query["code"][0]
            if not re.fullmatch(r"[!-~]{1,4096}", code):
                raise ValueError
            reply = self._exchange(flow, code)
            subject = self._subject(reply, flow, code)
            if time.monotonic() >= flow.deadline:
                raise ValueError
            return subject
        except (KeyError, TypeError, ValueError, RecursionError, OSError, http.client.HTTPException, subprocess.SubprocessError):
            raise PlatformError("企业登录未通过校验，请重新登录", 401) from None

    def _exchange(self, flow, code):
        target = self.token_endpoint
        fields = {"grant_type": "authorization_code", "redirect_uri": flow.redirect,
                  "code": code, "code_verifier": flow.verifier}
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        if self._secret_env:
            auth = quote_plus(self.client_id) + ":" + quote_plus(_credential(self._secret_env))
            headers["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
        else:
            fields["client_id"] = self.client_id

        # Direct connection only. Do not forward an authorization code or secret
        # through proxy environment variables or a token endpoint redirect.
        deadline = min(flow.deadline, time.monotonic() + _EXCHANGE_TIMEOUT)
        with closing(_connect(target, deadline)) as conn:
            sock = conn.sock

            def interrupt():
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

            timer = threading.Timer(deadline - time.monotonic(), interrupt)
            timer.daemon = True
            timer.start()
            try:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                conn.request("POST", target.path or "/", urlencode(fields), headers=headers)
                with conn.getresponse() as response:
                    result = _token_reply(response)
                if time.monotonic() >= deadline:
                    raise TimeoutError
                return result
            finally:
                timer.cancel()

    def _subject(self, reply, flow, code):
        access = reply.get("access_token")
        if ("error" in reply or not isinstance(access, str) or not re.fullmatch(r"[!-~]+", access)
                or not isinstance(reply.get("token_type"), str) or reply["token_type"].lower() != "bearer"
                or not isinstance(reply.get("id_token"), str)):
            raise ValueError
        first, second, signature = reply["id_token"].split(".")
        header = _object(_decode(first))
        if (header.get("alg") != "RS256" or header.get("typ", "JWT") != "JWT"
                or {"crit", "jku", "jwk", "x5u", "b64"}.intersection(header)):
            raise ValueError
        kid = header["kid"] if "kid" in header or len(self._keys) != 1 else next(iter(self._keys))
        _verify(self._keys[kid], (first + "." + second).encode("ascii"), _decode(signature))

        claims = _object(_decode(second))
        now = time.time()
        if (claims.get("iss") != self.issuer or claims.get("aud") not in (self.client_id, [self.client_id])
                or claims.get("azp", self.client_id) != self.client_id or claims.get("nonce") != flow.nonce
                or not isinstance(claims.get("sub"), str) or not re.fullmatch(r"[!-~]{1,255}", claims["sub"])
                or type(claims.get("iat")) is not int or type(claims.get("exp")) is not int
                or not flow.started - 60 <= claims["iat"] <= now + 60
                or claims["exp"] <= max(now, claims["iat"])
                or "nbf" in claims and (type(claims["nbf"]) is not int or claims["nbf"] > now)):
            raise ValueError
        for name, value in (("at_hash", access), ("c_hash", code)):
            if name in claims and claims[name] != _encode(hashlib.sha256(value.encode()).digest()[:16]):
                raise ValueError
        return claims["sub"]
