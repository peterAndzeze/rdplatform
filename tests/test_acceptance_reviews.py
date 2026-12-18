"""Exercise the same actions exposed to team editors and reviewers, with no external model."""
import json
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rdplatform import business_gates, maintenance, models
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.acceptance_scenarios import FREIGHT
from tests.workspace_cleanup import cleanup_workspace


class AcceptanceReviewTests(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(cleanup_workspace, d)
        self.owner = Actor("项目负责人", "demo", "owner", "lead")
        self.editor = Actor("产品经理", "demo", "editor", "author")
        self.viewer = Actor("评审观察员", "demo", "viewer", "guest")
        self.app = Platform(d.name, tracked_repos={})
        maintenance.register_bootstrap(self.app.store, (self.owner, self.editor, self.viewer))
        self.app.models = {"local-qwen": dict(
            id="local-qwen", label="local", model=models.QWEN_MODEL, provider="local",
            base_url="http://127.0.0.1:8795/v1", workspaces=["demo"], runtime="managed-qwen", runtime_dir=d.name)}
        self.repos = ["freight", "packing"]
        self.project = self.op("create_project", name="物流", repos=",".join(self.repos), mode="new")["id"]
        self.req = self.op("create_requirement", title="电商包裹运费", source=FREIGHT, project=self.project)["id"]
        self.base = dict(requirement=self.req, version=1)
        self.grant(self.editor)
        self.grant(self.viewer)
        self.op("confirm", **self.base)
        mock = patch("rdplatform.model_transport.chat", side_effect=self.answer)
        self.model = mock.start()
        self.addCleanup(mock.stop)

    def grant(self, actor, repos=None, test=True):
        self.op("set_access_grant", project=self.project, kind="member", subject=actor.identity,
                repos=self.repos if repos is None else repos, environments={"test": ["read"]} if test else {})

    def op(self, action, actor=None, **payload):
        return self.app.apply(actor or self.owner, action, payload)

    def answer(self, model, data, *, authorize, timeout):
        self.assertEqual(model["id"], "local-qwen")
        with authorize():
            cases = [dict(id=f"AC-0{i}", repo=repo, function=func, args=json.dumps([arg]), expected=str(value))
                     for i, (repo, func, arg, value) in enumerate([
                         ("freight", "shipping_fee", 99, 0), ("freight", "shipping_fee", 98, 8),
                         ("packing", "box_count", 7, 2), ("packing", "box_count", 6, 1)], 1)]
        return dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(dict(cases=cases))))],
                    usage=dict(prompt_tokens=500, completion_tokens=80, total_tokens=580))

    def revision(self, actor=None):
        return self.app.view(actor or self.owner)["requirements"][self.req]["revisions"][-1]

    def plan(self):
        return self.op("generate_acceptance_cases", self.editor, **self.base)

    def review(self, plan, actor=None, **change):
        payload = dict(self.base, token=plan["token"], decision="approve", note="已逐条复核", cases=plan["cases"])
        return self.op("review_acceptance_cases", actor, **{**payload, **change})

    def test_no_review_no_run_and_approved_plan_is_frozen(self):
        self.assertEqual(self.revision()["acceptance_review"]["status"], "ready")
        with self.assertRaises(PlatformError):
            self.op("start_delivery", **self.base)
        proposal = self.plan()
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(len(proposal["cases"]), 4)
        self.assertFalse(proposal["can_review"])
        self.assertTrue(self.revision()["acceptance_review"]["can_review"])
        with self.assertRaises(PlatformError):
            self.op("start_delivery", **self.base)
        with self.assertRaises(PlatformError):
            self.review(proposal, self.editor)
        approved = self.review(proposal)
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(self.revision()["business_plan"]["profile"], "reviewed-examples/v1")
        run = self.op("start_delivery", **self.base)
        self.assertNotIn("business_policy", run)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
        stored = state["runs"][run["key"]]
        self.assertTrue(business_gates.valid_policy(state, stored))
        self.assertEqual(stored["business_policy"]["plan"]["cases"], approved["cases"])
        self.assertFalse(business_gates.passed(stored))
        stored["business_policy"]["plan"]["cases"][0]["expected"] = False
        self.assertFalse(business_gates.valid_policy(state, stored))
        with self.assertRaises(PlatformError):
            self.plan()

    def test_rejection_edit_and_stale_review(self):
        first = self.plan()
        self.assertEqual(self.review(first, decision="reject", note="核对金额单位")["status"], "rejected")
        with self.assertRaises(PlatformError):
            self.op("start_delivery", **self.base)
        nxt = self.plan()
        self.assertNotEqual(first["token"], nxt["token"])
        with self.assertRaises(PlatformError):
            self.review(first)
        for key, val in [("line", 100), ("label", "other"), ("repo", "private"), ("function", "__init__")]:
            rows = deepcopy(nxt["cases"])
            rows[0][key] = val
            with self.assertRaises(PlatformError):
                self.review(nxt, cases=rows)
        for cases in [[], nxt["cases"][:-1], nxt["cases"]*2]:
            with self.assertRaises(PlatformError):
                self.review(nxt, cases=cases)
        approved = self.review(nxt, cases=[dict(nxt["cases"][0], expected=9), *nxt["cases"][1:]])
        self.assertEqual(approved["cases"][0]["expected"], 9)
        with self.assertRaises(PlatformError):
            self.review(nxt)

    def test_no_unauthorized_reads_or_model_calls(self):
        with self.assertRaises(PlatformError):
            self.op("generate_acceptance_cases", self.viewer, **self.base)
        self.assertFalse(self.revision(self.viewer)["acceptance_review"]["can_generate"])
        self.grant(self.editor, repos=["packing"])
        with self.assertRaises(PlatformError):
            self.plan()
        self.model.assert_not_called()
        self.review(self.op("generate_acceptance_cases", **self.base))
        for repos, test in [(["packing"], True), (self.repos, False)]:
            self.grant(self.editor, repos=repos, test=test)
            self.assertNotIn("acceptance_review", self.revision(self.editor))
            self.assertNotIn("business_plan", self.revision(self.editor))

    def test_revocation_and_regrant_in_flight_ignore_output(self):
        def interrupted(*args, **kwargs):
            response = self.answer(*args, **kwargs)
            self.op("revoke_access_grant", project=self.project, kind="member", subject=self.editor.identity)
            self.grant(self.editor)
            return response
        self.model.side_effect = interrupted
        with self.assertRaises(PlatformError):
            self.plan()
        self.assertNotIn(self.revision()["acceptance_review"]["status"], ("approved", "pending"))
        with self.assertRaises(PlatformError):
            self.op("start_delivery", **self.base)

    def test_no_cloud_fallback_or_shared_plan_across_versions(self):
        self.app.models["local-qwen"]["base_url"] = "https://unavailable.invalid/v1"
        with self.assertRaises(PlatformError):
            self.plan()
        self.model.assert_not_called()
        self.app.models["local-qwen"]["base_url"] = "http://127.0.0.1:8795/v1"
        current = self.plan()
        self.op("revise", requirement=self.req, source=FREIGHT.replace("98 元", "88 元"))
        self.op("confirm", requirement=self.req, version=2)
        with self.assertRaises(PlatformError):
            self.review(current)
        self.assertEqual(self.revision()["acceptance_review"]["status"], "ready")
        self.assertNotIn("business_plan", self.revision())

    def test_declared_section_without_valid_criteria_is_not_an_opt_out(self):
        for source in ["验收标准：\n> 旧用例，待更新", "## 验收条件\nAC-02 一\nAC-02 二"]:
            req = self.op("create_requirement", title="待补充", project=self.project, source=source)
            base = dict(requirement=req["id"], version=1)
            self.op("confirm", **base)
            with self.assertRaises(PlatformError) as error:
                self.op("start_delivery", **base)
            self.assertEqual(error.exception.status, 409)
        self.model.assert_not_called()

    def test_no_cloud_for_approved_auto_development(self):
        self.review(self.plan())
        run = self.op("start_delivery", **self.base)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            with patch.object(self.app.development, "configure", return_value={"model": {"id": "remote"}}):
                with self.assertRaises(PlatformError) as exc:
                    self.app._development_options(db, state, state["runs"][run["key"]], {}, self.owner)
                self.assertEqual(exc.exception.status, 403)

    def test_pending_cannot_be_overwritten_or_rejected_without_note(self):
        draft = self.plan()
        with self.assertRaises(PlatformError):
            self.plan()
        with self.assertRaises(PlatformError):
            self.review(draft, decision="reject", note=" ")
        self.assertEqual(draft["token"], self.revision()["acceptance_review"]["token"])
        self.model.assert_called_once()


