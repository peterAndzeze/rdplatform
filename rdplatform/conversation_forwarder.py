"""Forward explicitly selected visible Codex messages to the loopback platform."""

import argparse
import hmac
import json
import os
import secrets
import sqlite3
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import sleep
from uuid import NAMESPACE_URL, uuid5

from . import conversation_events, conversation_semantics, conversation_turns


MAX_SELECTED_RECORD = 131_072
MAX_REPLY = 4096
TERMINAL_HTTP = {400, 401, 403, 404, 405, 409, 410, 413, 415, 422}


class RetryableSend(ValueError):
    def __init__(self, reason):
        super().__init__("本机接收回执暂未确认，可按原选择重试")
        self.reason = reason


class RejectedSend(ValueError):
    def __init__(self, reason):
        super().__init__("本机平台拒收，请核对来源授权、需求版本及回执")
        self.reason = reason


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
    return _selected_excerpts(transcript, channel, user, assistant)[:3]


def _selected_excerpts(transcript, channel, user, assistant, offsets=None):
    if not 1 < assistant[0] < user[0]:
        raise ValueError("先选择较早的 AI 回复，再选择用户发言")
    chosen = (assistant, user)
    records = []
    with transcript.open("rb") as source:
        if _record(source.readline(MAX_SELECTED_RECORD + 1), "session_meta").get("id") != channel:
            raise ValueError("会话记录与来源通道不匹配")
        if offsets is None:
            positions = []
            for line in range(2, user[0] + 1):
                selected = line in (assistant[0], user[0])
                if selected:
                    positions.append(source.tell())
                raw = source.readline(MAX_SELECTED_RECORD + 1) if selected else source.readline()
                if not raw:
                    break
                if selected:
                    records.append(raw)
            offsets = positions
        else:
            header_end = source.tell()
            for offset in offsets:
                if offset < header_end:
                    raise ValueError("原会话选段位置已变化")
                source.seek(offset - 1)
                if source.read(1) != b"\n":
                    raise ValueError("原会话选段位置已变化")
                records.append(source.readline(MAX_SELECTED_RECORD + 1))
    if len(records) != len(chosen):
        raise ValueError("缺少已选消息或稳定消息标识")
    _, assistant_text = _excerpt(records[0], "assistant", assistant, 160)
    message_id, user_text = _excerpt(records[1], "user", user, 240)
    if not isinstance(message_id, str) or not message_id:
        raise ValueError("缺少已选消息或稳定消息标识")
    return message_id, user_text, assistant_text, offsets


def _read_reply(response):
    declared = response.length
    raw = response.read(MAX_REPLY + 1)
    if len(raw) > MAX_REPLY or type(declared) is int and len(raw) != declared:
        raise RetryableSend("response_unconfirmed")
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError):
        raise RetryableSend("response_unconfirmed") from None


def _authenticate_listener(conn, path, port, source, secret):
    nonce = secrets.token_hex(32)
    conn.connect()
    sock = conn.sock
    conn.request("GET", path + "/challenge", headers={"X-Conversation-Nonce": nonce})
    with conn.getresponse() as response:
        result = _read_reply(response) if response.status == 200 else {}
    proof = result.get("proof") if isinstance(result, dict) else None
    if (sock is None or conn.sock is not sock or not isinstance(proof, str)
            or not conversation_events.PEER_NONCE.fullmatch(proof)
            or not hmac.compare_digest(proof, conversation_events.peer_proof(secret, source, port, nonce))):
        raise RetryableSend("peer_unverified")


def _send(port, source, payload, secret, *, verify_peer=False):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = "sha256=" + hmac.digest(secret.encode(), raw, "sha256").hex()
    path = f"/api/improvement/conversations/{source}"
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=65)) as conn:
            if verify_peer or payload["action"] == conversation_semantics.ANALYZE:
                _authenticate_listener(conn, path, port, source, secret)
            conn.request("POST", path, raw,
                         {"Content-Type": "application/json", "X-Conversation-Signature-256": signature})
            with conn.getresponse() as response:
                if response.status != 202:
                    if response.status in TERMINAL_HTTP:
                        raise RejectedSend("receiver_rejected")
                    raise RetryableSend("receiver_unavailable")
                result = _read_reply(response)
    except (OSError, HTTPException):
        raise RetryableSend("connection_unconfirmed") from None
    status = result.get("status") if isinstance(result, dict) else None
    if status == "ignored":
        raise RejectedSend("receiver_rejected")
    if status not in ("accepted", "observed", "duplicate"):
        raise RetryableSend("response_unconfirmed")
    return status


