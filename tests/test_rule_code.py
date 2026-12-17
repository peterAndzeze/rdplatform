"""Real Git objects, simulated identities and transport. Never test the worktree."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import manual_completion, models, rule_code, rule_evidence
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding
from tests import test_product_teams as fixture

BAD = '''def cancel(request):
    action = "closed" if request["paid_at"] >= request["expires_at"] else "returned"
    return action
'''
GOOD = BAD.replace("paid_at", "accepted_at")
RULE = "BR-02 券状态以首次受理时间为准。"


class Locations(unittest.TestCase):
    def test_executable_condition_only(self):
        prefix = '# paid_at >= expires_at\nexample = "paid_at >= expires_at"\n'
        rows = rule_evidence.locations(prefix + BAD)
        self.assertEqual([(r["line"], r["actual"], r["original"]) for r in rows],
                         [(4, "paid_at", BAD.splitlines()[1])])
        self.assertEqual(rule_evidence.locations('def invoice():\n    return paid_at > expires_at\n'), [])
        self.assertEqual(rule_evidence.locations(BAD.replace("paid_at", "sent_at")), [])

    def test_multiline_and_unicode_use_the_right_token(self):
        code = BAD.replace('action =', '处理 = (').replace('else "returned"', '\n              else "returned")')
        row, = rule_evidence.locations(code)
        self.assertEqual(rule_evidence.replace_field(row, "accepted_at"), code.splitlines()[1].replace("paid_at", "accepted_at"))

    def test_deleting_or_hiding_the_original_condition_is_not_a_fix(self):
        before = rule_evidence.locations(BAD)
        after = rule_evidence.locations("\n\n"+GOOD)
        self.assertTrue(rule_evidence.corrected(before, after, "accepted_at"))
        for changed in ([], before+after, rule_evidence.locations(GOOD.replace("cancel", "demo")),
                        rule_evidence.locations(GOOD.replace(">=", "<"))):
            self.assertFalse(rule_evidence.corrected(before, changed, "accepted_at"))


class RuleCodeTests(unittest.TestCase):
    setUp = fixture.ProductTeamTests.setUp
    do = fixture.ProductTeamTests.do
    team = fixture.ProductTeamTests.team
    project = fixture.ProductTeamTests.project
    grant = fixture.ProductTeamTests.grant
    preview = fixture.ProductTeamTests.preview
    authorize_team = fixture.ProductTeamTests.authorize_team

    def commit(self, repo, source):
        path = Path(self.path) / repo
        (path / "service.py").write_text(source)
        GitWorkspace.git(path, "add", "service.py")
        GitWorkspace.git(path, "commit", "-m", "Service")
        return GitWorkspace.git(path, "rev-parse", "HEAD").stdout.strip()

    def setup_project(self, source=BAD):
        for repo in ("order", "stock"):
            path = Path(self.path) / repo
            path.mkdir()
            GitWorkspace.git(path, "init", "--initial-branch=main", "--template=")
            self.commit(repo, source if repo == "order" else "qty=1\n")
            self.app.tracked.repos["unit-team", repo] = RepoBinding(path, (sys.executable, "-B", "service.py"))
        self.key = self.project(self.team()["id"])
        self.grant(self.writer)
        self.grant(self.reader)
        self.authorize_team()
        req = self.do("create_requirement", project=self.key, title="优惠券取消", source="# 业务规则\n"+RULE)
        self.base = dict(requirement=req["id"], version=1)
        self.do("confirm", **self.base)
        self.run = self.do("start_delivery", **self.base)["key"]

    def scan(self, actor=None, before_return=None, value="accepted_at"):
        def reply(model, request, *, authorize, timeout):
            with authorize():
                self.assertEqual(model["id"], models.QWEN_ID)
                self.assertNotIn("qty=1", str(request))
                self.assertNotIn(self.path, str(request))
            if before_return:
                before_return()
            return dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps({"field":value})))],
                        usage=dict(total_tokens=88))
        self.args = dict(**self.base, token=self.preview(actor)["implementation"]["token"])
        with patch("rdplatform.model_transport.chat", side_effect=reply):
            return self.do("audit_rule_code", actor, **self.args)["implementation"]

    def test_baseline_ignores_dirty_worktree_and_binds_tasks(self):
        self.setup_project()
        (Path(self.path)/"order/service.py").write_text(GOOD)
        view = self.scan()
        self.assertEqual((view["status"], view["usage"]["total_tokens"]), ("repair", 88))
        problem, = view["findings"]
        self.assertEqual((problem["repo"], problem["path"], problem["line"]), ("order","service.py",2))
        self.assertEqual(problem["replacement"], GOOD.splitlines()[1])
        self.assertEqual([x["role"] for x in view["tasks"]], ["engineering","qa"])
        self.assertFalse(view["can_retest"])
        self.assertNotIn(problem["original"], str(self.app.view(self.owner)))
        with self.assertRaises(PlatformError):
            self.do("audit_rule_code", **self.args)
        with self.assertRaises(PlatformError):
            self.do("retest_rule_code", **self.base, token=view["token"])

    def test_no_cloud_or_unverified_field_fallback(self):
        self.setup_project()
        with self.assertRaises(PlatformError):
            self.scan(value="paid_at")
        self.app.models.clear()
        with patch("rdplatform.model_transport.chat") as call, self.assertRaises(PlatformError):
            self.do("audit_rule_code", **self.args)
        call.assert_not_called()

    def test_role_and_environment_access_and_revocation_during_generation(self):
        self.setup_project()
        with self.assertRaises(PlatformError):
            self.scan(self.reader)
        self.grant(self.writer, test=False)
        self.assertFalse(self.preview(self.writer).get("implementation"))
        def revoke():
            self.do("revoke_access_grant", project=self.key, kind="member", subject=self.writer.identity)
            self.grant(self.writer)
        self.grant(self.writer)
        with self.assertRaises(PlatformError):
            self.scan(self.writer, revoke)
        self.assertEqual(self.preview()["implementation"]["status"], "ready")
        self.grant(self.writer, repos=["stock"])
        with self.assertRaises(PlatformError):
            self.preview(self.writer)

    def test_only_authorized_file_can_enter_local_development(self):
        self.setup_project()
        view = self.scan(self.writer)
        row, = view["findings"]
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            tasks = {r["repo"]:r for r in run["tasks"]}
            suggestions = rule_code.repairs(state,run)
            self.assertEqual(rule_code.for_repository(suggestions,tasks["order"],["service.py"]), [row])
            self.assertFalse(rule_code.for_repository(suggestions,tasks["order"],["other.py"]))
            self.assertFalse(rule_code.for_repository(suggestions,tasks["stock"],["service.py"]))
            self.assertTrue(rule_code.blocks_completion(db,state,run))
        self.do("revoke_access_grant", project=self.key, kind="member", subject=self.writer.identity)
        self.grant(self.writer)
        self.assertEqual(self.preview()["implementation"]["status"],"stale")

    def test_aligned_and_unknown_are_distinct(self):
        self.setup_project(GOOD)
        self.assertEqual(self.scan()["status"], "matched")

    def test_no_evidence_does_not_claim_a_match(self):
        self.setup_project("def cancel(request):\n    pass\n")
        self.assertEqual(self.scan()["status"], "unknown")

    def test_cannot_verify_a_different_or_disappearing_condition_even_with_green_receipts(self):
        self.setup_project()
        self.scan()
        for repo, content in (("order", BAD+"\n"), ("stock", "qty=2\n")):
            self.do("tracked_commit", run=self.run, repo=repo, commit=self.commit(repo,content))
        def simulate_receipts():
            with self.app.store.transaction() as db:
                state = self.app.store.load(db, self.owner.workspace)
                run = state["runs"][self.run]
                run.pop("commit_group", None)
                group = manual_completion._registered_group(state, run)
                script = "1"*64
                joint = dict(group=group["id"], commits=group["commits"], passed=True, returncode=0, script_sha256=script)
                run.update(commit_group=group, integration=dict(sha256=script),
                           integration_review=joint, integration_validation=joint.copy())
                self.app.store.save(db, self.owner.workspace, state)
            return self.preview()["implementation"]
        board = simulate_receipts()
        self.assertTrue(board["can_retest"])
        with self.assertRaisesRegex(PlatformError, "差异"):
            self.do("retest_rule_code", **self.base, token=board["token"])
        for content in ("# no check\n", GOOD):
            self.do("tracked_commit", run=self.run, repo="order", commit=self.commit("order",content))
            with self.assertRaises(PlatformError):
                self.do("retest_rule_code", **self.base, token=board["token"])
            board = simulate_receipts()
            if content != GOOD:
                with self.assertRaisesRegex(PlatformError, "差异"):
                    self.do("retest_rule_code", **self.base, token=board["token"])
        final = self.do("retest_rule_code", **self.base, token=board["token"])["implementation"]
        self.assertEqual(final["status"], "verified")
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            run = state["runs"][self.run]
            self.assertFalse(rule_code.blocks_completion(db,state,run))
            run["integration_review"]["commits"][0]["commit"] = "f"*40
            self.assertTrue(rule_code.blocks_completion(db,state,run))
            self.app.store.save(db, self.owner.workspace, state)
        self.assertFalse(self.preview()["implementation"]["can_retest"])
        self.assertEqual(self.preview()["implementation"]["status"], "repair")

    def test_v4_named_key_in_v5_baseline(self):
        source = 'receipt_clock = "paid_at"\n' + BAD.replace('["paid_at"]', '[receipt_clock]')
        row, = rule_evidence.locations(source)
        self.assertEqual((row["line"], row["actual"]), (3, "paid_at"))
        self.assertEqual(rule_evidence.replace_field(row, "accepted_at"), GOOD.splitlines()[1])
        self.assertFalse(rule_evidence.locations(source + '\nreceipt_clock = other\n'))
        self.assertFalse(rule_evidence.locations(source.replace("cancel(request)", "cancel(request,receipt_clock)")))
