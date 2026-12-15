"""One-way copy to an explicitly configured Feishu Docs folder. No model calls."""
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException

from .domain import PlatformError


TYPES = {"paragraph": (2, "text"), "heading1": (3, "heading1"), "heading2": (4, "heading2"),
         "heading3": (5, "heading3"), "bullet": (12, "bullet"), "ordered": (13, "ordered"),
         "code": (14, "code"), "quote": (15, "quote"), "todo": (17, "todo")}
ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
BATCH = 40


@dataclass(frozen=True)
class Target:
    label: str
    app_id: str
    secret: str = field(repr=False)
    folder: str = field(repr=False)

    @property
    def destination(self):
        digest = hashlib.sha256(f"{self.app_id}/{self.folder}".encode()).hexdigest()
        return f"{self.label} · {digest[:12]}"


def targets(workspace):
    """Malformed or ambiguous bindings fail closed, without preventing local editing."""
    try:
        entries = json.loads(os.environ.get("AI_RD_FEISHU_DOCUMENTS_JSON", "[]"))
        if not isinstance(entries, list):
            return {}
        result = {}
        for entry in entries:
            if entry["workspace"] != workspace:
                continue
            project, label, app, folder, ref = (entry[k] for k in (
                "project", "label", "app_id", "folder_token", "app_secret_env"))
            if (not all(isinstance(v, str) and v.strip() for v in (project, label, app, folder, ref))
                    or not ID.fullmatch(app) or not ID.fullmatch(folder) or len(label) > 80
                    or not re.fullmatch(r"AI_RD_FEISHU_SECRET_[A-Z0-9_]+", ref) or project in result):
                return {}
            result[project] = Target(label.strip(), app, os.environ.get(ref, "").strip(), folder)
        return {project: item for project, item in result.items() if item.secret}
    except (TypeError, ValueError, KeyError):
        return {}


def block(item):
    number, key = TYPES[item["type"]]
    body = {"elements": [{"text_run": {"content": item["text"]}}]}
    if key == "todo":
        body["style"] = {"done": item.get("checked", False)}
    if key == "code":
        body["style"] = {"language": 1}
    return {"block_type": number, key: body}


class Refused(PlatformError):
    """A definite API refusal, as opposed to an unknown write outcome."""


def _post(path, body, token=None):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = "Bearer " + token
    connection = HTTPSConnection("open.feishu.cn", timeout=10)
    try:
        connection.request("POST", "/open-apis/" + path, json.dumps(body, ensure_ascii=False).encode(), headers)
        response = connection.getresponse()
        if response.status != 200:
            raise PlatformError("飞书连接未确认，请核对应用配置与服务状态", 502)
        data = json.loads(response.read(2_000_000))
        if not isinstance(data, dict) or type(data.get("code")) is not int:
            raise ValueError
        if data["code"] != 0:
            raise Refused("飞书拒绝写入，请核对应用权限、目录和文档版本", 502)
        return data
    except (HTTPException, OSError, ValueError, UnicodeError):
        raise PlatformError("未收到飞书的有效回执，请检查连接", 502) from None
    finally:
        connection.close()


def authenticate(target):
    reply = _post("auth/v3/tenant_access_token/internal", {"app_id": target.app_id, "app_secret": target.secret})
    token = reply.get("tenant_access_token")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,2048}", token):
        raise PlatformError("飞书应用授权失败", 502)
    return token


def create(target, token, title):
    result = _post("docx/v1/documents", {"title": title, "folder_token": target.folder}, token)
    data = result.get("data")
    doc = data.get("document") if isinstance(data, dict) else None
    identifier = doc.get("document_id") if isinstance(doc, dict) else None
    if (not isinstance(identifier, str) or not ID.fullmatch(identifier)
            or type(doc.get("revision_id")) is not int or doc["revision_id"] < 1):
        raise PlatformError("飞书新建文档回执不完整", 502)
    return identifier, doc["revision_id"]


def append(token, identifier, revision, items, nonce):
    path = (f"docx/v1/documents/{identifier}/blocks/{identifier}/children"
            f"?document_revision_id={revision}&client_token={nonce}")
    data = _post(path, {"index": -1, "children": [block(item) for item in items]}, token).get("data")
    if (not isinstance(data, dict) or not isinstance(data.get("children"), list)
            or len(data["children"]) != len(items) or type(data.get("document_revision_id")) is not int
            or data["document_revision_id"] <= revision):
        raise PlatformError("飞书正文回执不完整，已保留写入进度", 502)
    return data["document_revision_id"]
