"""Transaction acceptance must be model-derived, complete, reviewed and repository scoped."""

from contextlib import nullcontext
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

from rdplatform import development, java_sandbox, models, transaction_cases as cases
from rdplatform.domain import PlatformError
from tests.transaction_scenario import SOURCE


MODEL = dict(id="local-qwen", provider="local", runtime="managed-qwen", model=models.QWEN_MODEL,
             base_url="http://127.0.0.1:8795/v1", runtime_dir="/tmp/fixture")
REPOS = ["refund", "stock", "coupon"]
FAULTS = ["timeout_before", "timeout_after", "duplicate", "rollback"]
RAW = {key: dict(repo=repo, effect=effect, value=value, faults=FAULTS.copy())
       for key, repo, effect, value in [("AC-01", "refund", "退款", 1200),
                                        ("AC-02", "stock", "释放库存", 2), ("AC-03", "coupon", "返券", 1)]}
FULL = dict(stable=True, deduplicate=True, atomic=True, retry=True)


def reply(data, reason="stop"):
    return {"id": "test-transaction", "usage": {"total_tokens": 90, "extra": "secret"},
            "choices": [{"finish_reason": reason, "message": {"content": json.dumps(data)}}]}


class TransactionCases(TestCase):
    def setUp(self):
        chat = patch("rdplatform.model_transport.chat", return_value=reply(RAW))
        self.model = chat.start()
        self.addCleanup(chat.stop)

    def generate(self, source=SOURCE):
        return cases.generate(MODEL, source, REPOS, nullcontext)

    def test_quoted_examples_and_markers_do_not_opt_in(self):
        for s in ["> ## Java 事务验收", "```md\n## Java 事务验收\n```", "普通说明中提到了 Java 事务验收",
                  "## Java 事务验收附录"]:
            self.assertFalse(cases.declared(s))
        self.assertTrue(cases.declared(SOURCE))
        self.assertTrue(cases.declared("### Java事务验收"))
        with self.assertRaises(PlatformError):
            self.generate("## Java 事务验收\n## 验收标准\n> AC-01 仅供演示")
        self.model.assert_not_called()

    def test_coverage_requires_all_four_faults_for_all_effects(self):
        rows, usage = self.generate(SOURCE+"\n> AC-99 obsolete\n```\nAC-98 secret\n```")
        self.assertEqual(usage, {"total_tokens": 90})
        self.assertEqual(len(rows), 12)
        self.assertEqual([r["id"] for r in rows[:4]], ["AC-01-TB", "AC-01-TA", "AC-01-DU", "AC-01-RB"])
        self.assertEqual([r["fault"] for r in rows], FAULTS * 3)
        for r in rows:
            self.assertEqual(r["function"], "apply")
            self.assertEqual(r["args"], [r["fault"], r["expected"]])
            self.assertEqual(r["expected"], RAW[r["criterion"]]["value"])
            self.assertEqual(r["repo"], RAW[r["criterion"]]["repo"])
            self.assertIn(r["label"], SOURCE.splitlines()[r["line"]-1])
        self.assertIs(self.model.call_args.kwargs["authorize"], nullcontext)
        self.assertNotIn("obsolete", str(self.model.call_args))
        self.assertNotIn("secret", str(self.model.call_args))
        self.assertEqual(cases.validate(SOURCE, REPOS, rows), rows)

    def test_no_business_specific_mappings_required(self):
        source = "# 会员权益\n## Java 事务验收\n## 验收标准\n- 会员仓 loyalty 应发积分 8 分。\n- 次卡仓 pass 应核销 1 次。"
        self.model.return_value = reply({"AC-L4": dict(repo="loyalty", value=8, effect="发积分", faults=FAULTS),
                                         "AC-L5": dict(repo="pass", value=1, effect="核销", faults=FAULTS)})
        rows, _ = cases.generate(MODEL, source, ["loyalty", "pass"], nullcontext)
        self.assertEqual([r["criterion"] for r in rows], ["AC-L4"] * 4 + ["AC-L5"] * 4)
        self.assertEqual({r["expected"] for r in rows}, {8, 1})

    def test_invalid_model_output_never_backfilled_or_automatically_accepted(self):
        for change in [dict(faults=FAULTS[:3]), dict(faults=FAULTS[:3]+["duplicate"]),
                       dict(faults=FAULTS+["other"]), dict(repo="foreign"), dict(repo="stock"),
                       dict(value=-1), dict(value=1201), dict(value=True), dict(effect="unknown"),
                       dict(value=1.2), dict(code="execute")]:
            self.model.return_value = reply({**RAW, "AC-01": {**RAW["AC-01"], **change}})
            with self.subTest(change=change), self.assertRaises(PlatformError):
                self.generate()
        swapped = deepcopy(RAW)
        swapped["AC-01"]["repo"], swapped["AC-02"]["repo"] = "stock", "refund"
        for invalid in [reply(swapped), reply(RAW, "length"), reply({"AC-01": RAW["AC-01"]}), {}, reply([RAW])]:
            self.model.return_value = invalid
            with self.assertRaises(PlatformError):
                self.generate()

    def test_untrusted_number_fragments_never_become_transaction_values(self):
        for value in ("-1200", "1200.25", "1200,000", "r1200", "1.1200", "1,1200"):
            with self.subTest(value=value), self.assertRaises(PlatformError):
                self.generate(SOURCE.replace("1200", value))
        for bad in [REPOS[:2], REPOS + ["extras"], ["refund", "stock", "stock"]]:
            with self.assertRaises(PlatformError):
                cases.generate(MODEL, SOURCE, bad, nullcontext)

    def test_review_cannot_drop_reorder_or_substitute_an_assertion(self):
        rows, _ = self.generate()
        for bad in [[], rows[:-1], rows[1:]+[rows[0]], rows + rows[:1]]:
            with self.assertRaises(PlatformError):
                cases.validate(SOURCE, REPOS, bad)
        for key, val in [("id", "AC-01"), ("expected", True), ("expected", 1.0), ("effect", "发券"),
                         ("line", 99), ("text_sha256", "0"*64), ("args", ["rollback", True]),
                         ("function", "exit"), ("repo", "stock"), ("criterion", "AC-01"),
                         ("fault", "duplicate"), ("skip", True)]:
            changed = deepcopy(rows)
            changed[-1][key] = val
            with self.subTest(key=key, val=val), self.assertRaises(PlatformError):
                cases.validate(SOURCE, REPOS, changed)

    def test_no_external_model_or_missing_authorization(self):
        for model in [None, dict(MODEL, provider="chat"), dict(MODEL, base_url="https://example.invalid"),
                      dict(MODEL, runtime="unmanaged"), dict(MODEL, model="other")]:
            with self.assertRaises(PlatformError):
                cases.generate(model, SOURCE, REPOS, nullcontext)
            with self.assertRaises(PlatformError):
                cases.initial(model, {"repository": "refund"}, {}, nullcontext)
        with self.assertRaises(PlatformError):
            cases.generate(MODEL, SOURCE, REPOS, None)
        self.model.assert_not_called()

    def test_initial_write_rejects_extra_source_and_unreviewed_implementations(self):
        rows, _ = self.generate()
        initial = "// Pending reviewed transaction implementation.\n"
        req = dict(repository="refund", approved_cases=rows[:4], source="private-marker")
        self.model.return_value = reply(FULL)
        proposal, _ = cases.initial(MODEL, req, {"Effect.java": initial}, nullcontext)
        self.assertEqual(proposal["edits"], [dict(path="Effect.java", old=initial, new=java_sandbox.render(**FULL))])
        self.assertNotIn("private-marker", str(self.model.call_args))
        self.model.return_value = reply(FULL)
        self.model.return_value["choices"][0]["message"]["content"] = '{"retry":false,' + json.dumps(FULL)[1:]
        with self.assertRaises(development.RepairPatchError):
            cases.initial(MODEL, req, {"Effect.java": initial}, nullcontext)
        self.model.reset_mock()
        for invalid in [dict(req, approved_cases=[]), dict(req, approved_cases=rows), dict(req, repository="other")]:
            with self.assertRaises(PlatformError):
                cases.initial(MODEL, invalid, {"Effect.java": initial}, nullcontext)
        with self.assertRaises(PlatformError):
            cases.initial(MODEL, req, {"Effect.java": initial + "class Unexpected {}"}, nullcontext)
        self.model.assert_not_called()

    def test_patch_is_scoped_to_failed_requested_java_file(self):
        rows, _ = self.generate()
        failure = dict(cases=rows, suite=java_sandbox.PROFILE, failed_ids=["AC-01-TA", "AC-02-DU"],
                       results=[dict(id=r["id"], repo=r["repo"], passed=False, detail="重复外部记账",
                                     evidence={"local": 1, "remote": 2}) for r in (rows[1], rows[6])])
        requirement = dict(repository="refund", source="private-marker", repair={"suite": java_sandbox.PROFILE})
        old = java_sandbox.render(**dict(FULL, stable=False))
        self.model.return_value = reply(FULL)
        patch_data, receipt = cases.propose(MODEL, requirement, {"Effect.java": old}, {}, nullcontext, failure=failure)
        self.assertEqual(patch_data["edits"], [dict(path="Effect.java", old=old, new=java_sandbox.render(**FULL))])
        prompt = self.model.call_args.args[1]["messages"][-1]["content"]
        self.assertIn("AC-01-TA", prompt)
        self.assertNotIn("AC-02", prompt)
        self.assertNotIn("private-marker", prompt)
        self.assertEqual(receipt["finish_reason"], "stop")
        for bad in [dict(FULL, stable=False), dict(FULL, injected=True), dict(FULL, stable=1), {}]:
            self.model.return_value = reply(bad)
            with self.assertRaises(development.RepairPatchError):
                cases.propose(MODEL, requirement, {"Effect.java": old}, {}, nullcontext, failure=failure)
        self.model.reset_mock()
        for invalid in [dict(failure, suite="unknown"), dict(failure, failed_ids=["AC-02-DU"]),
                        dict(failure, results=[])]:
            with self.assertRaises(PlatformError):
                cases.propose(MODEL, requirement, {"Effect.java": old}, {}, nullcontext, failure=invalid)
        self.model.assert_not_called()
