"""Durable boundary checks use SQLite and fixture model/ledger outputs."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import patch
from unittest import TestCase

from rdplatform import access, assistance, spring_sandbox, workflow
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform
from tests import test_assistance as existing
from tests.spring_scenario import SOURCE
from tests.test_spring_gate import sample
from tests.test_transaction_cases import reply


class Checkpoints(TestCase):
    setUp = existing.Assistance.setUp
    op = existing.Assistance.op
    view = existing.Assistance.view
    stored = existing.Assistance.stored
    revoke = existing.Assistance.revoke

    def launch(self, text, answers):
        src = SOURCE.replace("## 验收标准", "## 执行前澄清\n"+text+"\n\n## 验收标准")
        req = self.op("create_requirement", project=self.project, title="部分取消", source=src)
        base = dict(requirement=req["id"], version=1)
        self.op("confirm", **base)
        with patch("rdplatform.model_transport.chat", side_effect=[reply(sample()), reply(answers)]):
            draft = self.op("generate_acceptance_cases", **base)
        self.op("review_acceptance_cases", **base, token=draft["token"], decision="approve")
        self.key = self.op("start_delivery", **base)["key"]
        with self.stored() as (db, state, run):
            dev = dict(repositories=[], model={"transport": "managed-qwen"}, integration={"sha256": "a"*64})
            workflow.start(run, state, self.owner, dev, repair_authority=access.subject(db, state, self.owner, self.project))

    def answer(self):
        item = self.view()["assistance"]
        return self.op("answer_assistance", run=self.key, assistance=item["id"], decision="confirm",
                       message="msg-"+item["id"], answer="按原文执行，确认当前条件。")

    def test_distinct_intake_and_product_answers_rechecked_at_git_write(self):
        self.launch("- 需求：同一笔取消只计一次退款吗？\n- 产品：库存退回原门店吗？",
                    {"Q1": "AC-01", "Q2": "AC-02"})
        for role in ("需求", "产品"):
            self.assertEqual(self.app.dispatch.advance(), (True, None))
            item = self.view()["assistance"]
            self.assertEqual((item["role"], item["stage"], item["group"]), (role, "product", ""))
            self.assertFalse(self.app.dispatch.tick())
            self.answer()
            self.app = Platform(self.root / "state", **self.config)
        self.assertTrue(self.app.dispatch.tick())
        _, job = self.app.dispatch.advance()
        self.assertEqual(job.stage, "development")
        self.revoke("产品")
        self.assertFalse(self.app.dispatch._renew(job))
        with self.assertRaises(PlatformError), self.app.dispatch._candidate_write(job):
            self.fail("a revoked handoff entered Git write")
        self.assertIsNone(self.app.dispatch.advance()[1])
        self.assertEqual(self.view()["assistance"]["status"], "stale")

    def test_developer_regrant_while_waiting_does_not_transfer_answer(self):
        self.launch("- 开发：退款是否复用请求号？", {"Q1": "AC-01"})
        self.assertTrue(self.app.dispatch.tick())
        self.assertEqual(self.app.dispatch.advance(), (True, None))
        self.assertEqual(self.view()["assistance"]["role"], "开发")
        self.revoke("业务系统开发")
        with self.assertRaises(PlatformError):
            self.answer()
        self.assertIsNone(self.app.dispatch.advance()[1])

    def test_code_change_invalidates_review_before_any_integration(self):
        self.launch("- 研发：库存释放是否核对次数？", {"Q1": "AC-02"})
        with self.stored() as (_, state, run):
            for i, t in enumerate(run["tasks"]):
                t["change"] = dict(commit=str(i+1)*40, file_count=1)
            run["commit_group"] = existing.commit_group("lab", self.key, run["tasks"])
            for step in run["workflow"]["stages"][:2]:
                step.update(status="completed", assignee=workflow._eligible(state, run, step))
        self.assertEqual(self.app.dispatch.advance(), (True, None))
        self.assertEqual(self.view()["assistance"]["role"], "研发")
        self.answer()
        with self.stored() as (_, state, run):
            run["tasks"][0]["change"]["commit"]="e"*40
        self.assertIsNone(self.app.dispatch.advance()[1])
        self.assertEqual(self.view()["assistance"]["status"], "stale")

    def test_uncertain_result_retains_safe_phase_without_exception_payload(self):
        existing.Assistance.begin(self)
        self.answer()
        _, job=self.app.dispatch.advance()
        with self.stored() as (_, _, run):
            assistance.mark_started(run)
        self.assertTrue(self.app.dispatch.finish(job, dict(business_gate=None, sandbox_phase="入账后超时",
                                                          sandbox_issue="缺少首次快照", sandbox_error="sensitive")))
        reason=self.view()["assistance"]["reason"]
        self.assertIn("入账后超时", reason)
        self.assertNotIn("sensitive", reason)
        self.assertIn("缺少首次快照", reason)
        self.assertFalse(self.app.dispatch.tick())

    def start_journal(self):
        existing.Assistance.begin(self)
        self.answer()
        _, job=self.app.dispatch.advance()
        self.job=job
        with self.stored() as (db, state, run):
            self.saved=dict(integration=run["integration_review"], repositories=[
                dict(repo=t["repo"], commit=t["change"]["commit"], returncode=0, passed=True) for t in run["tasks"]])
            self.cases=run["business_policy"]["plan"]["cases"]
        self.book=self.app.dispatch._journal(job, self.saved)

    def service_group(self, start=0):
        rows=[]
        for c in self.cases[start:start+5]:
            fault=c["fault"]
            pending=fault.startswith("timeout") or fault=="restart"
            e=dict(local_count=1, external_count=1, attempts=1+int(fault.startswith("timeout")),
                   local_total=c["expected"], external_total=c["expected"], acknowledged=1, pending=0,
                   intermediate_local=int(pending), intermediate_pending=int(pending),
                   intermediate_external=int(fault=="timeout_after"), restarts=int(fault=="restart"),
                   process_before=202+start, process_after=202+start+int(fault=="restart"),
                   rolled_back=fault=="rollback", timed_out=fault.startswith("timeout"), control_passed=True,
                   database="MySQL", runtime="Spring Boot", sandbox="MockWebServer",
                   operation_id=self.book.operations[fault], requests={"duplicate": 4, "rollback": 2}.get(fault, 1))
            rows.append(spring_sandbox.result(c, e))
        return rows

    def restart(self):
        with self.stored() as (_, _, run):
            run["workflow"]["stages"][-1]["lease"]["until"]=0
        self.app=Platform(self.root / "state", **self.config)
        return self.app.dispatch.advance()[1]

    def test_durable_prefix_survives_process_exit_without_reexecuting_refund(self):
        self.start_journal()
        self.book.begin("refund")
        self.book.commit(self.service_group())
        self.assertNotIn("test_reconciliation", self.view()["workflow"])
        recovered=self.restart()
        self.assertFalse(self.app.dispatch.finish(self.job, error="late"))
        with self.assertRaises(PlatformError):
            self.book.begin("stock")
        copy=self.app.dispatch._journal(recovered)
        self.assertEqual(copy.results, self.service_group())
        self.assertEqual(copy.template, self.saved)
        self.assertEqual(copy.operations, self.book.operations)
        with self.assertRaises(PlatformError):
            copy.begin("refund")
        copy.begin("stock")
        copy.commit(self.service_group(5))
        self.assertEqual(len(copy.results), 10)

    def test_incomplete_or_spliced_service_does_not_advance_known_boundary(self):
        self.start_journal()
        self.book.begin("refund")
        rows=self.service_group()
        for mutation in ({"pending": 1}, {"operation_id": str(uuid4())}, {"external_total": 1100}):
            changed=deepcopy(rows)
            changed[0]["evidence"].update(mutation)
            with self.assertRaises(PlatformError):
                self.book.commit(changed)
        with self.assertRaises(PlatformError):
            self.book.commit(rows[:-1])
        self.assertIsNone(self.restart())
        self.assertIn("账本", self.view()["assistance"]["reason"])

    def test_regrant_between_services_fences_the_old_executor(self):
        self.start_journal()
        self.book.begin("refund")
        self.book.commit(self.service_group())
        self.revoke("测试")
        with self.assertRaises(PlatformError):
            self.book.begin("stock")
        self.assertIsNone(self.restart())

    def test_tampered_ledger_fails_closed_on_restart(self):
        self.start_journal()
        self.book.begin("refund")
        self.book.commit(self.service_group())
        with self.stored() as (_, _, run):
            run["workflow"]["test_reconciliation"]["results"].clear()
        self.assertIsNone(self.restart())
        self.assertEqual(self.view()["assistance"]["status"], "stale")

    def test_safe_retry_after_lost_summary_reuses_three_verified_services(self):
        self.start_journal()
        for start, repo in enumerate(("refund", "stock", "coupon")):
            self.book.begin(repo)
            self.book.commit(self.service_group(start*5))
        self.assertTrue(self.app.dispatch.finish(self.job, error="response lost"))
        self.app=Platform(self.root / "state", **self.config)
        _, retry=self.app.dispatch.advance()
        self.assertIsNotNone(retry)
        with patch.object(self.app.tracked, "group_snapshot", return_value=existing.TemporaryDirectory()), \
                patch("rdplatform.spring_service.checked_sources"), \
                patch("rdplatform.spring_database.instance", side_effect=AssertionError("service repeated")):
            outcome=self.app.dispatch._execute_job(retry, ())
        self.assertEqual(outcome["business_gate"]["results"], self.book.results)
        self.assertTrue(self.app.dispatch.finish(retry, outcome))
        self.assertEqual(self.view()["business_gate"]["status"], "passed")
        self.assertFalse(self.app.dispatch.tick())

    def test_unknown_reply_before_complete_service_cannot_replay(self):
        self.start_journal()
        self.book.begin("refund")
        self.assertTrue(self.app.dispatch.finish(self.job, error="receipt missing"))
        self.assertFalse(self.app.dispatch.tick())
        self.assertEqual(self.view()["assistance"]["status"], "stale")
