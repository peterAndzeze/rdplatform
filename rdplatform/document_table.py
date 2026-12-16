"""Data-only tables used in document revisions, review and analysis."""
import re

from .domain import PlatformError


_INVALID = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x85\u2028\u2029\ud800-\udfff\ufffe\uffff]")


def validate(block):
    if (not isinstance(block, dict) or set(block) != {"type", "text", "rows"}
            or block["type"] != "table" or block["text"] != ""):
        raise PlatformError("表格只能保存单元格内容", 400)
    rows = block["rows"]
    if (not isinstance(rows, list) or not 1 <= len(rows) <= 100
            or not isinstance(rows[0], list) or not 1 <= len(rows[0]) <= 20):
        raise PlatformError("表格应有 1 至 100 行、1 至 20 列", 400)
    total = 0
    for row in rows:
        if not isinstance(row, list) or len(row) != len(rows[0]):
            raise PlatformError("请核对表格，每行的列数须一致", 400)
        for cell in row:
            if not isinstance(cell, str) or len(cell) > 2000 or _INVALID.search(cell):
                raise PlatformError("每格最多 2,000 字，不支持特殊控制字符", 400)
            total += len(cell)
        if total > 40_000:
            raise PlatformError("表格内容超过 40,000 字，请拆分文档", 400)


def description(block):
    """One source line per physical row, so an AC identifier in column one stays recognizable."""
    def literal(cell):
        return cell.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")

    return "\n".join("\t".join(literal(cell) for cell in row) for row in block["rows"])
