"""Private pipes to same-host native dispatch processes."""

import json
import logging
import os
import secrets
import stat
import subprocess
import sys
from dataclasses import asdict
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread


LOGGER = logging.getLogger(__name__)
STARTUP_TIMEOUT = 15
SHUTDOWN_TIMEOUT = 1
PARENT_CHECK_INTERVAL = 0.2
REPLY_LIMIT = 4096
_PARENT = "AI_RD_DISPATCH_PARENT_PID"
_IDENTIFIER = "AI_RD_DISPATCH_CLIENT_ID"
_NONCE = "AI_RD_DISPATCH_CLIENT_NONCE"


class ClientInterrupted(Exception):
    """The managed process did not return a reply for its leased job."""


def _write(stream, message):
    data = memoryview(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")
    while data:
        count = stream.write(data)
        if not count:
            raise OSError("无法写入执行客户端管道")
        data = data[count:]
    stream.flush()


def _read_replies(stream, replies):
    try:
        while line := stream.readline(REPLY_LIMIT + 1):
            if len(line) > REPLY_LIMIT or not line.endswith(b"\n"):
                break
            replies.put(json.loads(line))
    except (OSError, ValueError):
        pass
    finally:
        replies.put(None)


def _stop(process):
    try:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=SHUTDOWN_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=SHUTDOWN_TIMEOUT)
    except ProcessLookupError:
        process.poll()
    except subprocess.TimeoutExpired:
        LOGGER.warning("本机执行客户端尚未退出（PID %s）", process.pid)
    finally:
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()


class Client:
    """One supervised local process. Only the parent grants its jobs."""

    def __init__(self, name, command):
        self.identifier = name
        self.command = tuple(command)
        self._lifecycle = Lock()
        self._exchange = Lock()
        self._process = None
        self._replies = None
        self._ready = False
        self._closed = False

    def _online(self):
        return bool(self._ready and self._process and self._process.poll() is None)

    @property
    def online(self):
        with self._lifecycle:
            return self._online()

    @property
    def pid(self):
        with self._lifecycle:
            return self._process.pid if self._online() else None

    def _detach(self):
        process = self._process
        self._process = self._replies = None
        self._ready = False
        return process

    def _retire(self, process):
        with self._lifecycle:
            owned = self._detach() if self._process is process else None
        if owned:
            _stop(owned)

    def start(self):
        with self._exchange:
            with self._lifecycle:
                if self._closed:
                    raise ClientInterrupted("执行客户端已关闭")
                if self._online():
                    return
                stale = self._detach()
            if stale:
                _stop(stale)
            nonce = secrets.token_hex(32)
            env = {**os.environ, _PARENT: str(os.getpid()), _IDENTIFIER: self.identifier, _NONCE: nonce}
            with self._lifecycle:
                if self._closed:
                    raise ClientInterrupted("执行客户端已关闭")
                try:
                    process = subprocess.Popen(self.command, env=env, stdin=subprocess.PIPE,
                                               stdout=subprocess.PIPE, bufsize=0)
                except OSError as error:
                    raise ClientInterrupted("无法启动本机执行客户端") from error
                replies = SimpleQueue()
                self._process, self._replies = process, replies
                Thread(target=_read_replies, args=(process.stdout, replies), daemon=True).start()
            try:
                message = replies.get(timeout=STARTUP_TIMEOUT)
                expected = {"op": "ready", "client": self.identifier, "pid": process.pid, "nonce": nonce}
                with self._lifecycle:
                    ready = message == expected and self._process is process and process.poll() is None
                    if ready:
                        self._ready = True
                if not ready:
                    raise ClientInterrupted("本机执行客户端握手失败")
            except Empty as error:
                self._retire(process)
                raise ClientInterrupted("等待本机执行客户端启动超时") from error
            except ClientInterrupted:
                self._retire(process)
                raise

    def run(self, job):
        with self._exchange:
            with self._lifecycle:
                if not self._online():
                    raise ClientInterrupted("本机执行客户端尚未就绪")
                process, replies = self._process, self._replies
            try:
                _write(process.stdin, {"op": "run", "job": asdict(job)})
                if replies.get() != {"op": "done", "lease": job.lease}:
                    raise ClientInterrupted("执行客户端中断，未返回本轮租约的回执")
            except (OSError, ValueError) as error:
                self._retire(process)
                raise ClientInterrupted("本机执行客户端通信中断") from error
            except ClientInterrupted:
                self._retire(process)
                raise

    def close(self):
        with self._lifecycle:
            self._closed = True
            process = self._detach()
        if process:
            _stop(process)


def managed_child(name):
    """Reject accidental invocations without the launching service's pipe pair."""
    nonce = os.environ.get(_NONCE, "")
    try:
        return (os.getppid() > 1 and os.environ.get(_PARENT) == str(os.getppid())
                and os.environ.get(_IDENTIFIER) == name and len(nonce) == 64
                and all(character in "0123456789abcdef" for character in nonce)
                and stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode)
                and stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode))
    except (OSError, ValueError):
        return False


def _watch_parent(parent, stopped):
    while not stopped.wait(PARENT_CHECK_INTERVAL):
        if os.getppid() != parent:
            # The lease and the inherited file lock handle recovery after supervisor loss.
            os._exit(1)


def serve_child(dispatcher, name):
    from .workflow import StageJob

    if not managed_child(name):
        LOGGER.error("执行客户端须由本机平台进程启动")
        return 1
    nonce = os.environ.pop(_NONCE)
    parent = int(os.environ.pop(_PARENT))
    os.environ.pop(_IDENTIFIER)
    stopped = Event()
    Thread(target=_watch_parent, args=(parent, stopped), daemon=True).start()
    try:
        # Keep the protocol on non-inheritable descriptors, outside task subprocess stdio.
        with (os.fdopen(os.dup(sys.stdin.fileno()), "rb") as incoming,
              os.fdopen(os.dup(sys.stdout.fileno()), "wb") as outgoing,
              open(os.devnull, "rb") as quiet_input):
            os.dup2(quiet_input.fileno(), sys.stdin.fileno())
            os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
            _write(outgoing, {"op": "ready", "client": name, "pid": os.getpid(), "nonce": nonce})
            while line := incoming.readline():
                message = json.loads(line)
                if not isinstance(message, dict) or set(message) != {"op", "job"} or message["op"] != "run":
                    return 1
                job = StageJob(**message["job"])
                dispatcher._run_job(job)
                _write(outgoing, {"op": "done", "lease": job.lease})
    except (OSError, TypeError, ValueError):
        LOGGER.error("本机执行客户端通信中断")
        return 1
    finally:
        stopped.set()
    return 0
