"""Keep a single local platform supervisor per data directory."""

import errno
import os
import stat
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


LOCK_NAME = "supervisor.lock"


class SupervisorUnavailable(ValueError):
    """The platform cannot take ownership of the configured data directory."""


@contextmanager
def claim(data_dir):
    """Hold a kernel lock until supervisor shutdown or process exit."""
    try:
        directory = Path(data_dir).resolve()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / LOCK_NAME
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags, 0o600)
    except (OSError, RuntimeError) as error:
        raise SupervisorUnavailable("无法打开数据目录的调度服务锁") from error

    try:
        try:
            opened = os.fstat(descriptor)
            current = path.lstat()
        except OSError as error:
            raise SupervisorUnavailable("无法核验数据目录的调度服务锁") from error
        if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
            raise SupervisorUnavailable("数据目录的调度服务锁必须是普通文件")
        try:
            if os.name == "nt":
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise SupervisorUnavailable("此数据目录已有平台调度服务运行，请使用现有服务") from error
            raise SupervisorUnavailable("无法锁定数据目录的调度服务") from error
        yield directory
    finally:
        # Leave the pathname in place so all claimants always share the same inode.
        os.close(descriptor)
