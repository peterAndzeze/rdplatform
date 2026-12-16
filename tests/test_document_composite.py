"""Two stale client snapshots merge through the same path as save_document."""
import unittest
from copy import deepcopy

from rdplatform import document_blocks
from rdplatform.document_collaboration import working_copy
from rdplatform.domain import PlatformError


def node(i, label=None, **extra):
    return dict(id=f"n{i}", label=label or f"节点{i}", kind="rect", x=i*100, y=150, color="blue", **extra)


def edge(a, b, label="", **extra):
    return dict({"from": f"n{a}", "to": f"n{b}", "label": label}, **extra)


def board(nodes=None, edges=None):
    return dict(type="drawing", text="退款", drawing=dict(version=2, nodes=nodes or [node(1), node(2), node(3)],
                                                     edges=[edge(1, 2)] if edges is None else edges))


def grid(*rows):
    return dict(type="table", text="", rows=list(rows))


class CompositeMergeTests(unittest.TestCase):
    def merged(self, original, local, saved, coedit=True):
        def doc(block):
            document_blocks.validate([block])
            return dict(title="订单", block_ids=["a"], blocks=[block])

        versions = deepcopy((original, local, saved))
        try:
            _, result, ids = working_copy(dict(doc(local), coedit=coedit), "订单", doc(original), doc(saved))
            self.assertEqual(ids, ["a"])
            return result[0]
        finally:
            self.assertEqual((original, local, saved), versions)

    def conflict(self, *args):
        with self.assertRaises(PlatformError) as raised:
            self.merged(*args)
        self.assertEqual(raised.exception.status, 409)

    def test_cells_are_atomic_and_legacy_writes_remain_whole_block(self):
        original = grid(["名称", "金额"], ["订单", "20"])
        local = grid(["项目", "金额"], ["订单", "200"])
        saved = grid(["项目", "金额"], ["退券🎫", "20"])
        self.assertEqual(self.merged(original, local, saved), grid(["项目", "金额"], ["退券🎫", "200"]))
        self.conflict(original, local, saved, False)
        self.conflict(original, local, grid(["名称", "金额"], ["订单", "120"]))
        self.conflict(original, local, grid(["名称", "金额"]))
        self.conflict(original, grid(["名称", "", "金额"], ["订单", "", "20"]), saved)
        self.assertEqual(self.merged(original, local, local), local)

    def test_reordered_labels_cannot_move_a_concurrent_amount_to_another_row(self):
        original = grid(["订单", "20"], ["退券", "20"])
        local = grid(["订单", "10"], ["退券", "20"])
        self.conflict(original, local, grid(["退券", "20"], ["订单", "20"]))
        self.conflict(grid(["订单", "退券"], ["20", "20"]), grid(["订单", "退券"], ["10", "20"]),
                      grid(["退券", "订单"], ["20", "20"]))

    def test_merged_capacity_not_truncated(self):
        full = ["大" * 2000] * 20
        empty = [""] * 20
        self.conflict(grid(empty, empty), grid(empty, full), grid(full, empty))

    def test_same_node_and_edge_merge_independent_fields_with_title(self):
        original = board(edges=[edge(1, 2, fromPort="top", route="curve")])
        local = board(edges=[edge(1, 2, route="elbow")])
        local["drawing"]["nodes"][0].update(label="审批", width=100, height=90)
        local["text"] = "退款审核"
        saved = board(edges=[edge(1, 2, "通过", fromPort="top", route="curve")])
        saved["drawing"]["nodes"][0].update(x=350, color="teal")
        merged = self.merged(original, local, saved)
        self.assertEqual(merged["text"], "退款审核")
        self.assertEqual(merged["drawing"]["nodes"][0], dict(local["drawing"]["nodes"][0], x=350, color="teal"))
        self.assertEqual(merged["drawing"]["edges"], [edge(1, 2, "通过", route="elbow")])
        self.conflict(original, local, saved, False)
        saved["drawing"]["nodes"][0]["label"] = "退回"
        self.conflict(original, local, saved)

    def test_parallel_additions_with_same_local_ids_remap_groups_and_endpoints(self):
        original = board()
        def extend(prefix):
            return board(original["drawing"]["nodes"] + [node(i, prefix+str(i), group="g1") for i in (4, 5)],
                         [edge(1, 2), edge(1, 4), edge(4, 5, prefix), edge(5, 2)])
        local, saved = extend("通知"), extend("入库")
        result = self.merged(original, local, saved)["drawing"]
        self.assertEqual(result["nodes"], saved["drawing"]["nodes"] + [
            dict(node(4, "通知4", group="g2"), id="n6"), dict(node(5, "通知5", group="g2"), id="n7")])
        self.assertEqual(result["edges"], saved["drawing"]["edges"] + [edge(1, 6), edge(6, 7, "通知"), edge(7, 2)])

    def test_new_groups_of_existing_nodes_do_not_fuse(self):
        original = board([node(i) for i in range(1, 5)])
        local, saved = deepcopy(original), deepcopy(original)
        for item in local["drawing"]["nodes"][:2] + saved["drawing"]["nodes"][2:]:
            item["group"] = "g1"
        result = self.merged(original, local, saved)
        self.assertEqual([n["group"] for n in result["drawing"]["nodes"]], ["g2", "g2", "g1", "g1"])
        saved["drawing"]["nodes"][0]["group"] = "g1"
        self.conflict(original, local, saved)

    def test_delete_and_edit_cannot_lose_work_or_leave_dangling_references(self):
        original = board()
        local = board([node(1), node(3)], [])
        saved = board([node(1), node(2), node(3, "退款")])
        self.assertEqual(self.merged(original, local, saved), board([node(1), node(3, "退款")], []))
        self.conflict(original, local, board([node(1), node(2, "审批"), node(3)]))
        self.conflict(original, local, board(edges=[edge(1, 2, "同意")]))
        self.conflict(original, local, board(edges=[edge(1, 2), edge(2, 3)]))
        self.conflict(original, board(edges=[edge(1, 3)]), board(edges=[edge(3, 2)]))
        self.conflict(original, board(edges=[edge(1, 2, "同意")]), board(edges=[edge(1, 2, "拒绝")]))

    def test_layer_order_and_version_upgrade(self):
        original = board()
        del original["drawing"]["version"]
        local = board([node(2), node(1), node(3)], [edge(1, 2), edge(2, 3)])
        saved = deepcopy(original)
        saved["drawing"]["nodes"][1]["label"] = "审核"
        self.assertEqual(self.merged(original, local, saved), board(
            [node(2, "审核"), node(1), node(3)], [edge(1, 2), edge(2, 3)]))
        saved["drawing"]["nodes"].reverse()
        self.conflict(original, local, saved)
