"""Products keep a shared versioned team record without expanding access."""
import json
import tempfile
import unittest
from unittest.mock import patch

from rdplatform import maintenance, models, managed_qwen
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.workspace_cleanup import cleanup_workspace


class ProductTeamTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        self.path = temp.name
        self.app = Platform(self.path, tracked_repos={})
        self.owner, self.writer, self.reader = [
            Actor(name, "unit-team", role, role)
            for name, role in (("负责人", "owner"), ("产品同学", "editor"), ("观察员", "viewer"))]
        maintenance.register_bootstrap(self.app.store, [self.owner, self.writer, self.reader])

    def do(self, action, actor=None, **payload):
        return self.app.apply(actor or self.owner, action, payload)

    def team(self):
        return self.do("register_product", name="履约", purpose="订单取消与库存释放", projects=[])

    def project(self, product=None, name="门店"):
        return self.do("create_project", name=name, mode="existing", repos="order,stock",
                       **({"product": product} if product else {}))["id"]

    def grant(self, person, repos=("order", "stock"), test=True):
        self.do("set_access_grant", project=self.key, kind="member", subject=person.identity,
                repos=list(repos), environments={"test": ["read"]} if test else {})

    def open_case(self):
        self.key = self.project(self.team()["id"])
        req = self.do("create_requirement", title="部分取消", project=self.key,
                      source="# 业务规则\n只释放取消数量。\n# 验收\n- AC-01 五件取消三件，剩余两件。")
        self.base = dict(requirement=req["id"], version=1)
        self.grant(self.writer)
        self.grant(self.reader)
        self.roles = self.app.view(self.owner)["team_roles"]

    def preview(self, actor=None):
        return self.do("preview_team_outputs", actor, **self.base)

    def form(self, i, actor=None, status="shared"):
        stage = self.preview(actor)["stages"][i]
        return dict(**self.base, role=stage["role"], token=stage["token"], expected_revision=stage["revision"],
                    fields={f["id"]: "核对条款 " + f["label"] for f in self.roles[i]["fields"]}, status=status)

    def test_product_registration_creates_four_positions_but_no_execution_grants(self):
        team = self.team()
        self.assertEqual(team["projects"], [])
        self.assertEqual([r["id"] for r in team["positions"]], ["intake", "product", "engineering", "qa"])
        self.assertTrue(all(r["employees"] and len(r["fields"]) == 3 for r in team["positions"]))
        first, second = self.project(team["id"]), self.project(team["id"], "库存")
        world = self.app.view(self.owner)
        self.assertEqual(len(world["agents"]), 4)
        self.assertEqual(world["product_teams"][0]["projects"], [first, second])
        self.assertTrue(all(not r["ready"] for r in world["product_teams"][0]["positions"]))
        self.assertFalse(world["access"]["grants"].get(first, {}).get("employee"))
        self.assertEqual(self.app.view(self.reader)["product_teams"], [])
        self.key = first
        self.grant(self.reader)
        scoped = self.app.view(self.reader)["product_teams"]
        self.assertEqual(scoped[0]["projects"], [first])
        self.assertNotIn(second, str(scoped))
        self.assertEqual(len(self.app.view(self.owner)["agents"]), len(self.do("configure_employees")))

    def test_auto_team_and_unique_membership_owner_only_legacy_attach(self):
        existing = self.project()
        team = self.team()
        self.assertEqual(len(self.app.view(self.owner)["product_teams"]), 2)
        for who, name in ((self.writer, "新产品"), (self.owner, "履约")):
            with self.assertRaises(PlatformError):
                self.do("register_product", who, name=name, purpose="同一业务线", projects=[])
        with self.assertRaises(PlatformError):
            self.do("link_product_project", product=team["id"], expected_revision=1, project=existing)
        with self.assertRaises(PlatformError):
            self.project("no-such-product")
        sample = Actor("空间负责人", "store-demo", "owner")
        other = self.do("register_product", sample, name="门店", purpose="演练", projects=[])
        link = dict(product=other["id"], project="P-01")
        with self.assertRaises(PlatformError):
            self.do("link_product_project", sample, **link, expected_revision=0)
        linked = self.do("link_product_project", sample, **link, expected_revision=1)
        self.assertEqual(linked["projects"], ["P-01"])
        self.assertEqual(linked["revision"], 2)

    def test_invalid_inputs_never_publish_partial_stage(self):
        self.open_case()
        self.assertTrue(self.preview(self.writer)["stages"][0]["can_share"])
        with self.assertRaises(PlatformError):
            self.do("save_team_output", **self.form(1))
        p = self.form(0)
        blank = dict.fromkeys(p["fields"], " ")
        for bad in [dict(fields=blank), dict(fields=blank, status="draft"), dict(fields={}),
                    dict(role="admin"), dict(status="approved"), dict(expected_revision=False),
                    dict(fields=dict.fromkeys(p["fields"], "a"*2001)), dict(token="copied"),
                    dict(author="admin"), dict(version=True)]:
            with self.subTest(bad=list(bad)), self.assertRaises(PlatformError):
                self.do("save_team_output", **(p | bad))
        self.assertEqual(self.preview()["stages"][0]["revision"], 0)
        blank[next(iter(blank))] = "部分内容"
        output = self.do("save_team_output", **(p | dict(fields=blank, status="draft")))
        self.assertEqual(output["stages"][0]["status"], "draft")
        self.assertFalse(output["stages"][1]["can_share"])

    def test_chain_retains_the_exact_prior_revisions_and_rejects_stale_browser(self):
        self.open_case()
        for i, person in enumerate([self.owner, self.writer, self.owner, self.writer]):
            p = self.form(i, person)
            result = self.do("save_team_output", person, **p)
            history = result["stages"][i]["history"]
            self.assertEqual(history[-1]["author"]["id"], person.identity)
            self.assertEqual(history[-1]["upstream"], [dict(role=t["id"], revision=1) for t in self.roles[:i]])
            with self.assertRaises(PlatformError):
                self.do("save_team_output", person, **p)
        before = self.preview(self.reader)
        self.assertEqual([row["status"] for row in before["stages"]], ["shared"]*4)
        stale = self.form(3)
        update = self.form(1)
        update["fields"]["rules"] = "只允许未履约订单按行取消"
        self.do("save_team_output", **update)
        with self.assertRaises(PlatformError):
            self.do("save_team_output", **stale)
        self.app = Platform(self.path, tracked_repos={})
        after = self.preview(self.reader)["stages"]
        self.assertEqual([r["status"] for r in after], ["shared", "shared", "stale", "stale"])
        self.assertEqual(after[1]["history"][0], before["stages"][1]["history"][0])
        self.assertFalse(after[1]["can_edit"])
        for i in (2, 3):
            self.do("save_team_output", **self.form(i))
        self.assertEqual(self.preview()["stages"][3]["history"][-1]["upstream"][1]["revision"], 2)

    def test_role_access_rotation_rechecks_current_authority_and_isolates_test_outputs(self):
        self.open_case()
        for i in range(4):
            self.do("save_team_output", **self.form(i))
        p = self.form(1, self.writer)
        self.grant(self.writer, ("order",))
        with self.assertRaises(PlatformError):
            self.preview(self.writer)
        self.grant(self.writer)
        with self.assertRaises(PlatformError):
            self.do("save_team_output", self.writer, **p)
        self.grant(self.reader, test=False)
        rows = self.preview(self.reader)["stages"]
        self.assertEqual(rows[0]["status"], "shared")
        for row in rows[2:]:
            self.assertEqual(row["status"], "restricted")
            self.assertFalse(row["history"] or row["suggestions"] or row["sources"])
        with self.assertRaises(PlatformError):
            self.do("save_team_output", self.reader, **self.form(0, self.reader))
        with self.assertRaises(PlatformError):
            self.do("save_team_output", self.writer, **self.form(0, self.owner))

    def test_next_requirement_version_has_no_inherited_signature(self):
        self.open_case()
        self.do("save_team_output", **self.form(0))
        stale = self.form(0)
        self.do("confirm", **self.base)
        self.do("revise", requirement=self.base["requirement"], source="修订后剩余数量必须大于零")
        self.assertFalse(self.preview()["latest"])
        self.assertFalse(self.preview()["stages"][0]["can_edit"])
        self.assertTrue(self.preview()["stages"][0]["history"])
        with self.assertRaises(PlatformError):
            self.do("save_team_output", **stale)
        self.base["version"] = 2
        self.assertEqual([r["revision"] for r in self.preview()["stages"]], [0, 0, 0, 0])

    def authorize_team(self):
        self.app.models = {"local-qwen": {"id": "local-qwen", "label": "本机模型", "provider": "local",
            "runtime": managed_qwen.RUNTIME, "runtime_dir": "/private/tmp/example", "model": models.QWEN_MODEL,
            "base_url": "http://127.0.0.1:8795/v1", "workspaces": ["unit-team"]}}
        for person in self.app.view(self.owner)["access"]["employees"]:
            self.do("set_access_grant", project=self.key, kind="employee", subject=person["id"],
                    repos=["order", "stock"], environments={"test": ["read", "test"]})
            if person["role"] == "产品":
                self.product_employee = person["id"]

    def request(self, stage):
        row = self.preview()["stages"][stage]
        return {**self.base, "role": row["role"], "token": row["token"]}

    def test_generated_text_only_uses_authorized_inputs_and_never_supplies_test_results(self):
        self.open_case()
        self.assertFalse(self.preview()["stages"][0]["can_draft"])
        self.authorize_team()
        self.assertTrue(self.preview()["stages"][0]["can_draft"])
        self.assertFalse(self.preview()["stages"][1]["can_draft"])
        for i in range(3):
            self.do("save_team_output", **self.form(i))
        def reply(model, request, *, authorize, timeout):
            with authorize():
                self.assertEqual(model["id"], "local-qwen")
                content = request["messages"][-1]["content"]
                self.assertIn("核对条款 业务范围", content)
                self.assertIn("核对条款 分仓任务", content)
                self.assertNotIn("test-owner", content)
                response = {"scenarios": "AC-01 模拟部分取消", "risks": "复测异常"}
                return {"choices": [{"message": {"content": json.dumps(response)}, "finish_reason": "stop"}]}
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            result = self.do("draft_team_output", **self.request(3))
        self.assertFalse(result["fields"]["checks"])
        self.assertEqual(result["fields"]["risks"], "复测异常")
        self.assertEqual(self.preview()["stages"][3]["revision"], 0)

    def test_offline_or_revoked_employee_never_falls_back_or_saves(self):
        self.open_case()
        with patch("rdplatform.model_transport.chat") as transport:
            with self.assertRaises(PlatformError):
                self.do("draft_team_output", **self.request(0))
            transport.assert_not_called()
        self.authorize_team()
        old = self.request(0)
        def revoke(model, request, *, authorize, timeout):
            with authorize():
                pass
            self.do("revoke_access_grant", project=self.key, kind="employee", subject=self.product_employee)
            self.authorize_team()
            return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        with patch("rdplatform.model_transport.chat", side_effect=revoke):
            with self.assertRaises(PlatformError) as blocked:
                self.do("draft_team_output", **old)
            self.assertIn(blocked.exception.status, (403, 409))
        with patch("rdplatform.model_transport.chat", side_effect=OSError()) as offline:
            with self.assertRaises(PlatformError) as failed:
                self.do("draft_team_output", **self.request(0))
            self.assertEqual(failed.exception.status, 503)
            offline.assert_called_once()
        self.assertFalse(self.preview()["stages"][0]["history"])

    def test_no_draft_on_credential_material_or_fabricated_receipt(self):
        self.open_case()
        self.authorize_team()
        request = self.request(0)
        with patch("rdplatform.model_transport.chat", return_value={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"checks":"已通过"}'}}]}):
            with self.assertRaises(PlatformError) as error:
                self.do("draft_team_output", **request)
            self.assertEqual(error.exception.status, 502)
        form = self.form(0)
        form["fields"]["questions"] = "password=placeholder"
        self.do("save_team_output", **form)
        with patch("rdplatform.model_transport.chat") as transport:
            with self.assertRaises(PlatformError) as error:
                self.do("draft_team_output", **self.request(1))
            self.assertEqual(error.exception.status, 400)
            transport.assert_not_called()

    def test_cross_workspace_and_project_list_guards(self):
        self.open_case()
        other = Actor("负责人", "another", "owner", "owner")
        self.assertEqual(self.app.view(other)["product_teams"], [])
        with self.assertRaises(PlatformError):
            self.preview(other)
        with self.assertRaises(PlatformError):
            self.do("register_product", name="无效", purpose="项目重复", projects=[self.key, self.key])
        self.assertEqual(len(self.app.view(self.owner)["product_teams"]), 1)

    def test_shared_rules_and_acceptance_ids_cannot_be_replaced_with_model_headings(self):
        self.open_case()
        self.authorize_team()
        self.do("save_team_output", **self.form(0))
        original = self.preview()["stages"][1]["suggestions"]
        def reply(model, request, *, authorize, timeout):
            with authorize():
                self.assertEqual(request["response_format"]["json_schema"]["schema"]["required"], ["decisions"])
                return {"choices": [{"finish_reason": "stop",
                                     "message": {"content": json.dumps({"decisions": "先核实履约状态"})}}]}
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            result = self.do("draft_team_output", **self.request(1))
        self.assertEqual(result["fields"]["rules"], original["rules"])
        self.assertEqual(result["fields"]["acceptance"], original["acceptance"])
        self.assertIn("AC-01", result["fields"]["acceptance"])
        self.assertIn("只释放取消数量", result["fields"]["rules"])

    def test_refuse_template_echo_or_invented_acceptance_identifier(self):
        self.open_case()
        self.authorize_team()
        for value in ("业务范围", self.roles[0]["fields"][0]["hint"], "AC-87 任意新增条款"):
            message = json.dumps(dict(scope=value, changes="部分取消", questions="取消限制是否明确"))
            with patch("rdplatform.model_transport.chat", return_value={
                    "choices": [{"finish_reason": "stop", "message": {"content": message}}]}):
                with self.assertRaises(PlatformError) as failure:
                    self.do("draft_team_output", **self.request(0))
                self.assertEqual(failure.exception.status, 502)
        self.assertFalse(self.preview()["stages"][0]["history"])
