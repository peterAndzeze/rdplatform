"""Forward explicitly selected visible Codex messages to the loopback platform."""

import argparse
import hmac
import json
import os
import secrets
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from . import conversation_events, conversation_semantics, conversation_turns


MAX_SELECTED_RECORD = 131_072


def _record(raw, kind):
    if len(raw) > MAX_SELECTED_RECORD:
        raise ValueError("选中的会话记录过大")
    try:
        row = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise ValueError("选中的会话记录须为 UTF-8 JSON") from None
    if not isinstance(row, dict) or row.get("type") != kind or not isinstance(row.get("payload"), dict):
        raise ValueError("选中的会话记录类型无效")
    return row["payload"]


def _excerpt(raw, role, selection, limit):
    item = _record(raw, "response_item")
    if (item.get("type") != "message" or item.get("role") != role
            or role == "assistant" and item.get("phase") not in {"final_answer", "commentary"}):
        raise ValueError("只能选择可见的用户发言和 AI 回复")
    parts = item.get("content")
    if not isinstance(parts, list):
        raise ValueError("选中的会话消息没有可见文本")
    content_type = "input_text" if role == "user" else "output_text"
    text_parts = [part["text"] for part in parts if isinstance(part, dict)
                  and part.get("type") == content_type and isinstance(part.get("text"), str)]
    _, start, end = selection
    if not 0 <= start < end or end - start > limit:
        raise ValueError("节选范围超出所选消息或长度限制")
    offset = 0
    for part in text_parts:
        if offset <= start < end <= offset + len(part):
            if part.lstrip().startswith(("<environment_context>", "<send_user_message_question_reply>")):
                raise ValueError("请直接选择用户发言")
            snippet = part[start - offset:end - offset]
            break
        offset += len(part) + 1
    else:
        raise ValueError("节选必须落在同一段可见文本内")
    if not snippet.strip():
        raise ValueError("节选须包含可见文本")
    try:
        snippet.encode("utf-8")
    except UnicodeError:
        raise ValueError("选中的节选须为 UTF-8") from None
    return item.get("id"), snippet


def selected_excerpts(transcript, channel, user, assistant):
    """Read only the selected message records and the transcript's binding header."""
    if not 1 < assistant[0] < user[0]:
        raise ValueError("先选择较早的 AI 回复，再选择用户发言")
    user_item = assistant_item = None
    with transcript.open("rb") as source:
        if _record(source.readline(MAX_SELECTED_RECORD + 1), "session_meta").get("id") != channel:
            raise ValueError("会话记录与来源通道不匹配")
        for line, raw in enumerate(source, 2):
            if line == assistant[0]:
                _, assistant_item = _excerpt(raw, "assistant", assistant, 160)
            if line == user[0]:
                user_item = _excerpt(raw, "user", user, 240)
                break
    if user_item is None or assistant_item is None or not isinstance(user_item[0], str) or not user_item[0]:
        raise ValueError("缺少已选消息或稳定消息标识")
    return user_item[0], user_item[1], assistant_item


def _authenticate_listener(conn, path, port, source, secret):
    nonce = secrets.token_hex(32)
    conn.connect()
    sock = conn.sock
    conn.request("GET", path + "/challenge", headers={"X-Conversation-Nonce": nonce})
    with conn.getresponse() as response:
        result = json.loads(response.read(4096)) if response.status == 200 else {}
    proof = result.get("proof") if isinstance(result, dict) else None
    if (sock is None or conn.sock is not sock or not isinstance(proof, str)
            or not conversation_events.PEER_NONCE.fullmatch(proof)
            or not hmac.compare_digest(proof, conversation_events.peer_proof(secret, source, port, nonce))):
        raise ValueError("本机监听端无法验证为已授权的研发平台")


def _send(port, source, payload, secret):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = "sha256=" + hmac.digest(secret.encode(), raw, "sha256").hex()
    path = f"/api/improvement/conversations/{source}"
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=65)) as conn:
            if payload["action"] == conversation_semantics.ANALYZE:
                _authenticate_listener(conn, path, port, source, secret)
            conn.request("POST", path, raw,
                         {"Content-Type": "application/json", "X-Conversation-Signature-256": signature})
            with conn.getresponse() as response:
                if response.status != 202:
                    raise ValueError(f"本机平台返回 HTTP {response.status}，可按原选择重试")
                result = json.loads(response.read(4096))
    except (OSError, HTTPException):
        raise ValueError("无法连接本机平台，可按原选择重试") from None
    if not isinstance(result, dict) or result.get("status") not in {"accepted", "observed", "duplicate"}:
        raise ValueError("本机平台拒收，请核对来源授权、需求版本及回执")
    return result["status"]


def forward(*, transcript, channel, source, run, version, grant_revision, semantic_revision, reference, user, assistant,
            secret, port, participant=None, reference_role="tool", reference_revision=None):
    if (not conversation_events.ALIAS.fullmatch(source)
            or not all(conversation_events.COORDINATE.fullmatch(key) for key in (channel, run, reference))
            or not all(type(number) is int and number > 0 for number in (version, grant_revision, semantic_revision))
            or not 1 <= port <= 65535 or len(secret) < 32 or reference_role not in {"tool", "assistant"}
            or reference_revision is not None and (type(reference_revision) is not int or reference_revision <= 0)):
        raise ValueError("本机会话来源、回执或授权配置无效")
    message_id, user_text, assistant_text = selected_excerpts(transcript, channel, user, assistant)
    binding = json.dumps([source, channel, run, version, grant_revision, semantic_revision, message_id])
    message = str(uuid5(NAMESPACE_URL, "rdplatform/local-codex/" + binding))
    base = {"source": source, "channel": channel, "run": run, "version": version,
            "grant_revision": grant_revision, "message": message}
    user_fragment = {"index": 0, "count": 2, "role": "user", "signal": "unclassified"}
    if participant:
        user_fragment["speaker"] = hmac.digest(
            secret.encode(), json.dumps(["conversation-participant", channel, participant]).encode(), "sha256").hex()
    receipt = {"index": 1, "count": 2, "role": reference_role, "reference": reference}
    if reference_revision is not None:
        receipt["reference_revision"] = reference_revision
    for fragment in (user_fragment, receipt):
        _send(port, source, base | {"action": conversation_turns.FRAGMENT} | fragment, secret)
    status = _send(port, source, base | {"action": conversation_semantics.ANALYZE, "semantic_revision": semantic_revision,
                   "user_excerpt": user_text, "assistant_excerpt": assistant_text}, secret)
    return {"message": message, "status": status}


def _selection(value):
    try:
        line, start, end = (int(part) for part in value.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError("节选格式为 行号:起始字符:结束字符") from None
    return line, start, end


def main():
    parser = argparse.ArgumentParser(description="把明确选中的 Codex 会话轮次签名提交到本机研发平台")
    parser.add_argument("transcript", type=Path)
    for field in ("source", "channel", "run", "reference", "secret-env"):
        parser.add_argument("--" + field, required=True)
    for field in ("version", "grant-revision", "semantic-revision"):
        parser.add_argument("--" + field, required=True, type=int)
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--reference-role", choices=("tool", "assistant"), default="tool")
    parser.add_argument("--reference-revision", type=int)
    parser.add_argument("--participant")
    for role in ("user", "assistant"):
        parser.add_argument("--" + role, type=_selection, required=True, metavar="LINE:START:END")
    args = vars(parser.parse_args())
    secret = os.environ.get(args.pop("secret_env"), "")
    try:
        print(json.dumps(forward(**args, secret=secret)))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
