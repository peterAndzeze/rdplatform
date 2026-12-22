import argparse
import hashlib
import json
import logging
import os
import secrets
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import conversation_events, conversation_outbox, dispatch_clients, dispatch_maintenance, improvement_events
from . import document_stream, document_voice
from . import enterprise_directory, enterprise_identity, knowledge, maintenance, project_recovery, supervisor_lock, workflow
from .domain import Actor, PlatformError
from .git_workspace import segment
from .platform import Platform


WEB = Path(__file__).resolve().parent.parent / "web"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/case-delivery.css": ("case-delivery.css", "text/css; charset=utf-8"),
    "/case-delivery.js": ("case-delivery.js", "text/javascript; charset=utf-8"),
    "/case-requirement.js": ("case-requirement.js", "text/javascript; charset=utf-8"),
    "/requirement-design.js": ("requirement-design.js", "text/javascript; charset=utf-8"),
    "/service-catalog.js": ("service-catalog.js", "text/javascript; charset=utf-8"),
    "/service-catalog.css": ("service-catalog.css", "text/css; charset=utf-8"),
    "/cross-retest.js": ("cross-retest.js", "text/javascript; charset=utf-8"),
    "/cross-retest.css": ("cross-retest.css", "text/css; charset=utf-8"),
    "/service-map.js": ("service-map.js", "text/javascript; charset=utf-8"),
    "/service-map.css": ("service-map.css", "text/css; charset=utf-8"),
    "/release-evidence.js": ("release-evidence.js", "text/javascript; charset=utf-8"),
    "/release-evidence.css": ("release-evidence.css", "text/css; charset=utf-8"),
    "/case-knowledge.js": ("case-knowledge.js", "text/javascript; charset=utf-8"),
    "/knowledge-evolution.js": ("knowledge-evolution.js", "text/javascript; charset=utf-8"),
    "/improvement-events.js": ("improvement-events.js", "text/javascript; charset=utf-8"),
    "/template-improvements.js": ("template-improvements.js", "text/javascript; charset=utf-8"),
    "/maintenance.js": ("maintenance.js", "text/javascript; charset=utf-8"),
    "/document-origin.js": ("document-origin.js", "text/javascript; charset=utf-8"),
    "/document-collaboration.js": ("document-collaboration.js", "text/javascript; charset=utf-8"),
    "/doc-table.js": ("doc-table.js", "text/javascript; charset=utf-8"),
    "/doc-table.css": ("doc-table.css", "text/css; charset=utf-8"),
    "/doc-image.js": ("doc-image.js", "text/javascript; charset=utf-8"),
    "/doc-image.css": ("doc-image.css", "text/css; charset=utf-8"),
    "/doc-selection.js": ("doc-selection.js", "text/javascript; charset=utf-8"),
    "/doc-voice-audio.js": ("doc-voice-audio.js", "text/javascript; charset=utf-8"),
    "/doc-voice-outline.js": ("doc-voice-outline.js", "text/javascript; charset=utf-8"),
    "/doc-voice-qwen.js": ("doc-voice-qwen.js", "text/javascript; charset=utf-8"),
    "/doc-voice.js": ("doc-voice.js", "text/javascript; charset=utf-8"),
    "/doc-voice.css": ("doc-voice.css", "text/css; charset=utf-8"),
    "/doc-tools.js": ("doc-tools.js", "text/javascript; charset=utf-8"),
    "/drawing-shapes.js": ("drawing-shapes.js", "text/javascript; charset=utf-8"),
    "/drawing-routes.js": ("drawing-routes.js", "text/javascript; charset=utf-8"),
    "/drawing-workspace.js": ("drawing-workspace.js", "text/javascript; charset=utf-8"),
    "/order-board.js": ("order-board.js", "text/javascript; charset=utf-8"),
    "/drawing.js": ("drawing.js", "text/javascript; charset=utf-8"),
    "/drawing.css": ("drawing.css", "text/css; charset=utf-8"),
    "/rich-text.js": ("rich-text.js", "text/javascript; charset=utf-8"),
    "/rich-text.css": ("rich-text.css", "text/css; charset=utf-8"),
    "/doc-library.js": ("doc-library.js", "text/javascript; charset=utf-8"),
    "/doc-library.css": ("doc-library.css", "text/css; charset=utf-8"),
    "/doc-shell.html": ("index.html", "text/html; charset=utf-8"),
    "/doc-stream.js": ("doc-stream.js", "text/javascript; charset=utf-8"),
    "/doc-stream.css": ("doc-stream.css", "text/css; charset=utf-8"),
    "/doc-offline.js": ("doc-offline.js", "text/javascript; charset=utf-8"),
    "/doc-offline.css": ("doc-offline.css", "text/css; charset=utf-8"),
    "/doc-worker.js": ("doc-worker.js", "text/javascript; charset=utf-8"),
    "/drawing-live.js": ("drawing-live.js", "text/javascript; charset=utf-8"),
    "/doc-live.js": ("doc-live.js", "text/javascript; charset=utf-8"),
    "/doc-live.css": ("doc-live.css", "text/css; charset=utf-8"),
    "/doc-mentions.js": ("doc-mentions.js", "text/javascript; charset=utf-8"),
    "/doc-mentions.css": ("doc-mentions.css", "text/css; charset=utf-8"),
    "/doc-pages.js": ("doc-pages.js", "text/javascript; charset=utf-8"),
    "/doc-outline.js": ("doc-outline.js", "text/javascript; charset=utf-8"),
    "/doc-outline.css": ("doc-outline.css", "text/css; charset=utf-8"),
    "/doc-catalog.js": ("doc-catalog.js", "text/javascript; charset=utf-8"),
    "/doc-catalog.css": ("doc-catalog.css", "text/css; charset=utf-8"),
    "/doc-version-diff.js": ("doc-version-diff.js", "text/javascript; charset=utf-8"),
    "/doc-version-diff.css": ("doc-version-diff.css", "text/css; charset=utf-8"),
    "/documents.js": ("documents.js", "text/javascript; charset=utf-8"),
    "/documents.css": ("documents.css", "text/css; charset=utf-8"),
    "/manual-completion.js": ("manual-completion.js", "text/javascript; charset=utf-8"),
    "/manual-completion.css": ("manual-completion.css", "text/css; charset=utf-8"),
    "/recovery.js": ("recovery.js", "text/javascript; charset=utf-8"),
    "/access.js": ("access.js", "text/javascript; charset=utf-8"),
    "/project-repair.js": ("project-repair.js", "text/javascript; charset=utf-8"),
    "/decision-graph.js": ("decision-graph.js", "text/javascript; charset=utf-8"),
    "/teams.js": ("teams.js", "text/javascript; charset=utf-8"),
    "/teams.css": ("teams.css", "text/css; charset=utf-8"),
    "/workspace.js": ("workspace.js", "text/javascript; charset=utf-8"),
    "/workspace.css": ("workspace.css", "text/css; charset=utf-8"),
    "/assistance.js": ("assistance.js", "text/javascript; charset=utf-8"),
    "/assistance.css": ("assistance.css", "text/css; charset=utf-8"),
    "/acceptance-review.js": ("acceptance-review.js", "text/javascript; charset=utf-8"),
    "/acceptance-review.css": ("acceptance-review.css", "text/css; charset=utf-8"),
    "/business-gate.js": ("business-gate.js", "text/javascript; charset=utf-8"),
    "/business-gate.css": ("business-gate.css", "text/css; charset=utf-8"),
    "/product-space.js": ("product-space.js", "text/javascript; charset=utf-8"),
    "/product-space.css": ("product-space.css", "text/css; charset=utf-8"),
    "/journey.js": ("journey.js", "text/javascript; charset=utf-8"),
    "/journey.css": ("journey.css", "text/css; charset=utf-8"),
    "/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
    "/delivery-metrics.js": ("delivery-metrics.js", "text/javascript; charset=utf-8"),
    "/navigation.js": ("navigation.js", "text/javascript; charset=utf-8"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
    "/delivery-metrics.css": ("delivery-metrics.css", "text/css; charset=utf-8"),
    "/workbench.css": ("workbench.css", "text/css; charset=utf-8"),
}
DEMO = Actor("本地演示管理员", "store-demo", "owner")
LOGGER = logging.getLogger(__name__)


