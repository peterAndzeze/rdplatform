"""Loopback-only GET adapter for a trusted operator's fixed test groups."""

import argparse
import re
import socket
import sqlite3
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import cycle
from pathlib import Path
from threading import Lock, Timer
from time import monotonic

from . import dispatch_maintenance
from .deployments import TestDeployments
from .domain import PlatformError
from .git_workspace import segment
from .store import Store
from .tracked import TrackedDelivery


HOST = "127.0.0.1"
MAX_BYTES = 1_048_576
MAX_INSTANCES = 8
TIMEOUT = 2.0


def _forward(port, group, path):
    """Validate the actual responding group before admitting any success sample."""
    if port is None:
        return 502, b""
    deadline = monotonic() + TIMEOUT
    with closing(HTTPConnection(HOST, port, timeout=TIMEOUT)) as conn:
        try:
            conn.connect()
            upstream = conn.sock

            def interrupt():
                # Socket timeouts alone allow indefinitely trickled headers and bodies.
                with suppress(OSError):
                    upstream.shutdown(socket.SHUT_RDWR)

            timer = Timer(deadline - monotonic(), interrupt)
            timer.daemon = True
            timer.start()
            try:
                conn.request("GET", path)
                with conn.getresponse() as response:
                    if (response.getheader("X-RD-Group") != group or
                            not (200 <= response.status < 300 or 400 <= response.status < 600)):
                        return 502, b""
                    length = response.getheader("Content-Length")
                    if length is not None and ("Transfer-Encoding" in response.headers
                                               or not re.fullmatch(r"[0-9]+", length)
                                               or int(length) != response.length or int(length) > MAX_BYTES):
                        return 502, b""
                    data = response.read(MAX_BYTES + 1)
                    if monotonic() >= deadline:
                        return 504, b""
                    if len(data) > MAX_BYTES or response.length:
                        return 502, b""
                    return response.status, data
            finally:
                timer.cancel()
        except TimeoutError:
            return 504, b""
        except (OSError, HTTPException, ValueError):
            return (504 if monotonic() >= deadline else 502), b""


def make_server(worker, workspace, project, ports, paths, port=0):
    """Bind one project to distinct, immutable loopback routes. Never proxy arbitrary URLs."""
    segment(workspace)
    segment(project.lower())
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("测试入口端口无效")
    routes, used = {}, set()
    for group, value in ports.items() if hasattr(ports, "items") else ports:
        if not isinstance(group, str) or not re.fullmatch(r"CG-[a-f0-9]{64}", group) or group in routes:
            raise ValueError("上游提交组无效或重复")
        instances = tuple(value) if isinstance(value, (tuple, list)) else (value,)
        if not 1 <= len(instances) <= MAX_INSTANCES:
            raise ValueError(f"每个提交组须配置 1 至 {MAX_INSTANCES} 个实例")
        for number in instances:
            if type(number) is not int or not 1 <= number <= 65535 or number in used or number == port:
                raise ValueError("上游实例须使用有效且独立的本地端口")
            used.add(number)
        routes[group] = cycle(instances)
    if len(routes) < 2:
        raise ValueError("至少需要两组不同的提交组及对应的独立本地端口")
    rotation = Lock()
    allowed = frozenset(paths)
    if (not allowed or len(allowed) != len(paths)
            or any(not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_./~-]{0,255}", path)
                   or "//" in path or set(path.split("/")) & {".", ".."} for path in allowed)):
        raise ValueError("请提供固定且不重复的 GET 路径")

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_GET(self):
            hosts = (f"{HOST}:{self.server.server_port}", f"localhost:{self.server.server_port}")
            host = self.headers.get("Host")
            if (host not in hosts or self.headers.get_all("Host") != [host]
                    or self.headers.get_all("Origin", []) not in ([], ["http://" + host])
                    or self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")):
                return self.send_error(403)
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", []) not in ([], ["0"]):
                return self.send_error(400)
            # BaseHTTPRequestHandler strips repeated leading slashes. Check the raw target too.
            if self.path not in allowed or self.requestline.split()[1] != self.path:
                return self.send_error(404)

            def forward(snapshot):
                group = snapshot["group"]
                # Only advance the selected group. Never retry or hide a failing instance.
                with rotation:
                    target = next(routes[group]) if group in routes else None
                return _forward(target, group, self.path)

            try:
                status, data = worker.route_request(workspace, project, forward)
            except (PlatformError, OSError, sqlite3.Error):
                status, data = 503, b""
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer((HOST, port), Handler)
    if server.server_port in used:
        server.server_close()
        raise ValueError("测试入口与上游端口冲突")
    return server


class _ExistingStore(Store):
    """Reuse operator transactions so the gateway never creates or migrates a database."""

    def __init__(self, base):
        self.base = base

    def transaction(self, write=True):
        return dispatch_maintenance._operator_db(self.base, write=write)


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机测试灰度入口，须与平台部署进程一起运行")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--upstream", action="append", required=True, metavar="CG-...=PORT[,PORT...]",
                        help=f"每组指定一次，最多 {MAX_INSTANCES} 个本机端口，组内按请求轮询")
    parser.add_argument("--path", action="append", required=True, help="允许的 GET 路径，可重复指定")
    args = parser.parse_args(argv)
    try:
        routes = {}
        for pair in args.upstream:
            group, _, numbers = pair.partition("=")
            values = numbers.split(",", MAX_INSTANCES)
            if (group in routes or len(values) > MAX_INSTANCES
                    or any(not re.fullmatch(r"[0-9]{1,5}", number) for number in values)):
                raise ValueError("上游必须为唯一提交组及逗号分隔的本机端口")
            routes[group] = tuple(map(int, values))
        base = args.data_dir.resolve(strict=True)
        store = _ExistingStore(base)
        with store.transaction(write=False) as db:
            state = store.load(db, args.workspace)
            if not state or args.project not in state["projects"]:
                raise ValueError("没有找到指定的工作空间和项目")
        # Never initialize Platform here. Subscription scopes and executors belong to the supervisor.
        worker = TestDeployments(store, TrackedDelivery({}, base / "test-locks"), base / "test-environments")
        with make_server(worker, args.workspace, args.project, routes, args.path, args.port) as server:
            print(f"http://{HOST}:{server.server_port}", flush=True)
            server.serve_forever()
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
