"""Launch and verify the pinned, offline Qwen runtime on macOS."""

import argparse
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from . import managed_qwen, model_transport
from .checks import isolation_available
from .models import QWEN_MODEL, QWEN_WEIGHTS


def _port(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("端口范围须为 1–65535")
    return port


def _sandbox_profile(scratch, listen_socket):
    socket_path = json.dumps(str(listen_socket), ensure_ascii=False)
    return f"""(version 1)
(allow default)
(deny network*)
(allow network-bind network-inbound (local unix-socket (literal {socket_path})))
(deny file-write*)
(allow file-write* (subpath {json.dumps(str(scratch), ensure_ascii=False)}) (literal {socket_path}) (literal "/dev/null"))
"""


def _clear_socket(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode):
        raise ValueError("Qwen 运行目录存在不属于启动器的同名文件")
    path.unlink()


def start(binary, weights, port, *, model=QWEN_MODEL):
    port = _port(port)
    if not isolation_available():
        raise ValueError("本地 Qwen 启动器需要 macOS 进程沙箱")
    binary = Path(binary).resolve(strict=True)
    weights = Path(weights).resolve(strict=True)
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("llama-server 须为可执行文件")
    if not weights.is_file():
        raise ValueError("Qwen 权重须为本地普通文件")
    with weights.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != QWEN_WEIGHTS[model]:
            raise ValueError("Qwen 权重 SHA-256 与固定版本不一致")
    directory = managed_qwen.runtime_directory(port)
    listen_socket = directory / managed_qwen.SOCKET
    with managed_qwen.launcher_lock(directory), tempfile.TemporaryDirectory(prefix="ai-rd-qwen-") as scratch:
        scratch = Path(scratch).resolve()
        managed_qwen.clear_process(directory)
        _clear_socket(listen_socket)
        args = [
            "/usr/bin/sandbox-exec", "-p", _sandbox_profile(scratch, listen_socket), str(binary),
            "--model", str(weights), "--alias", model, "--host", str(listen_socket),
            "--ctx-size", "32768", "--parallel", "1", "--offline", "--log-disable", "--no-webui",
            "--no-slots", "--cache-ram", "0", "--slot-prompt-similarity", "0",
        ]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "en_US.UTF-8"}
        process = subprocess.Popen(
            args, cwd=scratch, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, umask=0o177,
        )
        try:
            managed_qwen.record_process(directory, process.pid, model=model)
            print(f"本地 Qwen 启动中，运行 verify --port {port} 检查是否就绪。", flush=True)
            code = process.wait()
        except KeyboardInterrupt:
            return
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            managed_qwen.clear_process(directory)
            _clear_socket(listen_socket)
        if code:
            raise ValueError(f"本地 Qwen 启动或运行失败，退出码 {code}。请检查运行时和权限。")


def verify(port, *, name=QWEN_MODEL):
    port = _port(port)
    model = {"provider": "local", "base_url": f"http://127.0.0.1:{port}/v1", "model": name,
             "runtime": managed_qwen.RUNTIME, "runtime_dir": str(managed_qwen.runtime_directory(port))}
    answer = model_transport.chat(model, {
        "model": name,
        "messages": [{"role": "user", "content": "Return a JSON object with status set to ok."}],
        "max_tokens": 32,
        "temperature": 0,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "local_runtime_probe", "strict": True,
            "schema": {"type": "object", "properties": {"status": {"type": "string", "enum": ["ok"]}},
                       "required": ["status"], "additionalProperties": False},
        }},
    }, timeout=30)
    try:
        parsed = json.loads(answer["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ValueError("本地 Qwen 探活未返回有效 JSON") from error
    if answer.get("model") != name or parsed != {"status": "ok"}:
        raise ValueError("本地端点未返回预期模型或结构化响应")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    launch = actions.add_parser("start", help="运行到收到终止信号。")
    launch.add_argument("--binary", type=Path, required=True, help="llama-server 的绝对路径。")
    launch.add_argument("--model-file", type=Path, required=True, help="本地 Qwen GGUF 权重文件。")
    launch.add_argument("--port", type=_port, default=8080)
    check = actions.add_parser("verify", help="发送固定结构化探活请求。")
    check.add_argument("--port", type=_port, default=8080)
    for action in (launch, check):
        action.add_argument("--model", choices=QWEN_WEIGHTS, default=QWEN_MODEL)
    args = parser.parse_args()
    try:
        if args.action == "start":
            def receive_sigterm(signum, frame):
                raise KeyboardInterrupt

            signal.signal(signal.SIGTERM, receive_sigterm)
            start(args.binary, args.model_file, args.port, model=args.model)
        else:
            verify(args.port, name=args.model)
            print(f"本地 Qwen 就绪，模型 {args.model} 通过结构化响应探活。")
    except OSError:
        parser.exit(1, "无法启动或访问本地 Qwen。请检查运行时文件、端口和权限。\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
