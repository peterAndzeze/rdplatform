"""Repository order and identity of an immutable delivery candidate."""

import json
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256

from .domain import PlatformError


def _pairs(value, field, maximum):
    if not isinstance(value, str) or len(value) > maximum:
        raise PlatformError(f"请填写有效的{field}", 400)
    for line in value.splitlines():
        if not line.strip():
            continue
        first, colon, second = line.partition(":")
        if not colon or not first.strip() or not second.strip():
            raise PlatformError(f"{field}每行须含两个由冒号分隔的值", 400)
        yield first.strip(), second.strip()


def repository_plan(tasks, sources, dependencies):
    paths = {task["repo"]: [] for task in tasks}
    for repo, path in _pairs(sources, "仓库文件", 16000):
        if repo not in paths:
            raise PlatformError("授权文件包含当前交付之外的仓库", 400)
        if path not in paths[repo]:
            paths[repo].append(path)
    if not all(paths.values()):
        raise PlatformError("每个仓库须指定至少一个授权文件", 400)
    return [{"repo": repo, "paths": paths[repo], "requires": needs}
            for repo, needs in repository_order(paths, dependencies).items()]


def repository_order(repositories, dependencies):
    graph = {repo: [] for repo in repositories}
    for repo, needs in _pairs(dependencies, "仓库依赖", 4000):
        if repo not in graph or needs not in graph or repo == needs:
            raise PlatformError("依赖必须是交付中两个不同的仓库", 400)
        if needs not in graph[repo]:
            graph[repo].append(needs)
    try:
        order = tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise PlatformError("仓库依赖存在循环", 400) from error
    return {repo: graph[repo] for repo in order}


def commit_group(workspace, run, tasks):
    commits = sorted(
        ({"repo": task["repo"], "base": task["base"], "commit": task["change"]["commit"]} for task in tasks),
        key=lambda item: item["repo"],
    )
    payload = json.dumps([workspace, run, commits], sort_keys=True, separators=(",", ":")).encode()
    return {"id": "CG-" + sha256(payload).hexdigest(), "commits": commits}
