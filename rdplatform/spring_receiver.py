"""Independent HTTP fault injection. No remote endpoint or arbitrary class path from an issue."""
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
from select import select
import subprocess
import tempfile
from uuid import UUID

from .domain import PlatformError

_SOURCE = Path(__file__).with_name("ReceiverSandbox.java").read_bytes()
_LOCK = Path(__file__).with_name("receiver.lock").read_bytes()
SCRIPT = sha256(_SOURCE + _LOCK + Path(__file__).read_bytes()).hexdigest()
ERROR = "第三方接口沙箱不可用，请核对 MockWebServer 依赖与运行环境。"


def _libraries(root=None):
    repo = Path.home() / ".m2/repository"
    for n, line in enumerate(_LOCK.decode().splitlines()):
        digest, name = line.split()
        base = Path(os.getenv("AI_RD_SPRING_REPOSITORY") or repo) if name.startswith("com/mysql/") else repo
        if not base.is_absolute():
            raise ValueError
        data = (base / name).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError
        if root:
            (root / f"lib/{n}.jar").write_bytes(data)


def available():
    try:
        _libraries()
        return True
    except (OSError, ValueError):
        return False


class Sandbox:
    def __enter__(self):
        from .rule_java import java_command
        self.cleanup = ExitStack()
        self.ports = {}
        try:
            java = java_command()
            if not java:
                raise ValueError
            root = Path(self.cleanup.enter_context(tempfile.TemporaryDirectory(prefix="mockweb-")))
            (root / "lib").mkdir()
            _libraries(root)
            (root / "ReceiverSandbox.java").write_bytes(_SOURCE)
            options = ["-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2", "-XX:-UsePerfData", "-Xmx160m",
                       "-Djava.io.tmpdir="+str(root), "-Duser.home="+str(root)]
            kw = dict(cwd=root, env={"HOME": str(root), "LANG":"en_US.UTF-8", "PATH":"/usr/bin:/bin"})
            subprocess.run([str(Path(java).with_name("javac")), *["-J"+s for s in options],
                            "-proc:none", "-cp", "lib/*", "ReceiverSandbox.java"],
                           capture_output=True, timeout=40, check=True, **kw)
            self.proc = subprocess.Popen([java, *options, "-cp", ".:lib/*", "ReceiverSandbox"],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         **kw)
            self.cleanup.callback(self._stop)
            return self
        except (ValueError, OSError, subprocess.SubprocessError):
            self.cleanup.close()
            raise PlatformError(ERROR, 503) from None

    def _stop(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        finally:
            self.proc.stdout.close()

    def __exit__(self, *args):
        self.cleanup.close()

    def _command(self, *args):
        try:
            self.proc.stdin.write((" ".join(map(str, args)) + "\n").encode("ascii"))
            self.proc.stdin.flush()
            if select([self.proc.stdout], [], [], 10)[0]:
                answer = self.proc.stdout.readline(128).decode("ascii").strip()
                if answer:
                    return answer
        except (ValueError, OSError):
            pass
        raise PlatformError(ERROR, 503)

    def open(self):
        port = int(self._command("open"))
        url = f"http://127.0.0.1:{port}/effects"
        self.ports[url] = port
        return url

    def arm(self, url, operation, fault, *, account=None):
        if fault not in ("timeout_before", "timeout_after", "duplicate", "rollback", "restart"):
            raise ValueError
        args = ()
        if account is not None:
            reader = account.observer()
            args = (reader.port, reader.database, reader.username, reader.password)
        if self._command("arm", self.ports[url], UUID(operation), fault, *args) != "ok":
            raise PlatformError(ERROR, 503)

    def first(self, url, operation):
        line = self._command("first", self.ports[url], UUID(operation))
        if line == "missing":
            raise PlatformError("接收方缺少首次请求快照。", 503)
        count, total, attempts, local, amount, pending = map(int, line.split())
        if attempts != 1:
            raise PlatformError("接收方首次请求快照不可核验。", 503)
        return dict(external_count=count, external_total=total, attempts=attempts,
                    local_count=local, local_total=amount, pending=pending)

    def read(self, url, operation):
        line = self._command("read", self.ports[url], UUID(operation))
        return dict(zip(("external_count","external_total","attempts"), map(int,line.split()), strict=True))
