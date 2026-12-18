"""Exercise role ordering, model boundaries and legacy anchors in reviewed questions."""
from contextlib import nullcontext
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

from rdplatform import assistance_cases as cases
from rdplatform.domain import PlatformError
from tests.spring_scenario import SOURCE
from tests.test_transaction_cases import MODEL, reply
from tests.transaction_scenario import SOURCE as JAVA


def document(lines, source=SOURCE):
    return source.replace("## 验收标准", f"## 执行前澄清\n{lines}\n\n## 验收标准")


class RoleQuestions(TestCase):
    def setUp(self):
        chat = patch("rdplatform.model_transport.chat")
        self.chat = chat.start()
        self.addCleanup(chat.stop)

    def match(self, source, *keys):
        self.chat.return_value = reply({f"Q{i}": key for i, key in enumerate(keys, 1)})
        return cases.generate(MODEL, source, nullcontext)[0]

    def test_match_in_source_order_then_route_by_role_and_real_acceptance_order(self):
        source = document("""- 测试中：取消时券有效，补发时券已过期，是否仍应返券？
- 产品：释放库存是否退回原门店？
- 研发：待确认 AC-42：并发重试时释放库存是否只能生效一次？
- 测试：退款接口超时是否需要核对退款流水？
- 开发：退款重试是否沿用同一退款单号？
- 需求：部分取消时退款只计算未履约商品吗？
- 测试中：释放库存前是否要核对流水？
- 需求：已明确 AC-01：以付款金额为准。
- 取消当日返券是否有次数限制？""").replace("AC-02", "AC-42")
        rows = self.match(source, "AC-03", "AC-42", "AC-42", "AC-01", "AC-01", "AC-01", "AC-42", "AC-03")
        self.assertEqual([(r.get("role"), r.get("timing"), r["criterion"]) for r in rows], [
            ("需求", "before", "AC-01"), ("产品", "before", "AC-42"),
            ("开发", "before", "AC-01"), ("研发", "before", "AC-42"),
            ("测试", "before", "AC-01"), (None, None, "AC-03"),
            ("测试", "during", "AC-42"), ("测试", "during", "AC-03")])
        self.assertEqual(cases.validate(source, rows), rows)
        self.assertEqual(rows[0]["question"], "部分取消时退款只计算未履约商品吗？")
        for row in rows:
            raw = source.splitlines()[row["line"]-1]
            self.assertEqual(row["text_sha256"], sha256(raw.encode()).hexdigest())
            self.assertIn(row["question"], raw)
        data = json.loads(self.chat.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(data["questions"]["Q1"], rows[-1]["question"])
        self.assertEqual(data["questions"]["Q3"], rows[3]["question"])

    def test_reject_reordered_reassigned_or_hidden_role_and_changed_source(self):
        source = document("- 测试中：返券后是否通知顾客？\n- 产品：退回库存归原门店吗？")
        rows = self.match(source, "AC-03", "AC-02")
        for change in (dict(role="研发"), dict(timing="during"), dict(role=[]), dict(timing=None)):
            with self.assertRaises(PlatformError):
                cases.validate(source, [rows[0] | change, rows[1]])
        for tampered in (rows[::-1], [{k: v for k, v in r.items() if k not in {"role", "timing"}} for r in rows]):
            with self.assertRaises(PlatformError):
                cases.validate(source, tampered)
        with self.assertRaises(PlatformError):
            cases.validate(source.replace("测试中", "测试"), rows)
        with self.assertRaises(PlatformError):
            self.match(document("- 产品：待确认 AC-01：是否返券？"), "AC-03")

    def test_no_during_pause_without_a_completed_service_or_without_spring(self):
        with self.assertRaises(PlatformError):
            self.match(document("- 测试中：退款是否原路返回？"), "AC-01")
        with self.assertRaises(PlatformError):
            self.match(document("- 测试中：过期券是否返券？", JAVA), "AC-03")

    def test_role_marker_cannot_mask_a_bad_line_or_change_model_instructions(self):
        for line in ("产品：测试中：如何确认退款？", "研发：？", "需求：待确认 退款吗？",
                     "开发：待确认 AC-99：是否退款？", "测试：是否返券。", "测试：待确认 AC-03：",
                     "研发：退款吗？\n- 产品：退款吗？", "测试：参考 AC_03？"):
            with self.subTest(line=line), self.assertRaises(PlatformError):
                self.match(document("- " + line), "AC-01")
        self.chat.assert_not_called()
        self.chat.return_value = reply({"Q1": "AC-03", "role": "需求"})
        with self.assertRaises(PlatformError):
            cases.generate(MODEL, document("- 测试：是否返券？"), nullcontext)

    def test_legacy_natural_question_keeps_existing_sealed_shape(self):
        source = document("- 如何确认返券？")
        rows = self.match(source, "AC-03")
        self.assertEqual({"line", "text_sha256", "question", "criterion", "criterion_line", "criterion_sha256", "label"},
                         set(rows[0]))
        self.assertEqual(cases.validate(source, rows), rows)

    def test_old_approved_wording_is_not_reinterpreted_as_a_new_checkpoint(self):
        from rdplatform import acceptance_reviews as reviews, transaction_cases
        from tests.test_transaction_cases import RAW, REPOS

        source = document("- 研发：退款是否原路返回？", JAVA)
        self.chat.return_value = reply(RAW)
        examples, _ = transaction_cases.generate(MODEL, source, REPOS, nullcontext)
        req = dict(id="R", project="P")
        rev = dict(number=1, source=source)
        state = dict(workspace="lab", projects={"P": {"repos": [dict(name=r) for r in REPOS]}})
        row = dict(status="approved", scope=reviews._scope(state, req, rev), cases=examples, candidate=examples,
                   reviewer="owner", reviewed_at="2026-12-12")
        raw = source.splitlines()
        old = dict(question="研发：退款是否原路返回？", line=7, text_sha256=sha256(raw[6].encode()).hexdigest(),
                   criterion="AC-01", label="支付仓 refund 应退款 1200 分。", criterion_line=10,
                   criterion_sha256=sha256(raw[9].encode()).hexdigest())
        row["clarifications"] = [old]
        row["token"] = reviews._seal(row)
        state[reviews.LEDGER] = {"R/1": row}
        plan = reviews.approved_plan(state, req, rev)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["clarifications"], [old])
        with self.assertRaises(PlatformError):
            cases.validate(source, [old])
        old["question"] = "研发：退款如何确认？"
        self.assertIsNone(reviews.approved_plan(state, req, rev))
