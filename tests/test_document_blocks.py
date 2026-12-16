"""Native drawings and text ranges share the document revision and merge protocol."""

import tempfile
import unittest
from unittest.mock import patch

from rdplatform import document_analysis, document_blocks, document_review, documents, maintenance
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


def node(index, label, **options):
    return {"id": f"n{index}", "kind": "rect", "x": 80, "y": 45, "label": label, "color": "blue", **options}


def edge(source, target, label=""):
    return {"from": f"n{source}", "to": f"n{target}", "label": label}


def diagram():
    return {"type": "drawing", "text": "", "drawing": {
        "nodes": [node(1, "首次受理", kind="ellipse"), node(2, "过期？", x=500, y=300, kind="diamond"),
                  node(3, "关闭绑定", x=920, y=555, color="teal")],
        "edges": [edge(1, 2), edge(2, 3, "是")]}}


class DocumentBlockTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.platform = Platform(folder.name, tracked_repos={})
        self.actor = Actor("作者", "store-demo", "owner", "owner")
        maintenance.register_bootstrap(self.platform.store, [self.actor])

    def save(self, blocks, base=None):
        payload = {"project": "P-01", "title": "取消流程", "blocks": blocks, "expected_version": 0}
        if base:
            payload.update(document=base["id"], block_ids=base["block_ids"], expected_version=base["version"])
        return self.platform.apply(self.actor, "save_document", payload)

    def reject(self, blocks):
        with self.assertRaises(PlatformError) as raised:
            self.save(blocks)
        self.assertEqual(raised.exception.status, 400)

    def test_tables_count_toward_document_budget_and_keep_original_cell_on_comment(self):
        table = {"type": "table", "text": "", "rows": [["验收项", "预期"], ["AC-03", "过期券"]]}
        version = self.save([table])
        self.platform.apply(self.actor, "add_document_comment", dict(document=version["id"], version=1,
                            block_id=version["block_ids"][0], text="需确认规则"))
        table["rows"][1][1] = "过期券只关闭绑定"
        changed = self.save([table], version)
        self.assertEqual(changed["comments"][0]["anchor"], "changed")
        self.assertTrue(changed["comments"][0]["quote"].endswith("AC-03\t过期券"))
        self.reject([table, *[{"type": "paragraph", "text": "字"*2000} for _ in range(20)]])

    def test_pure_drawing_immutable_revisions_and_native_description(self):
        first = self.save([diagram()])
        changed = diagram()
        changed["text"] = "过期券核对"
        changed["drawing"]["nodes"][0]["label"] = "收到取消请求"
        latest = self.save([changed], first)
        old = self.platform.apply(self.actor, "get_document", {"document": first["id"], "version": 1})
        self.assertEqual(old["blocks"], [diagram()])
        self.assertEqual(latest["blocks"], [changed])
        self.assertEqual(first["block_ids"], latest["block_ids"])
        lines = document_blocks.description(changed).splitlines()
        self.assertEqual(lines[0], "过期券核对")
        self.assertEqual(len(lines), 6)
        for text in ("收到取消请求", "过期？", "关闭绑定", "n1 → n2", "n2 → n3（是）"):
            self.assertEqual("\n".join(lines).count(text), 1)

    def test_independent_shape_and_text_format_edits_merge_but_not_concurrent_shape_changes(self):
        base = self.save([diagram(), {"type": "paragraph", "text": "先核对"}])
        changed = diagram()
        changed["drawing"]["nodes"][0]["x"] = 300
        self.save([changed, base["blocks"][1]], base)
        marked = {"type": "paragraph", "text": "先核对", "marks": [{"kind": "bold", "start": 0, "end": 3}]}
        merged = self.save([diagram(), marked], base)
        self.assertEqual(merged["blocks"], [changed, marked])
        self.assertTrue(merged["merged"])
        conflict = diagram()
        conflict["drawing"]["edges"].clear()
        with self.assertRaises(PlatformError):
            self.save([conflict, marked], base)

    def test_shape_library_survives_save_and_review_as_named_nodes(self):
        kinds = ("rect ellipse diamond note text circle triangle hexagon star arrow "
                 "terminator process data document database delay manual cloud server actor").split()
        labels = "矩形 椭圆 判断 便签 文字 圆形 三角形 六边形 五角星 右箭头 开始/结束 子流程 输入/输出 文档 数据库 延迟 人工操作 云 服务器 角色".split()
        nodes = [node(i, f"步骤{i}", kind=kind) for i, kind in enumerate(kinds, 1)]
        block = {"type": "drawing", "text": "流程", "drawing": {"nodes": nodes, "edges": []}}
        doc = self.save([block])
        self.assertEqual(doc["blocks"], [block])
        source, _ = document_review._source(doc)
        self.assertEqual(source.splitlines()[1:], [f"n{i} · {label} · 步骤{i}" for i, label in enumerate(labels, 1)])

    def test_canvas_upgrade_keeps_old_revisions_and_review_text_after_group_motion(self):
        original = self.save([diagram()])
        block = diagram()
        graph = block["drawing"]
        graph["version"] = 2
        graph["nodes"][0].update(group="g12345678", x=-800, y=-120, width=48, height=32)
        graph["nodes"][1].update(group="g12345678", x=1300, y=1770, width=1200, height=900)
        grouped = self.save([block], original)
        for member in graph["nodes"][:2]:
            member["x"] -= 33
            member["y"] += 135
        moved = self.save([block], grouped)
        self.assertEqual(moved["version"], 3)
        self.assertEqual(moved["block_ids"], original["block_ids"])
        self.assertEqual(moved["blocks"], [block])
        self.assertEqual(document_review._source(original), document_review._source(moved))
        self.assertEqual(document_analysis._evidence(original, []), document_analysis._evidence(moved, []))
        for revision in (original, grouped):
            read = self.platform.apply(self.actor, "get_document", dict(document=moved["id"], version=revision["version"]))
            self.assertEqual(read["blocks"], revision["blocks"])
        with self.assertRaises(PlatformError) as conflict:
            self.save([diagram()], grouped)
        self.assertEqual(conflict.exception.status, 409)

    def test_canvas_requires_explicit_version_paired_dimensions_and_valid_groups(self):
        def reject_graph(**changes):
            self.reject([{**diagram(), "drawing": {**diagram()["drawing"], **changes}}])
        for version in (None, True, False, 1, 3, "2", 2.0, {}, []):
            reject_graph(version=version)
        reject_graph(version=2, style={})
        for change in (dict(width=100, height=50), dict(group="g1"), dict(x=-10)):
            reject_graph(nodes=[node(i, "旧图", **change) for i in range(1, 4)])
        for change in (dict(x=-10_000_001), dict(x=10_000_001), dict(y=10_000_001), dict(y=-10_000_001),
                       dict(x=1.0), dict(y=True), dict(width=90), dict(height=40), dict(width=48, height=31),
                       dict(width=47, height=32), dict(width=1201, height=32), dict(width=48, height=901),
                       dict(width=48.0, height=32), dict(width=48, height=None), dict(width=True, height=False),
                       dict(group="g1"), dict(group=None), dict(group=[]), dict(group=True), dict(group="g"),
                       dict(group="g９"), dict(group="g123456789"), dict(group="g1\n"), dict(group="__proto__"),
                       dict(svg="unsafe")):
            with self.subTest(change=change):
                nodes = diagram()["drawing"]["nodes"]
                nodes[0].update(change)
                reject_graph(version=2, nodes=nodes)
        for links in ([edge(1, 1)], [edge(1, 2), edge(1, 2)], [edge(3, 4)], [dict(edge(2, 3), route=2)]):
            reject_graph(version=2, edges=links)
        self.assertEqual(self.platform.view(self.actor)["documents"], [])

    def test_canvas_limits_include_negative_coordinates_and_large_graphs(self):
        nodes = [node(i, "处理", x=i*100, group=f"g{i//2}") for i in range(160)]
        nodes[0].update(x=-10_000_000, y=10_000_000)
        nodes[-1].update(x=10_000_000, y=-10_000_000)
        edges = [edge(i, j) for i in range(2) for j in range(2, 130)]
        graph = dict(version=2, nodes=nodes, edges=edges)
        block = {**diagram(), "drawing": graph}
        self.assertEqual(self.save([block])["blocks"], [block])
        self.reject([{**block, "drawing": dict(graph, nodes=[*nodes, node(160, "新增")])}])
        self.reject([{**block, "drawing": dict(graph, edges=[*edges, edge(2, 3)])}])

    def test_canvas_reader_and_revoked_editor_cannot_change_geometry_or_access_old_versions(self):
        reader = Actor("只读", self.actor.workspace, "viewer", "reader")
        editor = Actor("编辑", self.actor.workspace, "editor", "editor")
        maintenance.register_bootstrap(self.platform.store, [self.actor, reader, editor])
        old = self.save([diagram()])
        block = diagram()
        block["drawing"]["version"] = 2
        block["drawing"]["nodes"][0].update(x=-400, width=500, height=64)
        payload = dict(project="P-01", title=old["title"], document=old["id"], expected_version=1,
                       block_ids=old["block_ids"], blocks=[block])
        def grant(actor, repos):
            self.platform.apply(self.actor, "set_access_grant", dict(project="P-01", kind="member",
                                subject=actor.identity, repos=repos, environments={}))
        for actor in (reader, editor):
            grant(actor, ["stock-service", "store-order", "promotion-service"])
        with self.assertRaises(PlatformError):
            self.platform.apply(reader, "save_document", payload)
        latest = self.platform.apply(editor, "save_document", payload)
        self.assertEqual(latest["version"], 2)
        self.assertFalse(self.platform.apply(reader, "get_document", dict(document=old["id"]))["can_edit"])
        grant(editor, ["store-order"])
        with self.assertRaises(PlatformError):
            self.platform.apply(editor, "save_document", dict(payload, expected_version=2, blocks=[diagram()]))
        for version in (1, 2):
            with self.assertRaises(PlatformError):
                self.platform.apply(editor, "get_document", dict(document=old["id"], version=version))

    def test_connector_options_preserve_history_without_changing_model_input(self):
        old = self.save([diagram()])
        styled = diagram()
        styled["drawing"]["edges"][0].update(route="elbow", fromPort="bottom", toPort="left")
        styled["drawing"]["edges"][1].update(route="curve", fromPort="right", toPort="top")
        doc = self.save([styled], old)
        self.assertEqual(doc["version"], 2)
        self.assertEqual(old["block_ids"], doc["block_ids"])
        self.assertEqual(document_review._source(old), document_review._source(doc))
        self.assertEqual(document_analysis._evidence(old, []), document_analysis._evidence(doc, []))
        another = diagram()
        another["drawing"]["edges"] = [dict(edge(1, 2), route="straight"), dict(edge(2, 1), toPort="right"),
                                       dict(edge(2, 3, "是"), fromPort="bottom")]
        self.assertEqual(self.save([another], doc)["blocks"], [another])
        for version, expected in enumerate((diagram(), styled), 1):
            item = self.platform.apply(self.actor, "get_document", dict(document=doc["id"], version=version))
            self.assertEqual(item["blocks"], [expected])

    def test_connector_options_are_closed_and_do_not_allow_duplicate_links(self):
        for key in ("route", "fromPort", "toPort"):
            for value in (None, False, 1, [], {}, "", "auto", "elbow" if key != "route" else "top"):
                with self.subTest(key=key, value=value):
                    block = diagram()
                    block["drawing"]["edges"][0][key] = value
                    self.reject([block])
        styled = dict(edge(1, 2), route="curve", fromPort="left")
        for key in ("from", "to", "label"):
            invalid = styled.copy()
            del invalid[key]
            self.reject([{**diagram(), "drawing": {"nodes": diagram()["drawing"]["nodes"], "edges": [invalid]}}])
        for edges in ([styled, dict(edge(1, 2, "重试"), route="elbow")], [dict(styled, path="M0 0")]):
            block = diagram()
            block["drawing"]["edges"] = edges
            self.reject([block])
        self.assertEqual(self.platform.view(self.actor)["documents"], [])

    def test_utf16_ranges_preserve_inline_marks_without_accepting_html_or_split_emoji(self):
        block = {"type": "todo", "text": "A😀中", "checked": True, "marks": [
            {"start": 1, "end": 3, "kind": k}
            for k in ("bold", "italic", "strike", "code", "highlight", "underline")]}
        self.assertEqual(self.save([block])["blocks"], [block])
        self.assertEqual(document_blocks.description(block), "A😀中")
        mark = block["marks"][0]
        for bad in (dict(start=True), dict(end=3.0), dict(start=-1), dict(start=2), dict(end=2),
                    dict(start=3), dict(end=5), dict(kind="html"), dict(kind="link"), dict(kind=[]),
                    dict(href="https://example.org"), dict(tag="b")):
            with self.subTest(bad=bad):
                self.reject([{**block, "marks": [{**mark, **bad}]}])
        for invalid in (None, {}, [None], [mark] * 257):
            self.reject([{**block, "marks": invalid}])
        self.reject([{"type": "code", "text": "abc", "marks": [mark]}])
        self.reject([{**diagram(), "marks": [mark]}])

    def test_limits_and_shape_enum(self):
        nodes = [node(i, "字" * 50, kind=("rect", "ellipse", "diamond", "note", "text")[i % 5],
                      color=("blue", "teal", "orange", "purple", "gray", "red")[i % 6]) for i in range(1, 41)]
        edges = [edge(i, j, "线" * 20) for i in (1, 2) for j in range(3, 35)]
        block = {**diagram(), "drawing": {"nodes": nodes, "edges": edges}}
        self.assertEqual(self.save([block])["blocks"], [block])
        self.reject([{**block, "drawing": {"nodes": nodes + [node(41, "新增")], "edges": edges}}])
        self.reject([{**block, "drawing": {"nodes": nodes, "edges": edges + [edge(1, 2)]}}])
        self.assertEqual(len(self.save([diagram()] * 20)["blocks"]), 20)
        self.reject([diagram()] * 21)

    def test_malformed_graph_does_not_persist(self):
        for invalid in ({"id": "n123456789"}, {"id": "n1\n"}, {"id": []}, {"x": 79}, {"x": 921},
                        {"x": 80.0}, {"y": True}, {"y": 44}, {"y": 556}, {"kind": "svg"},
                        {"color": "url(http://example.org)"}, {"label": " "}, {"label": "a\nb"},
                        {"label": "a\u2028b"}, {"label": "\ufffe"}, {"label": "a" * 51}, {"label": "\udfff"}, {"onclick": "x"}):
            with self.subTest(invalid=invalid):
                block = diagram()
                block["drawing"]["nodes"][0].update(invalid)
                self.reject([block])
        for edge_set in ([edge(1, 1)], [edge(1, 4)], [edge(1, 2), edge(1, 2, "否")],
                         [edge(1, 2, "a" * 21)], [edge(2, 3, "a\rb")], [{**edge(1, 2), "html": "x"}],
                         [{"from": [], "to": "n1", "label": ""}], [None], None):
            self.reject([{**diagram(), "drawing": {"nodes": diagram()["drawing"]["nodes"], "edges": edge_set}}])
        for graph in (None, {}, {"nodes": [], "edges": []}, {"nodes": [None], "edges": []},
                      {"nodes": [node(1, "A"), node(1, "B")], "edges": []}, {**diagram()["drawing"], "url": ""}):
            self.reject([{**diagram(), "drawing": graph}])
        self.reject([{**diagram(), "type": "paragraph"}])
        self.assertEqual(self.platform.view(self.actor)["documents"], [])

    def test_public_actions_ignore_retired_integration_and_preserve_its_archive(self):
        with patch("rdplatform.feishu.targets", side_effect=AssertionError("不可读取连接配置")):
            created = self.save([diagram()])
            with self.platform.store.transaction() as db:
                db.execute("""INSERT INTO feishu_copies(workspace,id,version,destination,requested_by,remote_id,completed)
                              VALUES(?,?,?,?,?,?,?)""", (self.actor.workspace, created["id"], 1, "old", "author", "id", "ok"))
            workspace = self.platform.view(self.actor)
            self.assertNotIn("feishu_projects", workspace)
            self.assertNotIn("feishu", workspace["documents"][0])
            self.assertNotIn("export_feishu_document", documents.ACTIONS)
            for call in (self.platform.apply, lambda *args: documents.apply(self.platform.store, *args)):
                with self.assertRaises(PlatformError):
                    call(self.actor, "export_feishu_document", {"document": created["id"], "version": 1})
            with self.platform.store.transaction(write=False) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM feishu_copies").fetchone(), (1,))
