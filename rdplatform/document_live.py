"""Conservative three-way edits within one native block of a shared revision."""
from difflib import SequenceMatcher

from . import document_composite
from .document_blocks import TEXT_TYPES
from .domain import PlatformError


def _characters(block):
    """Compare complete code points with their marks, never half a surrogate pair."""
    ranges = {}
    for item in block.get("marks", ()):
        for edge, delta in (("start", 1), ("end", -1)):
            ranges.setdefault(item[edge], []).append((item["kind"], delta))
    position = 0
    counts = {}
    for char in block["text"]:
        for kind, delta in ranges.get(position, ()):
            counts[kind] = counts.get(kind, 0) + delta
        yield char, frozenset(kind for kind in counts if counts[kind])
        position += 2 if ord(char) > 0xffff else 1


def _edits(source, dest):
    left, end, stop = 0, len(source), len(dest)
    while left < min(end, stop) and source[left] == dest[left]:
        left += 1
    while min(end, stop) > left and source[end-1] == dest[stop-1]:
        end -= 1
        stop -= 1
    if left == end == stop:
        return
    # Avoid quadratic matching on a wholesale replacement. Treat it as one
    # contiguous edit so conflicting changes will require human resolution.
    if (end-left)*(stop-left) > 160000:
        yield left, end, dest[left:stop]
        return
    matcher = SequenceMatcher(None, source[left:end], dest[left:stop], autojunk=False)
    for op, a, b, c, d in matcher.get_opcodes():
        if op != "equal":
            yield left+a, left+b, dest[left+c:left+d]


def _marked(chars):
    start, position, marks = {}, 0, []
    for char, kinds in [*chars, ("", frozenset())]:
        for kind in sorted(start.keys() - kinds):
            marks.append({"kind": kind, "start": start.pop(kind), "end": position})
        for kind in kinds:
            start.setdefault(kind, position)
        position += 2 if char and ord(char) > 0xffff else 1
    return marks


def merge_block(original, mine, saved, choose):
    if (not original or not mine or not saved or mine == original or saved == original or mine == saved
            or not original["type"] == mine["type"] == saved["type"]):
        return choose(original, mine, saved)
    if original["type"] in {"table", "drawing"}:
        return document_composite.merge(original, mine, saved, choose)
    if original["type"] not in TEXT_TYPES:
        return choose(original, mine, saved)
    source = list(_characters(original))
    saved_edits = list(_edits(source, list(_characters(saved))))
    local_edits = list(_edits(source, list(_characters(mine))))
    # Compare in the common base's coordinates. Equal edits only apply once.
    # At an identical insertion point, retain the order of DB commits.
    edits = saved_edits + [edit for edit in local_edits if edit not in saved_edits]
    cursor, result = 0, []
    for first, last, replacement in sorted(edits, key=lambda edit: edit[:2]):
        if first < cursor:
            raise PlatformError("文档已更新，双方改写的文字有重叠，请对照合并", 409)
        result.extend(source[cursor:first])
        result.extend(replacement)
        cursor = last
    result.extend(source[cursor:])
    block = {"type": original["type"], "text": "".join(char for char, _ in result)}
    if marks := _marked(result):
        block["marks"] = marks
    if block["type"] == "todo":
        block["checked"] = choose(original.get("checked", False), mine.get("checked", False), saved.get("checked", False))
    return block
