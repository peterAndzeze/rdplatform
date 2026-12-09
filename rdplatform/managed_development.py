"""Bind managed repositories for the duration of an existing development operation."""

import re
from contextlib import nullcontext
from copy import copy

from .development import Development
from .models import is_local


REPOSITORY_HEADING = re.compile(r"##[ \t]+([a-z0-9-]+)([ \t]*仓(?:库)?)?[ \t]*")
MARKDOWN_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _legacy_repository_headings(source, aliases):
    """Map explicit 仓/仓库 headings to the unchanged local proposer's repository labels."""
    lines = source.splitlines(keepends=True)
    fence = None
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if marker := MARKDOWN_FENCE.fullmatch(body):
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        heading = REPOSITORY_HEADING.fullmatch(body)
        if not heading or heading[1] not in aliases:
            continue
        if fence and not heading[2]:
            # The legacy splitter cannot distinguish a bare marker embedded in a code example.
            return source
        if not fence and heading[2]:
            lines[index] = f"## {heading[1]}" + line[len(body):]
    return "".join(lines)


class ManagedDevelopment(Development):
    def _scoped(self, workspace, tasks):
        tracked = self.tracked.scoped_for_development(workspace, tasks)
        if tracked is self.tracked:
            return self
        scoped = copy(self)
        scoped.tracked = tracked
        return scoped

    def configure(self, workspace, run, payload, *, preview=False):
        return Development.configure(self._scoped(workspace, run.get("tasks", ())), workspace, run, payload,
                                     preview=preview)

    def check_current_scope(self, workspace, tasks, configuration, *, repair=False):
        return Development.check_current_scope(self._scoped(workspace, tasks), workspace, tasks, configuration,
                                               repair=repair)

    def execute(self, workspace, snapshot, lock_fds, is_current=None, *, candidate_write=nullcontext, authorize_model=None):
        tasks = snapshot.get("tasks", ())
        scoped = self._scoped(workspace, tasks)
        if scoped is not self:
            aliases = {task["repo"] for task in tasks}
            proposal = scoped.propose

            def propose(model, requirement, base, files, **options):
                if is_local(model) and requirement.get("repository") in aliases and isinstance(requirement.get("source"), str):
                    requirement = {**requirement, "source": _legacy_repository_headings(requirement["source"], aliases)}
                return proposal(model, requirement, base, files, **options)

            scoped.propose = propose
        return Development.execute(scoped, workspace, snapshot, lock_fds, is_current,
                                   candidate_write=candidate_write, authorize_model=authorize_model)