def _prepare(*, transcript, channel, source, run, version, grant_revision, semantic_revision, reference, user, assistant,
             secret, port, participant=None, reference_role="tool", reference_revision=None, offsets=None, speaker=None):
    if (not conversation_events.ALIAS.fullmatch(source)
            or not all(conversation_events.COORDINATE.fullmatch(key) for key in (channel, run, reference))
            or not all(type(number) is int and number > 0 for number in (version, grant_revision, semantic_revision))
            or not 1 <= port <= 65535 or len(secret) < 32 or reference_role not in {"tool", "assistant"}
            or reference_revision is not None and (type(reference_revision) is not int or reference_revision <= 0)):
        raise ValueError("本机会话来源、回执或授权配置无效")
    message_id, user_text, assistant_text, offsets = _selected_excerpts(transcript, channel, user, assistant, offsets)
    binding = json.dumps([source, channel, run, version, grant_revision, semantic_revision, message_id])
    message = str(uuid5(NAMESPACE_URL, "rdplatform/local-codex/" + binding))
    base = {"source": source, "channel": channel, "run": run, "version": version,
            "grant_revision": grant_revision, "message": message}
    user_fragment = {"index": 0, "count": 2, "role": "user", "signal": "unclassified"}
    if participant:
        speaker = hmac.digest(
            secret.encode(), json.dumps(["conversation-participant", channel, participant]).encode(), "sha256").hex()
    if speaker:
        user_fragment["speaker"] = speaker
    receipt = {"index": 1, "count": 2, "role": reference_role, "reference": reference}
    if reference_revision is not None:
        receipt["reference_revision"] = reference_revision
    fragments = [base | {"action": conversation_turns.FRAGMENT} | fragment for fragment in (user_fragment, receipt)]
    semantic = base | {"action": conversation_semantics.ANALYZE, "semantic_revision": semantic_revision,
                       "user_excerpt": user_text, "assistant_excerpt": assistant_text}
    return message, [*fragments, semantic], offsets


def forward(*, secret, **selection):
    message, packets, _ = _prepare(secret=secret, **selection)
    for packet in packets:
        status = _send(selection["port"], selection["source"], packet, secret)
    return {"message": message, "status": status}


def _selection(value):
    try:
        line, start, end = (int(part) for part in value.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError("节选格式为 行号:起始字符:结束字符") from None
    return line, start, end


def _selection_arguments(parser):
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


def _outbox_args(command, argv):
    from .conversation_outbox import ConversationOutbox

    parser = argparse.ArgumentParser(prog=f"conversation_forwarder {command}")
    parser.add_argument("--outbox", type=Path, required=True)
    if command == "enqueue":
        _selection_arguments(parser)
    elif command == "serve":
        parser.add_argument("--once", action="store_true")
    else:
        parser.add_argument("--message")
    args = vars(parser.parse_args(argv))
    try:
        outbox = ConversationOutbox(args.pop("outbox"))
        if command == "serve":
            once = args["once"]
            while True:
                result = outbox.tick()
                if once or result is not None:
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                if once:
                    return
                if result is None:
                    sleep(0.5)
        result = outbox.enqueue(**args) if command == "enqueue" else outbox.status(**args)
        print(json.dumps(result, ensure_ascii=False))
    except KeyboardInterrupt:
        return
    except (OSError, sqlite3.Error):
        parser.exit(1, "无法访问本机会话发送队列或选定记录\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in {"enqueue", "serve", "status"}:
        return _outbox_args(argv[0], argv[1:])
    parser = argparse.ArgumentParser(description="把明确选中的 Codex 会话轮次签名提交到本机研发平台",
                                     epilog="持久队列子命令：enqueue, serve, status，分别运行 --help 查看参数。")
    _selection_arguments(parser)
    args = vars(parser.parse_args(argv))
    secret = os.environ.get(args.pop("secret_env"), "")
    try:
        print(json.dumps(forward(**args, secret=secret)))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
