"""Evidence guides the model, never the verifier or the set of editable files."""
from contextlib import nullcontext
import json
import unittest
from unittest.mock import patch

from rdplatform import development, network_patch, repair_feedback as feedback, project_patch
from rdplatform.domain import PlatformError
from tests.test_source_repair import ANSWER, ISSUE, JAVA, MODEL
from tests.test_repair_feedback import reply


class GuidedRepairTests(unittest.TestCase):
    def test_nonzero_controls_and_contradictions(self):
        args = [dict(budget=7, count=5, rate=6), dict(budget=9, count=4, rate=7),
                dict(budget=8, count=8, rate=3)]
        self.assertEqual(feedback.sample_factors(args, [30, 28, 24]), ["count", "rate"])
        self.assertFalse(feedback.sample_factors(args[:2], [30, 28]))
        self.assertFalse(feedback.sample_factors(args, [30, 28, 1]))
        self.assertFalse(feedback.sample_factors(args, [0, 0, 0]))
        self.assertFalse(feedback.can_project(args + [dict(args[0], budget=2)], [30,28,24,60], ["count","rate"]))

    def test_bound_needs_evidence_on_both_sides(self):
        args = [dict(cap=x) for x in (30, 70, 10, 15)]
        self.assertEqual(feedback.bound_evidence(args, [33, 50, 12, 15], [30, 50, 10, 15]), "cap")
        self.assertIsNone(feedback.bound_evidence(args, [33, 50, 12, 15], [30, 50, 11, 15]))
        self.assertIsNone(feedback.bound_evidence(args, [33, 90, 12, 15], [30, 70, 10, 15]))
        self.assertIsNone(feedback.bound_evidence([dict(a=x,b=x) for x in (5,2,7)], [4,8,9], [4,2,7]))

    def test_repeated_external_call_is_never_allowed(self):
        bad = dict(method="amount", body="return Math.min(used, price);")
        first = {**ANSWER, "Amount.java": bad}
        with patch("rdplatform.model_transport.chat", side_effect=[
                reply(1,first), reply(2,{"Amount.java":bad}), reply(3,{"Amount.java":bad})]) as chat:
            with self.assertRaises(development.RepairPatchError) as error:
                network_patch.propose(MODEL, dict(ISSUE, repair_mode="guided"), JAVA, nullcontext)
        rounds = error.exception.model_receipt["repair_rounds"]
        self.assertEqual([r["files"][0]["reason"] for r in rounds], ["call"] * 3)
        for call in chat.call_args_list[1:]:
            body = call.args[1]
            self.assertIn("?", body["messages"][0]["content"])
            self.assertEqual(list(json.loads(body["messages"][1]["content"])["files"]), ["Amount.java"])
            self.assertNotIn("Math.min", json.dumps(body))

    def test_no_inline_caller_or_scope_expansion(self):
        scope = dict(paths=ISSUE["paths"], model=development.model_descriptor(MODEL))
        group = dict(id=ISSUE["group"], commits=ISSUE["commits"])
        bean = dict(ISSUE,repair_mode="beans",bean_paths=["Entry.java"])
        network_patch.scope(scope, group, bean)
        for changes in (dict(repair_mode="guided"), dict(bean_paths=[]), dict(bean_paths=ISSUE["paths"]),
                        dict(bean_paths=["Entry.java"] * 2), dict(bean_paths=["src/test/Entry.java"]),
                        dict(bean_callers={"Entry.java":"class E {}"})):
            with self.subTest(changes=changes), self.assertRaises(PlatformError):
                network_patch.scope(scope, group, {**bean, **changes})
        with patch("rdplatform.model_transport.chat") as chat:
            for callers in (None, {}, {"Other.java":"source"}, {"Entry.java":"*"*8193}):
                with self.assertRaises(PlatformError):
                    network_patch.propose(MODEL, bean, JAVA, nullcontext, bean_callers=callers)
            chat.assert_not_called()

    def test_only_verified_declaration_preserved_and_new_body_rechecked(self):
        from rdplatform import source_repair
        rows = [dict(inputs=list(r["inputs"]), actual=list(r["actual"]), expected=[r["expected"][0], value])
                for r, value in zip(ISSUE["examples"], [1, 0, 3, 2, 1], strict=True)]
        rows[1]["inputs"][3] = 0
        rows[1]["actual"] = [0, 0]
        issue = dict(ISSUE, repair_mode="guided", examples=rows)
        # A local computation falls below the limit for one control and exceeds it for others.
        rows[2]["inputs"][2] = 15
        rows[2]["expected"][1] = 12
        sites = source_repair._sites(JAVA, issue)
        wrong = dict(method="amount", body="return raw > used ? raw : used;")
        answers = feedback.complete(JAVA, sites, issue, {"Amount.java":wrong})
        self.assertTrue(answers["Amount.java"]["body"].startswith("int raw = price * reserved;"))
        self.assertNotIn("int raw", wrong["body"])
        bad = {**ANSWER, **answers}
        with self.assertRaises(development.RepairPatchError):
            source_repair._assemble(issue, JAVA, sites, bad, {})
        self.assertEqual(feedback.complete(JAVA, sites, ISSUE, bad), bad)
        with patch("rdplatform.model_transport.chat", side_effect=[
                reply(1, {**ANSWER, "Amount.java":wrong}),
                reply(2, {"Amount.java":dict(method="amount",body="return raw < used ? raw : used;")})]) as chat:
            result, receipt = network_patch.propose(MODEL, issue, JAVA, nullcontext)
        self.assertEqual(len(receipt["repair_rounds"]), 2)
        self.assertEqual(chat.call_count, 2)
        self.assertIn("int raw = price * reserved; return raw < used", result["edits"][0]["new"])

    def test_bean_reader_rejects_moved_group_and_mid_read_revocation(self):
        from unittest.mock import Mock
        tracked = Mock()
        tracked.original_file.return_value = ("100644", b"service")
        task = {"change":ISSUE["commits"][0]}
        failure = dict(ISSUE, repair_mode="beans", bean_paths=["A.java","B.java"])
        check = Mock(side_effect=[None, PlatformError("revoked",403)])
        with self.assertRaises(PlatformError):
            project_patch._read_callers(tracked, "repo", {"change":{"commit":"c"*40}}, failure, check)
        tracked.original_file.assert_not_called()
        check.assert_not_called()
        with self.assertRaisesRegex(PlatformError, "revoked"):
            project_patch._read_callers(tracked, "repo", task, failure, check)
        tracked.original_file.assert_called_once_with("repo", "b"*40, "A.java", maximum=8192, local_only=True)
        tracked.original_file.return_value = ("100644", b"\xff")
        with self.assertRaisesRegex(PlatformError, "UTF-8"):
            project_patch._read_callers(tracked, "repo", task, failure, lambda: None)
