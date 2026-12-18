"""Real SQLite arbitration and dispatch boundaries. Model answers and the pre-test group are fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from rdplatform import access, maintenance, workflow
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.spring_project import project_bindings
from tests.spring_scenario import SOURCE
from tests.test_assistance_cases import COUPON, HEADING, REFUND
from tests.test_spring_gate import sample
from tests.test_transaction_cases import MODEL, REPOS, reply
from tests.workspace_cleanup import cleanup_workspace


class Assistance(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(cleanup_workspace, directory)
        self.root = Path(directory.name)
        self.config = project_bindings(self.root / "repos")
        self.app = Platform(self.root / "state", **self.config)
        self.owner = Actor("负责人甲", "lab", "owner", "principal-a")
        self.other = Actor("负责人乙", "lab", "owner", "principal-b")
        self.reader = Actor("产品", "lab", "editor", "product")
        maintenance.register_bootstrap(self.app.store, (self.owner, self.other, self.reader))
        self.app.models["local-qwen"] = dict(MODEL, label="Qwen", workspaces=["lab"])
        self.project = self.op("create_project", name="履约", mode="existing", repos=",".join(REPOS))["id"]
        self.grants = {}
        for employee in self.op("configure_employees"):
            role = employee["role"]
            grant = dict(project=self.project, kind="employee", subject=access.employee_id(employee),
                         repos=REPOS, write_repos=REPOS if role == "业务系统开发" else [],
                         environments={"test": ["test"]} if role == "测试" else {})
            self.op("set_access_grant", **grant)
            self.grants[role] = grant

    def op(self, action, actor=None, **payload):
        return self.app.apply(actor or self.owner, action, payload)

    @contextmanager
    def stored(self):
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, "lab")
            yield db, state, state["runs"][self.key]
            self.app.store.save(db, "lab", state)

    def view(self):
        return self.app.view(self.owner)["runs"][self.key]

    def begin(self, multiple=False):
        src = SOURCE + HEADING + COUPON + ("\n"+REFUND if multiple else "")
        req = self.op("create_requirement", project=self.project, title="部分取消", source=src)
        self.base = dict(requirement=req["id"], version=1)
        self.op("confirm", **self.base)
        answers = {"Q1": "AC-03", "Q2": "AC-01"} if multiple else {"Q1": "AC-03"}
        with patch("rdplatform.model_transport.chat", side_effect=[reply(sample()), reply(answers)]):
            draft = self.op("generate_acceptance_cases", **self.base)
        self.assertEqual([r["criterion"] for r in draft["clarifications"]], list(answers.values()))
        self.op("review_acceptance_cases", **self.base, token=draft["token"], decision="approve")
        self.key = self.op("start_delivery", **self.base)["key"]
        with self.stored() as (db, state, run):
            development = {"repositories": [], "model": {"transport": "managed-qwen"}, "integration": {"sha256": "a"*64}}
            workflow.start(run, state, self.owner, development,
                           repair_authority=access.subject(db, state, self.owner, self.project))
            flow = run["workflow"]
            for i, task in enumerate(run["tasks"]):
                task["change"] = dict(commit=str(i+1)*40, file_count=1)
            group = run["commit_group"] = commit_group("lab", self.key, run["tasks"])
            flow["code_revision"] = run["code_revision"] = 1
            flow["committer"] = dict(id=self.grants["业务系统开发"]["subject"], kind="employee", generation=1)
            run["integration_review"] = dict(passed=True, group=group["id"], commits=group["commits"],
                                              script_sha256="a"*64, returncode=0, suite="三仓联调")
            for step in flow["stages"][:-1]:
                step.update(status="completed", assignee=workflow._eligible(state, run, step))
            flow["stages"][-2]["receipt"] = run["integration_review"]
        self.assertEqual(self.app.dispatch.advance(), (True, None))
        self.question = self.view()["assistance"]
        self.assertEqual(self.question["status"], "waiting")
        self.payload = dict(run=self.key, assistance=self.question["id"], message="msg-initial",
                            decision="confirm", answer="按原产品规则，在取消时判断有效性。")

    def answer(self, actor=None, **changes):
        return self.op("answer_assistance", actor, **(self.payload | changes))

    def test_resume_exactly_once_after_two_restarts(self):
        self.begin()
        self.assertFalse(self.app.dispatch.tick())
        self.assertIn("assistance:"+self.key, [i["id"] for i in self.app.view(self.owner)["workbench"]["items"]])
        for step in self.view()["workflow"]["stages"]:
            self.assertNotIn("lease", step)
        self.assertIsNone(self.view()["completion"]["confirmation"])
        self.app = Platform(self.root / "state", **self.config)
        self.assertFalse(self.answer()["duplicate"])
        self.app = Platform(self.root / "state", **self.config)
        self.assertTrue(self.answer()["duplicate"])
        _, job = self.app.dispatch.advance()
        self.assertEqual((job.stage, job.run, job.round), ("test", self.key, 1))
        self.assertEqual(self.app.dispatch.advance(), (False, None))
        self.assertTrue(self.answer()["duplicate"])
        self.assertEqual(self.view()["assistance"]["status"], "resumed")
        self.assertFalse(self.app.dispatch.tick())

    def test_two_owners_only_one_resume_and_no_content_rebinding(self):
        self.begin()
        sync = Barrier(2)
        def respond(user):
            sync.wait()
            try:
                return self.answer(user, message="response-"+user.identity)
            except PlatformError as error:
                return error.status
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(respond, [self.owner, self.other]))
        self.assertEqual(responses.count(409), 1)
        self.assertEqual(sum(isinstance(r, dict) and not r["duplicate"] for r in responses), 1)
        self.assertEqual(self.view()["assistance"]["status"], "answered")
        winner = [self.owner, self.other][next(i for i, r in enumerate(responses) if isinstance(r, dict))]
        with self.assertRaises(PlatformError):
            self.answer(winner, message="response-"+winner.identity, answer="相同消息号不能改内容")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.app.dispatch.advance(), range(2)))
        self.assertEqual(sum(job is not None for _, job in results), 1)

    def test_revision_blocks_old_answer_and_direct_execution(self):
        self.begin()
        self.answer(decision="revise", answer="返券标准需重新确认。")
        self.assertEqual(self.view()["assistance"]["status"], "revision_required")
        self.assertFalse(self.app.dispatch.tick())
        for action in ("tracked_validate", "retry_workflow"):
            with self.assertRaises(PlatformError):
                self.op(action, run=self.key)
        with self.assertRaises(PlatformError):
            self.answer()
        self.assertIsNone(self.view()["completion"]["confirmation"])

    def test_multiple_requests_require_distinct_answers(self):
        self.begin(multiple=True)
        self.answer()
        self.assertEqual(self.app.dispatch.advance(), (True, None))
        second = self.view()["assistance"]
        self.assertEqual(second["status"], "waiting")
        self.assertEqual(second["criterion"], "AC-01")
        self.assertEqual(len(second["history"]), 1)
        self.assertTrue(self.answer()["duplicate"])
        with self.assertRaises(PlatformError):
            self.answer(assistance=second["id"])
        self.assertFalse(self.app.dispatch.tick())
        self.answer(assistance=second["id"], message="next-message", answer="依据退款规则一。")
        self.assertEqual(self.app.dispatch.advance()[1].stage, "test")

    def test_owner_and_employee_permissions_and_private_details(self):
        self.begin()
        grant = dict(project=self.project, kind="member", subject=self.reader.identity, repos=REPOS)
        self.op("set_access_grant", **grant, environments={})
        self.assertNotIn("assistance", self.app.view(self.reader)["runs"][self.key])
        self.op("set_access_grant", **grant, environments={"test": ["read", "test"]})
        view = self.app.view(self.reader)["runs"][self.key]
        self.assertFalse(view["assistance"]["can_answer"])
        self.assertNotIn("membership_revision", json.dumps(view["assistance"]))
        self.assertNotIn("assistance_records", view["workflow"])
        with self.assertRaises(PlatformError) as denied:
            self.answer(self.reader)
        self.assertEqual(denied.exception.status, 403)
        for values in [{"answer": " "}, {"decision": "accept"}, {"message": ""}, {"owner": "x"}, {"message": None},
                       {"run": "other"}, {"assistance": "old-key"}]:
            with self.assertRaises(PlatformError):
                self.answer(**values)
        self.assertFalse(self.app.dispatch.tick())

    def revoke(self, role="测试"):
        grant = self.grants[role]
        self.op("revoke_access_grant", **{k: grant[k] for k in ("project", "kind", "subject")})
        self.op("set_access_grant", **grant)

    def assert_stopped(self):
        self.assertIsNone(self.app.dispatch.advance()[1])
        self.assertEqual(self.view()["assistance"]["status"], "stale")
        with self.assertRaises(PlatformError):
            self.op("retry_workflow", run=self.key)
        self.assertFalse(self.app.dispatch.tick())

    def test_regrant_does_not_revive_waiting_test(self):
        self.begin()
        self.revoke()
        with self.assertRaises(PlatformError):
            self.answer()
        self.assert_stopped()

    def test_developer_revocation_after_answer(self):
        self.begin()
        self.answer()
        self.revoke("业务系统开发")
        self.assert_stopped()

    def test_owner_disabled_and_reenabled_cannot_resume(self):
        self.begin()
        self.answer(self.other)
        for status in ("disabled", "active"):
            self.op("set_member_status", member=self.other.identity, status=status)
        self.assert_stopped()

    def test_revoke_between_lease_and_finish(self):
        self.begin()
        self.answer(self.other)
        _, job = self.app.dispatch.advance()
        self.op("set_member_role", member=self.other.identity, role="editor")
        self.assertFalse(self.app.dispatch._renew(job))
        self.assertFalse(self.app.dispatch.finish(job, error="late"))
        self.assert_stopped()

    def test_changed_review_or_code_after_answer_stops_before_lease(self):
        self.begin()
        self.answer()
        with self.stored() as (_, _, run):
            run["integration_review"]["script_sha256"] = "d"*64
        self.assert_stopped()

    def test_changed_policy_blocks_while_waiting(self):
        self.begin()
        with self.stored() as (_, _, run):
            run["business_policy"]["plan"]["clarifications"].clear()
        with self.assertRaises(PlatformError):
            self.answer()
        self.assert_stopped()

    def test_interruption_before_effects_reuses_checkpoint_without_reasking(self):
        self.begin()
        self.answer()
        _, job = self.app.dispatch.advance()
        with self.stored() as (_, _, run):
            run["workflow"]["stages"][-1]["lease"]["until"] = 0
        _, recovered = self.app.dispatch.advance()
        self.assertEqual(recovered.stage, "test")
        self.assertNotEqual(job.lease, recovered.lease)
        self.assertFalse(self.app.dispatch.finish(job, error="late"))
        self.assertTrue(self.app.dispatch._renew(recovered))
        self.assertEqual(self.view()["assistance"]["id"], self.question["id"])

    def test_crash_after_effects_start_never_replays_uncertain_result(self):
        from rdplatform import assistance
        self.begin()
        self.answer()
        _, job = self.app.dispatch.advance()
        with self.stored() as (_, _, run):
            assistance.mark_started(run)
            run["workflow"]["stages"][-1]["lease"]["until"] = 0
        self.app = Platform(self.root / "state", **self.config)
        self.assert_stopped()
        self.assertIn("账本", self.view()["assistance"]["reason"])
        self.assertFalse(self.app.dispatch.finish(job, error="late"))

    def test_lost_receipt_after_started_is_not_a_retryable_test_failure(self):
        from rdplatform import assistance
        self.begin()
        self.answer()
        _, job = self.app.dispatch.advance()
        with self.stored() as (_, _, run):
            assistance.mark_started(run)
        self.assertTrue(self.app.dispatch.finish(job, error="no receipt"))
        self.assert_stopped()

    def test_revision_before_owner_reply_cannot_resume_old_scope(self):
        self.begin()
        self.op("revise", requirement=self.base["requirement"], source=SOURCE+"\n新版另行核对")
        with self.assertRaises(PlatformError):
            self.answer()
        self.assert_stopped()

    def test_revoked_then_reappointed_owner_cannot_answer_old_request(self):
        self.begin()
        for new_role in ("editor", "owner"):
            self.op("set_member_role", member=self.other.identity, role=new_role)
        self.assertFalse(self.app.view(self.other)["runs"][self.key]["assistance"]["can_answer"])
        with self.assertRaises(PlatformError):
            self.answer(self.other)
        self.assertFalse(self.answer(self.owner)["duplicate"])

    def test_changed_question_or_decision_digest_cannot_run(self):
        from rdplatform import assistance
        self.begin()
        self.answer()
        with self.stored() as (_, _, run):
            run["workflow"][assistance.RECORDS][-1]["answer"] = "changed"
        self.assert_stopped()
