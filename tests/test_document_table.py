import unittest

from rdplatform import document_table
from rdplatform.domain import PlatformError


def table(*rows):
    return {"type": "table", "text": "", "rows": list(rows)}


class DocumentTableTests(unittest.TestCase):
    def test_matrix_and_header_are_preserved_for_review_and_analysis(self):
        block = table(["编号", "结果", "说明"], ["AC-03", "过期券", "原文\n第二行\t…"],
                      ["AC-04", r"\n", "保留空列"], ["", "", ""])
        document_table.validate(block)
        self.assertEqual(document_table.description(block),
                         "编号\t结果\t说明\nAC-03\t过期券\t原文\\n第二行\\t…\nAC-04\t\\\\n\t保留空列\n\t\t")
        self.assertEqual(block["rows"][1][2], "原文\n第二行\t…")

    def test_header_only_and_unicode_capacity(self):
        document_table.validate(table([""]))
        document_table.validate(table(*[[""]*20 for _ in range(100)]))
        document_table.validate(table(["券🎫"*1000]*20))
        document_table.validate(table(["=1+1", "<strong>文本</strong>"]))

    def test_invalid_cells_and_shapes_are_rejected_before_versioning(self):
        for block in [None, {}, table(), table([]), table([True]), table([2.5]), table(None), table([""], None),
                      table(["标题"], ["", ""]), table([""]*21), table(*[[""]]*101),
                      table(["\x00"]), table(["\ud800"]), table(["\u2028"]), table(["a"*2001]),
                      table(["a"*2000]*20, ["b"]*20), {**table([""]), "text":"other"},
                      {**table([""]), "type":"unknown"}, {**table([""]), "html":"unsupported"}]:
            with self.subTest(size=len(str(block))), self.assertRaises(PlatformError) as raised:
                document_table.validate(block)
            self.assertEqual(raised.exception.status, 400)
