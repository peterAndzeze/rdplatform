"""Source proposals must fix the original implementation without prescribing a replacement."""
from contextlib import nullcontext
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from rdplatform import development, network_patch, source_repair
from rdplatform.domain import PlatformError
from tests.test_network_patch import FAILURE, FILES
from tests.test_project_patch import MODEL

RULE = "截止日当天仍可使用。按实用数量计费，数量无效时不收费。"
ISSUE = dict(FAILURE, business_rule=RULE)
JAVA = {
    "Window.java": FILES["Window.java"].replace("return age", "boolean valid = age").replace(
        "used > 0;", "used > 0; return valid;"),
    "Amount.java": FILES["Amount.java"].replace("return price * reserved;",
        "int raw = price * reserved;\n        return raw;").replace("class Amount {",
        "class Amount {\n    static int audit(int price) { return price; }"),
}
ANSWER = {
    "Window.java": dict(method="allowed", body="if (used <= 0) { return false; } return age >= 0 && age <= ttl;"),
    "Amount.java": dict(method="amount", body="int value = used > 0 ? price * used : 0; return value;"),
}


class SourceTest(unittest.TestCase):
    def propose(self, answer, issue=ISSUE, files=JAVA):
        raw = answer if isinstance(answer, str) else json.dumps(answer)
        reply = dict(id="source-1", choices=[dict(finish_reason="stop", message=dict(content=raw))])
        with patch("rdplatform.model_transport.chat", return_value=reply) as chat:
            result = network_patch.propose(MODEL, issue, files, nullcontext)
        body = chat.call_args.args[1]
        self.assertIs(chat.call_args.kwargs["authorize"], nullcontext)
        self.assertEqual(body["max_tokens"], 950)
        self.assertEqual(chat.call_count, 1)
        data = json.loads(body["messages"][-1]["content"])
        self.assertEqual(data["files"].keys(), files.keys())
        self.assertEqual(data["business_rule"], RULE)
        self.assertEqual(data["skill"], issue["skill"])
        self.assertEqual(data["files"]["Window.java"]["method"], "allowed")
        self.assertNotIn("audit", json.dumps(data))
        self.assertNotIn("refundDays", json.dumps(data))
        self.assertEqual(data["files"]["Window.java"]["preserve"], ["age >= 0"])
        self.assertEqual(len(data["files"]["Amount.java"]["examples"]), 3)
        self.assertFalse({"choices","scorecard","proposal"} & data.keys())
        self.assertNotIn('"enum"', json.dumps(body["response_format"]))
        return result

    def test_model_names_the_method_and_writes_multi_statement_changes(self):
        edits, receipt = self.propose(ANSWER)
        self.assertEqual(receipt["request"], "source-1")
        self.assertEqual(receipt["source_edits"], [
            dict(path="Amount.java", method="amount", start_line=3, end_line=6),
            dict(path="Window.java", method="allowed", start_line=3, end_line=5),
        ])
        self.assertEqual(len(edits["edits"]), 2)
        for edit in edits["edits"]:
            path = edit["path"]
            self.assertIn(ANSWER[path]["body"], edit["new"])
            self.assertEqual(edit["old"], JAVA[path])
        self.assertIn("int audit(int price) { return price; }", edits["edits"][0]["new"])

    def test_wrong_method_scope_missing_edits_and_regressions_rejected(self):
        for key, value in (
            ("method", "audit"), ("path", "Else.java"), ("body", "return 0;"),
            ("body", "return price * used + 100 - 100;"),
            ("body", "if (used == reserved) return 0; return price * used;"),
            ("body", "return price * used; } static int extra() { return 0;"),
            ("body", "return price * used; /* */"), ("body", "return System.exit(0);"),
            ("body", "int v = price * used; return v++;"), ("body", "return price * used; return 0;"),
            ("body", "if (used < 0) { run(); } return price * used;"),
            ("body", "return price * used" + chr(92) + "u003b"),
            ("body", "return price * used + (price < 0 ? true : 0);"),
            ("body", "return price * used + age;"), ("body", "return " + "(" * 600 + "0;"),
        ):
            bad = deepcopy(ANSWER)
            bad["Amount.java"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(development.RepairPatchError):
                self.propose(bad)
        for bad in ({}, dict(ANSWER, extra=0), {"Window.java": ANSWER["Window.java"]},
                    '{"Amount.java":{} ,' + json.dumps(ANSWER)[1:]):
            with self.assertRaises(development.RepairPatchError):
                self.propose(bad)

    def test_untrusted_or_ambiguous_location_never_reaches_transport(self):
        for files in (
            {**JAVA, "Amount.java": JAVA["Amount.java"].replace("return raw;", "return raw + 1;")},
            {**JAVA, "Amount.java": JAVA["Amount.java"].replace("class Amount {",
                "class Amount { static int copy(int price, int reserved) { return price * reserved; }")},
            {**JAVA, "Window.java": JAVA["Window.java"].replace("age < ttl", "age < other")},
        ):
            with patch("rdplatform.model_transport.chat") as call, self.assertRaises(PlatformError):
                network_patch.propose(MODEL, ISSUE, files, nullcontext)
            call.assert_not_called()

    def test_arithmetic_intermediate_overflow_is_rejected(self):
        bad = deepcopy(ANSWER)
        bad["Amount.java"]["body"] = "int x = price * price * price * price * price; return price * used;"
        with self.assertRaises(development.RepairPatchError):
            self.propose(bad)

    def test_no_external_or_missing_authority(self):
        for model, grant in [(dict(MODEL, runtime="cloud"), nullcontext), (MODEL, None)]:
            for propose in (network_patch.propose, source_repair.propose):
                with patch("rdplatform.model_transport.chat") as call, self.assertRaises(PlatformError):
                    propose(model, ISSUE, JAVA, grant)
                call.assert_not_called()
