import unittest
from copy import deepcopy

from rdplatform import access, release_access, requirement_design
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, project, revision, seed
from rdplatform.workbench import build


WORKSPACE = "store-demo"
DATE = "2026-12-01T10:00:00+00:00"
AUTHOR = Actor("Author", WORKSPACE, "owner", "author")
OWNER = Actor("Owner", WORKSPACE, "owner", "owner")
EDITOR = Actor("Editor", WORKSPACE, "editor", "editor")
VIEWER = Actor("Viewer", WORKSPACE, "viewer", "viewer")


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.state = seed(WORKSPACE)
        self.state["projects"].update({
            "P-REAL": project("真实订单", "existing", ("orders", "stock"), "P-REAL", "0" * 40),
            "P-HIDDEN": project("受限项目", "existing", ("finance",), "P-HIDDEN", "0" * 40),
        })
        self.req = self.add_requirement("REQ-REAL", "P-REAL", "核对旧订单回执")
        self.add_requirement("REQ-HIDDEN", "P-HIDDEN", "受限需求")

    def add_requirement(self, identifier, project_id, title):
        row = {"id": identifier, "project": project_id, "title": title, "active": None, "sample": False,
               "revisions": [revision(1, "# 业务规则\n订单保存唯一回执。", "订单.md")]}
        self.state["requirements"][identifier] = row
        return row

    def grant(self, actor, repos, *, environments=None, project_id="P-REAL"):
        grants = access.matrix(self.state)["grants"]
        grants.setdefault(project_id, {}).setdefault("member", {})[actor.identity] = {
            "repos": list(repos), "write_repos": [], "environments": environments or {},
        }

    def view(self, actor, *, configured=True):
        projects = {key: row for key, raw in self.state["projects"].items()
                    if (row := access.project_view(self.state, actor, raw)) is not None}
        workspace = {
            "workspace": actor.workspace,
            "actor": {"id": actor.identity, "role": actor.role, "model_approval_eligible": configured},
            "maintenance": {"can_manage": actor.role == "owner" and configured},
            "projects": projects,
            "requirements": {key: row for key, row in self.state["requirements"].items() if row["project"] in projects},
            "runs": {key: row for key, raw in self.state["runs"].items()
                     if (row := access.visible_run(self.state, actor, raw)) is not None},
        }
        for environment in ("test", "preproduction"):
            field = f"{environment}_environments"
            workspace[field] = {
                key: value for key, value in self.state.get(field, {}).items()
                if key in projects and access.allowed(self.state, actor, key, environment=environment,
                    repos=access.project_repositories(self.state["projects"][key]))
            }
        original = deepcopy(self.state)
        result = build(self.state, actor, workspace)
        self.assertEqual(self.state, original)
        return result

    def test_draft_action_requires_all_project_repos_and_editor(self):
        self.grant(EDITOR, ("orders",))
        self.grant(VIEWER, ("orders", "stock"))
        partial = self.view(EDITOR)
        self.assertEqual(partial["projects"], [{"id": "P-REAL", "name": "真实订单"}])
        self.assertEqual(partial["items"], [])
        self.assertEqual(self.view(VIEWER)["items"], [])

        self.grant(EDITOR, ("orders", "stock"))
        granted = self.view(EDITOR)
        [item] = granted["items"]
        self.assertEqual((item["project"], item["kind"], item["title"], item["path"]),
                         ("P-REAL", "confirmation", self.req["title"], "requirements/REQ-REAL/1"))
        self.assertNotIn("受限需求", str(granted))
        self.assertFalse(granted["sample_available"])

    def test_sample_project_only_enters_real_list_when_it_has_a_real_requirement(self):
        self.assertTrue(self.view(OWNER)["sample_available"])
        self.assertNotIn("P-01", {row["id"] for row in self.view(OWNER)["projects"]})
        self.add_requirement("REQ-IN-SAMPLE-PROJECT", "P-01", "真实门店交付")
        result = self.view(OWNER)
        self.assertIn("P-01", {row["id"] for row in result["projects"]})
        self.assertTrue(any(row["title"] == "真实门店交付" for row in result["items"]))
        self.assertTrue(all(row["title"] != "门店订单部分取消" for row in result["items"]))

    def test_design_requires_a_registered_owner_and_current_reviewed_frozen_plan(self):
        current = self.req["revisions"][0]
        current.update(status="confirmed", confirmed_at=DATE)
        self.req["active"] = 1
        draft = requirement_design.preview(self.state, AUTHOR, {"requirement": self.req["id"], "version": 1})
        item, = draft["items"]
        sheet = {"revision": 2, "decisions": {item["id"]: {"decision": "adopted", "repos": ["orders"]}}}
        sheet["plan"] = requirement_design._draft(
            self.req, current, self.state["projects"]["P-REAL"], sheet, dependencies="", compatibility="保留旧协议",
            release="测试环境先验收", based_on=2,
        )
        self.state["requirement_reviews"] = {self.req["id"]: {"1": sheet}}
        self.grant(EDITOR, ("orders", "stock"))
        self.assertEqual(self.view(EDITOR)["items"], [])
        self.assertFalse(any(item["kind"] == "approval" for item in self.view(OWNER, configured=False)["items"]))
        [approval] = [item for item in self.view(OWNER)["items"] if item["kind"] == "approval"]
        self.assertEqual(approval["path"], "requirements/REQ-REAL/1")

        self.state["projects"]["P-REAL"]["repos"][0]["baseline"] = "1" * 40
        self.assertFalse(any(item["kind"] == "approval" for item in self.view(OWNER)["items"]))

    def add_run(self):
        self.req["active"] = 1
        self.req["revisions"][0]["status"] = "confirmed"
        key = "req-real-v1"
        tasks = [{"repo": name, "status": "verified", "base": "0" * 40, "change": {"commit": digit * 40}}
                 for name, digit in (("orders", "1"), ("stock", "2"))]
        run = {"id": "D-REAL", "key": key, "requirement": self.req["id"], "kind": "tracked", "version": 1,
               "status": "tracked_verified", "tasks": tasks, "commit_group": commit_group(WORKSPACE, key, tasks)}
        self.state["runs"][key] = run
        return run

    def test_manual_confirmation_tracks_only_current_authorized_projection(self):
        run = self.add_run()
        self.grant(EDITOR, ("orders", "stock"))
        self.grant(VIEWER, ("orders", "stock"))
        # Stored history by itself must not turn into an actionable task or a recent confirmation.
        run["manual_completions"] = [{"pipeline": "private", "note": "hidden"}]
        self.assertEqual(self.view(EDITOR)["recent_completions"], [])
        self.assertEqual(self.view(EDITOR)["items"], [])
        run["completion"] = {"confirmation": {"snapshot": "form-secret"}, "current": None}
        pending = self.view(EDITOR)
        [item] = pending["items"]
        self.assertEqual((item["id"], item["path"], item["kind"]),
                         ("completion:req-real-v1", "delivery/req-real-v1", "confirmation"))
        self.assertNotIn("form-secret", str(pending))
        self.assertEqual(self.view(VIEWER)["items"], [])
        run["completion"] = {"confirmation": None, "current": {"at": DATE, "note": "hidden"}}
        for actor in (EDITOR, VIEWER):
            completed = self.view(actor)
            self.assertEqual(completed["items"], [])
            self.assertEqual(completed["recent_completions"], [
                {"project": "P-REAL", "run": "req-real-v1", "at": DATE}])
            self.assertNotIn("hidden", str(completed))
        self.grant(EDITOR, ("orders",))
        self.assertEqual(self.view(EDITOR)["recent_completions"], [])
        run["status"] = "superseded"
        self.assertEqual(self.view(VIEWER)["recent_completions"], [])

    def test_blocked_workflow_and_live_release_visible_to_read_only_account(self):
        run = self.add_run()
        run["workflow"] = {"id": "WF-TEST", "status": "blocked", "started_at": DATE, "stages": [
            {"id": "product", "status": "completed"},
            {"id": "development", "status": "failed", "role": "业务系统开发", "recovery": {"state": "attention"}},
        ]}
        self.state["test_environments"] = {"P-REAL": {"releases": {
            "TD-LIVE": {"id": "TD-LIVE", "run": run["key"], "status": "installing", "created_at": DATE},
        }}}
        self.grant(VIEWER, ("orders", "stock"), environments={"test": ["read"]})
        rows = self.view(VIEWER)["items"]
        self.assertEqual([item["kind"] for item in rows], ["attention", "execution"])
        self.assertTrue(all(item["path"] == "delivery/req-real-v1" for item in rows))
        self.assertIn("等待负责人接管", rows[0]["detail"])
        self.grant(VIEWER, ("orders", "stock"))
        self.assertEqual(self.view(VIEWER)["items"], [])

    def test_workflow_uses_a_valid_timestamp_when_legacy_queue_time_is_invalid(self):
        run = self.add_run()
        run["workflow"] = {"status": "active", "started_at": DATE, "stages": [
            {"status": "queued", "queued_at": 123},
        ]}
        item = next(row for row in self.view(OWNER)["items"] if row["kind"] == "execution")
        self.assertEqual(item["at"], DATE)

    def stopped_canary(self):
        run = self.add_run()
        alert = {"at": DATE, "reason": "候选版本返回 HTTP 503，停止扩量"}
        release = {"id": "TD-STOP", "run": run["key"], "status": "rolling_back", "created_at": DATE,
                   "group": run["commit_group"], "rollout": {"canary": {"state": "stopped", "alert": alert}}}
        self.state["test_environments"] = {"P-REAL": {"releases": {release["id"]: release}}}
        return release

    def test_canary_stop_is_one_scoped_alert_through_withdrawal_and_recovery(self):
        row = self.stopped_canary()
        self.grant(VIEWER, ("orders", "stock"), environments={"test": ["read"]})
        for status, expected in (("rolling_back", "回滚中"), ("rollback_failed", "回滚失败"),
                                 ("rolled_back", "已恢复上版，待排查")):
            row.update(status=status, rollback={"passed": status == "rolled_back"})
            item, = self.view(VIEWER)["items"]
            self.assertEqual((item["id"], item["kind"], item["at"], item["path"]),
                             ("release:TD-STOP", "attention", DATE, "delivery/req-real-v1"))
            for text in ("灰度告警", "HTTP 503", expected):
                self.assertIn(text, item["detail"])
        self.grant(VIEWER, ("orders", "stock"), environments={"preproduction": ["read"]})
        self.assertEqual(self.view(VIEWER)["items"], [])
        self.grant(VIEWER, ("orders",), environments={"test": ["read"]})
        self.assertEqual(self.view(VIEWER)["items"], [])

    def test_canary_stop_follows_current_group_until_a_successful_retry(self):
        row = self.stopped_canary()
        row.update(status="rolled_back", rollback={"passed": True})
        releases = self.state["test_environments"]["P-REAL"]["releases"]
        self.grant(VIEWER, ("orders", "stock"), environments={"test": ["read"]})
        retry = releases["TD-RETRY"] = {**row, "id": "TD-RETRY", "status": "accepting", "rollout": {}}
        item, = self.view(VIEWER)["items"]
        self.assertIn("HTTP 503", item["detail"])
        self.assertIn("重试", item["detail"])
        retry.update(status="rolling_back", rollout=deepcopy(row["rollout"]))
        retry["rollout"]["canary"]["alert"]["reason"] = "候选请求耗时 1200 ms，停止扩量"
        item, = self.view(VIEWER)["items"]
        self.assertEqual(item["id"], "release:TD-RETRY")
        self.assertIn("1200 ms", item["detail"])
        self.assertNotIn("503", item["detail"])
        retry["status"] = "rolled_back"
        releases["TD-GREEN"] = {"id": "TD-GREEN", "run": row["run"], "group": row["group"],
                                "status": "passed", "created_at": DATE}
        self.assertEqual(self.view(VIEWER)["items"], [])
        del releases["TD-GREEN"]
        self.state["runs"][row["run"]]["commit_group"] = {"id": "CG-OTHER", "commits": []}
        self.assertEqual(self.view(VIEWER)["items"], [])

    def test_workflow_lists_legacy_requirement_without_title_or_revision_documents(self):
        run = self.add_run()
        self.req.pop("title")
        self.req.pop("revisions")
        run["workflow"] = {"status": "active", "stages": [{"status": "waiting_ci"}]}
        item = next(row for row in self.view(OWNER)["items"] if row["kind"] == "execution")
        self.assertEqual((item["title"], item["path"]), (self.req["id"], f"delivery/{run['key']}"))

    def test_approvals_require_independence_current_evidence_and_environment_grants(self):
        run = self.add_run()
        request = {"id": AUTHOR.identity, "at": DATE, "kind": "member"}

        def record(identifier, **fields):
            return {"id": identifier, "status": "awaiting_approval", "requested": request, "usable": True, **fields}

        run["model_approvals"] = [record("MA-CURRENT")]
        run["test_approvals"] = [record("TA-CURRENT", **release_access._target(self.state, run))]
        run["preproduction_source"] = "TD-SOURCE"
        self.state["preproduction_environments"] = {"P-REAL": {"releases": {
            "PP-CURRENT": record("PP-CURRENT", run=run["key"], group=run["commit_group"],
                                 test_release="TD-SOURCE", created_at=DATE),
        }}}

        def approval_ids(actor):
            return {row["id"].rsplit(":", 1)[-1] for row in self.view(actor)["items"] if row["kind"] == "approval"}
        self.assertEqual(approval_ids(AUTHOR), set())
        self.assertEqual(approval_ids(OWNER), {"TA-CURRENT", "MA-CURRENT", "PP-CURRENT"})
        self.grant(EDITOR, ("orders", "stock"), environments={"test": ["read", "approve"]})
        self.assertEqual(approval_ids(EDITOR), {"TA-CURRENT"})

        run["test_approvals"][0]["group"] = {"id": "CG-STALE", "commits": []}
        run["model_approvals"][0]["usable"] = False
        self.state["preproduction_environments"]["P-REAL"]["releases"]["PP-CURRENT"]["test_release"] = "TD-STALE"
        self.assertEqual(approval_ids(OWNER), set())
