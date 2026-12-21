"""Regression checks for bounded, per-file repair and the existing Git fence."""
from contextlib import contextmanager, nullcontext
import json
import unittest
from unittest.mock import patch

from rdplatform import development, network_patch, delivery_trace
from rdplatform.domain import Actor, PlatformError
from tests.test_source_repair import ANSWER, ISSUE, JAVA, MODEL

CASE = dict(ISSUE, repair_mode="diagnostic")
BAD = {"method":"amount", "body":"int total = Math.max(0, used);"}


def reply(n, answer):
    return dict(id=f"repair-{n}", choices=[dict(finish_reason="stop",
                message=dict(content=json.dumps(answer)))], usage=dict(prompt_tokens=22, completion_tokens=17))


class FeedbackTests(unittest.TestCase):
    def test_only_invalid_files_retried_and_calls_individually_recorded(self):
        first = {**ANSWER, "Amount.java":BAD}
        with patch("rdplatform.model_transport.chat", side_effect=[
                reply(1,first), reply(2,{"Amount.java":ANSWER["Amount.java"]})]) as chat:
            result, receipt = network_patch.propose(MODEL, CASE, JAVA, nullcontext)
        self.assertEqual([r["request"] for r in receipt["repair_calls"]], ["repair-1","repair-2"])
        self.assertEqual(receipt["request"],"repair-2")
        second = chat.call_args_list[1].args[1]
        self.assertEqual(second["max_tokens"],950)
        self.assertEqual(second["temperature"],0)
        self.assertNotIn("Window.java",json.dumps(second))
        data = json.loads(second["messages"][1]["content"])["files"]["Amount.java"]
        self.assertIn("feedback",data)
        self.assertEqual(len(result["edits"]),2)
        self.assertIn(ANSWER["Window.java"]["body"], result["edits"][1]["new"])
        rows = receipt["repair_rounds"][0]["files"]
        self.assertIn(rows[0]["reason"],("call","missing_return"))
        self.assertEqual(rows[1]["status"],"passed")
        self.assertNotIn("Math.max",json.dumps(receipt))
        state,run = {},dict(key="v1",workflow={})
        for _ in range(2):
            delivery_trace.models(state,run,Actor("用户","unit","owner","alice"),receipt)
        events = list(delivery_trace.evidence(state,run).values())
        self.assertEqual([(e["request"],e["outcome"]) for e in events],
                         [("repair-1","rejected"),("repair-2","recorded")])

    def test_reports_all_files_including_regression_never_partially_applies(self):
        first = {"Amount.java":dict(method="amount",body="return 0;"),
                 "Window.java":dict(method="allowed",body="return false;")}
        with patch("rdplatform.model_transport.chat", side_effect=[reply(i,first) for i in range(3)]) as chat:
            with self.assertRaises(development.RepairPatchError) as error:
                network_patch.propose(MODEL, CASE, JAVA, nullcontext)
        self.assertEqual(chat.call_count,3)
        receipt = error.exception.model_receipt
        self.assertNotIn("source_edits",receipt)
        self.assertEqual(len(receipt["repair_rounds"]),3)
        rows = receipt["repair_rounds"][0]["files"]
        self.assertEqual([row["regressions"] for row in rows],[1,1])
        self.assertEqual([row["reason"] for row in rows],["regression","regression"])
        self.assertEqual(rows[1]["preserved"],3)

    def test_retry_cannot_override_a_validated_file_or_change_method(self):
        for second in (ANSWER, {"Amount.java":dict(method="audit",body="return price;")}):
            with patch("rdplatform.model_transport.chat",side_effect=[
                    reply(1,{**ANSWER,"Amount.java":BAD}),reply(2,second)]) as chat:
                with self.assertRaises(development.RepairPatchError):
                    network_patch.propose(MODEL, CASE, JAVA, nullcontext)
                self.assertEqual(chat.call_count,2)

    def test_revoked_between_calls_blocks_followup_before_data_is_sent(self):
        sent = []
        @contextmanager
        def authorize():
            if sent:
                raise PlatformError("expired",403)
            yield
        def send(model, payload, **kw):
            with kw["authorize"]():
                sent.append(payload)
            return reply(1,{**ANSWER,"Amount.java":BAD})
        with patch("rdplatform.model_transport.chat",side_effect=send):
            with self.assertRaisesRegex(PlatformError,"expired"):
                network_patch.propose(MODEL,CASE,JAVA,authorize)
        self.assertEqual(len(sent),1)

    def test_legacy_source_is_single_attempt(self):
        with patch("rdplatform.model_transport.chat",return_value=reply(1,{**ANSWER,"Amount.java":BAD})) as chat:
            with self.assertRaises(development.RepairPatchError):
                network_patch.propose(MODEL, ISSUE, JAVA, nullcontext)
            self.assertEqual(chat.call_count,1)

    def test_no_model_for_wrong_mode_or_unknown_authority(self):
        with patch("rdplatform.model_transport.chat") as chat:
            for f in (dict(CASE,repair_mode="unsafe"),dict(CASE,repair_mode=True)):
                with self.assertRaises(PlatformError):
                    network_patch.propose(MODEL, f, JAVA, nullcontext)
            chat.assert_not_called()

    def test_scope_must_be_opted_in_and_bound_to_this_exact_ac(self):
        group = dict(id=CASE["group"], commits=CASE["commits"])
        cfg = dict(paths=CASE["paths"], model=development.model_descriptor(MODEL))
        network_patch.scope(cfg,group,CASE)
        for invalid in (dict(CASE, extra=True),dict(CASE,repair_mode="auto"),
                        dict(CASE,business_rule=""),dict(CASE,paths=["Amount.java"]),
                        dict(CASE,commits=[]),dict(CASE,repair_mode=["diagnostic"])):
            with self.assertRaises(PlatformError):
                network_patch.scope(cfg,group,invalid)

    def test_handoff_exposes_only_matching_file_reports(self):
        from rdplatform import project_network as graph
        first = dict(passed=False,results=[dict(actual=[[0]],expected=[[1]],id="late")])
        first["digest"] = graph.digest(first)
        node = dict(project="stock",run="r",prior_group="one",group="one",criterion="AC-01",
                    status="failed",repair_status="blocked",repair_mode="diagnostic",
                    paths={"policy":CASE["paths"]})
        plan = dict(trials=[first],nodes=[node])
        row = dict(round=1,files=[dict(path="Amount.java",method="amount",reason="syntax",
                                      status="blocked",failed=0,preserved=0,regressions=0)])
        repair = dict(failure=dict(CASE,digest=first["digest"]),prior_group={"id":"one"})
        receipt = dict(error="rejected",failure_sha256=first["digest"],model_receipt=dict(repair_rounds=[row]))
        step = dict(id="development",receipt=receipt)
        state = {"runs":{"r":{"workflow":dict(repairs=[repair],stages=[step])}}}
        def visible():
            return graph._handoffs(state,plan,"blocked",[node],None)[0]["repair_rounds"]
        self.assertEqual(visible(),[row])
        receipt["failure_sha256"] = "other"
        self.assertEqual(visible(),[])
        receipt["failure_sha256"] = first["digest"]
        repair["prior_group"] = {"id":"different"}
        self.assertEqual(visible(),[])

    def test_duplicate_keys_stop_before_retry(self):
        mock = reply(1,ANSWER)
        mock["choices"][0]["message"]["content"] = '{"Amount.java":{},'+json.dumps(ANSWER)[1:]
        with patch("rdplatform.model_transport.chat",return_value=mock) as chat:
            with self.assertRaises(development.RepairPatchError):
                network_patch.propose(MODEL,CASE,JAVA,nullcontext)
        self.assertEqual(chat.call_count,1)

    def test_quantity_hints_require_nontrivial_evidence_and_no_counterexample(self):
        from rdplatform import repair_feedback as feedback
        values = [dict(a=a,b=b,c=c) for a,b,c in [(0,4,10),(5,0,3),(3,4,7),(6,2,11),(9,5,7)]]
        self.assertEqual(feedback.factor_evidence(values,[0,0,12,12,45]),["a","b"])
        self.assertEqual(feedback.factor_evidence(values,[0,0,12,12,41]),[])
        self.assertEqual(feedback.factor_evidence(values[:2],[0,0]),[])
        self.assertEqual(feedback.factor_evidence(values[2:],[12,12,45]),[])

    def test_retry_projection_does_not_conflate_incompatible_results_or_remove_checks(self):
        from rdplatform import repair_feedback as feedback
        values = [dict(a=1,b=3,c=4),dict(a=1,b=3,c=5)]
        self.assertFalse(feedback.can_project(values, [3,4], ["a","b"]))
        self.assertTrue(feedback.can_project(values, [3,3], ["a","b"]))
        self.assertEqual(values[1]["c"],5)
