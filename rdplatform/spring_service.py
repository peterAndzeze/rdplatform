"""Compile verified Spring sources from a Git snapshot and run a disposable HTTP service."""

from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from .domain import PlatformError


_ASSETS = Path(__file__).with_name("spring")
_SRC = "src/main/java/rd/"
PATH = _SRC + "EffectService.java"
_MAIN = _SRC + "Application.java"
_CODE = {p: (_ASSETS / Path(p).name).read_text(encoding="utf8") for p in (_MAIN, PATH, "pom.xml")}
_LOCK = (_ASSETS / "classpath.sha256").read_bytes()
SCRIPT = sha256(Path(__file__).read_bytes() + _LOCK + "".join(_CODE.values()).encode()).hexdigest()
_RECOVER = _CODE[PATH].split("public void recover() throws IOException {\n")[1].split("\n    }")[0]
_TIMEOUT = 45


def repair_alternatives():
    """Old statements and their independently reviewed replacements."""
    return {
        "stable": ("String key = UUID.randomUUID().toString();", "String key = row.operation();"),
        "deduplicate": ("String dedup = UUID.randomUUID().toString();", "String dedup = operation;"),
        "recover": ("        // Pending events need manual reconciliation.", _RECOVER),
        "atomic": ("if (!pause) publish(new Pending(dedup, operation, amount));",
                   "if (committed && !pause) publish(new Pending(dedup, operation, amount));"),
    }


def healthy():
    return _CODE[PATH]


def damaged(*names):
    source = healthy()
    for name in names:
        old, fixed = repair_alternatives()[name]
        source = source.replace(fixed, old)
    return source


def starter_files():
    return {**_CODE, PATH: damaged(*repair_alternatives())}


def trusted_versions(workspace, project, repo):
    """Only the service operator may attest executable modules, never an issue, model or project member."""
    try:
        catalog = json.loads(os.environ.get("AI_RD_SPRING_TRUST_JSON", "{}"))
        versions = catalog.get(f"{workspace}/{project}/{repo}", [])
        if (type(versions) is not list or len(versions) > 64
                or any(not isinstance(v, dict) or v.keys() != _CODE.keys()
                       or any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h)
                              for h in v.values()) for v in versions)):
            raise ValueError
        return versions
    except (ValueError, AttributeError, RecursionError):
        raise PlatformError("管理员登记的 Spring 服务指纹无效。", 503) from None


