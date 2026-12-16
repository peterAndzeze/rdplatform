"""Three-way merge of validated native grids and diagrams from the same block."""
from copy import deepcopy

from . import document_blocks
from .domain import PlatformError


def _conflict(message):
    raise PlatformError("文档已更新，" + message + "，请对照合并", 409)


def _table(original, mine, saved):
    # These coordinates carry no row/column identity. A parallel insertion or
    # deletion could silently attach a value to the wrong order or amount.
    for rows in (mine, saved):
        if len(rows) != len(original) or len(rows[0]) != len(original[0]):
            _conflict("表格行列已变化")
        if rows != original and (sorted(rows) == sorted(original) or
                                 sorted(zip(*rows)) == sorted(zip(*original))):
            _conflict("表格行列顺序已变化")
    result = deepcopy(saved)
    for r, row in enumerate(original):
        for c, value in enumerate(row):
            if mine[r][c] != value:
                if saved[r][c] not in (value, mine[r][c]):
                    _conflict(f"双方修改了第 {r+1} 行第 {c+1} 列")
                result[r][c] = mine[r][c]
    return result


def _groups(nodes):
    groups = {}
    for node in nodes:
        if "group" in node:
            groups.setdefault(node["group"], set()).add(node["id"])
    return groups


def _fresh(prefix, used):
    i = 1
    while prefix + str(i) in used:
        i += 1
    value = prefix + str(i)
    used.add(value)
    return value


def _separate_additions(original, mine, saved):
    """Older clients allocate the first free n1/g1 locally, even when offline."""
    mine = deepcopy(mine)
    before, local, remote = ({n["id"]: n for n in graph["nodes"]} for graph in (original, mine, saved))
    used = before.keys() | local.keys() | remote.keys()
    renames = {}
    for key, node in local.items():
        if key not in before and key in remote and node != remote[key]:
            renames[key] = node["id"] = _fresh("n", used)
    for edge in mine["edges"]:
        for key in ("from", "to"):
            edge[key] = renames.get(edge[key], edge[key])

    before, local, remote = (_groups(graph["nodes"]) for graph in (original, mine, saved))
    used = before.keys() | local.keys() | remote.keys()
    groups = {key: _fresh("g", used) for key, members in local.items()
              if key not in before and key in remote and members != remote[key]}
    for node in mine["nodes"]:
        if node.get("group") in groups:
            node["group"] = groups[node["group"]]
    return mine


def _entity(original, mine, saved, choose):
    if original is None or mine is None or saved is None or mine == original or saved == original or mine == saved:
        # A delete and an edit to that same entity conflict, as do two different
        # specifications of a new directed connection.
        return choose(original, mine, saved)
    result = {}
    for key in dict.fromkeys([*saved, *mine, *original]):
        value = choose(original.get(key), mine.get(key), saved.get(key))
        if value is not None:  # Omitted ports and routes restore automatic routing.
            result[key] = value
    return result


def _entities(original, mine, saved, key, choose, edges=False):
    before, local, remote = ({key(item): item for item in rows} for rows in (original, mine, saved))
    if edges and before.keys() - local.keys() - remote.keys():
        # Endpoints are the only identity. Two rewires of the same connection
        # cannot safely turn into two parallel branches.
        if local.keys() - before.keys() != remote.keys() - before.keys():
            _conflict("同一条连线被删除或改接")
    common = before.keys() & local.keys() & remote.keys()
    orders = [[k for k in mapping if k in common] for mapping in (before, local, remote)]
    order = choose(*orders)
    # Retain layer order, inserting new elements after their preceding survivor.
    additions = {None: []}
    seen = set()
    for mapping in (remote, local):
        previous = None
        for k in mapping:
            if k in common:
                previous = k
            elif k not in before and k not in seen:
                additions.setdefault(previous, []).append(k)
                seen.add(k)
    merged = {k: _entity(before.get(k), local.get(k), remote.get(k), choose)
              for k in before.keys() | local.keys() | remote.keys()}
    result = [merged[k] for k in additions[None]]
    for k in order:
        result.append(merged[k])
        result.extend(merged[new] for new in additions.get(k, ()))
    return result


def _drawing(original, mine, saved, choose):
    if mine == original or saved == original or mine == saved:
        return choose(original, mine, saved)
    mine = _separate_additions(original, mine, saved)
    graph = {}
    version = choose(original.get("version"), mine.get("version"), saved.get("version"))
    if version is not None:
        graph["version"] = version
    for name, key in (("nodes", lambda n: n["id"]), ("edges", lambda e: (e["from"], e["to"]))):
        graph[name] = _entities(original[name], mine[name], saved[name], key, choose, name == "edges")
    return graph


def merge(original, mine, saved, choose):
    if original["type"] == "table":
        result = dict(original, rows=_table(original["rows"], mine["rows"], saved["rows"]))
    else:
        result = dict(original, text=choose(original["text"], mine["text"], saved["text"]),
                      drawing=_drawing(original["drawing"], mine["drawing"], saved["drawing"], choose))
    # Two individually valid inputs can still leave dangling edges, an orphaned
    # group or a combined result over the size limit. Never drop items to fit.
    try:
        document_blocks.validate([result])
    except PlatformError as exc:
        raise PlatformError(f"文档已更新，合并后内容无效，请对照合并。{exc}", 409) from exc
    return result