def _digest(token):
    return hashlib.sha256(token.encode()).digest()


def build_server(platform, port, actors, demo_token=None):
    enterprise = enterprise_identity.Enterprise.configured()
    # A recovered workspace has no inherited identities. Require an explicit
    # login source before reconciliation, without the local demo fallback.
    with platform.store.transaction(write=False) as db:
        for workspace in platform.store.workspaces(db):
            if platform.store.load(db, workspace).get("recovery"):
                has_owner = any(a.workspace == workspace and a.role == "owner" and token != demo_token
                                for token, a in actors.items())
                directory = enterprise.directory if enterprise else None
                managed_owner = (directory and directory.workspace == workspace and directory.owners
                                 and any(rule["role"] == "owner" for rule in directory.groups.values()))
                if not has_owner and not managed_owner:
                    raise ValueError("恢复空间须重新配置管理员或企业身份源")
                if demo_token:
                    actors = {k: v for k, v in actors.items() if k != demo_token}
                    demo_token = None
    managed = enterprise_directory.reconcile(platform.store, enterprise.directory if enterprise else None)
    if managed and demo_token:
        # Removing the enterprise configuration must not re-enable automatic demo access.
        actors = {token: actor for token, actor in actors.items() if token != demo_token}
        demo_token = None
    event_sources = improvement_events.configured_sources()
    auth = {_digest(token): actor for token, actor in actors.items()}
    maintenance.register_bootstrap(platform.store, actors)
    streams = document_stream.Hub(platform.store)
    sessions = {}
    lock = threading.Lock()

    def issue(actor):
        with platform.store.transaction(write=False) as db:
            actor = maintenance.session_actor(db, actor)
        token = secrets.token_urlsafe(36)
        current = time.monotonic()
        with lock:
            for key in [key for key, (_, expires) in sessions.items() if expires <= current]:
                sessions.pop(key)
            if len(sessions) >= 512:
                sessions.pop(next(iter(sessions)))
            sessions[_digest(token)] = actor, current + 8 * 60 * 60
        return token

    def known_session(token):
        with lock:
            value = sessions.get(_digest(token))
            return value[0] if value and value[1] > time.monotonic() else None

    def authenticate(token):
        if not isinstance(token, str) or not token or len(token) > 512:
            return None
        if configured := auth.get(_digest(token)):
            return maintenance.resolve_actor(platform.store, configured)
        return maintenance.lookup_actor(platform.store, token)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def log_message(self, format, *args):
            # Callback URLs contain single-use codes and state.
            LOGGER.debug("%s - %s", self.address_string(), getattr(self, "command", ""))

        def _check_host(self):
            address = self.headers.get("Host", "")
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.server.server_port == 80:
                allowed.update({"127.0.0.1", "localhost"})
            if address not in allowed:
                raise PlatformError("本地服务仅接受回环域名", 403)

        def _session(self):
            current = self.headers.get("Authorization", "")
            if current.startswith("Bearer "):
                actor = authenticate(current[7:])
            else:
                if self.command == "POST":
                    self._same_origin()
                actor = known_session(self._cookie_token())
                if actor:
                    actor = maintenance.resolve_actor(platform.store, actor)
            if not actor:
                raise PlatformError("需要有效会话", 401)
            return actor

        def _same_origin(self):
            if self.headers.get("Origin") != "http://" + self.headers["Host"]:
                raise PlatformError("浏览器写入须来自工作台", 403)

        def _cookie_name(self):
            return f"rd_session_{self.server.server_port}"

        def _cookie_token(self, name=None):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except CookieError:
                return ""
            name = name or self._cookie_name()
            return cookie[name].value if name in cookie else ""

        def _clear_session(self):
            with lock:
                old = sessions.pop(_digest(self._cookie_token()), None)
            if old:
                streams.invalidate(old[0])

        def _set_cookie(self, name, token, age, mode="Strict"):
            cookie = SimpleCookie({name: token})
            cookie[name].update({"max-age": str(age), "httponly": True, "samesite": mode, "path": "/"})
            self.send_header("Set-Cookie", cookie[name].OutputString())

        def _enterprise_login(self, path, query):
            callback = "http://" + self.headers["Host"] + "/api/enterprise/callback"
            key = f"rd_login_{self.server.server_port}"
            token = None
            if path == "/api/enterprise/start":
                location, challenge = enterprise.start(platform.store, callback)
            else:
                challenge = ""
                try:
                    actor = enterprise.finish(platform.store, query, self._cookie_token(key), callback)
                    token = issue(actor)
                    self._clear_session()
                    location = "/"
                except PlatformError:
                    location = "/#login/enterprise-error"
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self._set_cookie(key, challenge, 300 if challenge else 0, "Lax")
            if token:
                self._set_cookie(self._cookie_name(), token, 8 * 60 * 60)
            self.end_headers()

        def _send(self, status, content, mime, token=None, *, attachment=False, recovery_digest=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            if recovery_digest:
                self.send_header("Content-Disposition", 'attachment; filename="project-recovery.zip"')
                self.send_header("X-Recovery-SHA256", recovery_digest)
            elif attachment:
                self.send_header("Content-Disposition", 'attachment; filename="business-knowledge.html"')
            if token is not None:
                self._set_cookie(self._cookie_name(), token, 8 * 60 * 60 if token else 0)
                if demo_token and token == "":
                    self._set_cookie("rd_signed_out_" + str(self.server.server_port), "1", 8 * 60 * 60)
            self.end_headers()
            self.wfile.write(content)

        def _json(self, status, value, token=None):
            self._send(status, json.dumps(value, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8", token)

        def _read_body(self, limit=1_450_000):
            if self.headers.get_content_type() != "application/json":
                raise PlatformError("需要 application/json", 415)
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise PlatformError("请求长度格式无效", 400) from error
            if not 1 <= size <= limit:
                raise PlatformError("请求体为空或超出大小限制", 413)
            return self.rfile.read(size)

        @staticmethod
        def _read_json_body(body):
            try:
                value = json.loads(body)
            except (UnicodeError, ValueError) as error:
                raise PlatformError("JSON 请求不合法", 400) from error
            if not isinstance(value, dict):
                raise PlatformError("JSON 请求须为对象", 400)
            return value

        def _read_json(self):
            return self._read_json_body(self._read_body())

        def do_GET(self):
            try:
                self._check_host()
                location = urlsplit(self.path)
                path = location.path
                if path == "/api/enterprise/login":
                    self._json(200, {"enabled": bool(enterprise), "label": enterprise.directory.label if enterprise else ""})
                elif enterprise and path in {"/api/enterprise/start", "/api/enterprise/callback"}:
                    self._enterprise_login(path, location.query)
                elif path == "/api/document-events":
                    if "Origin" in self.headers:
                        self._same_origin()
                    streams.serve(self, location.query)
                elif path == "/api/workspace":
                    self._json(200, platform.view(self._session()))
                elif path in {"/api/knowledge", "/api/knowledge/export"}:
                    actor = self._session()
                    try:
                        pairs = parse_qsl(location.query, keep_blank_values=True, max_num_fields=10)
                    except ValueError as error:
                        raise PlatformError("查询范围格式不合法", 400) from error
                    params = dict(pairs)
                    if len(params) != len(pairs):
                        raise PlatformError("查询范围含重复字段", 400)
                    if path.endswith("/export"):
                        content = knowledge.export_html(platform, actor, params, origin="http://" + self.headers["Host"])
                        self._send(200, content.encode(), "text/html; charset=utf-8", attachment=True)
                    else:
                        self._json(200, knowledge.query(platform, actor, params))
                elif path.startswith("/api/improvement/conversations/") and path.endswith("/challenge"):
                    name = path.removeprefix("/api/improvement/conversations/").removesuffix("/challenge")
                    scope = platform.conversation_sources.get(name)
                    nonce = self.headers.get("X-Conversation-Nonce", "")
                    if not scope:
                        raise PlatformError("找不到接口", 404)
                    secret = os.environ.get(scope["secret_env"], "")
                    if len(secret) < 32 or not conversation_events.PEER_NONCE.fullmatch(nonce):
                        raise PlatformError("会话接收端认证失败", 401)
                    self.protocol_version = "HTTP/1.1"
                    self.close_connection = False
                    self._json(200, {"proof": conversation_events.peer_proof(secret, name, self.server.server_port, nonce)})
                elif path in STATIC:
                    filename, mime = STATIC[path]
                    token = None
                    if (path == "/" and demo_token and not known_session(self._cookie_token())
                            and not self._cookie_token("rd_signed_out_" + str(self.server.server_port))):
                        demo = authenticate(demo_token)
                        if demo:
                            token = issue(demo)
                    self._send(200, (WEB / filename).read_bytes(), mime, token)
                elif path == "/health":
                    self._json(200, {"status": "ok", "execution": "local_scenario"})
                else:
                    raise PlatformError("找不到页面", 404)
            except PlatformError as error:
                self._json(error.status, {"error": str(error)})
            except Exception:
                LOGGER.exception("Request failed")
                self._json(500, {"error": "操作未能完成，请查看本地服务日志"})

        def do_POST(self):
            try:
                self._check_host()
                path = urlsplit(self.path).path
                if enterprise and path == "/api/enterprise/directory":
                    if len(self.headers.get_all("Content-Length", [])) != 1 or "Transfer-Encoding" in self.headers:
                        raise PlatformError("组织请求长度无效", 400)
                    result = enterprise.snapshot(platform.store, self.headers, self._read_body())
                    streams.invalidate()
                    self._json(200, result)
                elif path == "/api/logout":
                    self._same_origin()
                    self._read_json()
                    self._clear_session()
                    self._json(200, {"status": "signed_out"}, "")
                elif path == "/api/session":
                    self._same_origin()
                    token = self._read_json().get("token")
                    actor = authenticate(token)
                    if not actor:
                        raise PlatformError("会话令牌无效", 401)
                    self._clear_session()
                    self._json(200, {"status": "ok"}, issue(actor))
                elif path == "/api/recovery/package":
                    actor = self._session()
                    content, digest = project_recovery.download(
                        platform, actor, self._read_json(), current_actor=self._session)
                    self._send(200, content, "application/zip", recovery_digest=digest)
                elif path == "/api/documents/voice":
                    self._same_origin()
                    self._session()
                    if len(self.headers.get_all("Content-Length", [])) != 1 or "Transfer-Encoding" in self.headers:
                        raise PlatformError("语音请求长度无效", 400)
                    result = document_voice.transcribe(platform, self._session, self._read_json())
                    self._json(200, result)
                elif path == "/api/actions":
                    actor = self._session()
                    body = self._read_json()
                    action, payload = body.get("action"), body.get("payload", {})
                    result = platform.apply(actor, action, payload)
                    streams.committed(actor, action, payload, result)
                    self._json(200, {"result": result})
                elif path.startswith("/api/improvement/webhooks/"):
                    scope = event_sources.get(path.removeprefix("/api/improvement/webhooks/"))
                    if not scope:
                        raise PlatformError("找不到接口", 404)
                    raw = self._read_body()
                    improvement_events.authenticate(scope, raw, self.headers.get("X-Hub-Signature-256"))
                    result = platform.receive_improvement_event(
                        scope, self.headers.get("X-GitHub-Event"), self._read_json_body(raw))
                    self._json(202, {"status": result})
                elif path.startswith("/api/improvement/conversations/"):
                    name = path.removeprefix("/api/improvement/conversations/")
                    scope = platform.conversation_sources.get(name)
                    if not scope:
                        raise PlatformError("找不到接口", 404)
                    raw = self._read_body(limit=6144)
                    improvement_events.authenticate(scope, raw, self.headers.get("X-Conversation-Signature-256"))
                    status = platform.receive_conversation_event(name, self._read_json_body(raw))
                    self._json(202, {"status": status})
                else:
                    raise PlatformError("找不到接口", 404)
            except PlatformError as error:
                self._json(error.status, {"error": str(error)})
            except Exception:
                LOGGER.exception("Request failed")
                self._json(500, {"error": "操作未能完成，请查看本地服务日志"})

    class Server(ThreadingHTTPServer):
        def server_close(self):
            streams.close()
            super().server_close()

    return Server(("127.0.0.1", port), Handler)


def _configured_actors():
    entries = json.loads(os.environ.get("AI_RD_USERS_JSON", "[]"))
    if not isinstance(entries, list):
        raise ValueError("AI_RD_USERS_JSON 需要 JSON 数组")
    actors = {}
    identities = set()
    for entry in entries:
        token_env = entry["token_env"]
        token = os.environ.get(token_env, "")
        if not token or token in actors or entry["role"] not in {"owner", "editor", "viewer"}:
            raise ValueError("用户令牌缺失、重复或角色无效")
        name = entry["name"]
        principal = entry.get("id", "user-" + hashlib.sha256(token_env.encode()).hexdigest()[:20])
        if not all(isinstance(item, str) and item.strip() and len(item) <= 120 for item in (name, principal)):
            raise ValueError("用户名称和身份标识须为非空文本")
        actor = Actor(name.strip(), segment(entry["workspace"]), entry["role"], principal.strip())
        key = actor.workspace, actor.identity
        if key in identities:
            raise ValueError("同一工作空间的用户身份标识需要唯一")
        identities.add(key)
        actors[token] = actor
    return actors


def main():
    parser = argparse.ArgumentParser(description="AI 研发平台本地工作台")
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--data-dir", type=Path, default=Path(".data"))
    parser.add_argument("--dispatch-workers", type=int, choices=range(1, workflow.MAX_DISPATCH_WORKERS + 1), default=2,
                        help="原生岗位执行槽数量，默认 2")
    parser.add_argument("--dispatch-mode", choices=("thread", "process"),
                        default=os.environ.get("AI_RD_DISPATCH_MODE", "thread"), help="原生岗位执行方式")
    parser.add_argument("--dispatch-executor", help=argparse.SUPPRESS)
    parser.add_argument("--no-demo-login", action="store_true")
    parser.add_argument("--scenario", action="store_true", help="运行门店订单验收案例并退出")
    parser.add_argument("--precheck-evaluation", action="store_true", help="安装本机单仓预检对照协议")
    parser.add_argument("--precheck-contract-guard", action="store_true", help="在本机预检对照中安装回执边界候选")
    args = parser.parse_args()
    if args.dispatch_mode not in {"thread", "process"} or args.dispatch_executor and args.dispatch_mode != "process":
        parser.error("岗位执行模式无效")
    if args.dispatch_executor and not dispatch_clients.managed_child(args.dispatch_executor):
        parser.error("执行客户端须由本机平台进程启动")
    if args.precheck_contract_guard and not args.precheck_evaluation:
        parser.error("--precheck-contract-guard 需要 --precheck-evaluation")
    if args.dispatch_executor:
        _run(args)
        return
    try:
        with supervisor_lock.claim(args.data_dir) as directory:
            args.data_dir = directory
            _run(args)
    except supervisor_lock.SupervisorUnavailable as error:
        parser.error(str(error))


def _run(args):
    if args.precheck_evaluation:
        from . import precheck_profiles

        strategies = precheck_profiles.builtin()
        if args.precheck_contract_guard:
            from . import precheck_contract_runtime

            strategies.update(precheck_contract_runtime.builtin())
        platform = Platform(args.data_dir, precheck_strategies=strategies, dispatch_workers=args.dispatch_workers)
    else:
        platform = Platform(args.data_dir, dispatch_workers=args.dispatch_workers)
    if args.dispatch_executor:
        raise SystemExit(dispatch_clients.serve_child(platform.dispatch, args.dispatch_executor))
    if args.scenario:
        data = platform.start_scenario(DEMO)
        run, skill = data["runs"]["req-042-v2"], data["evolution"]
        print(json.dumps({"delivery": run["status"], "models": [i["model"] for i in run["model_history"]],
                          "acceptance": sum(test["passed"] for test in run["tests"]),
                          "release": run["release"]["status"], "flag_open": run["release"]["flag_open"],
                          "skill": skill["status"], "eval": skill["evaluation"]["candidate_passed"]},
                         ensure_ascii=False))
        return
    platform.project_coordinator.configure(os.environ.get("AI_RD_PROJECT_PROBES_JSON", "[]"))
    platform.project_coordinator.network.configure(os.environ.get("AI_RD_PROJECT_NETWORKS_JSON", "[]"))
    actors = _configured_actors()
    token = secrets.token_urlsafe(36) if not args.no_demo_login and not actors and "AI_RD_ENTERPRISE_JSON" not in os.environ else None
    if token:
        actors[token] = DEMO
    if args.dispatch_mode == "process":
        command = [sys.executable, *sys.orig_argv[1:], "--data-dir", str(args.data_dir)]
        names = [f"local-worker-{index}" for index in range(1, args.dispatch_workers + 1)]
        platform.dispatch.clients = tuple(dispatch_clients.Client(name, [*command, "--dispatch-executor", name])
                                          for name in names)
    with build_server(platform, args.port, actors, token) as server:
        with platform.store.transaction() as db:
            dispatch_maintenance.configure(db, args.dispatch_workers if args.dispatch_mode == "process" else None)
        stopped = threading.Event()
        sender = platform.conversation_sender = conversation_outbox.ManagedSender.configured(platform, server.server_port)
        sender_worker = None
        if sender:
            sender_worker = threading.Thread(target=sender.serve, args=(stopped,), daemon=True)
            sender_worker.start()
        worker = threading.Thread(target=platform.dispatch.serve, args=(stopped,), daemon=True)
        deployment_worker = threading.Thread(target=platform.test_deployments.serve, args=(stopped,), daemon=True)
        worker.start()
        deployment_worker.start()
        alert_worker = threading.Thread(target=platform.alerts.serve, args=(stopped,), daemon=True)
        alert_worker.start()
        preproduction_worker = threading.Thread(target=platform.preproduction.serve, args=(stopped,), daemon=True)
        preproduction_worker.start()
        evolution_worker = threading.Thread(target=platform.release_evolution.serve, args=(stopped,), daemon=True)
        evolution_worker.start()
        repair_worker = threading.Thread(target=platform.repair_exploration.serve, args=(stopped,), daemon=True)
        repair_worker.start()
        precheck_worker = threading.Thread(target=platform.precheck_exploration.serve, args=(stopped,), daemon=True)
        precheck_worker.start()
        review_worker = threading.Thread(target=platform.pr_review_automation.serve, args=(stopped,), daemon=True)
        review_worker.start()
        github_worker = threading.Thread(target=platform.github_subscriptions.serve, args=(stopped,), daemon=True)
        github_worker.start()
        issue_worker = threading.Thread(target=platform.issue_workflow.serve, args=(stopped,), daemon=True)
        issue_worker.start()
        print(f"Local: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stopped.set()
            platform.dispatch.close_clients()
            worker.join(timeout=1)
            deployment_worker.join(timeout=1)
            alert_worker.join(timeout=4)
            preproduction_worker.join(timeout=1)
            evolution_worker.join(timeout=1)
            repair_worker.join(timeout=1)
            precheck_worker.join(timeout=1)
            review_worker.join(timeout=1)
            github_worker.join(timeout=1)
            issue_worker.join(timeout=1)
            if sender_worker:
                sender_worker.join(timeout=1)


if __name__ == "__main__":
    main()
