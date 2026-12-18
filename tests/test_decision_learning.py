"""Integration at the signed answer / approved plan boundary, with deterministic model replies."""
from contextlib import nullcontext
from datetime import date
import json
from unittest import TestCase
from unittest.mock import patch

from rdplatform import access, ambiguity, assistance, assistance_memory, business_repair, development
from rdplatform.domain import PlatformError
from tests import test_acceptance_reviews as rig
from tests.test_transaction_cases import MODEL, reply


SOURCE = """# 配送费用展示
## freight
未达到门槛收取运费8元。
## 验收标准
- AC-01 普通快递按原门槛包邮。运费仓 freight 的 service.py 中 shipping_fee，实付 120 元时应返回 0。"""
ANSWER = "普通快递实付满99元包邮。"


class Learning(TestCase):
    op = rig.AcceptanceReviewTests.op
    grant = rig.AcceptanceReviewTests.grant
    answer = rig.AcceptanceReviewTests.answer

    def setUp(self):
        rig.AcceptanceReviewTests.setUp(self)
        self.app.development.models = self.app.models
        for person in self.op("configure_employees"):
            self.op("set_access_grant", project=self.project, kind="employee", subject=access.employee_id(person),
                    repos=self.repos, write_repos=self.repos if person["role"] == "业务系统开发" else [],
                    environments={"test": ["test"]} if person["role"] == "测试" else {})

    def prepare(self, title="配送费用展示", source=SOURCE, ac="AC-01"):
        source = source.replace("AC-01", ac)
        rid = self.op("create_requirement", title=title, source=source, project=self.project)["id"]
        base = dict(requirement=rid, version=1)
        self.op("confirm", **base)
        example = dict(id=ac, repo="freight", function="shipping_fee", args="[120]", expected="0")
        self.model.side_effect = [reply(dict(cases=[example])),
                                  reply({f"L{n}": ac if n == 5 else "none" for n in ambiguity._rows(source)})]
        return base, self.op("generate_acceptance_cases", **base)

    def start(self, base, draft):
        self.op("review_acceptance_cases", **base, decision="approve", token=draft["token"], cases=draft["cases"])
        key = self.op("start_delivery", **base)["key"]
        self.op("start_workflow", run=key, development_model="local-qwen",
                source_paths="freight:service.py\npacking:service.py", dependencies="packing:freight")
        return key

    def wait(self):
        self.key = self.start(*self.prepare())
        self.app.dispatch.tick()
        help_row = self.run_view()["assistance"]
        self.assertEqual(help_row["status"], "waiting")
        self.payload = dict(run=self.key, assistance=help_row["id"], decision="confirm",
                            answer=ANSWER, message="reply-one", share_decision=True)
        return help_row

    def run_view(self):
        return self.app.view(self.owner)["runs"][self.key]

    def send(self, **kwargs):
        return self.op("answer_assistance", **(self.payload | kwargs))

    def test_changed_title_and_ac_need_explicit_project_scope(self):
        self.wait()
        self.send(share_decision=False)
        self.assertTrue(self.prepare("订单详情页", ac="AC-15")[1]["clarifications"])
        self.assertFalse(self.prepare()[1]["clarifications"])

    def test_duplicate_message_does_not_change_expiry_or_double_count(self):
        self.assertTrue(self.wait()["can_share"])
        self.assertFalse(self.send(valid_until="2090-01-03")["duplicate"])
        self.assertTrue(self.send(valid_until="2090-01-03")["duplicate"])
        for changed in (dict(share_decision=False), dict(valid_until="2090-01-04")):
            with self.assertRaises(PlatformError):
                self.send(**changed)
        self.assertEqual(self.run_view()["learning"], dict(answers=1, repairs=0, reused=0, revisions=0))
        original = self.key
        self.key = self.start(*self.prepare("订单详情页", ac="AC-15"))
        self.assertEqual(self.run_view()["learning"], dict(answers=0, repairs=0, reused=1, revisions=0))
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            for key in (self.key, original):
                row, = assistance_memory.development_rules(state, state["runs"][key])
                self.assertEqual(row["value"], "99元")
                self.assertEqual(row["repo"], "freight")
                self.assertNotIn("answer", row)

    def test_invalid_date_untrusted_scope_or_unrelated_answer_cannot_be_shared(self):
        self.wait()
        for fields in (dict(valid_until="2026-02-29"), dict(valid_until="2000-01-01"), dict(valid_until=True),
                       dict(valid_until="2090-01-01", share_decision=False), dict(share_decision=1),
                       dict(decision="revise"), dict(answer="明白了"), dict(answer="特快实付满99元包邮。")):
            with self.subTest(fields=fields), self.assertRaises(PlatformError):
                self.send(**fields)
        self.assertEqual(self.run_view()["learning"]["answers"], 0)
        self.send(share_decision=False, decision="revise")
        self.assertEqual(self.run_view()["learning"], dict(answers=1, revisions=1, repairs=0, reused=0))
        self.assertTrue(self.prepare("新渠道")[1]["clarifications"])

    def test_expiry_rechecked_on_frozen_approval_and_old_resume(self):
        self.wait()
        self.send(valid_until="2090-01-03")
        with patch.object(assistance_memory, "today", return_value=date(2090, 1, 3)):
            base, draft = self.prepare("新购物车")
            self.assertFalse(draft["clarifications"])
            self.assertEqual(draft["discovery"][0]["status"], "resolved")
        with patch.object(assistance_memory, "today", return_value=date(2090, 1, 4)):
            with self.assertRaises(PlatformError):
                self.op("review_acceptance_cases", **base, decision="approve", token=draft["token"])
            self.assertEqual(self.run_view()["assistance"]["memory"], "expired")
            self.assertEqual(self.run_view()["assistance"]["status"], "stale")
            fresh = self.prepare("三期")[1]
            self.assertEqual(len(fresh["clarifications"]), 1)
            self.assertEqual(fresh["discovery"][0]["expired_count"], 1)
            self.assertNotIn(ANSWER, str(fresh))

    def test_conflicting_text_does_not_silently_take_last_answer(self):
        self.wait()
        self.send()
        draft = self.prepare("新购物车", SOURCE.replace("普通快递按原门槛包邮", "普通快递实付满110元包邮"))[1]
        self.assertEqual(draft["discovery"][0]["status"], "conflict")
        self.assertTrue(draft["clarifications"])

    def test_changing_signed_expiry_does_not_extend_a_rule(self):
        self.wait()
        self.send(valid_until="2090-01-03")
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            row = state["runs"][self.key]["workflow"][assistance.RECORDS][0]
            row["valid_until"] = "2091-01-03"
            self.app.store.save(db, self.owner.workspace, state)
        self.assertEqual(self.run_view()["assistance"]["status"], "stale")
        self.assertTrue(self.prepare("新购物车")[1]["clarifications"])

    def test_only_approved_repo_receives_a_value_and_new_functions_are_bounded(self):
        rule = dict(repo="freight", criterion="AC-01", topic="包邮门槛", value="99元")
        plan = dict(cases=[dict(id="AC-01", repo="freight", function="shipping_fee",
                                label="包邮", args=[120], expected=0)])
        original = "def current():\n    return 8\n"
        request = dict(repository="freight", source=SOURCE)
        self.model.side_effect = [reply(dict(replacement=text)) for text in (
            "def current():\n    return 0", "def shipping_fee(amount):\n    return 0 if amount >= 99 else 8")]
        def initial():
            return business_repair.initial(MODEL, request, original, plan, [rule], nullcontext)
        with self.assertRaises(development.RepairPatchError):
            initial()
        proposal, _ = initial()
        self.assertTrue(proposal["edits"][0]["new"].startswith(original))
        data = json.loads(self.model.call_args.args[1]["messages"][-1]["content"])
        self.assertNotIn("failed_acceptance", data)
        self.assertEqual(data["verified_decisions"], [dict(criterion="AC-01", topic="包邮门槛", value="99元")])

    def test_unscoped_answer_still_must_match_the_active_business_object(self):
        self.wait()
        for answer in ("好的。", "加急快递实付满99元包邮。"):
            with self.assertRaises(PlatformError):
                self.send(share_decision=False, answer=answer)
        self.assertEqual(self.run_view()["assistance"]["status"], "waiting")
        self.assertFalse(self.send(share_decision=False)["duplicate"])

    def test_newly_confirmed_answer_invalidates_an_already_open_draft(self):
        self.wait()
        base, draft = self.prepare("收银台")
        self.assertTrue(draft["clarifications"])
        self.send()
        with self.assertRaises(PlatformError):
            self.op("review_acceptance_cases", **base, decision="approve", token=draft["token"])
        self.model.side_effect = [reply(dict(cases=[dict(id="AC-01", repo="freight", function="shipping_fee",
                                                      args="[120]", expected="0")])),
                                  reply({f"L{n}": "AC-01" if n == 5 else "none" for n in ambiguity._rows(SOURCE)})]
        new = self.op("generate_acceptance_cases", **base)
        self.assertFalse(new["clarifications"])

    def test_approved_existing_method_can_change_but_unrelated_code_cannot(self):
        plan = dict(cases=[dict(id="AC-01", repo="freight", function="shipping_fee",
                                label="包邮", args=[120], expected=0)])
        rule = dict(repo="freight", criterion="AC-01", topic="包邮门槛", value="99元")
        source = "def current():\n    return 8\n\ndef shipping_fee(amount):\n    return 8"
        request = dict(repository="freight", source=SOURCE)
        self.model.side_effect = [reply(dict(replacement="def shipping_fee(amount):\n    return 0 if amount >= 99 else 8"))]
        proposal, _ = business_repair.initial(MODEL, request, source, plan, [rule], nullcontext)
        self.assertIn("def current():\n    return 8", proposal["edits"][0]["new"])
        self.assertIn("amount >= 99", proposal["edits"][0]["new"])

    def test_modified_worker_snapshot_cannot_write_a_different_threshold(self):
        from types import SimpleNamespace
        self.wait()
        self.send()
        self.app.dispatch.tick()
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.key]
            decisions = list(assistance_memory.development_rules(state, run))
            job = SimpleNamespace(stage="development", snapshot=dict(verified_decisions=decisions))
            self.assertTrue(assistance.authorize_job(db, state, run, job))
            decisions[0]["value"] = "88元"
            self.assertFalse(assistance.authorize_job(db, state, run, job))

    def test_reuse_without_any_help_request_must_recheck_at_execution(self):
        self.wait()
        self.send(valid_until="2090-01-03")
        target = self.start(*self.prepare("优选商城"))
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][target]
            self.assertNotIn(assistance.RECORDS, run["workflow"])
            self.assertTrue(assistance_memory.authorized(db, state, run))
            with patch.object(assistance_memory, "today", return_value=date(2090, 1, 4)):
                self.assertFalse(assistance_memory.authorized(db, state, run))

    def test_owner_cannot_override_current_text_with_historical_threshold(self):
        self.wait()
        self.send()
        self.app.dispatch.tick()
        source = SOURCE.replace("普通快递按原门槛包邮", "普通快递实付满110元包邮")
        self.key = self.start(*self.prepare("新购物车", source))
        # Schedule only the product handoff; the first run has already completed that stage.
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.key]
            self.app.dispatch._advance_run(db, state, run, set(), False)
            self.app.store.save(db, self.owner.workspace, state)
        question = self.run_view()["assistance"]
        self.assertEqual(question["discovery"]["status"], "conflict")
        self.payload.update(run=self.key, assistance=question["id"], share_decision=False)
        with self.assertRaises(PlatformError):
            self.send()
        self.send(answer="普通快递实付满110元包邮。")
        self.assertEqual(self.run_view()["assistance"]["memory"], "review")
