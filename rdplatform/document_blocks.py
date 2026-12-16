"""Closed native block schema shared by versioning, review and analysis."""
import re

from . import document_table, document_images
from .domain import PlatformError


TEXT_TYPES = {"paragraph", "heading1", "heading2", "heading3", "bullet", "ordered", "todo", "quote", "code"}
MARKS = {"bold", "italic", "strike", "code", "highlight", "underline"}
SHAPES = {
    "rect": "矩形", "ellipse": "椭圆", "diamond": "判断", "note": "便签", "text": "文字",
    "circle": "圆形", "triangle": "三角形", "hexagon": "六边形", "star": "五角星", "arrow": "右箭头",
    "terminator": "开始/结束", "process": "子流程", "data": "输入/输出", "document": "文档", "database": "数据库",
    "delay": "延迟", "manual": "人工操作", "cloud": "云", "server": "服务器", "actor": "角色",
}
NODE_REQUIRED = {"id", "kind", "x", "y", "label", "color"}
NODE_FIELDS_V2 = NODE_REQUIRED | {"width", "height", "group"}
PORTS = {"left", "right", "top", "bottom"}
EDGE_OPTIONS = {"route": {"straight", "elbow", "curve"}, "fromPort": PORTS, "toPort": PORTS}
EDGE_REQUIRED = {"from", "to", "label"}
EDGE_FIELDS = EDGE_REQUIRED | EDGE_OPTIONS.keys()
COLORS = {"blue", "teal", "orange", "purple", "gray", "red"}
INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
INVALID_LINE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029\ud800-\udfff\ufffe\uffff]")


def _line(value, limit):
    return isinstance(value, str) and len(value) <= limit and not INVALID_LINE.search(value)


def _marks(text, marks):
    if not isinstance(marks, list) or len(marks) > 256:
        raise PlatformError("每块正文最多可设置 256 个格式范围", 400)
    # Browser selection offsets count UTF-16 code units, not Unicode code points.
    boundaries = {0}
    offset = 0
    for char in text:
        offset += 2 if ord(char) > 0xffff else 1
        boundaries.add(offset)
    for mark in marks:
        if (not isinstance(mark, dict) or set(mark) != {"start", "end", "kind"}
                or not isinstance(mark["kind"], str) or mark["kind"] not in MARKS
                or type(mark["start"]) is not int or type(mark["end"]) is not int
                or mark["start"] not in boundaries or mark["end"] not in boundaries
                or mark["start"] >= mark["end"]):
            raise PlatformError("请核对格式类型，选区须包含完整字符且不能超出正文", 400)


