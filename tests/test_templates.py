import tempfile
import unittest

from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


class ProjectTemplateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.platform = Platform(folder.name, tracked_repos={})
        self.owner = Actor("平台负责人", "store-demo", "owner")
        self.project = "P-01"

    def operation(self, action, **payload):
        return self.platform.apply(self.owner, action, {"project": self.project, **payload})

    def view(self):
        return self.platform.view(self.owner)["project_templates"][self.project]

    def test_changes_only_conflict_with_overrides_of_the_same_node(self):
        self.operation("template_override", version=1, project_revision=0,
                       node="integration_review", text="复核项目联调回执")
        self.operation("publish_template", version=1, node="requirements_review", text="复核需求来源")
        state = self.view()
        self.assertEqual(state["version"], 2)
        self.assertFalse(state["nodes"]["integration_review"]["conflict"])
        self.assertEqual(state["nodes"]["requirements_review"]["effective"], "复核需求来源")
        self.operation("publish_template", version=2, node="integration_review", text="新增审计联调")
        state = self.view()
        node = state["nodes"]["integration_review"]
        self.assertEqual(node["effective"], "复核项目联调回执")
        self.assertTrue(node["conflict"])
        with self.assertRaises(PlatformError):
            self.operation("template_override", version=3, project_revision=0,
                           node="integration_review", text="陈旧编辑")

    def test_pin_resolves_against_selected_version_without_changing_other_project(self):
        self.operation("set_template_reference", version=1, project_revision=0, mode="pinned", reference_version=1)
        self.operation("publish_template", version=1, node="test_deploy_policy", text="automatic")
        pinned = self.view()
        self.assertEqual((pinned["version"], pinned["inherited_version"]), (2,1))
        self.assertEqual(pinned["nodes"]["test_deploy_policy"]["effective"], "workflow_default")
        self.operation("set_template_reference", version=2, project_revision=1, mode="following")
        following = self.view()
        self.assertEqual(following["inherited_version"], 2)
        self.assertEqual(following["nodes"]["test_deploy_policy"]["effective"], "automatic")

    def test_legacy_versions_and_project_overrides_keep_their_original_values(self):
        from rdplatform.domain import seed

        legacy = seed("store-demo")
        legacy["template"].update({"version": 3, "global": "新版联调",
                                   "history": [{"version": 1, "text": "首版联调"}, {"version": 2, "text": "原联调"}],
                                   "overrides": {self.project: {"text": "项目联调", "base_version": 2}}})
        with self.platform.store.transaction() as db:
            self.platform.store.save(db, "store-demo", legacy)
        view = self.view()
        self.assertEqual(view["effective"], "项目联调")
        self.assertEqual(view["nodes"]["integration_review"]["override"]["base_value"], "原联调")
        self.assertTrue(view["conflict"])
        self.assertEqual([row["version"] for row in view["versions"]], [3,2,1])
        self.operation("set_template_reference", version=3, project_revision=0, mode="pinned", reference_version="2")
        pinned = self.view()
        self.assertEqual(pinned["nodes"]["integration_review"]["inherited"], "原联调")
        self.assertEqual(pinned["nodes"]["integration_review"]["latest"], "新版联调")
        self.assertFalse(pinned["conflict"])

    def test_legacy_edit_cannot_override_version_guarded_project_configuration(self):
        self.operation("template_override", version=1, project_revision=0,
                       node="integration_review", text="新版界面保存")
        with self.assertRaises(PlatformError):
            self.operation("template_override", version=1, text="旧页面覆盖")
        self.assertEqual(self.view()["effective"], "新版界面保存")

    def test_only_owner_changes_defaults_that_can_trigger_a_deployment(self):
        from rdplatform import maintenance

        editor = Actor("编辑", "store-demo", "editor")
        maintenance.register_bootstrap(self.platform.store, [self.owner, editor])
        self.platform.apply(self.owner, "set_access_grant", {"project": self.project, "kind": "member",
                            "subject": editor.identity, "repos": [], "environments": {}})
        decision = {"project": self.project, "version": 1, "project_revision": 0,
                    "node":"test_deploy_policy", "text":"automatic"}
        with self.assertRaises(PlatformError) as forbidden:
            self.platform.apply(editor, "template_override", decision)
        self.assertEqual(forbidden.exception.status, 403)
        self.platform.apply(editor, "template_override", {**decision, "node":"integration_review", "text":"核对回执"})

    def test_omitted_deployment_option_in_legacy_launch_preserves_previous_default(self):
        from rdplatform import templates
        from rdplatform.domain import seed

        state = seed("store-demo")
        templates.override(state, self.owner, {"project": self.project, "version":1, "project_revision":0,
                                               "node":"test_deploy_policy","text":"automatic"})
        frozen = templates.freeze(state, self.project)
        self.assertFalse(templates.deployment_default(frozen, None, eligible=True, versioned=False))
        self.assertTrue(templates.deployment_default(frozen, None, eligible=True, versioned=True))
        self.assertFalse(templates.deployment_default(frozen, False, eligible=True, versioned=True))
