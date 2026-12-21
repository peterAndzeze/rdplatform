"""A short response may be regenerated, never completed from a truncated fragment."""
from contextlib import nullcontext
import json
import unittest
from unittest.mock import patch

from rdplatform import delivery_trace, development, network_patch, repair_feedback as feedback, source_repair
from rdplatform.domain import Actor, PlatformError
from tests.test_repair_feedback import reply
from tests.test_source_repair import ANSWER, ISSUE, JAVA, MODEL


def clipped(number):
    row = reply(number, ANSWER)
    row["choices"][0].update(finish_reason="length", message={"content":"partial sensitive fragment"})
    return row


class AdaptiveRepairTests(unittest.TestCase):
    issue = dict(ISSUE, repair_mode="adaptive")

    def test_discard_complete_looking_length_and_renew_all_pending_files(self):
        cut = reply(1, ANSWER)
        cut["choices"][0]["finish_reason"] = "length"
        with patch("rdplatform.model_transport.chat", side_effect=[cut, reply(2, ANSWER)]) as chat:
            _, receipt = network_patch.propose(MODEL, self.issue, JAVA, nullcontext)
        self.assertEqual(len(receipt["repair_calls"]), 2)
        retried = json.loads(chat.call_args.args[1]["messages"][1]["content"])
        self.assertEqual(sorted(retried["files"]), sorted(JAVA))
        self.assertEqual([r["reason"] for r in receipt["repair_rounds"][0]["files"]], ["truncated"] * 2)
        state, run = {}, {"key":"test", "workflow":{}}
        delivery_trace.models(state, run, Actor("操作员", "unit", "owner", "a"), receipt)
        self.assertEqual([v["outcome"] for v in delivery_trace.evidence(state, run).values()],
                         ["truncated", "recorded"])

    def test_after_one_success_clip_then_retry_only_pending_and_forget_body(self):
        bad = {**ANSWER, "Amount.java":dict(method="amount", body="return 0;")}
        with patch("rdplatform.model_transport.chat", side_effect=[
                reply(1, bad), clipped(2), reply(3, {"Amount.java":ANSWER["Amount.java"]})]) as chat:
            proposal, receipt = network_patch.propose(MODEL, self.issue, JAVA, nullcontext)
        self.assertEqual([c["finish_reason"] for c in receipt["repair_calls"]], ["stop","length","stop"])
        self.assertEqual([len(r["files"]) for r in receipt["repair_rounds"]], [2,1,1])
        self.assertEqual(len(proposal["edits"]), 2)
        self.assertNotIn("partial sensitive", json.dumps([receipt, proposal, chat.call_args.args]))
        self.assertNotIn("Window.java", json.dumps(chat.call_args.args))
        self.assertEqual(chat.call_args.args[1]["max_tokens"], 950)

    def test_three_truncations_exhaust_budget_and_legacy_stops_immediately(self):
        for mode, count in [("adaptive",3),("guided",1)]:
            with patch("rdplatform.model_transport.chat", side_effect=[clipped(i) for i in range(3)]) as chat:
                with self.assertRaises(development.RepairPatchError) as blocked:
                    network_patch.propose(MODEL, dict(ISSUE,repair_mode=mode), JAVA, nullcontext)
            self.assertEqual(chat.call_count, count)
            self.assertNotIn("source_edits",blocked.exception.model_receipt)
            self.assertEqual(len(blocked.exception.model_receipt["repair_calls"]), count)

    def test_invalid_json_and_invalid_method_never_retry(self):
        for raw in ("{", json.dumps({**ANSWER,"Amount.java":dict(method="audit",body="return 0;")})):
            row = reply(1, {})
            row["choices"][0]["message"]["content"] = raw
            with patch("rdplatform.model_transport.chat", return_value=row) as chat:
                with self.assertRaises(development.RepairPatchError):
                    network_patch.propose(MODEL, self.issue, JAVA, nullcontext)
                self.assertEqual(chat.call_count,1)

    def test_revoke_at_regeneration_blocks_next_answer(self):
        count = []
        def auth():
            if count:
                raise PlatformError("grant withdrawn",403)
            count.append(True)
            return nullcontext()
        def send(model, body, authorize, timeout):
            with authorize():
                return clipped(1)
        with patch("rdplatform.model_transport.chat", side_effect=send):
            with self.assertRaisesRegex(PlatformError, "grant withdrawn"):
                network_patch.propose(MODEL, self.issue, JAVA, auth)

    def test_zero_boundary_is_deduced_from_both_signs_and_keeps_original_calculation(self):
        files = dict(JAVA)
        files["Amount.java"] = JAVA["Amount.java"].replace("price * reserved","price + reserved").replace(
            "return raw;", "return raw - used;")
        rows = [dict(inputs=xs, actual=[gate,x], expected=[want,y])
                for xs,gate,x,want,y in [([8,8,7,2,1],0,-4,1,0),([4,8,3,2,1],1,0,1,0),
                                        ([1,8,1,3,1],1,3,1,3),([2,8,8,2,3],1,-3,1,0)]]
        issue = dict(self.issue, examples=rows)
        sites = source_repair._sites(files,issue)
        ans = {"Amount.java":dict(method="amount",body="return result < 0 ? 0 : result;")}
        request = feedback.request(MODEL, issue, files, sites, {})
        fields = request["response_format"]["json_schema"]["schema"]["properties"]
        rule = fields["Amount.java"]["properties"]["body"]["pattern"]
        self.assertNotRegex("return Math.max(result, 0);",rule)
        self.assertNotRegex("return result > 3 ? 3 : 0;",rule)
        self.assertRegex(ans["Amount.java"]["body"],rule)
        self.assertRegex("return result < 0 ? result : 0;",rule)
        self.assertNotIn("pattern",fields["Window.java"]["properties"]["body"])
        full = feedback.complete(files,sites,issue,ans)
        final = {**ANSWER,**full}
        proposal,_ = source_repair._assemble(issue,files,sites,final,{})
        self.assertIn("raw - used",proposal["edits"][0]["new"])
        inconsistent = dict(issue, examples=[*rows[:-1],dict(rows[-1],expected=[1,2])])
        self.assertEqual(feedback.complete(files,sites,inconsistent,ans),ans)
        with self.assertRaises(development.RepairPatchError):
            source_repair._assemble(inconsistent,files,sites,final,{})

    def test_projected_retry_keeps_independent_zero_and_divisibility_observations(self):
        rows = [dict(inputs=xs, actual=[gate,x], expected=[want,y])
                for xs,gate,x,want,y in [([8,8,7,2,1],0,2,1,14),([4,8,3,2,3],1,6,1,6),
                                        ([1,8,0,8,1],0,8,0,0),([2,8,8,0,3],1,0,1,0),
                                        ([4,8,9,4,2],1,8,1,36)]]
        issue = dict(self.issue, examples=rows)
        sites = source_repair._sites(JAVA,issue)
        path = "Amount.java"
        bad = dict(method="amount", body="return price * (used > 0 ? used : 1);")
        _,notes = feedback.diagnose(JAVA,sites,rows,{path:bad},[path])
        request = feedback.request(MODEL, issue, JAVA, sites, notes)
        info = json.loads(request["messages"][-1]["content"])["files"][path]
        self.assertEqual(set(info["parameters"]),{"price","used"})
        self.assertIn("evidence",info)
        self.assertNotIn("reserved",json.dumps(info))
        pattern = request["response_format"]["json_schema"]["schema"]["properties"][path]["properties"]["body"]["pattern"]
        self.assertRegex("return used - price;",pattern)
        self.assertRegex("return price * used;",pattern)
        self.assertNotRegex("return used > 0 ? used : 1;",pattern)
        self.assertNotRegex("return price * reserved;",pattern)
