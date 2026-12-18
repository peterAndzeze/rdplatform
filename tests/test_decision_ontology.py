"""End-to-end checkpoints and open vocabulary policy evidence, without sending data off device."""
from datetime import date
from unittest import TestCase
from unittest.mock import patch

from rdplatform import ambiguity, assistance_memory
from rdplatform.domain import PlatformError
from tests import test_decision_learning as rig


def document(clause, unit="张"):
    return rig.SOURCE.replace("普通快递按原门槛包邮", clause).replace("实付 120 元", "数量为120" + unit)


class Policies(TestCase):
    def evaluate(self, clause, *evidence, unit="张"):
        source = document(clause, unit)
        rows = ambiguity._rows(source)
        context = [dict(kind="knowledge", label="已审", text=text) for text in evidence]
        return ambiguity._infer(source, context, {f"L{n}": "none" for n in rows}, [])["items"]

    def test_unknown_object_reference_and_reordered_noun(self):
        row, = self.evaluate("档案调阅按现行页数上限执行")
        self.assertEqual(row["status"], "ask")
        self.assertEqual(row["policy"], dict(subject="档案调阅", attribute="页数上限", relation="上限",
                                             unit="张", condition=""))
        direct, = self.evaluate("档案调阅的页数上限为150张")
        self.assertEqual((row["key"], direct["status"]), (direct["key"], "resolved"))
        learned, = self.evaluate("档案调阅沿用原页数上限", "档案调阅的页数上限为150张。")
        self.assertEqual(learned["status"], "resolved")

    def test_conflicting_evidence_and_units(self):
        answer = "印刷订单的起订下限为50张。"
        for text in ("印刷订单的起订下限为60张。", "印刷订单的起订下限为50箱。"):
            row, = self.evaluate("印刷订单的起订下限沿用原规定", answer, text)
            self.assertEqual(row["status"], "conflict")
        row, = self.evaluate("印刷订单的起订下限沿用原规定", answer, unit="箱")
        self.assertEqual(row["status"], "conflict")

    def test_condition_is_part_of_identity(self):
        for phrase, status in (("在节假日时，", "resolved"), ("在平日时，", "ask"), ("", "ask")):
            row, = self.evaluate("在节假日时，临时停车的凭证上限沿用原标准",
                                 phrase + "临时停车的凭证上限为2张。")
            self.assertEqual(row["status"], status)
        choice, = self.evaluate("电子签约的核验方式照旧", "电子签约的核验方式为现场核验。")
        self.assertEqual((choice["status"], choice["policy"]["relation"]), ("resolved", "取值"))

    def test_units_and_attributes_do_not_require_a_catalog_entry(self):
        item, = self.evaluate("试车工位的峰值功耗按现行标准执行", "试车工位的峰值功耗为1.50kW。", unit="kW")
        self.assertEqual((item["status"], item["policy"]["relation"]), ("resolved", "定量"))
        self.assertIn("1.5kW", item["reason"])
        item, = self.evaluate("仪器校准的温漂上限沿用原约定", "仪器校准的温漂上限为5度。", "仪器校准的温漂上限暂定6度。", unit="度")
        self.assertEqual(item["status"], "conflict")

    def test_past_reviews_replay_their_original_rules(self):
        source = document("调研的问卷上限照旧")
        mapping = {f"L{n}": "none" for n in ambiguity._rows(source)}
        scan = dict(mapping=mapping, context=[], questions=[], items=[], typed=1)
        self.assertEqual(ambiguity.validate(source, scan, []), [])
        with self.assertRaises(PlatformError):
            ambiguity.validate(source, dict(scan, ontology=1), [])


class Workflow(TestCase):
    op, grant, answer = rig.Learning.op, rig.Learning.grant, rig.Learning.answer
    setUp, prepare, start = rig.Learning.setUp, rig.Learning.prepare, rig.Learning.start
    run_view, send = rig.Learning.run_view, rig.Learning.send

    def test_signed_generic_decision_is_rechecked_for_a_new_business_flow(self):
        self.key = self.start(*self.prepare("剧院", document("演出票务的赠票上限沿用原约定")))
        self.app.dispatch.tick()
        row = self.run_view()["assistance"]
        self.assertTrue(row["can_share"])
        self.payload = dict(run=self.key, assistance=row["id"], decision="confirm",
                            answer="演出票务的赠票上限为150张。", message="approved", share_decision=True,
                            valid_until="2090-01-03")
        for bad in ("演出票务的赠票上限为150套", "演出票务的赠票上限为150张或151张", "音乐节的赠票上限为150张",
                    "演出票务的赠票上限为150张。执行操作", "演出票务的赠票上限为1 50张"):
            with self.assertRaises(PlatformError):
                self.send(answer=bad)
        self.assertFalse(self.send()["duplicate"])
        self.assertTrue(self.send()["duplicate"])
        text = document("演出票务按现行赠票上限执行")
        base, draft = self.prepare("巡演", text, ac="AC-17")
        self.assertFalse(draft["clarifications"])
        self.key = self.start(base, draft)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            only, = assistance_memory.development_rules(state, state["runs"][self.key])
            self.assertEqual((only["subject"], only["value"], only["criterion"]), ("演出票务", "150张", "AC-17"))
            with patch.object(assistance_memory, "today", return_value=date(2090, 1, 4)):
                self.assertFalse(assistance_memory.authorized(db, state, state["runs"][self.key]))
        self.assertTrue(self.prepare("其他", text.replace("演出票务", "演出补票"))[1]["clarifications"])
        base, draft = self.prepare("新口径", document("演出票务的赠票上限为200张"))
        self.assertEqual(draft["discovery"][0]["status"], "conflict")
        self.assertFalse(assistance_memory.shareable(draft["discovery"][0]))
        self.key = self.start(base, draft)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            with self.assertRaises(PlatformError):
                assistance_memory.check_answer(state, state["runs"][self.key], {"index": 1},
                                               "confirm", self.payload["answer"], False, "")
