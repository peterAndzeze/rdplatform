"""Private runtime discovery and macOS Unix-socket peer verification."""

import ctypes
import json
import os
import stat
import struct
import sys
import tempfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

RUNTIME = "managed-qwen"
DEFAULT_MODEL = "Qwen2.5-Coder-3B-Instruct-Q4_K_M"
SOCKET = "qwen.sock"
_RECORD = "process.json"
_SOL_LOCAL = 0
_LOCAL_PEERPID = 2
_PROC_PIDTBSDINFO = 3
_BSD_INFO = struct.Struct("=12I16s32s6I2Q")


def runtime_directory(port, override=None):
    if override is None:
        override = os.environ.get("AI_RD_QWEN_RUNTIME_DIR")
    if override is not None and not isinstance(override, str):
        raise ValueError("Qwen 运行目录须为绝对路径")
    path = Path(override) if override else Path(f"/private/tmp/ai-rd-qwen-{os.getuid()}-{port}")
    if not path.is_absolute() or path.name in {"", ".."}:
        raise ValueError("Qwen 运行目录须为绝对路径")
    path = path.parent.resolve() / path.name
    # Darwin sockaddr_un.sun_path has room for 104 bytes including the terminator.
    if len(os.fsencode(path / SOCKET)) >= 104:
        raise ValueError("Qwen 运行目录路径过长")
    return path


@contextmanager
def _directory_fd(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError("Qwen 运行目录须由当前用户独占")
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def launcher_lock(path):
    import fcntl

    path.mkdir(mode=0o700, exist_ok=True)
    with _directory_fd(path) as directory:
        lock = os.open("launcher.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=directory)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(lock)


@lru_cache(maxsize=1)
def _pid_info():
    function = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    function.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    function.restype = ctypes.c_int
    return function


def process_identity(pid):
    if sys.platform != "darwin":
        raise OSError("Qwen 进程身份校验需要 macOS")
    buffer = ctypes.create_string_buffer(_BSD_INFO.size)
    if _pid_info()(pid, _PROC_PIDTBSDINFO, 0, buffer, len(buffer)) != len(buffer):
        raise OSError("无法核对 Qwen 进程身份")
    values = _BSD_INFO.unpack(buffer.raw)
    if values[3] != pid or values[5] != os.getuid():
        raise PermissionError("Qwen 运行进程身份不匹配")
    return {"pid": pid, "parent": values[4], "started": list(values[-2:])}


def record_process(directory, pid, *, model=None):
    identity = process_identity(pid)
    if model:
        identity["model"] = model
    path = directory / _RECORD
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, prefix="process-", delete=False) as target:
        temporary = Path(target.name)
        try:
            json.dump(identity, target)
            target.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def clear_process(directory):
    (directory / _RECORD).unlink(missing_ok=True)


def _record(directory):
    with _directory_fd(directory) as descriptor:
        with os.fdopen(os.open(_RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                               dir_fd=descriptor), "rb") as source:
            info = os.fstat(source.fileno())
            if (info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode)
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 256):
                raise PermissionError("Qwen 运行记录不可信")
            try:
                return json.loads(source.read(257))
            except ValueError as error:
                raise OSError("Qwen 运行记录无效") from error


def connect(connection, directory, *, model=None):
    if sys.platform != "darwin":
        raise OSError("Qwen Unix 套接字认证需要 macOS")
    directory = Path(directory)
    expected = _record(directory)
    if not isinstance(expected, dict):
        raise PermissionError("Qwen 运行记录不可信")
    # Existing runtimes without a model field were only able to launch the default weights.
    recorded_model = expected.pop("model", DEFAULT_MODEL)
    if model and recorded_model != model:
        raise PermissionError("本机模型权重与任务固定的模型不一致")
    socket_path = directory / SOCKET
    info = socket_path.lstat()
    if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise PermissionError("Qwen 套接字不可信")
    connection.connect(os.fspath(socket_path))
    pid = connection.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID)
    if pid != expected.get("pid") or process_identity(pid) != expected:
        raise PermissionError("Qwen 套接字与受管运行进程不匹配")
