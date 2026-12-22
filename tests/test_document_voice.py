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
