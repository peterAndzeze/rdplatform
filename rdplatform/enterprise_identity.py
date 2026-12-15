"""One explicitly configured enterprise identity provider and its signed directory feed."""

import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import parse_qs

from .domain import PlatformError
from .enterprise_directory import Directory
from .enterprise_oidc import Client


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


class Enterprise:
    @classmethod
    def configured(cls):
        raw = os.environ.get("AI_RD_ENTERPRISE_JSON")
        if raw is None:
            return None
        try:
            config = json.loads(raw, object_pairs_hook=_unique)
            if not isinstance(config, dict) or set(config) - {
                    "oidc", "label", "workspace", "groups", "owner_subjects", "sync_secret_env"}:
                raise ValueError
            return cls(config)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError("企业登录配置无效，请核对目录凭据、空间、授权和签名公钥") from None

    def __init__(self, config):
        self.client = Client.from_config(config["oidc"])
        self.directory = Directory(config["workspace"], self.client.issuer, config["label"], config["groups"],
                                   config.get("owner_subjects"), client_id=self.client.client_id)
        name = config["sync_secret_env"]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,126}", name):
            raise ValueError
        self._key = os.environ.get(name, "").encode()
        secret_env = config["oidc"].get("client_secret_env")
        if (len(self._key) < 32 or not self._key.strip()
                or secret_env and hmac.compare_digest(self._key, os.environ.get(secret_env, "").encode())):
            raise ValueError
        self._browser = secrets.token_bytes(32)

    def snapshot(self, store, headers, body):
        stamp = headers.get("X-RD-Timestamp", "")
        signature = headers.get("X-RD-Signature", "")
        if (len(headers.get_all("X-RD-Timestamp", [])) != 1 or len(headers.get_all("X-RD-Signature", [])) != 1
                or not re.fullmatch(r"[0-9]{10}", stamp) or abs(time.time()-int(stamp)) > 300
                or not re.fullmatch(r"sha256=[a-f0-9]{64}", signature)
                or not hmac.compare_digest(signature[7:], hmac.digest(self._key, stamp.encode()+b"."+body, "sha256").hex())):
            raise PlatformError("组织同步签名无效", 401)
        try:
            data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise PlatformError("组织快照无效", 400) from None
        if not isinstance(data, dict) or data.pop("complete", None) is not True:
            raise PlatformError("仅接收明确标注的完整快照", 400)
        if data.pop("workspace", None) != self.directory.workspace or data.pop("issuer", None) != self.client.issuer:
            raise PlatformError("组织快照与登录来源不匹配", 403)
        return self.directory.sync(store, data)

    def start(self, store, redirect):
        url, cookie = self.client.start(redirect)
        value = f"{self.directory.version(store)}.{cookie}"
        return url, value+"."+hmac.digest(self._browser, value.encode(), "sha256").hex()

    def finish(self, store, query, cookie, redirect):
        try:
            fields = parse_qs(query, keep_blank_values=True, max_num_fields=12, errors="strict")
            version, challenge, mac = cookie.split(".")
            expected = hmac.digest(self._browser, (version+"."+challenge).encode(), "sha256").hex()
            if not hmac.compare_digest(mac, expected):
                raise ValueError
        except (ValueError, TypeError):
            raise PlatformError("登录上下文已失效", 401) from None
        subject = self.client.finish(fields, challenge, redirect)
        return self.directory.login(store, subject, version=int(version))
