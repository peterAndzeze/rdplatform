"""The approved fault matrix must not be bypassed by manual or partial delivery."""
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rdplatform import business_gates as gates, maintenance, models
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.transaction_scenario import SOURCE
from tests.workspace_cleanup import cleanup_workspace


class TransactionGateTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(cleanup_workspace, tmp)
        self.actor = Actor("复核", "lab", "owner", "reviewer")
        self.app = Platform(tmp.name, tracked_repos={})
        maintenance.register_bootstrap(self.app.store, [self.actor])
        self.app.models = {"local-qwen": dict(id="local-qwen", label="Qwen", model=models.QWEN_MODEL,
            provider="local", base_url="http://127.0.0.1:8795/v1", workspaces=["lab"],
            runtime="managed-qwen", runtime_dir=tmp.name)}
        self.repos = ["refund", "stock", "coupon"]
        self.project = self.act("create_project", name="门店", repos=",".join(self.repos), mode="new")["id"]
        self.source = SOURCE
        self.req = self.act("create_requirement", title="门店订单部分取消", source=self.source,
                            project=self.project)["id"]
        self.base = dict(requirement=self.req, version=1)
        self.act("confirm", **self.base)

    def act(self, action, **payload):
        return self.app.apply(self.actor, action, payload)

    def revision(self):
        return self.app.view(self.actor)["requirements"][self.req]["revisions"][0]

    def test_java_declaration_overrides_keyword_match_and_cannot_skip_review(self):
        self.assertNotIn("business_plan", self.revision())
        review = self.revision()["acceptance_review"]
        self.assertEqual(review["profile"], "java-transaction/v1")
        self.assertTrue(review["required"])
        with self.assertRaisesRegex(PlatformError, "复核"):
            self.act("start_delivery", **self.base)

    def test_starter_is_owned_by_the_managed_repository(self):
        for repo in self.repos:
            path = self.app.git.directory("lab", self.app.git.managed_key(self.project, repo))
            self.assertEqual(self.app.git.git(path, "show", "HEAD:Effect.java", check=False).returncode, 0)

    def draft(self):
        from tests.test_transaction_cases import RAW, reply
        with patch("rdplatform.model_transport.chat", return_value=reply(RAW)):
            return self.act("generate_acceptance_cases", **self.base)

    def approve(self, draft, **options):
        return self.act("review_acceptance_cases", **self.base, token=draft["token"], decision="approve", **options)

    def test_all_cases_locked_and_case_scope_checked_against_design(self):
        draft = self.draft()
        self.assertEqual(draft["status"], "pending")
        self.assertEqual(len(draft["cases"]), 12)
        for key, value in [("expected", 0), ("args", ["timeout_after", 1200]), ("repo", "coupon"),
                           ("id", "AC-01"), ("effect", "退款2")]:
            changed = deepcopy(draft["cases"])
            changed[0][key] = value
            with self.assertRaises(PlatformError):
                self.approve(draft, cases=changed)
        with self.assertRaises(PlatformError):
            self.approve(draft, cases=draft["cases"][:-1])
        self.approve(draft)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.actor.workspace)
        req = state["requirements"][self.req]
        with self.assertRaisesRegex(PlatformError, "仓库分工"):
            gates.require_approval(state, req, self.repos,
                                   {"clauses": [dict(start_line=1, end_line=30, repos=["refund"])]})
        run = self.act("start_delivery", **self.base)
        stored = self.app.view(self.actor)["runs"][run["key"]]
        self.assertEqual(stored["business_gate"]["profile"], draft["profile"])
        with self.assertRaises(PlatformError):
            self.act("start_workflow", run=run["key"])
        for path in ("service.py", "Effect.java\nrefund:service.py"):
            with self.assertRaises(PlatformError):
                self.act("start_workflow", run=run["key"], development_model="local-qwen",
                         source_paths="\n".join(r + ":" + path for r in self.repos))

    def test_reseal_cannot_override_approved_candidate(self):
        from rdplatform import acceptance_reviews as review
        self.approve(self.draft())
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.actor.workspace)
            row = state[review.LEDGER][self.req + "/1"]
            row["cases"] = row["cases"][:-1]
            row["token"] = review._seal(row)
            self.app.store.save(db, self.actor.workspace, state)
        with self.assertRaisesRegex(PlatformError, "复核"):
            self.act("start_delivery", **self.base)

    def test_mixed_transaction_ids_rejected_even_if_each_result_looks_successful(self):
        from uuid import uuid4
        from rdplatform import java_sandbox
        cases = self.draft()["cases"]
        ids = {f: str(uuid4()) for f in java_sandbox.FAULTS}
        rows = [{"repo": c["repo"], "evidence": {"operation_id": ids[c["fault"]]}} for c in cases]
        self.assertTrue(gates.same_transactions(cases, rows))
        rows[0]["evidence"]["operation_id"] = str(uuid4())
        self.assertFalse(gates.same_transactions(cases, rows))
        for c, row in zip(cases, rows):
            if c["fault"] == "timeout_before":
                row["evidence"]["operation_id"] = ids["timeout_after"]
        self.assertFalse(gates.same_transactions(cases, rows))
        self.assertFalse(gates.same_transactions(cases, rows[:-1]))

    def test_local_model_only_and_review_access_requires_test_permission(self):
        user = Actor("产品观察", "lab", "editor", "reader")
        maintenance.register_bootstrap(self.app.store, (self.actor, user))
        self.act("set_access_grant", project=self.project, kind="member", subject=user.identity,
                 repos=self.repos, environments={})
        with self.assertRaises(PlatformError) as denied:
            self.app.apply(user, "generate_acceptance_cases", self.base)
        self.assertEqual(denied.exception.status, 403)
        with patch("rdplatform.model_transport.chat") as chat:
            self.app.models["local-qwen"]["runtime"] = "remote"
            with self.assertRaises(PlatformError):
                self.act("generate_acceptance_cases", **self.base)
            chat.assert_not_called()
        self.assertEqual(self.revision()["acceptance_review"]["status"], "failed")
        self.assertNotIn("acceptance_review", self.app.view(user)["requirements"][self.req]["revisions"][0])
        with self.assertRaises(PlatformError):
            self.act("start_delivery", **self.base)
