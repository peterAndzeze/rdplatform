"""Execution questions stay attached to the exact two lines the owner can verify."""

from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

from rdplatform import assistance_cases as cases
from rdplatform.domain import PlatformError
from tests.spring_scenario import SOURCE
from tests.test_transaction_cases import MODEL, reply

HEADING = "\n\n## 执行前澄清\n"
QUESTION = "取消时券有效，补发时券已过期，是否仍应返券？"
COUPON = "- 待确认 AC-03：" + QUESTION
REFUND = "- 待确认 AC-01：退款通道关闭时，是否仍退回原账户？"
SETTLED = "- 已明确 AC-02：按原订单的发货门店释放。"
DOCUMENT = SOURCE + HEADING + "\n".join([COUPON, SETTLED, REFUND])
MAPPING = {"Q1": "AC-03", "Q2": "AC-01"}


class AssistanceCases(TestCase):
    def setUp(self):
        chat = patch("rdplatform.model_transport.chat", return_value=reply(MAPPING))
        self.chat = chat.start()
        self.addCleanup(chat.stop)

    def generate(self, source=DOCUMENT):
        return cases.generate(MODEL, source, nullcontext)

    def test_only_unanswered_lines_reach_local_matching_and_source_links_survive(self):
        rows, usage = self.generate(DOCUMENT + "\n> 待确认 AC-02：示例\n~~~md\n机密\n~~~")
        self.assertEqual({"total_tokens": 90}, usage)
        self.assertEqual([r["criterion"] for r in rows], ["AC-03", "AC-01"])
        self.assertEqual(rows[0]["question"], QUESTION)
        for row in rows:
            question = DOCUMENT.splitlines()[row["line"] - 1]
            rule = DOCUMENT.splitlines()[row["criterion_line"] - 1]
            self.assertEqual(row["text_sha256"], sha256(question.encode()).hexdigest())
            self.assertEqual(row["criterion_sha256"], sha256(rule.encode()).hexdigest())
            self.assertIn(row["label"], rule)
            self.assertIn(row["criterion"], rule)
        model, body = self.chat.call_args.args
        self.assertEqual(MODEL, model)
        self.assertIs(self.chat.call_args.kwargs["authorize"], nullcontext)
        self.assertEqual("assistance_cases", body["response_format"]["json_schema"]["name"])
        data = json.loads(body["messages"][-1]["content"])
        self.assertEqual(data["questions"]["Q1"], QUESTION)
        self.assertFalse(any("AC-" in q for q in data["questions"].values()))
        for excluded in ("机密", "示例", "发货门店", "尚未履约"):
            self.assertNotIn(excluded, body["messages"][-1]["content"])

    def test_spring_document_preserves_all_criteria_when_a_question_precedes_the_acceptance_section(self):
        from rdplatform import spring_cases

        document = SOURCE.replace("## 验收标准", "## 执行前澄清\n" + COUPON + "\n\n## 验收标准")
        self.chat.return_value = reply({"Q1": "AC-03"})
        (pending,), _ = self.generate(document)
        criteria = spring_cases.criteria(document)
        self.assertEqual([c["id"] for c in criteria], ["AC-01", "AC-02", "AC-03"])
        self.assertEqual(pending["criterion"], criteria[2]["id"])
        self.assertLess(pending["line"], pending["criterion_line"])
        self.assertEqual(cases.validate(document, [pending]), [pending])
        with self.assertRaises(PlatformError):
            cases.validate(document.replace("待确认", "已明确"), [pending])

    def test_markers_in_prose_fences_quotes_or_resolved_rules_do_not_open_questions(self):
        for text in [SOURCE, "文档中引用 ## 执行前澄清", "> ## 执行前澄清\n> " + COUPON,
                     "~~~md" + HEADING + COUPON + "\n~~~", "## 执行前澄清案例"]:
            self.assertFalse(cases.declared(text))
            self.assertEqual(self.generate(text), ([], {}))
        self.assertTrue(cases.declared(DOCUMENT))
        self.assertEqual(self.generate(SOURCE + HEADING + SETTLED), ([], {}))
        self.chat.assert_not_called()

    def test_multiple_boundaries_may_address_the_same_criterion(self):
        text = HEADING + COUPON + "\n- 待确认 AC-03：补发的新券是否重新计算有效期？\n" + SOURCE
        self.chat.return_value = reply({"Q1": "AC-03", "Q2": "AC-03"})
        rows, _ = self.generate(text)
        self.assertEqual(["AC-03", "AC-03"], [r["criterion"] for r in rows])
        self.assertEqual(rows, cases.validate(text, rows))

    def test_unanchored_unknown_duplicate_and_malformed_input_fails_before_dispatch(self):
        for line in ("", "AC-01 退款", "待确认 AC-00：这项如何执行？", COUPON + "\n" + COUPON,
                     "待确认 AC-03：", "待确认 AC-03：参考 AC-01", COUPON + HEADING + REFUND,
                     "待确认 AC-03：券\x00", COUPON + "\n遗漏条件"):
            with self.subTest(line=line), self.assertRaises(PlatformError):
                self.generate(SOURCE + HEADING + line)
        with self.assertRaises(PlatformError):
            self.generate("## 示例\nAC-03 示例内容" + HEADING + COUPON)
        self.chat.assert_not_called()

    def test_model_cannot_answer_drop_reassign_duplicate_or_create_questions(self):
        for result in (reply({"Q1": "AC-03"}), reply(MAPPING | {"Q1": "AC-02"}),
                       reply(MAPPING | {"answer": "可以恢复执行"}), reply(MAPPING, reason="length"),
                       reply(MAPPING | {"Q2": "unmatched"}), {"choices": reply(MAPPING)["choices"] * 2},
                       reply(MAPPING | {"Q1": None}), reply(MAPPING | {"Q1": {"decision": "continue"}}),
                       {"choices": [{"message": {"content": '{"Q1":"AC-03","Q1":"AC-03","Q2":"AC-01"}'},
                                     "finish_reason": "stop"}]}, {}, None):
            self.chat.return_value = result
            with self.assertRaises(PlatformError):
                self.generate()

    def test_unmarked_question_uses_an_independent_model_match_with_exact_sources(self):
        document = SOURCE + HEADING + "- " + QUESTION
        self.chat.return_value = reply({"Q1": "AC-03"})
        rows, _ = self.generate(document)
        anchored, _ = self.generate(SOURCE + HEADING + COUPON)
        self.assertEqual(self.chat.call_args_list[0], self.chat.call_args_list[1])
        self.assertEqual(rows[0]["criterion"], "AC-03")
        self.assertEqual(rows[0]["question"], QUESTION)
        self.assertNotEqual(rows[0]["text_sha256"], anchored[0]["text_sha256"])
        self.assertEqual(cases.validate(document, rows), rows)
        for change in (dict(criterion="AC-01"), dict(criterion="AC-99"), dict(criterion="unmatched"),
                       dict(criterion=[]), dict(label="已修改"), dict(criterion_line=1), dict(criterion_sha256="0"*64),
                       dict(line=False), dict(answer="允许执行")):
            with self.assertRaises(PlatformError):
                cases.validate(document, [rows[0] | change])
        with self.assertRaises(PlatformError):
            cases.validate(document, anchored)
        with self.assertRaises(PlatformError):
            cases.validate(document.replace("返券 1", "返券 2"), rows)

    def test_unmarked_questions_cannot_hide_malformed_ids_or_lose_the_second_explicit_check(self):
        for bad in ("是否返券。", "?", "已明确 是否返券？", "待确认：是否返券？", "对照 AC_03 返券？",
                    "AC-09 是否返券？", COUPON + "\n- " + QUESTION):
            with self.subTest(line=bad), self.assertRaises(PlatformError):
                self.generate(SOURCE + HEADING + bad)
        with self.assertRaises(PlatformError):
            self.generate(HEADING + QUESTION)
        self.chat.assert_not_called()
        combined = DOCUMENT.replace(COUPON, QUESTION.replace("？", "?"))
        rows, _ = self.generate(combined)
        self.assertEqual(cases.validate(combined, rows), rows)
        for answer in ({"Q1": "AC-03"}, MAPPING | {"Q1": "unmatched"}, MAPPING | {"Q1": "AC-99"},
                       MAPPING | {"Q1": None}, MAPPING | {"Q1": ["AC-03"]}, MAPPING | {"decision": "allow"},
                       MAPPING | {"Q2": "AC-03"}):
            self.chat.return_value = reply(answer)
            with self.assertRaises(PlatformError):
                self.generate(combined)

    def test_offline_or_other_model_cannot_fall_back(self):
        for override in ({"runtime": "unmanaged"}, {"provider": "chat"}, {"model": "other"},
                         {"id": "other"}, {"base_url": "https://example.invalid"}):
            with self.assertRaises(PlatformError):
                cases.generate(MODEL | override, DOCUMENT, nullcontext)
        with self.assertRaises(PlatformError):
            cases.generate(MODEL, DOCUMENT, None)
        self.chat.assert_not_called()
        self.chat.side_effect = OSError("local runtime unavailable")
        with self.assertRaises(PlatformError) as err:
            self.generate()
        self.assertEqual(err.exception.status, 503)
        self.chat.assert_called_once()

    def test_persisted_questions_require_exact_text_location_order_and_schema(self):
        rows, _ = self.generate()
        self.assertEqual(cases.validate(DOCUMENT, rows), rows)
        for key, value in [("line", float(rows[0]["line"])), ("criterion", "AC-01"),
                           ("question", "已答复"), ("criterion_sha256", "0" * 64), ("answer", "同意")]:
            changed = deepcopy(rows)
            changed[0][key] = value
            with self.assertRaises(PlatformError):
                cases.validate(DOCUMENT, changed)
        for bad in [rows[::-1], rows[:-1], [], None, [None, rows[1]]]:
            with self.assertRaises(PlatformError):
                cases.validate(DOCUMENT, bad)
        with self.assertRaises(PlatformError):
            cases.validate(DOCUMENT.replace("返券 1", "返券 2"), rows)
