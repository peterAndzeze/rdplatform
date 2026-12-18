"""Approval and file scope for Spring Boot projects registered as existing repositories."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rdplatform import business_gates, maintenance, spring_service
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.spring_project import project_bindings
from tests.spring_scenario import SOURCE
from tests.test_transaction_cases import MODEL, REPOS, reply


class ExistingSpringReview(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.owner = Actor("负责人", "lab", "owner", "reviewer")
        self.viewer = Actor("观察员", "lab", "viewer", "reader")
        self.app = Platform(root / "state", **project_bindings(root / "repos"))
        maintenance.register_bootstrap(self.app.store, (self.owner, self.viewer))
        self.app.models.clear()
        self.app.models["local-qwen"] = dict(MODEL, label="Qwen", workspaces=["lab"], runtime_dir=folder.name)
        self.project = self.act("create_project", name="门店", mode="existing", repos=",".join(REPOS))["id"]
        self.req = self.act("create_requirement", project=self.project, title="门店订单部分取消", source=SOURCE)["id"]
        self.base = dict(requirement=self.req, version=1)
        self.act("confirm", **self.base)

    def act(self, action, actor=None, **payload):
        return self.app.apply(actor or self.owner, action, payload)

    def revision(self, actor=None):
        return self.app.view(actor or self.owner)["requirements"][self.req]["revisions"][-1]

    def draft(self):
        from tests.test_spring_gate import sample

        with patch("rdplatform.model_transport.chat", return_value=reply(sample())):
            return self.act("generate_acceptance_cases", **self.base)

    def approve(self, draft, actor=None, **changes):
        payload = dict(self.base, token=draft["token"], decision="approve", cases=draft["cases"])
        return self.act("review_acceptance_cases", actor, **(payload | changes))

    def test_confirmed_existing_project_still_needs_approval(self):
        review = self.revision()["acceptance_review"]
        self.assertTrue(review["required"])
        self.assertEqual(review["profile"], "spring-mysql/v1")
        with self.assertRaisesRegex(PlatformError, "复核"):
            self.act("start_delivery", **self.base)
        draft = self.draft()
        self.assertEqual(draft["status"], "pending")
        self.assertEqual(len(draft["cases"]), 15)
        with self.assertRaisesRegex(PlatformError, "复核"):
            self.act("start_delivery", **self.base)
        approved = self.approve(draft)
        run = self.act("start_delivery", **self.base)
        with self.app.store.transaction(write=False) as db:
            persisted = self.app.store.load(db, "lab")
        stored = persisted["runs"][run["key"]]
        self.assertTrue(business_gates.valid_policy(persisted, stored))
        self.assertFalse(any(t.get("managed_repo") for t in stored["tasks"]))
        plan = stored["business_policy"]["plan"]
        self.assertEqual(plan["review_sha256"], approved["token"])
        self.assertEqual(plan["cases"], draft["cases"])
        self.assertEqual(plan["profile"], "spring-mysql/v1")
        plan["profile"] = "java-transaction/v1"
        self.assertFalse(business_gates.valid_policy(persisted, stored))

    def test_cannot_remove_restart_or_substitute_legacy_java_review(self):
        draft = self.draft()
        cases = draft["cases"]
        changed = deepcopy(cases)
        changed[-1]["expected"] += 1
        for override in (dict(cases=cases[:-1]), dict(cases=changed), dict(profile="java-transaction/v1"),
                         dict(cases=[c for c in cases if c["fault"] != "restart"])):
            with self.assertRaises(PlatformError):
                self.approve(draft, **override)
            self.assertEqual(self.revision()["acceptance_review"]["token"], draft["token"])
        self.assertNotIn("business_plan", self.revision())

    def test_mixed_java_and_spring_markers_cannot_select_the_smaller_matrix(self):
        req = self.act("create_requirement", project=self.project, title="重复验收声明",
                       source="## Java 事务验收\n" + SOURCE)["id"]
        scope = dict(requirement=req, version=1)
        self.act("confirm", **scope)
        with patch("rdplatform.model_transport.chat") as model:
            with self.assertRaises(PlatformError):
                self.act("generate_acceptance_cases", **scope)
            model.assert_not_called()
        with self.assertRaises(PlatformError):
            self.act("start_delivery", **scope)

    def test_missing_test_access_hides_cases_and_viewers_cannot_launch_or_approve(self):
        viewer = dict(project=self.project, kind="member", subject=self.viewer.identity, repos=REPOS)
        self.act("set_access_grant", **viewer, environments={})
        draft = self.draft()
        self.assertNotIn("acceptance_review", self.revision(self.viewer))
        self.act("set_access_grant", **viewer, environments={"test": ["read"]})
        view = self.revision(self.viewer)["acceptance_review"]
        self.assertFalse(view["can_review"] or view["can_generate"])
        with self.assertRaises(PlatformError) as denied:
            self.approve(draft, self.viewer)
        self.assertEqual(denied.exception.status, 403)
        self.approve(draft)
        self.act("set_access_grant", **viewer, environments={})
        self.assertNotIn("business_plan", self.revision(self.viewer))
        with self.assertRaises(PlatformError) as denied:
            self.act("start_delivery", self.viewer, **self.base)
        self.assertEqual(denied.exception.status, 403)

    def test_approved_design_must_assign_the_business_line_to_the_correct_repo(self):
        sheet = self.act("preview_requirement_design", **self.base)
        for item in sheet["items"]:
            # Keep all repositories in the plan, but assign just the refund line to stock.
            assigned = ["stock"] if "AC-01" in item["text"] else REPOS
            sheet = self.act("review_requirement_item", **self.base, item=item["id"], decision="adopted",
                             repos=assigned, expected_revision=sheet["revision"])
        design = self.act("save_requirement_design", **self.base, expected_revision=sheet["revision"],
                          dependencies="stock:refund\ncoupon:refund", compatibility="保留原订单", release="人工确认")
        digest = design["plan"]["sha256"]
        self.act("approve_requirement_design", **self.base, expected_revision=design["revision"], plan_sha256=digest)
        self.approve(self.draft())
        with self.assertRaisesRegex(PlatformError, "仓库分工"):
            self.act("start_delivery", **self.base, design_sha256=digest)

    @patch("rdplatform.spring_sandbox.available", return_value=True)
    @patch("rdplatform.development.isolation_available", return_value=True)
    def test_approval_does_not_allow_legacy_entrypoints_or_extra_files(self, _isolation, _available):
        self.approve(self.draft())
        run = self.act("start_delivery", **self.base)
        paths = "\n".join(f"{repo}:{spring_service.PATH}" for repo in REPOS)
        for bad in (paths.replace(spring_service.PATH, "Effect.java"), paths + "\nrefund:pom.xml",
                    paths + "\nstock:check_api.py", paths + "\nrefund:check_compatibility.py"):
            with self.assertRaises(PlatformError):
                self.act("start_workflow", run=run["key"], development_model="local-qwen", source_paths=bad)
        self.assertFalse(self.app.view(self.owner)["runs"][run["key"]].get("workflow"))
        self.act("start_workflow", run=run["key"], development_model="local-qwen", source_paths=paths)
        self.assertTrue(self.app.view(self.owner)["runs"][run["key"]]["workflow"])

    def test_replacement_of_registered_module_invalidates_approval(self):
        import os
        from tests.spring_delivery_live import attested
        self.approve(self.draft())
        self.assertEqual(self.revision()["acceptance_review"]["status"], "approved")
        with patch.dict(os.environ, AI_RD_SPRING_TRUST_JSON=attested(self.project)):
            current = self.revision()
            self.assertEqual(current["acceptance_review"]["status"], "blocked")
            self.assertNotIn("business_plan", current)
            with self.assertRaises(PlatformError):
                self.act("start_delivery", **self.base)
