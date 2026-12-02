"""Operating system boundary for executing model-authored repository changes."""

import json
import sys
import sysconfig
from pathlib import Path

from .domain import PlatformError


def isolation_available():
    return sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file()


def isolated_command(command, source, scratch):
    if not isolation_available():
        raise PlatformError("当前服务器没有配置隔离的自动开发检查环境")
    runtime = Path(sys.base_prefix).resolve()
    # The check can read its source and runtimes and can write only to its own scratch.
    directories = (source, scratch, runtime / "bin", sysconfig.get_path("stdlib"),
                   "/System", "/usr/bin", "/usr/lib", "/usr/share", "/bin", "/sbin", "/dev",
                   "/Library/Apple", "/Library/Developer/CommandLineTools",
                   "/private/var/db/dyld", "/private/var/db/timezone")
    ancestors = {str(path) for path in (*runtime.parents, runtime, *source.parents)}
    locations = [f"(subpath {json.dumps(str(path))})" for path in directories]
    locations += [f"(literal {json.dumps(path)})" for path in sorted(ancestors)]
    profile = f"""(version 1)
(deny default)
(allow process-fork process-exec process-info* signal)
(allow sysctl-read)
(allow mach-lookup)
(allow ipc-posix-shm-read*)
(allow file-read-metadata)
(allow file-read* {' '.join(locations)})
(allow file-write* (subpath {json.dumps(str(scratch))}) (literal "/dev/null"))
"""
    return ("/usr/bin/sandbox-exec", "-p", profile, *command)
