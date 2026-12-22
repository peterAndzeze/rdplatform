"""Only the local speech process is substituted. Exercise HTTP and real document grants."""
import base64
import json
import tempfile
import unittest
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server


class VoiceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.platform = Platform(folder.name, tracked_repos={})
        self.owner = Actor("产品", "store-demo", "owner", "owner")
        self.editor = Actor("研发", "store-demo", "editor", "editor")
        actors = {"admin": self.owner, "user": self.editor,
                  "view": Actor("审阅", "store-demo", "viewer", "view"),
                  "else": Actor("隔离", "elsewhere", "owner", "owner")}
        server = build_server(self.platform, 0, actors)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.grant = dict(project="P-01", kind="member", subject="editor", repos=list(REPOS))
        self.platform.apply(self.owner, "set_access_grant", self.grant)
        doc = self.platform.apply(self.owner, "save_document", dict(project="P-01", expected_version=0,
                                  title="原始标题", blocks=[{"type": "paragraph", "text": "原始内容"}]))
        self.key = doc["id"]
        self.scope = dict(project="P-01", document=self.key, edit_token=self.document()["edit_token"])
        self.audio = (b"\x00\x13\x00\xed") * 4500
        self.body = {**self.scope, "pcm": base64.b64encode(self.audio).decode()}

    def document(self):
        return self.platform.apply(self.editor, "get_document", dict(document=self.key))

    def request(self, payload, token="user", **headers):
        req = Request(self.url + "/api/documents/voice", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "Origin": self.url,
                               "Authorization": "Bearer " + token, **headers})
        with urlopen(req, timeout=5) as reply:
            self.assertEqual(reply.headers.get("Cache-Control"), "no-store")
            return json.load(reply)

    def denied(self, payload, status, token="user", **headers):
        with self.assertRaises(HTTPError) as exc:
            self.request(payload, token, **headers)
        with exc.exception as error:
            self.assertEqual(error.code, status, error.read())

    def test_session_origin_and_edit_grant_precede_recognition(self):
        self.denied(self.body, 401, "invalid")
        self.denied(self.body, 403, Origin="https://elsewhere.invalid")
        self.denied(self.body, 403, "view")
        self.denied(self.body, 404, "else")
        self.denied({**self.body, "edit_token": "stale"}, 409)
        self.denied({**self.body, "project": "P-02"}, 404)

    def test_probe_and_transcription_do_not_create_versions_or_edit_the_document(self):
        before = self.document()
        with patch("rdplatform.document_voice.ready", return_value=True), \
             patch("rdplatform.document_voice.infer", return_value="申请退款") as run:
            self.assertEqual(self.request(self.scope), {"available": True})
            run.assert_not_called()
            self.assertEqual(self.request(self.body), {"text": "申请退款"})
            run.assert_called_once_with(self.audio)
        self.assertEqual(self.document()["history"], before["history"])
        self.assertEqual(self.document()["blocks"], before["blocks"])

    def test_new_document_requires_the_live_create_token(self):
        token = self.platform.view(self.editor)["document_create_tokens"]["P-01"]
        scope = dict(project="P-01", create_token=token)
        with patch("rdplatform.document_voice.ready", return_value=False):
            self.assertEqual(self.request(scope), {"available": False})
            self.denied({**scope, "pcm": self.body["pcm"]}, 503)
            self.denied({**scope, "create_token": "stale"}, 409)

    def test_revoke_then_regrant_during_decode_blocks_response_and_replay(self):
        def revoke(_audio):
            self.platform.apply(self.owner, "revoke_access_grant", self.grant)
            self.platform.apply(self.owner, "set_access_grant", self.grant)
            return "不可再返回"
        with patch("rdplatform.document_voice.ready", return_value=True), \
             patch("rdplatform.document_voice.infer", side_effect=revoke) as run:
            self.denied(self.body, 409)
            self.denied(self.body, 409)
            self.assertEqual(run.call_count, 1)

    def test_reject_extra_fields_bad_pcm_oversize_and_silence_without_running_model(self):
        with patch("rdplatform.document_voice.ready", return_value=True), \
             patch("rdplatform.document_voice.infer") as run:
            for bad in ({"url": "https://example.invalid"}, {"pcm": "!"}, {"pcm": None},
                        {"pcm": "AAAA"}, {"pcm": "A"*1280004}, {"model": "remote"},
                        {"pcm": base64.b64encode(bytes(32000)).decode()}):
                self.denied({**self.body, **bad}, 400)
            run.assert_not_called()

    def test_busy_and_timeout_leave_storage_unchanged_and_do_not_expose_errors(self):
        from rdplatform import document_voice
        with patch.object(document_voice, "ready", return_value=True):
            with document_voice.slot:
                self.denied(self.body, 429)
            with patch.object(document_voice.subprocess, "run", side_effect=TimeoutError("internal")):
                self.denied(self.body, 503)
        self.assertEqual(self.document()["version"], 1)

    def test_worker_keeps_local_models_pinned_and_disallows_network_access(self):
        from rdplatform import voice_worker
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in voice_worker.FILES:
                (root / name).write_bytes(b"unexpected")
            with self.assertRaises(ValueError):
                voice_worker.verify(root)
            (root / "unexpected.py").touch()
            with self.assertRaises(ValueError):
                voice_worker.verify(root)
        for operation in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            with self.assertRaises(PermissionError):
                voice_worker.offline(operation, ())

    def test_worker_rejects_malformed_output_and_does_not_forward_session_environment(self):
        from rdplatform import document_voice
        from rdplatform.domain import PlatformError
        with patch.object(document_voice.subprocess, "run") as process:
            for value in ("", "长" * 2001, {"other": "意外字段"}):
                process.return_value.stdout = json.dumps(value).encode()
                with self.assertRaises(PlatformError):
                    document_voice.infer(self.audio)
            process.return_value.stdout = json.dumps("门店取消").encode()
            self.assertEqual(document_voice.infer(self.audio), "门店取消")
            args = process.call_args
            self.assertEqual(args.kwargs["input"], self.audio)
            self.assertEqual(args.kwargs["env"]["HF_HUB_OFFLINE"], "1")
            self.assertNotIn("RD_PLATFORM_GITHUB_ISSUES_TOKEN", args.kwargs["env"])
            self.assertNotIn(self.body["pcm"], str(args.args))

    def _model(self):
        from rdplatform import models, managed_qwen
        self.platform.models = {"local-qwen": dict(id="local-qwen", model=models.QWEN_MODEL, provider="local",
            runtime=managed_qwen.RUNTIME, base_url="http://127.0.0.1:8795/v1", runtime_dir="/tmp",
            workspaces=["store-demo"])}

    def test_continuous_scope_vocabulary_and_sentence_end(self):
        self._model()
        with patch("rdplatform.voice_terms.collect", return_value=["会员积分", "退换货"]), \
             patch("rdplatform.document_voice.ready", return_value=True), \
             patch("rdplatform.document_voice.infer", return_value="会员积分退换货规则需要调整") as asr:
            probe=self.request(dict(self.scope, mode="continuous"))
            self.assertEqual(probe, dict(available=True, terms=["会员积分", "退换货"], can_organize=True))
            self.assertFalse(asr.called)
            result=self.request(dict(self.body, mode="continuous", custom_terms=["优惠额度","退换货"]))
            self.assertEqual(result["text"], "会员积分退换货规则需要调整。")
            self.assertEqual(result["terms"], ["优惠额度", "退换货", "会员积分"])
            asr.assert_called_once_with(self.audio, result["terms"])
            asr.return_value="还需要哪些材料？"
            self.assertEqual(self.request(dict(self.body, mode="continuous"))["text"],asr.return_value)
            self.assertEqual(self.document()["version"],1)

    def test_changed_glossary_is_not_returned_on_transcribe(self):
        with patch("rdplatform.voice_terms.collect", side_effect=[["内测产品"],[]]), \
             patch("rdplatform.document_voice.ready", return_value=True), \
             patch("rdplatform.document_voice.infer", return_value="内测产品"):
            self.denied(dict(self.body, mode="continuous"),409)

    def test_bad_dictation_mode_and_fields_are_rejected_before_inference(self):
        with patch("rdplatform.document_voice.infer") as run:
            for extra in ({"mode":None},{"mode":"remote"},{"mode":"outline","text":"x"},
                          {"mode":"continuous","custom_terms":"词"},{"mode":"continuous","custom_terms":["a"]*13},
                          {"mode":"continuous","text":"别的项目"},{"mode":"continuous","endpoint":"url"}):
                self.denied({**self.body, **extra},400)
            self.assertFalse(run.called)

    def test_outline_requires_current_editor_and_enrolled_local_model(self):
        data=dict(self.scope,mode="outline",text="超时不可重复退款")
        self._model()
        with patch("rdplatform.model_transport.chat") as run:
            self.denied(data,403,"view")
            self.denied(data,404,"else")
            self.denied(dict(data, edit_token="stale"),409)
            for v in (" ", ["文本"], "a"*12001, "失效\u0001"):
                self.denied(dict(data,text=v),400)
            for update in ({"workspaces":[]},{"runtime":"other"},{"provider":"chat"},{"base_url":"https://example.org"}):
                self._model()
                self.platform.models["local-qwen"].update(update)
                self.denied(data,503)
            run.assert_not_called()

    def test_outline_uses_source_sentences_only_and_preserves_negations(self):
        self._model()
        body=dict(self.scope,mode="outline",text="申请发票。金额不得超过 12.50 元！已开票还能退吗？")
        request=[]
        def generate(model, data, *, authorize, timeout):
            self.assertEqual(model["id"],"local-qwen")
            with authorize():
                request.append(data)
            return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(dict(
                title="申请发票",s1="背景与目标",s2="业务规则",s3="待确认"))}}]}
        with patch("rdplatform.model_transport.chat",side_effect=generate):
            answer=self.request(body)
        self.assertEqual(answer["title"],"申请发票")
        self.assertEqual(answer["model"],"local-qwen")
        self.assertFalse(request[0]["cache_prompt"])
        self.assertEqual(answer["sections"],[
            {"heading":"背景与目标","items":["申请发票。"]},
            {"heading":"业务规则","items":["金额不得超过 12.50 元！"]},
            {"heading":"待确认","items":["已开票还能退吗？"]}])
        self.assertEqual(self.document()["version"],1)

    def test_incomplete_duplicate_or_forged_outline_cannot_be_inserted(self):
        self._model()
        data=dict(self.scope,mode="outline",text="自动退款。退款失败重试。")
        with patch("rdplatform.model_transport.chat") as run:
            for reason, answer in (("length",'{"title":"退款","s1":"业务规则","s2":"业务规则"}'),
                ("stop",'{"title":"退款","s1":"业务规则"}'),("stop",'{"title":"退款","s1":"业务规则","s2":"增加补贴"}'),
                ("stop",'{"title":"退款","s1":"业务规则","s2":"待确认","s2":"验收标准"}')):
                run.return_value={"choices":[{"finish_reason":reason,"message":{"content":answer}}]}
                self.denied(data,502)
            run.side_effect=OSError("private text")
            self.denied(data,503)

    def test_revoke_during_outline_blocks_return_even_after_regrant(self):
        self._model()
        data=dict(self.scope,mode="outline",text="自动退款。")
        def generate(model, body, *, authorize, timeout):
            with authorize():
                pass
            self.platform.apply(self.owner, "revoke_access_grant", self.grant)
            self.platform.apply(self.owner, "set_access_grant", self.grant)
            return {"choices":[{"finish_reason":"stop","message":{"content":'{"title":"退款","s1":"业务规则"}'}}]}
        with patch("rdplatform.model_transport.chat",side_effect=generate) as run:
            self.denied(data,409)
            self.denied(data,409)
            self.assertEqual(run.call_count,1)

    def test_local_model_access_removed_mid_outline_suppresses_result(self):
        self._model()
        def generate(model, body, *, authorize, timeout):
            with authorize():
                pass
            self.platform.models["local-qwen"]["workspaces"].clear()
            return {"choices":[{"finish_reason":"stop","message":{"content":'{"title":"退款","s1":"业务规则"}'}}]}
        with patch("rdplatform.model_transport.chat",side_effect=generate):
            self.denied(dict(self.scope,mode="outline",text="自动退款。"),409)

    def test_long_recording_classified_in_batches_without_truncation(self):
        self._model()
        sentences=[f"第{i}项必须核对金额。" for i in range(1,53)]
        def generate(model, body, *, authorize, timeout):
            with authorize():
                items=json.loads(body["messages"][-1]["content"])
            answer={"title":"凭空增加的承诺",**{k:"业务规则" for k in items}}
            return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(answer)}}]}
        with patch("rdplatform.model_transport.chat",side_effect=generate) as run:
            data=self.request(dict(self.scope,mode="outline",text="".join(sentences)))
            self.assertEqual(data["sections"],[{"heading":"业务规则","items":sentences}])
            self.assertEqual(data["title"],"需求草稿")
            self.assertEqual(run.call_count,3)


    def test_spoken_section_boundaries_take_priority_over_positional_labels(self):
        self._model()
        data=dict(self.scope,mode="outline",text="申请退货。运费不得重复扣款。验收时，提交两次只能成功一次。还需要保留记录吗？")
        with patch("rdplatform.model_transport.chat") as run:
            run.return_value={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(dict(
                title="退货",s1="背景与目标",s2="验收标准",s3="待确认",s4="业务规则"))}}]}
            answer=self.request(data)
        self.assertEqual(answer["sections"],[
            {"heading":"背景与目标","items":["申请退货。"]},
            {"heading":"业务规则","items":["运费不得重复扣款。"]},
            {"heading":"验收标准","items":["验收时，提交两次只能成功一次。"]},
            {"heading":"待确认","items":["还需要保留记录吗？"]}])

    def test_speech_punctuation_keeps_units_decimals_and_quotes(self):
        from rdplatform.voice_outline import sentences
        self.assertEqual(sentences("软件版本 v3.4。状态为“成功。”时延不能超过 1.2 秒！\n是否允许重试吗"),
                         ["软件版本 v3.4。","状态为“成功。”时延不能超过 1.2 秒！","是否允许重试吗？"])
        self.assertEqual(sentences("返券时限为2小时\n过期后还能发吗"),["返券时限为2小时。","过期后还能发吗？"])
