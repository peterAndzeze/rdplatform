"""Private pipes to same-host native dispatch processes."""

import json
import logging
import math
import os
import secrets
import selectors
import stat
import subprocess
import sys
from contextvars import ContextVar
from dataclasses import asdict
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread
from time import monotonic

from .domain import now


LOGGER = logging.getLogger(__name__)
STARTUP_TIMEOUT = 15
SHUTDOWN_TIMEOUT = 1
IDLE_TIMEOUT = 300
JOB_TIMEOUT = 3600
LEASE_POLL_SECONDS = 2
PIPE_POLL_SECONDS = 0.25
PARENT_CHECK_INTERVAL = 0.2
REPLY_LIMIT = 4096
_PARENT = "AI_RD_DISPATCH_PARENT_PID"
_IDENTIFIER = "AI_RD_DISPATCH_CLIENT_ID"
_NONCE = "AI_RD_DISPATCH_CLIENT_NONCE"
_PROGRESS = ContextVar("native_dispatch_progress", default=None)


class ClientInterrupted(Exception):
    """The managed process did not return a reply for its leased job."""


class ClientStalled(ClientInterrupted):
    """The exact executing process exceeded a watchdog boundary."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


class ClientCancelled(ClientInterrupted):
    """The parent no longer authorizes the work in this process."""


def report_progress():
    # Heartbeat threads never send progress. Only the executing thread can report a work boundary.
    if sender := _PROGRESS.get():
        try:
            sender()
        except (OSError, ValueError) as error:
            raise ClientInterrupted("无法发送岗位进展") from error


def _packet(message):
    return memoryview(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")


def _write(stream, message):
    data = _packet(message)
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


def _lease_poll(lease_state):
    next_check = monotonic() + LEASE_POLL_SECONDS if lease_state is not None else math.inf

    def poll(current):
        nonlocal next_check
        if current >= next_check:
            state = lease_state()
            if state == "cancelled":
                raise ClientCancelled("执行任务的原授权或交付证据已变化")
            if state == "expired":
                raise ClientStalled("lease_timeout")
            next_check = monotonic() + LEASE_POLL_SECONDS
        return next_check

    return poll


def _send_wait(deadline, poll_lease):
    current = monotonic()
    if current >= deadline:
        raise ClientStalled("send_timeout")
    wake = min(deadline, poll_lease(current))
    return min(PIPE_POLL_SECONDS, max(0, wake - monotonic()))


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

    def __init__(self, name, command, *, idle_timeout=IDLE_TIMEOUT, job_timeout=JOB_TIMEOUT):
        if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
               for value in (idle_timeout, job_timeout)):
            raise ValueError("客户端看门狗时限必须为正数")
        self.identifier = name
        self.command = tuple(command)
        self.idle_timeout = idle_timeout
        self.job_timeout = job_timeout
        self._lifecycle = Lock()
        self._exchange = Lock()
        self._process = None
        self._replies = None
        self._ready = False
        self._closed = False
        self._stalls = 0
        self._last_stall_at = None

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

    @property
    def watchdog(self):
        with self._lifecycle:
            return {"idle_seconds": self.idle_timeout, "job_seconds": self.job_timeout,
                    "stalls": self._stalls, "last_stall_at": self._last_stall_at}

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

    def _send_job(self, process, job, deadline, poll_lease):
        message = {"op": "run", "job": asdict(job)}
        if os.name != "posix":
            self._send_blocking_pipe(process, message, deadline, poll_lease)
            return
        data = _packet(message)
        with self._lifecycle:
            if self._process is not process:
                raise ClientInterrupted("本机执行客户端已关闭")
            fd = process.stdin.fileno()
            os.set_blocking(fd, False)
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_WRITE)
            while data:
                with self._lifecycle:
                    if self._process is not process:
                        raise ClientInterrupted("本机执行客户端已关闭")
                if not selector.select(_send_wait(deadline, poll_lease)):
                    continue
                with self._lifecycle:
                    if self._process is not process:
                        raise ClientInterrupted("本机执行客户端已关闭")
                    try:
                        count = os.write(fd, data)
                    except BlockingIOError:
                        continue
                if not count:
                    raise OSError("无法写入执行客户端管道")
                data = data[count:]

    def _send_blocking_pipe(self, process, message, deadline, poll_lease):
        # Platforms without selectable anonymous pipes still have a bounded supervisor wait.
        results = SimpleQueue()

        def send():
            try:
                _write(process.stdin, message)
            except (OSError, ValueError) as error:
                results.put(error)
            else:
                results.put(None)

        Thread(target=send, daemon=True).start()
        while True:
            with self._lifecycle:
                if self._process is not process:
                    raise ClientInterrupted("本机执行客户端已关闭")
            try:
                error = results.get(timeout=_send_wait(deadline, poll_lease))
            except Empty:
                continue
            if error is not None:
                raise error
            return

    def _wait_for_job(self, replies, job, hard_deadline, poll_lease):
        done = {"op": "done", "lease": job.lease}
        progress = {"op": "progress", "lease": job.lease}
        idle_deadline = monotonic() + self.idle_timeout
        while True:
            current = monotonic()
            if current >= hard_deadline:
                raise ClientStalled("job_timeout")
            if current >= idle_deadline:
                raise ClientStalled("progress_timeout")
            deadline = min(hard_deadline, idle_deadline, poll_lease(current))
            try:
                reply = replies.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                continue
            if reply == done:
                return
            if reply != progress:
                raise ClientInterrupted("执行客户端中断，未返回本轮租约的回执")
            idle_deadline = monotonic() + self.idle_timeout

    def run(self, job, *, lease_expired=None, lease_state=None):
        if lease_expired is not None:
            if lease_state is not None:
                raise ValueError("执行客户端只能使用一个租约巡检")
            lease_state = lambda: "expired" if lease_expired() else None
        with self._exchange:
            with self._lifecycle:
                if not self._online():
                    raise ClientInterrupted("本机执行客户端尚未就绪")
                process, replies = self._process, self._replies
            try:
                started = monotonic()
                hard_deadline = started + self.job_timeout
                poll_lease = _lease_poll(lease_state)
                self._send_job(process, job, min(hard_deadline, started + self.idle_timeout), poll_lease)
                self._wait_for_job(replies, job, hard_deadline, poll_lease)
            except (OSError, ValueError) as error:
                self._retire(process)
                raise ClientInterrupted("本机执行客户端通信中断") from error
            except ClientStalled:
                with self._lifecycle:
                    if self._process is process:
                        self._stalls += 1
                        self._last_stall_at = now()
                self._retire(process)
                raise
            except ClientInterrupted:
                self._retire(process)
                raise
            except Exception:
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
                progress = _PROGRESS.set(lambda: _write(outgoing, {"op": "progress", "lease": job.lease}))
                try:
                    dispatcher._run_job(job)
                finally:
                    _PROGRESS.reset(progress)
                _write(outgoing, {"op": "done", "lease": job.lease})
    except (ClientInterrupted, OSError, TypeError, ValueError):
        LOGGER.error("本机执行客户端通信中断")
        return 1
    finally:
        stopped.set()
    return 0