class DocumentAcceptanceTests(TestCase):
    def test_native_document_transfer_through_design_and_review(self):
        from tests.test_document_decisions import DocumentDecisionTests
        fixture = DocumentDecisionTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.check()
        fixture.act("confirm", **fixture.base, check_revision=1)
        sheet = fixture.act("preview_requirement_design", **fixture.req)
        for row in sheet["items"]:
            sheet = fixture.act("review_requirement_item", **fixture.req, item=row["id"], decision="adopted",
                                repos=row["proposed_repos"] or ["billing"], expected_revision=sheet["revision"])
        plan = fixture.act("save_requirement_design", **fixture.req, expected_revision=sheet["revision"],
                           dependencies="messages:billing", compatibility="兼容旧消息", release="走外部流水线")
        fixture.act("approve_requirement_design", **fixture.req, expected_revision=plan["revision"],
                    plan_sha256=plan["plan"]["sha256"])
        app = fixture.platform
        app.models = {"local-qwen": dict(
            id="local-qwen", label="local", model=models.QWEN_MODEL, provider="local",
            base_url="http://127.0.0.1:8795/v1", workspaces=[fixture.author.workspace],
            runtime="managed-qwen", runtime_dir="/tmp/fixture")}
        examples = [dict(id="AC-07", repo="billing", function="issued", args="[20]", expected="true")]
        reply = dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(dict(cases=examples))))])
        with patch("rdplatform.model_transport.chat", return_value=reply):
            draft = fixture.act("generate_acceptance_cases", **fixture.req)
        self.assertEqual(draft["cases"][0]["line"], 4)
        self.assertEqual(draft["criteria"][0]["text"], "账单生成成功。")
        with self.assertRaisesRegex(PlatformError, "复核"):
            fixture.act("start_delivery", **fixture.req, design_sha256=plan["plan"]["sha256"])
        approved = fixture.act("review_acceptance_cases", **fixture.req, token=draft["token"], decision="approve")
        run = fixture.act("start_delivery", **fixture.req, design_sha256=plan["plan"]["sha256"])
        with app.store.transaction(write=False) as db:
            state = app.store.load(db, fixture.author.workspace)
        saved = state["runs"][run["key"]]
        self.assertEqual(saved["business_policy"]["plan"]["review_sha256"], approved["token"])
        self.assertTrue(business_gates.valid_policy(state, saved))
        state["document_links"]["{requirement}/{version}".format(**fixture.req)]["digest"] = "changed"
        self.assertFalse(business_gates.valid_policy(state, saved))
