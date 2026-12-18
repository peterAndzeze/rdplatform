"""The reviewed question and the authorized decision must stay bound to one delivery."""
from unittest import TestCase
from unittest.mock import patch
from rdplatform import ambiguity, product_teams
from rdplatform.domain import PlatformError
from tests import test_assistance as rig
from tests.test_ambiguity import IMPLICIT, RULE
from tests.test_spring_gate import sample
from tests.test_transaction_cases import reply, REPOS


class ImplicitDelivery(TestCase):
    setUp = rig.Assistance.setUp
    op = rig.Assistance.op
    stored = rig.Assistance.stored
    view = rig.Assistance.view
    answer = rig.Assistance.answer

    def prepare(self, title="部分取消", source=IMPLICIT):
        req = self.op("create_requirement", project=self.project, title=title, source=source)
        base = dict(requirement=req["id"], version=1)
        self.op("confirm", **base)
        lines = {"L"+str(n): "AC-03" if n == 3 else "none" for n in ambiguity._rows(source)}
        with patch("rdplatform.model_transport.chat", side_effect=[reply(sample()), reply(lines)]) as model:
            draft = self.op("generate_acceptance_cases", **base)
            self.assertEqual(model.call_count, 2)
        return base, draft

    def begin(self):
        self.product = next(t["id"] for t in self.app.view(self.owner)["product_teams"] if self.project in t["projects"])
        self.base, draft = self.prepare()
        item, = draft["discovery"]
        self.assertEqual((item["criterion"], item["status"]), ("AC-03", "ask"))
        with self.assertRaises(PlatformError):
            self.op("start_delivery", **self.base)
        self.op("review_acceptance_cases", **self.base, token=draft["token"], decision="approve")
        self.key = self.op("start_delivery", **self.base)["key"]
        self.op("start_workflow", run=self.key, development_model="local-qwen",
                source_paths="\n".join(r+":src/main/java/rd/EffectService.java" for r in REPOS))
        self.app.dispatch.tick()
        self.question = self.view()["assistance"]
        self.assertEqual(self.question["status"], "waiting")
        self.assertEqual(self.question["discovery"], item)
        self.payload = dict(run=self.key, assistance=self.question["id"], message="msg-confirm",
                            decision="confirm", answer=RULE)

    def library(self, actor=None):
        result = self.op(product_teams.LIBRARY, actor, project=self.project, product=self.product)
        return [v for v in result["items"] if v["label"] == "求助决策"]

    def test_answer_is_atomic_idempotent_scoped_and_reusable(self):
        self.begin()
        self.assertFalse(self.answer()["duplicate"])
        self.assertTrue(self.answer()["duplicate"])
        self.assertEqual(self.view()["assistance"]["memory"], "recorded")
        self.assertEqual(len(self.library()), 1)
        self.op("set_access_grant", project=self.project, kind="member", subject=self.reader.identity,
                repos=REPOS, environments={})
        self.assertFalse(self.library(self.reader))
        other, draft = self.prepare("同一项目的不同业务")
        self.assertTrue(draft["clarifications"])
        _, draft = self.prepare()
        self.assertFalse(draft["clarifications"])
        self.assertEqual(draft["discovery"][0]["status"],"resolved")
        self.assertIn("memory", {r["kind"] for r in draft["discovery"][0]["evidence"]})

    def test_revision_and_private_note_are_not_authoritative(self):
        self.begin()
        self.answer(decision="revise")
        self.assertFalse(self.library())
        self.assertTrue(self.prepare()[1]["clarifications"])

    def test_weak_answer_not_used_for_a_future_decision(self):
        self.begin()
        self.answer(answer="先按已经审核的规则执行。")
        self.assertFalse(self.library())
        self.assertTrue(self.prepare()[1]["clarifications"])

    def test_secrets_and_contradictions_do_not_become_rules(self):
        self.begin()
        with self.assertRaises(PlatformError):
            self.answer(answer="返券资格以补发时为准，不返券。")
        for text in ("返券资格以补发时为准，过期不予发放。","返券资格按补发时判断。", "过期券不予发放。",
                     "返券资格以取消时为准，但补发时过期直接作废。", "取消时有效但过期取消发放。"):
            with self.assertRaises(PlatformError):
                self.answer(answer=text)
        self.answer(answer=RULE+" 密码：禁止入库")
        self.assertEqual(self.view()["assistance"]["memory"], "private")
        self.assertFalse(self.library())
        self.assertTrue(self.prepare()[1]["clarifications"])

    def test_revoke_regrant_before_review_invalidates_frozen_memory(self):
        self.begin()
        self.answer(actor=self.other)
        base, draft = self.prepare()
        self.assertFalse(draft["clarifications"])
        with self.stored() as (db,state,_):
            db.execute("UPDATE workspace_members SET auth_revision=auth_revision+1 WHERE workspace=? AND principal=?",
                       ("lab", self.other.identity))
        public = self.app.view(self.owner)["requirements"][base["requirement"]]["revisions"][-1]["acceptance_review"]
        self.assertEqual(public["status"],"blocked")
        self.assertEqual(public["discovery"],[])
        with self.assertRaises(PlatformError):
            self.op("review_acceptance_cases", **base, token=draft["token"], decision="approve")
        self.assertFalse(self.library())
        self.assertTrue(self.prepare()[1]["clarifications"])

    def test_changed_knowledge_before_review_stales_candidate(self):
        base, draft = self.prepare()
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, "lab")
            state["projects"][self.project]["repos"][0]["baseline"] = "b"*40
            self.app.store.save(db, "lab", state)
        with self.assertRaises(PlatformError):
            self.op("review_acceptance_cases", **base, token=draft["token"], decision="approve")