def _drawing(graph):
    # Only an explicit schema upgrade lifts the original canvas bounds.
    if not isinstance(graph, dict):
        raise PlatformError("请核对画板格式", 400)
    expanded = "version" in graph
    if expanded and (type(graph["version"]) is not int or graph["version"] != 2):
        raise PlatformError("不支持此画板版本", 400)
    node_limit, edge_limit = (160, 256) if expanded else (40, 64)
    fields = NODE_FIELDS_V2 if expanded else NODE_REQUIRED
    left, top, right, bottom = (-10_000_000, -10_000_000, 10_000_000, 10_000_000) if expanded else (80, 45, 920, 555)
    if (set(graph) != ({"version", "nodes", "edges"} if expanded else {"nodes", "edges"})
            or not isinstance(graph["nodes"], list) or not 1 <= len(graph["nodes"]) <= node_limit
            or not isinstance(graph["edges"], list) or len(graph["edges"]) > edge_limit):
        raise PlatformError(f"每幅图应有 1 至 {node_limit} 个节点，最多 {edge_limit} 条连线", 400)
    ids = set()
    groups = {}
    for node in graph["nodes"]:
        if (not isinstance(node, dict) or not NODE_REQUIRED <= node.keys() <= fields
                or not isinstance(node["id"], str) or not re.fullmatch(r"n[0-9]{1,8}", node["id"])
                or node["id"] in ids or not isinstance(node["kind"], str) or node["kind"] not in SHAPES
                or not isinstance(node["color"], str) or node["color"] not in COLORS
                or type(node["x"]) is not int or not left <= node["x"] <= right
                or type(node["y"]) is not int or not top <= node["y"] <= bottom
                or not _line(node["label"], 50) or not node["label"].strip()):
            raise PlatformError("请核对图形、颜色、位置和节点编号，节点须有 1 至 50 字的单行文字", 400)
        if "width" in node or "height" in node:
            if (type(node.get("width")) is not int or not 48 <= node["width"] <= 1200
                    or type(node.get("height")) is not int or not 32 <= node["height"] <= 900):
                raise PlatformError("图形宽度须为 48 至 1200，高度须为 32 至 900，均为整数", 400)
        if "group" in node:
            group = node["group"]
            if not isinstance(group, str) or not re.fullmatch(r"g[0-9]{1,8}", group):
                raise PlatformError("请核对图形组合编号", 400)
            groups[group] = groups.get(group, 0) + 1
        ids.add(node["id"])
    if 1 in groups.values():
        raise PlatformError("每组至少需要两个图形", 400)
    links = set()
    for edge in graph["edges"]:
        if (not isinstance(edge, dict) or not EDGE_REQUIRED <= edge.keys() <= EDGE_FIELDS
                or not _line(edge["label"], 20)
                or not all(isinstance(edge[k], str) and edge[k] in ids for k in ("from", "to"))
                or edge["from"] == edge["to"] or (edge["from"], edge["to"]) in links):
            raise PlatformError("连线须指向不同的有效节点，同向连线不可重复，条件最多 20 字", 400)
        # Omitted routing and ports remain automatic, preserving older snapshots.
        for key, choices in EDGE_OPTIONS.items():
            if key in edge and (not isinstance(edge[key], str) or edge[key] not in choices):
                raise PlatformError("请核对连线样式和起止连接点", 400)
        links.add((edge["from"], edge["to"]))


def validate(blocks):
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 200:
        raise PlatformError("文档应包含 1 至 200 个内容块", 400)
    drawings = images = tables = cells = 0
    for block in blocks:
        kind = block.get("type") if isinstance(block, dict) else None
        if not isinstance(kind, str):
            raise PlatformError("请核对内容块类型", 400)
        if kind == "table":
            document_table.validate(block)
            tables += 1
            cells += sum(len(cell) for row in block["rows"] for cell in row)
            continue
        if kind == "image":
            document_images.validate(block)
            images += 1
            if images > 20:
                raise PlatformError("每篇文档最多插入 20 张图片", 400)
            continue
        if kind == "drawing":
            drawings += 1
            if drawings > 20:
                raise PlatformError("每篇文档最多可保存 20 幅图", 400)
            if set(block) != {"type", "text", "drawing"} or not _line(block["text"], 2000):
                raise PlatformError("请核对绘图内容，图名应为单行文字", 400)
            _drawing(block["drawing"])
            continue
        if (kind not in TEXT_TYPES or set(block) - {"text", "type", "checked", "marks"}
                or ("checked" in block and (kind != "todo" or type(block["checked"]) is not bool))
                or ("marks" in block and kind == "code")
                or not isinstance(block.get("text"), str) or len(block["text"]) > 2000
                or INVALID_TEXT.search(block["text"])):
            raise PlatformError("请核对内容块类型和正文，每块最多 2,000 字", 400)
        if "marks" in block:
            _marks(block["text"], block["marks"])
    if (not (drawings or images or tables) and not any(b["text"].strip() for b in blocks)) or (
            cells + sum(len(b["text"]) for b in blocks) > 40_000):
        raise PlatformError("请输入正文或插入内容，全文含表格最多 40,000 字", 400)


def description(block):
    """Emit every node once, including disconnected ones. Use IDs to disambiguate repeated labels."""
    if block["type"] == "table":
        return document_table.description(block)
    if block["type"] == "image":
        return document_images.description(block)
    if block["type"] != "drawing":
        return block["text"]
    graph = block["drawing"]
    lines = [block["text"].strip() or "流程图"]
    lines.extend(f"{node['id']} · {SHAPES[node['kind']]} · {node['label']}" for node in graph["nodes"])
    for edge in graph["edges"]:
        condition = f"（{edge['label']}）" if edge["label"] else ""
        lines.append(f"{edge['from']} → {edge['to']}{condition}")
    return "\n".join(lines)
