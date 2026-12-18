"""Per-gate MySQL instance. Never resolve a DSN or read a user's MySQL defaults."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path
from secrets import token_hex
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from .domain import PlatformError


_BASE = Path(os.getenv("AI_RD_MYSQL_HOME") or "/usr/local/mysql")
SCRIPT = sha256(Path(__file__).read_bytes()).hexdigest()


def available():
    return (_BASE.is_absolute() and hasattr(os, "geteuid") and os.geteuid() != 0
            and all(exe.is_file() and os.access(exe, os.X_OK)
                    for exe in (_BASE / "bin/mysql", _BASE / "bin/mysqld")))


def _env(root):
    return {"HOME": str(root), "TMPDIR": str(root), "PATH": "/usr/bin:/bin", "LANG": "C"}


def _private(path, content):
    with path.open("x", encoding="utf8") as out:
        path.chmod(0o600)
        out.write(content)
    return path


def _query(root, options, sql):
    # --binary-mode also disables shell commands in non-interactive input.
    try:
        answer = subprocess.run(
            [str(_BASE / "bin/mysql"), f"--defaults-file={options}", "--binary-mode", "--local-infile=0",
             "--batch", "--skip-column-names", "--raw", "--connect-timeout=2", "--default-character-set=utf8mb4"],
            cwd=root, env=_env(root), input=sql.encode(), capture_output=True, timeout=10, check=True)
        return [line.split("\t") for line in answer.stdout.decode().splitlines()]
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise PlatformError("隔离 MySQL 查询失败，请核对事务和数据库授权。") from None


@dataclass(frozen=True)
class Account:
    port: int
    database: str
    username: str
    password: str = field(repr=False)
    _server: object = field(repr=False)

    def observer(self):
        """Dedicated credentials for a read-only witness on one disposable service."""
        user, password = "obs" + token_hex(10), token_hex(24)
        self._server.admin(
            f"CREATE USER '{user}'@'127.0.0.1' IDENTIFIED BY '{password}';"
            f"GRANT SELECT ON {self.database}.ledger TO '{user}'@'127.0.0.1';"
            f"GRANT SELECT ON {self.database}.outbox TO '{user}'@'127.0.0.1';")
        return self._server.account(self.database, user, password)

    def query(self, sql):
        self._server.check()
        root = self._server.root
        return _query(root, root / self.username, sql)


class _Server:
    def __init__(self, root, process, port):
        self.root, self.process, self.port = root, process, port
        self.version = None

    def check(self):
        if self.process.poll() is not None:
            raise PlatformError("隔离 MySQL 已退出。")

    def admin(self, sql):
        self.check()
        return _query(self.root, self.root / "admin.cnf", sql)

    def create(self):
        schema, user, password = "db" + token_hex(10), "svc" + token_hex(10), token_hex(24)
        self.admin(f"CREATE DATABASE {schema} CHARACTER SET utf8mb4;"
                   f"CREATE USER '{user}'@'127.0.0.1' IDENTIFIED BY '{password}';"
                   f"GRANT CREATE,SELECT,INSERT,UPDATE,DELETE,INDEX ON {schema}.* TO '{user}'@'127.0.0.1';")
        return self.account(schema, user, password)

    def account(self, schema, user, password):
        _private(self.root / user, f"[client]\nprotocol=tcp\nhost=127.0.0.1\nport={self.port}\n"
                 f"user={user}\npassword={password}\ndatabase={schema}\n")
        return Account(self.port, schema, user, password, self)

    def ready(self):
        deadline = monotonic() + 30
        while monotonic() < deadline:
            self.check()
            if (self.root / "gate.sock").exists():
                try:
                    rows = self.admin("SELECT VERSION(),@@port,@@datadir,@@bind_address")
                except PlatformError:
                    sleep(.1)
                    continue
                version, port, directory, host = rows[0]
                if (not version.startswith("8.") or int(port) != self.port or host != "127.0.0.1"
                        or Path(directory).resolve() != (self.root / "data").resolve()):
                    raise PlatformError("隔离 MySQL 版本、端口或数据目录不匹配。")
                self.version = version
                return
            sleep(.1)
        raise PlatformError("隔离 MySQL 启动超时。")


def _start(root):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    password = token_hex(24)
    _private(root / "admin.cnf", f"[client]\nprotocol=socket\nsocket={root}/gate.sock\n"
             f"user=root\npassword={password}\n")
    init = _private(root / "init.sql", f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{password}';\n")
    base = _BASE.resolve()
    command = [str(base / "bin/mysqld"), "--no-defaults", f"--basedir={base}",
               f"--datadir={root}/data", f"--socket={root}/gate.sock", f"--tmpdir={root}",
               f"--pid-file={root}/mysqld.pid", f"--port={port}", "--bind-address=127.0.0.1",
               "--mysqlx=OFF", "--skip-name-resolve", "--skip-log-bin", "--local-infile=0",
               "--secure-file-priv=NULL", "--performance-schema=OFF", "--innodb-buffer-pool-size=32M",
               "--innodb-log-file-size=8M", "--max-connections=48"]
    opts = dict(cwd=root, env=_env(root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
    subprocess.run(command + ["--initialize"], timeout=45, check=True, **opts)
    return _Server(root, subprocess.Popen(command + [f"--init-file={init}"], **opts), port)


@contextmanager
def instance():
    if not available():
        raise PlatformError("请由非 root 用户配置本机 MySQL 8 服务端与客户端。")
    # Keep the UNIX socket path short even under a deep repository checkout.
    with TemporaryDirectory(prefix="rd-mysql-", dir="/tmp") as path:
        try:
            db = _start(Path(path).resolve())
        except (OSError, subprocess.SubprocessError):
            raise PlatformError("隔离 MySQL 初始化失败，未连接其他数据库。") from None
        try:
            db.ready()
            yield db
        finally:
            if db.process.poll() is None:
                db.process.terminate()
                try:
                    db.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    db.process.kill()
                    db.process.wait()
