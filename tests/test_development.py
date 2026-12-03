import json
import tempfile
import unittest
from hashlib import sha256
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import patch

from rdplatform import access, delivery_trace, maintenance, model_transport
from rdplatform.development import Development, RepairPatchError, apply_edits, propose, source_paths
from rdplatform.domain import Actor, PlatformError


class DevelopmentEditsTests(unittest.TestCase):
    def test_precheck_feedback_is_opt_in_local_evidence_for_a_complete_baseline_edit(self):
        model = {"model": "local", "provider": "local", "runtime": "managed-qwen", "base_url": "http://127.0.0.1:8795/v1"}
        original = {"source": "Validate repository receipts."}
        feedback = {"request": "failed-call", "suite": "Fixed Git check", "check_sha256": "c" * 64, "draft_commit": "d" * 40,
                    "cases": ["test_one_repo"], "diagnostic": {"kind": "AssertionError", "message": "ValueError not raised"}}
        response = {"id": "chatcmpl-test", "choices": [{"message": {"content": '{"edits":[]}'}}]}
        with patch("rdplatform.development.model_transport.chat", return_value=response) as chat:
            propose(model, original, "a" * 40, {"app.py": "again"})
            first = json.loads(chat.call_args.args[1]["messages"][1]["content"])
            self.assertNotIn("precheck_feedback", first["requirement"])
            _, record = propose(model, {**original, "precheck_feedback": feedback}, "a" * 40, {"app.py": "again"})
            system, user = chat.call_args.args[1]["messages"]
            second = json.loads(user["content"])
            self.assertEqual(second["git_baseline"], first["git_baseline"])
            self.assertEqual(second["files"], first["files"])
            self.assertIn("original Git baseline", system["content"])
            self.assertEqual(record["precheck_input"], {key: feedback[key] for key in ("request", "suite", "check_sha256", "draft_commit")})

    def test_local_qwen_copies_approved_python_literal_verbatim_and_validates_its_response(self):
        old = "JSON file or - for stdin"
        rule = "UTF-8 JSON receipt array from a file or standard input."
        model = {"model": "local", "provider": "local", "base_url": "http://127.0.0.1:8795/v1"}
        source = f"Replace only this exact string: `{old}` with the confirmed help for standard input."
        requirement = {"source": source, "approved_project_knowledge": [{
            "id": "KN-1", "version": 1, "replace_exact": old, "rule": rule,
            "literal_source_sha256": sha256(source.encode()).hexdigest(),
        }]}
        files = {"app.py": f'parser.add_argument("file", help="{old}")'}
        expected = {"path": "app.py", "old": old, "new": rule}

        def response(edited):
            return {"id": "chatcmpl-help", "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"edits": [edited]})}}]}

        with patch("rdplatform.development.model_transport.chat", return_value=response(expected)) as chat:
            result, receipt = propose(model, requirement, "a" * 40, files)
            shape = chat.call_args.args[1]["response_format"]["json_schema"]["schema"]["properties"]["edits"]
            self.assertEqual(shape["items"]["properties"]["new"]["enum"], [rule])
            self.assertEqual(shape["maxItems"], 1)
        self.assertEqual(result, {"edits": [expected]})
        self.assertEqual(receipt["patch_mode"], "approved_literal")
        omitted = {**expected, "new": rule.removeprefix("UTF-8 ")}
        with patch("rdplatform.development.model_transport.chat", return_value=response(omitted)):
            with self.assertRaisesRegex(RepairPatchError, "批准的原文") as error:
                propose(model, requirement, "a" * 40, files)
            self.assertEqual(error.exception.model_receipt["knowledge_versions"], [{"id": "KN-1", "version": 1}])
        changed = {**requirement, "source": source + ' Use "Alternate text."'}
        with patch("rdplatform.development.model_transport.chat", return_value=response(omitted)) as chat:
            propose(model, changed, "a" * 40, files)
            shape = chat.call_args.args[1]["response_format"]["json_schema"]["schema"]["properties"]["edits"]
            self.assertNotIn("enum", shape["items"]["properties"]["new"])
        unsafe_contexts = (
            {"app.py": f'# Help: {old}\npass'},
            {"app.py": f'first = "{old}"\nsecond = "{old}"'},
        )
        for unsafe in unsafe_contexts:
            with patch("rdplatform.development.model_transport.chat", return_value=response(omitted)) as chat:
                propose(model, requirement, "a" * 40, unsafe)
                shape = chat.call_args.args[1]["response_format"]["json_schema"]["schema"]["properties"]["edits"]
                self.assertNotIn("enum", shape["items"]["properties"]["new"])

    def test_delivery_trace_counts_each_model_receipt_once_after_recovery(self):
        state = {}
        run = {"key": "req-trace-v1", "version": 1, "workflow": {"round": 1}}
        actor = Actor("Developer", "engineering", "业务系统开发")
        deadline = {"request": "earlier", "finish_reason": "length", "output_tokens": 2400}
        actual = {"repo": "scope", "model": "Qwen", "request": "later", "truncated_request": "earlier", "truncation": deadline}
        receipt = {"repositories": [actual, {"repo": "scope", "model": "Qwen", "request": 123}]}
        delivery_trace.models(state, run, actor, receipt)
        run["workflow"]["round"] = 2
        delivery_trace.models(state, run, actor, receipt)
        trace = delivery_trace.public(state, run)
        self.assertEqual(trace["counts"]["model"], 2)
        self.assertEqual([(row["request"], row["outcome"], row["round"]) for row in trace["events"]],
                         [("later", "recorded", 1), ("earlier", "truncated", 1)])
        self.assertIsNone(delivery_trace.request_id({"arbitrary": "response content"}))
        self.assertIsNone(delivery_trace.request_id("\ud800"))

    def test_only_explicit_anchors_on_approved_files_are_applied(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "app.py"
            file.write_text("before\n")
            apply_edits(root, ("app.py",), {"edits": [{"path": "app.py", "old": "before", "new": "after"}]})
            self.assertEqual(file.read_text(), "after\n")
            with self.assertRaises(PlatformError):
                apply_edits(root, ("app.py",), {"edits": [{"path": "app.py", "old": "before", "new": "other"}]})
            with self.assertRaises(PlatformError):
                apply_edits(root, ("app.py",), {"edits": [{"path": ".git/config", "old": "before", "new": "other"}]})

    def test_deny_invalid_file_scope(self):
        for paths in ("../outside", "/absolute", ".git/config", "a//b", "a\n./a"):
            with self.subTest(paths=paths), self.assertRaises(PlatformError):
                source_paths(paths)

    def test_model_handoff_keeps_required_input_and_reduces_large_upstream_files_to_references(self):
        model = {"model": "local", "provider": "local", "base_url": "http://127.0.0.1:8795/v1"}
        requirement = {"source": "Change the rule.", "repository": "downstream",
            "model_handoff": {"checkpoint": "MC-1", "continue_repository": "downstream"},
            "checked_dependencies": {"upstream": {"commit": "a" * 40, "files": {"big.py": "a" * 35_000}}}}
        with patch("rdplatform.development.model_transport.chat", return_value={
                "choices": [{"message": {"content": '{"edits":[]}'}}]}) as chat:
            propose(model, requirement, "b" * 40, {"app.py": "approved contents"})
            sent = json.loads(chat.call_args.args[1]["messages"][1]["content"])
            self.assertEqual(sent["files"], {"app.py": "approved contents"})
            self.assertEqual(sent["requirement"]["checked_dependencies"],
                             {"upstream": {"commit": "a" * 40, "paths": ["big.py"]}})
            self.assertEqual(sent["requirement"]["source"], "Change the rule.")
            chat.reset_mock()
            with self.assertRaises(PlatformError):
                propose(model, requirement, "b" * 40, {"app.py": "required source" * 3_000})
            chat.assert_not_called()

    def test_legacy_repair_retains_metadata_for_malformed_or_truncated_local_patch(self):
        model = {"model": "local", "provider": "local", "base_url": "http://127.0.0.1:8795/v1"}
        requirement = {"source": "Fix the calculation.", "repair": {"attempt": 1, "guidance": []}}
        for finish, answer, kind in (("stop", '{"edits":[', "invalid_json"),
                                     ("length", '{"edits":[]}', "token_limit")):
            with self.subTest(kind=kind):
                reply = {"id": "chatcmpl-checked", "usage": {"completion_tokens": 12}, "choices": [
                    {"finish_reason": finish, "message": {"content": answer}}]}
                with patch("rdplatform.development.model_transport.chat", return_value=reply):
                    with self.assertRaises(RepairPatchError) as error:
                        propose(model, requirement, "b" * 40, {"app.py": "old"})
                failure = error.exception
                self.assertEqual(failure.model_receipt["request"], "chatcmpl-checked")
                self.assertEqual(failure.model_receipt["output_tokens"], 12)
                self.assertEqual(failure.model_receipt["finish_reason"], finish)
                self.assertEqual(failure.diagnostic["kind"], kind)
                if kind == "invalid_json":
                    self.assertEqual(failure.diagnostic["line"], 1)
                    self.assertGreater(failure.diagnostic["column"], 1)

    def test_syntax_retry_keeps_the_dictionary_key_and_only_requests_its_value(self):
        model = {"model": "local", "provider": "local", "runtime": "managed-qwen",
                 "base_url": "http://127.0.0.1:8795/v1"}
        requirement = {"source": "Calculate receipt field output_lines.", "repair": {
            "attempt": 2, "guidance": [], "regions": {"receipt.py": [', "output_lines": len(log.splitlines())']},
            "focus": "receipt.py [output_lines:unicode] expected 1, got 4. Keep the key and replace its value with log.count('\\n') + 1.",
            "previous_check": {"diagnostic": {"kind": "invalid_syntax", "path": "receipt.py", "line": 2, "column": 35}}}}
        source = ('def receipt(log):\n    return {\n'
                  '        "size": len(log), "output_lines": len(log.splitlines()), "status": True,\n    }\n')
        def response(new):
            edits = [{"path": "receipt.py", "old": "len(log.splitlines())", "new": new}]
            return {"id": "chatcmpl-syntax-retry", "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"edits": edits})}}]}

        with patch("rdplatform.development.model_transport.chat", return_value=response("log.count('\\n') + 1")) as chat:
            edits, receipt = propose(model, requirement, "b" * 40, {"receipt.py": source})
        body = chat.call_args.args[1]
        packet = json.loads(body["messages"][-1]["content"])
        self.assertNotIn("files", packet)
        self.assertEqual(packet["old_value"], "len(log.splitlines())")
        self.assertEqual(packet["syntax_failure"], requirement["repair"]["previous_check"]["diagnostic"])
        schema = body["response_format"]["json_schema"]["schema"]["properties"]["edits"]
        self.assertEqual(schema["maxItems"], 1)
        self.assertEqual(schema["items"]["properties"]["old"]["enum"], ["len(log.splitlines())"])
        self.assertEqual(receipt["patch_mode"], "syntax_value_retry")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "receipt.py").write_text(source)
            apply_edits(root, ("receipt.py",), edits)
            self.assertIn('"size": len(log), "output_lines": log.count(', (root / "receipt.py").read_text())
            self.assertIn('"status": True', (root / "receipt.py").read_text())
        for rejected in ("0, 'extra': 1", "log.count('\\n')", "log.count('\\n') + 1 # hide the next field"):
            with self.subTest(rejected=rejected), patch("rdplatform.development.model_transport.chat", return_value=response(rejected)):
                with self.assertRaises(RepairPatchError) as failure:
                    propose(model, requirement, "b" * 40, {"receipt.py": source})
            self.assertEqual(failure.exception.model_receipt["request"], "chatcmpl-syntax-retry")

        with patch("rdplatform.development.model_transport.chat", return_value=response("log.count('\\n') + 1")):
            _, literal_receipt = propose(model, requirement, "b" * 40, {"receipt.py": f"literal = {source!r}\n"})
        self.assertNotIn("patch_mode", literal_receipt)

        truncated = {"id": "chatcmpl-no-widen", "choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
        with patch("rdplatform.development.model_transport.chat", return_value=truncated) as chat:
            with self.assertRaises(RepairPatchError) as failure:
                Development(None, {})._local_repair_proposal(model, requirement, "b" * 40, {"receipt.py": source},
                    {"receipt.py": 'def receipt(log):\n    return {"size": len(log)}\n'}, lambda: None, nullcontext)
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(failure.exception.model_receipt["patch_mode"], "syntax_value_retry")

    def test_truncated_managed_repair_uses_one_bound_followup(self):
        model = {"model": "local", "provider": "local", "runtime": "managed-qwen",
                 "base_url": "http://127.0.0.1:8795/v1"}
        requirement = {"source": "Correct the value.", "repair": {"attempt": 2, "guidance": [],
                       "focus": "app.py value is incorrect",
                       "previous_check": {"error": "repository check failed", "output": "ValueError: invalid value"}}}
        truncated = {"id": "chatcmpl-truncated", "choices": [{"finish_reason": "length",
                     "message": {"content": '{"edits":['}}]}
        completed = {"id": "chatcmpl-recovered", "choices": [{"finish_reason": "stop",
                     "message": {"content": json.dumps({"edits": [{"region": 1, "replacement": "value = 3\n"}]})}}]}
        files = {"app.py": "value = 2\n"}
        original = {"app.py": "value = 1\n"}
        development = Development(None, {})
        for revoked, second in ((False, completed), (False, truncated), (True, completed)):
            sent = []

            @contextmanager
            def authorize():
                if revoked:
                    raise PlatformError("revoked", 403)
                yield

            def chat(selected, body, *, authorize, timeout):
                self.assertEqual(selected, model)
                with authorize() if authorize is not None else nullcontext():
                    sent.append(body)
                return truncated if len(sent) == 1 else second

            with self.subTest(revoked=revoked, truncated_again=second is truncated):
                with patch("rdplatform.development.model_transport.chat", side_effect=chat):
                    execute = lambda: development._local_repair_proposal(
                        model, requirement, "b" * 40, files, original, lambda: None, authorize)
                    if revoked:
                        with self.assertRaisesRegex(PlatformError, "revoked"):
                            execute()
                        self.assertEqual(len(sent), 1)
                        continue
                    if second is truncated:
                        with self.assertRaises(RepairPatchError) as failure:
                            execute()
                        self.assertEqual(failure.exception.model_receipt["truncated_request"], "chatcmpl-truncated")
                    else:
                        proposal, receipt = execute()
                        self.assertEqual(proposal["edits"], [{"path": "app.py", "old": files["app.py"], "new": "value = 3\n"}])
                        self.assertEqual(receipt["truncated_request"], "chatcmpl-truncated")
                        self.assertEqual(receipt["request"], "chatcmpl-recovered")
                    self.assertEqual(len(sent), 2)
                    payload = json.loads(sent[1]["messages"][-1]["content"])
                    self.assertNotIn("files", payload)
                    self.assertEqual(payload["previous_check"]["output"], "ValueError: invalid value")
                    self.assertEqual(payload["regions"], [{"id": 1, "path": "app.py",
                                                          "original": original["app.py"], "current": files["app.py"]}])
                    self.assertLess(sent[1]["max_tokens"], sent[0]["max_tokens"])

    def test_compact_recipe_preserves_precheck_and_original_truncation_receipt(self):
        development = Development(None, {})
        model = {"model": "local", "provider": "local", "runtime": "managed-qwen",
                 "base_url": "http://127.0.0.1:8795/v1"}
        requirement = {"source": "Add tail_count.", "repair": {"attempt": 2, "guidance": [],
            "focus": "app.py tail_count: expected 1, got None. Set count = len(values); use count if count else 0.",
            "previous_check": {"error": "repository check failed", "output": "NameError: name 'count' is not defined"}}}
        original = {"app.py": "def f(values):\n    return {'count': len(values)}\n"}
        files = {"app.py": "def f(values):\n    return {'count': len(values) + 1}\n"}
        truncated = {"id": "chatcmpl-original", "usage": {"completion_tokens": 2400}, "choices": [
            {"finish_reason": "length", "message": {"content": '{"edits":['}}]}
        completed = {"id": "chatcmpl-followup", "choices": [{"finish_reason": "stop", "message": {"content":
            json.dumps({"setup": "count = len(values)", "value": "count if count else 0"})}}]}

        def execute():
            return development._local_repair_proposal(model, requirement, "b" * 40, files, original,
                                                       lambda: None, nullcontext)

        with patch("rdplatform.development.model_transport.chat", side_effect=[truncated, completed]) as chat:
            proposal, receipt = execute()
        self.assertIn("\"tail_count\": count if count else 0", proposal["edits"][0]["new"])
        packet = json.loads(chat.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(packet["failed_repository_check"], requirement["repair"]["previous_check"])
        self.assertEqual(receipt["patch_mode"], "compact_recipe")
        self.assertEqual(receipt["truncation"]["request"], "chatcmpl-original")
        self.assertEqual(receipt["truncation"]["finish_reason"], "length")
        self.assertEqual(receipt["truncation"]["output_tokens"], 2400)

        for unavailable in (OSError("connection reset"), model_transport.ModelHTTPError(503)):
            with self.subTest(unavailable=type(unavailable).__name__):
                with patch("rdplatform.development.model_transport.chat", side_effect=[truncated, unavailable]) as chat:
                    with self.assertRaises(PlatformError) as failure:
                        execute()
                self.assertNotIsInstance(failure.exception, RepairPatchError)
                self.assertEqual(failure.exception.model_receipt["truncation"], receipt["truncation"])
                self.assertEqual(chat.call_count, 2)


class DevelopmentWorkflowTests(unittest.TestCase):
    def setUp(self):
        import sys

        from rdplatform.domain import Actor
        from rdplatform.git_workspace import GitWorkspace
        from rdplatform.platform import Platform
        from rdplatform.tracked import RepoBinding

        self.git = GitWorkspace.git
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "--initial-branch=main")
        (self.repo / "app.py").write_text("print('old')\n")
        (self.repo / "check.py").write_text(
            "import pathlib, subprocess, sys\n"
            "assert 'print(\\'new\\')' in pathlib.Path('app.py').read_text()\n"
            "assert subprocess.check_output([sys.executable, 'app.py'], text=True).strip() == 'new'\n"
            "print('sandbox candidate checked')\n"
        )
        self.git(self.repo, "add", "app.py", "check.py")
        self.git(self.repo, "commit", "-m", "Fixture baseline")
        self.base = self.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.actor = Actor("Owner", "engineering", "owner")
        self.calls = []
        self.model = {"id": "fixture-codex", "label": "已登记的模型", "model": "fixture",
                      "provider": "local", "base_url": "http://127.0.0.1:12345/v1", "workspaces": ["engineering"]}
        bindings = {("engineering", "local"): RepoBinding(self.repo, (sys.executable, "-B", "check.py"))}
        self.platform = Platform(root / "state", tracked_repos=bindings, development_proposal=self.propose)
        self.platform.models[self.model["id"]] = self.model
        project = self.action("create_project", name="AI 研发平台", mode="existing", repos="local")
        req = self.action("create_requirement", project=project["id"], title="New output", source="# 验收\n输出 new")
        self.action("confirm", requirement=req["id"], version=1)
        self.run = self.action("start_delivery", requirement=req["id"], version=1)["key"]
        for employee in self.action("configure_employees"):
            environments = {"test": ["test"]} if employee["role"] == "测试" else {}
            writable = ["local"] if employee["role"] == "业务系统开发" else []
            self.action("set_access_grant", project=project["id"], kind="employee",
                        subject=access.employee_id(employee), repos=["local"], write_repos=writable,
                        environments=environments)

    def propose(self, model, requirement, base, files):
        self.calls.append((model["id"], requirement, base, files))
        return {"edits": [{"path": "app.py", "old": "print('old')", "new": "print('new')"}]}, {"request": "fake-model-job"}

    def action(self, action, **payload):
        return self.platform.apply(self.actor, action, payload)

    def test_model_scope_is_required_and_enforced(self):
        from unittest.mock import patch

        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            with self.assertRaises(PlatformError):
                self.action("start_workflow", run=self.run, development_model="unknown", source_paths="app.py")
            with self.assertRaises(PlatformError):
                self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="../app.py")
            self.assertFalse(self.calls)

    def test_development_creates_an_isolated_candidate_then_test_role_verifies_it(self):
        import sys
        from unittest.mock import patch

        if sys.platform != "darwin":
            self.skipTest("local model check isolation is provided by macOS")
        with patch("rdplatform.development.codex_executable", return_value="/fake/codex"):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            with self.assertRaisesRegex(PlatformError, "自动登记"):
                self.action("tracked_commit", run=self.run, repo="local", commit=self.base)
            for _ in range(12):
                if not self.platform.dispatch.tick():
                    break
        run = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(run["workflow"]["status"], "completed", run["workflow"]["stages"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][2:], (self.base, {"app.py": "print('old')\n"}))
        commit = run["tasks"][0]["change"]["commit"]
        receipt = run["workflow"]["stages"][1]["receipt"]
        self.assertEqual(receipt["request"], "fake-model-job")
        self.assertEqual(receipt["check"]["returncode"], 0)
        self.assertEqual(receipt["commit"], commit)
        self.assertIn("sandbox candidate checked", run["validation"][0]["output"])
        self.assertEqual(run["validation"][0]["commit"], commit)
        trace = run["trace"]
        self.assertEqual(trace["counts"], {"operation": 1, "feedback": 0, "model": 1, "check": 1})
        model_event = next(event for event in trace["events"] if event["kind"] == "model")
        self.assertEqual((model_event["request"], model_event["repo"], model_event["commit"]), ("fake-model-job", "local", commit))
        self.assertFalse(any("output" in event or "source" in event for event in trace["events"]))
        self.assertEqual(run["handoffs"][-1]["snapshot"]["development"]["commit"], commit)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.base)
        ref = run["tasks"][0]["change"]["candidate_ref"]
        self.assertEqual(self.git(self.repo, "rev-parse", ref).stdout.strip(), commit)

    def test_delivery_trace_keeps_request_id_for_a_rejected_patch(self):
        import sys

        if sys.platform != "darwin":
            self.skipTest("local model check isolation is provided by macOS")
        proposal = {"edits": [{"path": "app.py", "old": "missing exact source", "new": "print('new')"}]}
        with patch.object(self.platform.development, "propose", return_value=(proposal, {"request": "rejected-patch"})):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            for _ in range(12):
                if not self.platform.dispatch.tick():
                    break
        run = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(run["workflow"]["status"], "blocked")
        event = next(row for row in run["trace"]["events"] if row["kind"] == "model")
        self.assertEqual((event["request"], event["outcome"], event["commit"]), ("rejected-patch", "rejected", None))

    def test_failed_repository_precheck_is_eligible_evidence_for_context_feedback(self):
        import sys

        if sys.platform != "darwin":
            self.skipTest("local model check isolation is provided by macOS")
        proposal = {"edits": [{"path": "app.py", "old": "print('old')", "new": "print('wrong')"}]}
        with patch.object(self.platform.development, "propose", return_value=(proposal, {"request": "failed-precheck"})):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            for _ in range(12):
                if not self.platform.dispatch.tick():
                    break
        run = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(run["workflow"]["status"], "blocked")
        event = next(row for row in run["trace"]["events"] if row["kind"] == "model")
        self.assertEqual((event["request"], event["outcome"], event["commit"]), ("failed-precheck", "check_failed", None))
        self.assertEqual(run["friction"]["counts"]["pending"], 0)
        self.action("record_delivery_feedback", run=self.run, category="context", reference=event["id"],
                    note="说明候选必须输出已确认的 new", submission="88a085f8-8b65-49d4-90ab-a5d70d509d62")
        board = self.platform.view(self.actor)["runs"][self.run]["friction"]
        self.assertEqual(board["counts"]["pending"], 1)
        self.assertEqual(board["candidates"][0]["reference"]["id"], event["id"])

    @contextmanager
    def precheck_workflow(self, outputs, *, fail_independent_test=False, mismatched_input=False,
                          failure_output="AssertionError: expected new\n", captured_feedback=None):
        self.model.update(runtime="managed-qwen", runtime_dir="/private/tmp/fixture-qwen")
        proposals = iter(enumerate(outputs, 1))
        checks_on_new = 0

        def propose_retry(_model, requirement, _base, files):
            number, output = next(proposals)
            receipt = {"request": f"precheck-{number}"}
            if feedback := requirement.get("precheck_feedback"):
                if captured_feedback is not None:
                    captured_feedback.append(feedback)
                receipt["precheck_input"] = {key: feedback[key] for key in ("request", "suite", "check_sha256", "draft_commit")}
                if mismatched_input:
                    receipt["precheck_input"]["check_sha256"] = "f" * 64
            return {"edits": [{"path": "app.py", "old": files["app.py"].rstrip(), "new": f"print({output!r})"}]}, receipt

        def check_snapshot(_binding, target, _locks, **_options):
            nonlocal checks_on_new
            if (target / "app.py").read_text() != "print('new')\n":
                return 1, failure_output, 1
            checks_on_new += 1
            if checks_on_new > 1 and fail_independent_test:
                return 1, "AssertionError: independent check failed\n", 1
            return 0, "OK\n", 1

        with patch("rdplatform.development.isolation_available", return_value=True), \
             patch.object(self.platform.development, "propose", side_effect=propose_retry), \
             patch.object(self.platform.tracked, "check_snapshot", side_effect=check_snapshot):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            while self.platform.dispatch.tick():
                pass
            yield

    def precheck_events(self):
        run = self.platform.view(self.actor)["runs"][self.run]
        return {event["evidence"]["request"]: event for child in run["improvement"]["children"]
                for event in child["events"] if event["source"] == "local_model_precheck"}

    def test_retained_precheck_retry_carries_case_context_from_its_original_receipt(self):
        output = ("FAIL: test_cli (LocalTests)\n"
                  "AssertionError: 2 != 0 : usage: app.py [-h]\n"
                  "app.py: error: expected a text input\nfull check data stays in its receipt\n")
        captured = []
        with self.precheck_workflow(("bad", "new"), failure_output=output, captured_feedback=captured):
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="precheck-1")
            while self.platform.dispatch.tick():
                pass

        feedback, = captured
        self.assertEqual(feedback["case_details"], [{"case": "test_cli", "assertion": "2 != 0",
                                                    "program_error": "expected a text input", "program": "app.py"}])
        self.assertNotIn("full check data", str(feedback))
        verified = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(verified["status"], "tracked_verified")
        self.assertEqual(self.precheck_events()["precheck-1"]["state"], "done")

    def test_ordinary_successful_retry_does_not_close_previous_precheck_diagnosis(self):
        with self.precheck_workflow(("bad", "new")):
            self.action("retry_workflow", run=self.run)
            while self.platform.dispatch.tick():
                pass

        self.assertEqual(self.platform.view(self.actor)["runs"][self.run]["status"], "tracked_verified")
        self.assertEqual(self.precheck_events()["precheck-1"]["state"], "open")

    def test_passing_retry_precheck_leaves_diagnosis_open_when_independent_test_fails(self):
        with self.precheck_workflow(("bad", "new"), fail_independent_test=True):
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="precheck-1")
            while self.platform.dispatch.tick():
                pass

        run = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(run["workflow"]["stages"][1]["receipt"]["check"]["returncode"], 0)
        self.assertEqual(run["validation"][0]["returncode"], 1)
        self.assertEqual(self.precheck_events()["precheck-1"]["state"], "open")

    def test_verified_retry_resolves_only_its_precheck_source_and_is_idempotent(self):
        dispatch = self.platform.dispatch
        with self.precheck_workflow(("first-failure", "second-failure", "new")):
            self.action("retry_workflow", run=self.run)
            while dispatch.tick():
                pass
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="precheck-2")
            self.assertTrue(dispatch.tick())
            self.assertEqual({key: row["state"] for key, row in self.precheck_events().items()},
                             {"precheck-1": "open", "precheck-2": "open"})
            self.assertTrue(dispatch.tick())  # Review of the registered candidate.
            changed, job = dispatch.advance()
            self.assertTrue(changed)
            self.assertEqual(job.stage, "test")
            result = dispatch._execute_job(job, ())
            self.assertTrue(dispatch.finish(job, result))
            events = self.precheck_events()
            self.assertFalse(dispatch.finish(job, result))
            self.assertEqual(self.precheck_events(), events)

        self.assertEqual(events["precheck-1"]["state"], "open")
        recovered = events["precheck-2"]
        self.assertEqual(recovered["state"], "done")
        run = self.platform.view(self.actor)["runs"][self.run]
        trace = next(row for row in run["trace"]["events"] if row.get("stage") == "test" and row.get("passed") is True)
        self.assertEqual(recovered["resolved_by"]["trace"], trace["id"])
        self.assertEqual(recovered["resolved_by"]["commits"], {"local": run["tasks"][0]["change"]["commit"]})

    def test_authenticated_retry_with_mismatched_source_proof_cannot_close_diagnosis(self):
        with self.precheck_workflow(("bad", "new"), mismatched_input=True):
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="precheck-1")
            while self.platform.dispatch.tick():
                pass

        self.assertEqual(self.platform.view(self.actor)["runs"][self.run]["status"], "tracked_verified")
        self.assertEqual(self.precheck_events()["precheck-1"]["state"], "open")

    def test_acceptance_for_a_different_sha_leaves_original_precheck_open(self):
        dispatch = self.platform.dispatch
        with self.precheck_workflow(("bad", "new")):
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="precheck-1")
            self.assertTrue(dispatch.tick())
            self.assertTrue(dispatch.tick())
            _, job = dispatch.advance()
            result = dispatch._execute_job(job, ())
            self.assertNotEqual(result[0]["commit"], self.base)
            result[0]["commit"] = self.base
            self.assertTrue(dispatch.finish(job, result))

        self.assertEqual(self.precheck_events()["precheck-1"]["state"], "open")

    def test_managed_retry_uses_its_previous_precheck_and_original_baseline(self):
        import sys

        if sys.platform != "darwin":
            self.skipTest("local model check isolation is provided by macOS")
        self.model.update(runtime="managed-qwen", runtime_dir="/private/tmp/fixture-qwen")
        captured = []

        def propose_retry(model, requirement, base, files):
            captured.append((requirement, base, files))
            old, change = ("wrong", "new") if requirement.get("precheck_feedback") else ("old", "wrong")
            return {"edits": [{"path": "app.py", "old": f"print('{old}')", "new": f"print('{change}')"}]}, {
                "request": f"job-{len(captured)}"}

        with patch.object(self.platform.development, "propose", side_effect=propose_retry):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            while self.platform.dispatch.tick():
                pass
            failed = self.platform.view(self.actor)["runs"][self.run]
            self.assertTrue(failed["workflow"]["stages"][1]["precheck_retry_available"])
            self.assertNotIn("precheck_failure", failed["workflow"]["stages"][1])
            self.assertNotIn("precheck_failure", failed["workflow"]["stages"][1]["receipt"])
            with self.assertRaises(PlatformError):
                self.action("retry_workflow", run=self.run, use_precheck_feedback=True,
                            precheck_request="job-1", development_model=self.model["id"], source_paths="app.py")
            with self.assertRaisesRegex(PlatformError, "回执已更新"):
                self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="stale")
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="job-1")
            while self.platform.dispatch.tick():
                pass
        passed = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(passed["workflow"]["status"], "completed")
        self.assertIsNone(captured[0][0].get("precheck_feedback"))
        self.assertEqual(captured[0][1], captured[1][1])
        self.assertEqual(captured[1][2], {"app.py": "print('wrong')\n"})
        evidence = captured[1][0]["precheck_feedback"]
        self.assertEqual(evidence["request"], "job-1")
        self.assertEqual(evidence["diagnostic"]["kind"], "AssertionError")
        self.assertEqual(evidence["draft"], [{"path": "app.py", "replacement": "print('wrong')"}])
        self.assertEqual(self.git(self.repo, "rev-parse", evidence["draft_commit"] + "^").stdout.strip(), self.base)
        self.assertEqual(self.git(self.repo, "rev-parse", passed["tasks"][0]["change"]["commit"] + "^").stdout.strip(), self.base)

    def test_precheck_retry_cannot_register_a_candidate_after_requester_revocation(self):
        import sys

        if sys.platform != "darwin":
            self.skipTest("local model check isolation is provided by macOS")
        self.model.update(runtime="managed-qwen", runtime_dir="/private/tmp/fixture-qwen")
        successor = Actor("Other owner", self.actor.workspace, "owner", "second-owner")
        maintenance.register_bootstrap(self.platform.store, {"owner-test": self.actor, "other-test": successor})

        def propose_retry(model, requirement, base, files):
            if requirement.get("precheck_feedback"):
                self.platform.apply(successor, "set_member_status", {"member": self.actor.identity, "status": "disabled"})
                old, change = "wrong", "new"
            else:
                old, change = "old", "wrong"
            return {"edits": [{"path": "app.py", "old": f"print('{old}')", "new": f"print('{change}')"}]}, {
                "request": f"job-{old}"}

        with patch.object(self.platform.development, "propose", side_effect=propose_retry):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            while self.platform.dispatch.tick():
                pass
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="job-old")
            while self.platform.dispatch.tick():
                pass
        result = self.platform.view(successor)["runs"][self.run]
        self.assertEqual(result["workflow"]["status"], "blocked")
        self.assertIn("发起人授权已变化", result["workflow"]["stages"][1]["detail"])
        self.assertIsNone(result["tasks"][0]["change"])
        self.assertEqual(self.git(self.repo, "for-each-ref", "refs/ai-rd/").stdout, "")

    def test_precheck_retry_that_reverts_the_draft_keeps_rejected_model_evidence(self):
        import sys

        if sys.platform != "darwin":
            self.skipTest("local model check isolation is provided by macOS")
        self.model.update(runtime="managed-qwen", runtime_dir="/private/tmp/fixture-qwen")
        first = {"edits": [{"path": "app.py", "old": "print('old')", "new": "print('wrong')"}]}
        second = {"edits": [{"path": "app.py", "old": "print('wrong')", "new": "print('old')"}]}

        def propose_retry(model, requirement, base, files):
            if not (feedback := requirement.get("precheck_feedback")):
                return first, {"request": "job-initial"}
            return second, {"request": "job-reverted", "precheck_input": {
                key: feedback[key] for key in ("request", "suite", "check_sha256", "draft_commit")}}

        with patch.object(self.platform.development, "propose", side_effect=propose_retry):
            self.action("start_workflow", run=self.run, development_model=self.model["id"], source_paths="app.py")
            while self.platform.dispatch.tick():
                pass
            self.action("retry_workflow", run=self.run, use_precheck_feedback=True, precheck_request="job-initial")
            while self.platform.dispatch.tick():
                pass
        result = self.platform.view(self.actor)["runs"][self.run]
        self.assertEqual(result["workflow"]["status"], "blocked")
        failed = next(event for event in result["trace"]["events"] if event.get("request") == "job-reverted")
        self.assertEqual(failed["outcome"], "rejected")
        self.assertEqual(failed["precheck_input"]["request"], "job-initial")
        self.assertIsNone(failed["commit"])
