"""Bounded retries for local test workspaces touched by Git integrations."""

import errno
import time


def cleanup_workspace(directory):
    # A workstation service may populate .git/hooks between scandir and rmdir.
    for attempt in range(3):
        try:
            directory.cleanup()
            return
        except OSError as error:
            if error.errno != errno.ENOTEMPTY or attempt == 2:
                raise
            time.sleep(0.05 * (attempt + 1))
