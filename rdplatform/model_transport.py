"""Direct OpenAI-compatible requests for registered model endpoints."""

import http.client
import json
import os
import re
import socket
import ssl
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from urllib.error import URLError
from urllib.parse import urlsplit

from . import managed_qwen

_MAX_RESPONSE = 1_048_576
_LOOPBACK_AUTHORITY = re.compile(r"(?:127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
_HTTPS_AUTHORITY = re.compile(r"(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:.]+\])(?::[0-9]{1,5})?")
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_BASE_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)*/?")
_CHAT_OBSERVER = ContextVar("model_chat_observer", default=None)


def _endpoint(value, scheme):
    if (not isinstance(value, str) or not value.startswith(scheme + "://")
            or not re.fullmatch(r"[!-~]+", value) or "?" in value or "#" in value):
        return None
    try:
        endpoint = urlsplit(value)
        port = endpoint.port
    except ValueError:
        return None
    authority = _LOOPBACK_AUTHORITY if scheme == "http" else _HTTPS_AUTHORITY
    if (not authority.fullmatch(endpoint.netloc) or port == 0
            or not _BASE_PATH.fullmatch(endpoint.path)
            or {".", ".."}.intersection(endpoint.path.split("/"))):
        return None
    if scheme == "https" and not endpoint.netloc.startswith("["):
        host = endpoint.hostname
        if len(host) > 253 or any(not _HOST_LABEL.fullmatch(label) for label in host.split(".")):
            return None
    return endpoint


def is_local_endpoint(value):
    return _endpoint(value, "http") is not None


def is_remote_endpoint(value):
    return _endpoint(value, "https") is not None


class ModelHTTPError(URLError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"模型端点返回 HTTP {code}")


class _LoopbackConnection(http.client.HTTPConnection):
    def connect(self):
        family = socket.AF_INET6 if self.host == "::1" else socket.AF_INET
        connection = socket.socket(family, socket.SOCK_STREAM)
        try:
            connection.settimeout(self.timeout)
            connection.connect((self.host, self.port))
        except OSError:
            connection.close()
            raise
        self.sock = connection


class _ManagedConnection(http.client.HTTPConnection):
    def __init__(self, host, port, *, timeout, directory, model):
        super().__init__(host, port, timeout=timeout)
        self.directory = directory
        self.model = model

    def connect(self):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(self.timeout)
            managed_qwen.connect(connection, self.directory, model=self.model)
        except OSError:
            connection.close()
            raise
        self.sock = connection


@contextmanager
def observe_chat(observer, *, require_authorization=False):
    """Observe and enforce experiment requests without changing other workers' transport."""
    token = _CHAT_OBSERVER.set((observer, require_authorization))
    try:
        yield
    finally:
        _CHAT_OBSERVER.reset(token)


def chat(model, payload, *, authorize=None, timeout=125):
    """Send the payload once. Authorize the body write before reading any response."""
    observation = _CHAT_OBSERVER.get()
    if observation is None:
        return _request(model, payload, authorize=authorize, timeout=timeout, is_probe=False)
    observer, require_authorization = observation
    if require_authorization and not callable(authorize):
        raise ValueError("预检评测模型请求缺少发送授权检查")
    observer(model, payload, None)
    reply = _request(model, payload, authorize=authorize, timeout=timeout, is_probe=False)
    observer(model, payload, reply)
    return reply


def probe(model, *, timeout=12):
    """Send a constant connectivity fixture without any project context."""
    return _request(model, {
        "model": model["model"],
        "messages": [{"role": "user", "content": "Reply with OK only."}],
        "max_tokens": 16,
    }, authorize=None, timeout=timeout, is_probe=True)


def _request(model, payload, *, authorize, timeout, is_probe):
    provider = model.get("provider", "chat")
    base = model.get("base_url")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    setup_timeout = min(timeout, 10)
    if provider == "local":
        endpoint = _endpoint(base, "http")
        if endpoint is None or "token_env" in model:
            raise ValueError("本地模型必须使用回环 HTTP 地址且无需模型密钥")
        if model.get("runtime") == managed_qwen.RUNTIME:
            directory = model.get("runtime_dir")
            if not isinstance(directory, str) or not os.path.isabs(directory):
                raise ValueError("缺少 Qwen 受管进程运行目录")
            connection = _ManagedConnection(endpoint.hostname, endpoint.port or 80,
                                            timeout=setup_timeout, directory=directory, model=model.get("model"))
        elif "runtime" in model or model.get("id") == "local-qwen":
            raise ValueError("未配置 Qwen 受管进程")
        else:
            connection = _LoopbackConnection(endpoint.hostname, endpoint.port or 80, timeout=setup_timeout)
    elif provider == "chat":
        endpoint = _endpoint(base, "https")
        if endpoint is None:
            raise ValueError("外部模型必须使用有效的 HTTPS 地址")
        if not is_probe and authorize is None:
            raise PermissionError("外部模型请求需要外发授权")
        token = os.environ.get(model.get("token_env", ""))
        if not token:
            raise ValueError("模型密钥未配置")
        if not re.fullmatch(r"[!-~]+", token):
            raise ValueError("模型密钥格式无效")
        headers["Authorization"] = f"Bearer {token}"
        # Avoid proxy resolution and SSLKEYLOGFILE. The TLS client checks the configured hostname.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        connection = http.client.HTTPSConnection(
            endpoint.hostname, endpoint.port or 443, timeout=setup_timeout, context=context,
        )
    else:
        raise ValueError("模型执行端不支持 HTTP 请求")
    body = json.dumps(payload, ensure_ascii=False).encode()
    path = endpoint.path.rstrip("/") + "/chat/completions"
    try:
        with closing(connection):
            with authorize() if authorize is not None else nullcontext():
                connection.request("POST", path, body=body, headers=headers)
            connection.sock.settimeout(timeout)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise ModelHTTPError(response.status)
                raw = response.read(_MAX_RESPONSE + 1)
    except http.client.HTTPException as error:
        raise URLError("模型 HTTP 响应无效") from error
    if len(raw) > _MAX_RESPONSE:
        raise ValueError("模型响应超过大小限制")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("模型响应不是 JSON 对象")
    return result