def trust_digest(versions):
    return sha256(json.dumps(versions, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def checked_sources(root, versions=()):
    """Validate actual snapshot bytes. Ignore any repository build tooling and classpath."""
    files = {}
    try:
        if Path(root).is_symlink():
            raise ValueError
        for name in _CODE:
            src = Path(root)
            for part in Path(name).parts:
                src /= part
                if src.is_symlink():
                    raise ValueError
            if not src.is_file() or src.stat().st_size > 131072:
                raise ValueError
            text = src.read_bytes().decode("utf8")
            files[name] = text
        if versions:
            actual = {p:sha256(s.encode()).hexdigest() for p,s in files.items()}
            if actual not in versions:
                raise ValueError
        else:
            normalized = files.copy()
            for old, fixed in repair_alternatives().values():
                normalized[PATH] = normalized[PATH].replace(old, fixed)
            if normalized != _CODE:
                raise ValueError
        return files
    except (OSError, ValueError):
        raise PlatformError("Spring Boot 服务源码缺失或包含未批准的改动，拒绝编译。", 400) from None


def _dependencies(dest=None):
    repo = Path(os.environ.get("AI_RD_SPRING_REPOSITORY") or Path.home() / ".m2/repository")
    if not repo.is_absolute():
        raise ValueError
    for line in _LOCK.decode("ascii").splitlines():
        expected, relative = line.split()
        jar = repo / relative
        if not jar.is_file() or jar.stat().st_size > 12_000_000:
            raise ValueError
        binary = jar.read_bytes()
        if sha256(binary).hexdigest() != expected:
            raise ValueError
        if dest:
            (dest / jar.name).write_bytes(binary)


def available():
    from .rule_java import java_command
    try:
        _dependencies()
        return bool(java_command())
    except (ValueError, OSError):
        return False


def _operation(key):
    if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9-]{1,64}", key):
        raise PlatformError("无效的事务请求号。", 400)
    return key


class Service:
    """One compiled repository, JVM and database account. Restart retains the MySQL schema."""

    def __init__(self, root, account, url, *, versions=()):
        self.versions = versions
        endpoint = re.fullmatch(r"http://127[.]0[.]0[.]1:([1-9][0-9]{3,4})/effects", url)
        if not endpoint or not 1024 <= int(endpoint[1]) <= 65535:
            raise PlatformError("Spring 接收端必须是本机隔离接口。", 400)
        self.source, self.account, self.receiver = root, account, url
        self.process = None

    def __enter__(self):
        from .rule_java import java_command
        self.java = java_command()
        if not self.java:
            raise PlatformError("Spring 事务验收需要 JDK 17+。")
        self.temp = TemporaryDirectory(prefix="rd-boot-")
        self.root = Path(self.temp.name)
        try:
            self._compile()
            self._start()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _compile(self):
        sources = {p: text for p, text in checked_sources(self.source, self.versions).items() if p.endswith(".java")}
        self.env = {"HOME": str(self.root), "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"}
        self.options = ["-Xmx256m", "-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2", "-XX:-UsePerfData",
                        "-XX:TieredStopAtLevel=1", "-Djava.io.tmpdir=" + str(self.root),
                        "-Duser.home=" + str(self.root)]
        try:
            jars = self.root / "jars"
            jars.mkdir()
            _dependencies(jars)
            for name, content in sources.items():
                (self.root / Path(name).name).write_bytes(content.encode())
        except (ValueError, OSError):
            raise PlatformError("本机 Spring Boot 依赖或指纹核对失败，请检查 classpath.sha256。") from None
        try:
            subprocess.run([str(Path(self.java).with_name("javac")), *["-J" + arg for arg in self.options],
                            "-proc:none", "--release", "17", "-parameters", "-encoding", "UTF-8",
                            "-classpath", "jars/*", "-d", "classes", *[Path(p).name for p in sources]],
                           env=self.env, cwd=self.root, capture_output=True, check=True, timeout=_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise PlatformError("Spring Boot 服务编译超时。") from None
        except (OSError, subprocess.CalledProcessError):
            raise PlatformError("Spring Boot 服务编译失败。") from None

    def _start(self):
        db = self.account
        marker = self.root / "boot.port"
        marker.unlink(missing_ok=True)
        self.token = token_hex(32)
        env = dict(self.env, RD_TOKEN=self.token, RD_RECEIVER=self.receiver,
                   SPRING_DATASOURCE_URL=f"jdbc:mysql://127.0.0.1:{db.port}/{db.database}"
                   "?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC&allowLoadLocalInfile=false",
                   SPRING_DATASOURCE_USERNAME=db.username, SPRING_DATASOURCE_PASSWORD=db.password)
        cmd = [self.java, *self.options, "-cp", "classes:jars/*", "rd.Application", "--server.port=0",
               "--server.address=127.0.0.1", "--spring.main.banner-mode=off",
               "--spring.datasource.hikari.maximum-pool-size=6", "--spring.datasource.hikari.minimum-idle=1",
               "--spring.datasource.hikari.connection-timeout=7000"]
        try:
            with (self.root / "server.log").open("wb") as out:
                self.process = subprocess.Popen(cmd, cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                                stdout=out, stderr=subprocess.STDOUT)
            self.pid = self.process.pid
            deadline = monotonic() + _TIMEOUT
            while monotonic() < deadline:
                if self.process.poll() is not None:
                    raise PlatformError("Spring Boot 服务启动失败，请核对 MySQL 与未确认消息。")
                if marker.is_file() and (port := marker.read_text().strip()):
                    self.port = int(port)
                    return
                sleep(.05)
        except (OSError, ValueError):
            raise PlatformError("无法启动隔离的 Spring Boot 进程。") from None
        raise PlatformError("Spring Boot 初始化或重启对账超时。")

    def _kill(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=10)

    def restart(self):
        if self.process.poll() is not None:
            raise PlatformError("Spring Boot 服务已退出，无法核验中断时机。")
        old = self.pid
        self._kill()
        if self.process.returncode != -9:
            raise PlatformError("未确认服务已被强制中断。")
        self._start()
        if self.pid == old:
            raise PlatformError("无法确认重启后的进程身份。")

    def __exit__(self, *args):
        try:
            self._kill()
        finally:
            self.temp.cleanup()

    def post(self, operation_id, amount, fault=""):
        _operation(operation_id)
        if type(amount) is not int or not 1 <= amount <= 10**12 or fault not in ("duplicate", "rollback", "restart", ""):
            raise PlatformError("无效的 Spring 事务请求。", 400)
        body = json.dumps(dict(operation_id=operation_id, amount=amount, fault=fault)).encode()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            if self.process.poll() is not None:
                raise PlatformError("Spring Boot 服务已退出。")
            conn.request("POST", "/apply", body, {"Content-Type": "application/json", "X-Sandbox": self.token})
            response = conn.getresponse()
            if response.status != {"rollback": 409, "restart": 202, "duplicate": 200, "": 200}[fault]:
                raise PlatformError("Spring Boot 提交状态与故障场景不符。")
            return response.status
        except (HTTPException, OSError):
            raise PlatformError("Spring Boot 接口断开或超时，未判定通过。") from None
        finally:
            conn.close()

    def totals(self, operation_id):
        key = _operation(operation_id)
        rows = self.account.query(
            f"SELECT COUNT(*),COALESCE(SUM(amount),0) FROM ledger WHERE operation_id='{key}';"
            "SELECT COALESCE(SUM(acknowledged),0),COALESCE(SUM(1-acknowledged),0),"
            f"COALESCE(SUM(timed_out),0) FROM outbox WHERE operation_id='{key}';")
        try:
            (count, total), (confirmed, pending, timeouts) = rows
            return dict(local_count=int(count), local_total=int(total), acknowledged=int(confirmed),
                        pending=int(pending), timed_out=int(timeouts))
        except (TypeError, ValueError):
            raise PlatformError("MySQL 事务对账结果不完整。") from None
