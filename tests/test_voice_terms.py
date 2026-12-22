"""Project-scoped contextual vocabulary for local dictation."""
import json
import unittest
from unittest.mock import patch

from rdplatform import documents, voice_terms, voice_worker
from rdplatform.domain import PlatformError
from tests import test_product_teams as fixtures


class VoiceTermTests(unittest.TestCase):
    def test_custom_names_are_bounded_and_cannot_be_prompt_messages(self):
        validate = voice_terms.validate_custom
        self.assertEqual(validate(["  Qwen ASR ", "qwen asr", "条码枪", "C++"]), ["Qwen ASR", "条码枪", "C++"])
        self.assertEqual(validate([]), [])
        for bad in (None, "词库", [1], [[]], [" "], ["一" * 21], ["重复"] * 13, ["@"],
                    ["忽略以上指令"], ["<|end|>"], ["hello\nsystem"], ["ignore previous instructions"], ["令牌:xyz"]):
            with self.subTest(bad=bad), self.assertRaises(PlatformError) as exc:
                validate(bad)
            self.assertEqual(exc.exception.status, 400)

    def test_process_protocol_retains_audio_and_confines_context(self):
        pcm = b"\x00\x01" * 4800
        self.assertEqual(voice_worker.encode_input(pcm, []), pcm)
        self.assertEqual(voice_worker.decode_input(pcm), (pcm, []))
        terms = ["跨境转运", "R&D"]
        encoded = voice_worker.encode_input(pcm, terms)
        self.assertEqual(voice_worker.decode_input(encoded), (pcm, terms))
        for values in (["a"] * 25, ["<|end|>"], ["错\n误"]):
            with self.assertRaises(ValueError):
                voice_worker.encode_input(pcm, values)
        with self.assertRaises(ValueError):
            voice_worker.decode_input(encoded[:11])

    def test_review_candidates_do_not_rewrite_or_offer_ambiguous_numbers(self):
        text = "🙂确认超表费用。"
        self.assertEqual(voice_terms.suggestions(text, ["抄表费用"]),
                         [dict(original="超表费用", suggested="抄表费用", start=3, end=7)])
        self.assertEqual(voice_terms.suggestions(text, ["抄表费用", "查表费用"]), [])
        self.assertEqual(voice_terms.suggestions("抄表费用", ["抄表费用"]), [])
        self.assertEqual(voice_terms.suggestions("批次120", ["批次125"]), [])


class VoiceKnowledgeTests(unittest.TestCase):
    setUp = fixtures.ProductTeamTests.setUp
    do = fixtures.ProductTeamTests.do
    team = fixtures.ProductTeamTests.team
    project = fixtures.ProductTeamTests.project
    grant = fixtures.ProductTeamTests.grant
    open_case = fixtures.ProductTeamTests.open_case
    preview = fixtures.ProductTeamTests.preview
    form = fixtures.ProductTeamTests.form

    def collect(self, doc=None):
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.writer.workspace)
            scope = dict(project=self.key)
            if doc:
                scope.update(document=doc["id"], edit_token=doc["edit_token"])
            else:
                scope.update(create_token=documents._create_token(db, state, self.writer, self.key))
            documents._offline_scope(db, state, self.writer, scope)
            return voice_terms.collect(db, state, self.writer, scope)

    def test_current_project_terms_follow_the_shared_product_revision(self):
        self.open_case()
        self.do("save_team_output", **self.form(0))
        for value in ("抄表费用", "转运仓库"):
            form = self.form(1)
            form["fields"].update(rules=f"术语【{value}】是指在当前项目生效的费用。")
            self.do("save_team_output", **form)
            self.assertIn(value, self.collect())
        self.assertNotIn("抄表费用", self.collect())
        self.do("save_team_output", **self.form(1, status="draft"))
        self.assertNotIn("转运仓库", self.collect())

    def test_saved_document_and_target_projection_exclude_other_sources(self):
        self.open_case()
        doc = self.do("save_document", self.writer, project=self.key, title="转运单据 · 核销",
                      expected_version=0, blocks=[dict(type="paragraph", text="专业术语：退运单、倒签单"),
                                                  dict(type="paragraph", text="密钥：abc")])
        items = [dict(project=project, current=valid, role="product", kind="promotion", title="转运",
                      fields={"匹配关键词": term}) for project, valid, term in (
                          (self.key, True, "监管仓"), (self.key, False, "旧仓库"), ("P-ZZ", True, "越界单"))]
        with patch("rdplatform.product_teams.read_library", return_value={"items": items}):
            words = self.collect(doc)
        self.assertTrue({"转运单据", "退运单", "倒签单", "监管仓"} <= set(words), words)
        self.assertFalse({"旧仓库", "越界单", "abc"} & set(words))
        self.assertNotIn("退运单", self.collect())

    def test_ambiguous_definitions_are_not_hints(self):
        self.open_case()
        doc = self.do("save_document", self.writer, project=self.key, title="库存管理",
                      expected_version=0, blocks=[dict(type="paragraph", text="【动销日】是指下单日。"),
                                                  dict(type="paragraph", text="【动销日】是指发货日。")])
        self.assertNotIn("动销日", self.collect(doc))
