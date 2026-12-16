import tempfile
import unittest
from unittest.mock import patch

from rdplatform import maintenance
from rdplatform.domain import Actor, CASE_V2, REPOS, PlatformError
from rdplatform.platform import Platform


class DocumentReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.platform = Platform(temp.name, tracked_repos={})
        self.owner = Actor("产品", "store-demo", "owner", "product")
        self.reviewer = Actor("研发", "store-demo", "editor", "reviewer")
        self.other = Actor("测试", "store-demo", "viewer", "observer")
        maintenance.register_bootstrap(self.platform.store, [self.owner, self.reviewer, self.other])
        for user in (self.reviewer, self.other):
            self.grant(user, REPOS)
        fake = patch("rdplatform.document_analysis.analyze", side_effect=self.fake)
        self.ai = fake.start()
        self.addCleanup(fake.stop)

    def grant(self, actor, repos, project="P-01"):
        return self.act("set_access_grant", project=project, kind="member", subject=actor.identity,
                        repos=list(repos), environments={})

    def act(self, action, actor=None, **payload):
        return self.platform.apply(actor or self.owner, action, payload)

    @staticmethod
    def fake(platform, workspace, document, repositories, authorize):
        with authorize():
            return {"model": "local-qwen", "model_name": "fixture", "rules": [], "questions": [],
                    "scenarios": [{"id": "AC-03", "text": "过期券", "block": len(document["blocks"])}],
                    "tasks": [{"repo": r, "block": 1, "text": "核对业务规则"} for r in repositories],
                    "usage": {}}

    def draft(self, body=CASE_V2, **options):
        return self.act("save_document", **{**dict(project="P-01", title="门店订单部分取消",
            blocks=[{"text": line, "type": "paragraph"} for line in body.splitlines()],
            source={"requirement": "REQ-042", "version": 1}, expected_version=0), **options})

    @staticmethod
    def key(item):
        return dict(document=item["id"], version=item["version"])

    def receipt(self, item):
        return dict(**self.key(item), digest=item["review"]["digest"], comment_revision=item["comment_revision"])

    def analyze(self, item):
        return self.act("analyze_document", **self.key(item))

    def approve(self, item):
        return self.act("approve_document", self.reviewer, **self.receipt(item))

    def transfer(self, item):
        return self.act("transfer_document", **self.receipt(item))

    def test_order_v2_independent_review_confirm_and_three_real_git_tasks(self):
        draft = self.draft()
        result = self.analyze(draft)
        with self.assertRaises(PlatformError):
            self.act("approve_document", **self.receipt(result))
        with self.assertRaises(PlatformError):
            self.transfer(result)
        approved = self.approve(result)
        self.assertEqual(approved["review"]["approved_by"], "研发")
        target = self.transfer(approved)["review"]["target"]
        self.assertEqual(target, {"requirement": "REQ-042", "version": 2, "status": "draft"})
        self.assertEqual(self.transfer(approved)["review"]["target"], target)
        world = self.platform.view(self.owner)
        link = world["document_links"]["REQ-042/2"]
        req = world["requirements"]["REQ-042"]
        self.assertEqual((req["active"], len(req["revisions"])), (1, 2))
        self.assertEqual(req["revisions"][1]["source"], CASE_V2)
        self.assertEqual(link["scenarios"][0]["id"], "AC-03")
        self.assertEqual([t["repo"] for t in link["tasks"]], list(REPOS))
        payload = dict(requirement=req["id"], version=2)
        with self.assertRaises(PlatformError):
            self.act("start_delivery", **payload)
        with self.assertRaises(PlatformError):
            self.act("confirm", **payload, document_digest="stale")
        self.act("confirm", **payload, document_digest=link["confirmation"])
        run = self.act("start_delivery", **payload)
        self.assertEqual([row["repo"] for row in run["tasks"]], list(REPOS))
        self.assertEqual(run["document_origin"]["digest"], approved["review"]["digest"])
        self.assertEqual(self.act("get_document", document=draft["id"])["review"]["target"]["status"], "confirmed")

    def test_comment_or_grant_change_invalidates_approval_even_after_regrant(self):
        result = self.analyze(self.draft())
        approved = self.approve(result)
        self.grant(self.reviewer, ["store-order"])
        self.grant(self.reviewer, REPOS)
        with self.assertRaises(PlatformError):
            self.transfer(approved)
        approved = self.approve(result)
        self.transfer(approved)
        old = self.platform.view(self.owner)["document_links"]["REQ-042/2"]["confirmation"]
        self.act("add_document_comment", **self.key(result), text="需验证过期券")
        with self.assertRaises(PlatformError):
            self.act("confirm", requirement="REQ-042", version=2, document_digest=old)
        with self.assertRaises(PlatformError):
            self.approve(result)
        changed = self.act("get_document", document=result["id"])
        self.assertFalse(changed["review"]["can_approve"])
        note = changed["comments"][0]
        self.act("resolve_document_comment", **self.key(result), comment=note["id"], revision=note["revision"], resolved=True)
        refreshed = self.act("get_document", document=result["id"])
        self.assertIsNone(refreshed["review"]["approved_by"])
        again = self.transfer(self.approve(refreshed))
        self.assertEqual(again["review"]["target"]["version"], 2)
        with self.assertRaises(PlatformError):
            self.act("confirm", requirement="REQ-042", version=2, document_digest=old)

    def test_only_current_analysis_and_frozen_source_can_be_reviewed(self):
        doc = self.analyze(self.draft())
        with self.assertRaises(PlatformError):
            self.act("approve_document", self.reviewer, **{**self.receipt(doc), "digest": "0" * 64})
        self.draft(document=doc["id"], expected_version=1, title="调整标题")
        with self.assertRaises(PlatformError):
            self.approve(doc)
        with self.assertRaises(PlatformError):
            self.analyze(doc)
        self.assertIsNone(self.act("get_document", document=doc["id"])["review"]["analysis"])

    def test_analysis_rechecks_version_and_authority_outside_network(self):
        doc = self.draft()
        def change(*args):
            answer = self.fake(*args)
            self.grant(self.reviewer, ["store-order"])
            self.grant(self.reviewer, REPOS)
            return answer
        self.ai.side_effect = change
        with self.assertRaises(PlatformError):
            self.act("analyze_document", self.reviewer, **self.key(doc))
        self.assertIsNone(self.act("get_document", document=doc["id"])["review"]["analysis"])
        def save(*args):
            answer = self.fake(*args)
            self.draft(document=doc["id"], expected_version=1, title="新标题")
            return answer
        self.ai.side_effect = save
        with self.assertRaises(PlatformError):
            self.analyze(doc)
        self.assertIsNone(self.act("get_document", document=doc["id"], version=1)["review"]["analysis"])

    def test_forbid_reader_hidden_projects_and_user_supplied_model_or_body(self):
        doc = self.draft()
        for actor in (self.other, Actor("其他", "outside", "owner")):
            with self.assertRaises(PlatformError):
                self.act("analyze_document", actor, **self.key(doc))
        for extra in (dict(model="cloud"), dict(text="other"), dict(blocks=[]), dict(version=True)):
            with self.assertRaises(PlatformError):
                self.act("analyze_document", **{**self.key(doc), **extra})
        self.ai.assert_not_called()
        self.transfer(self.approve(self.analyze(doc)))
        self.grant(self.reviewer, ["store-order"])
        self.assertFalse(self.platform.view(self.reviewer)["document_links"])
        self.assertNotIn("REQ-042", self.platform.view(self.reviewer)["requirements"])

    def test_new_document_creates_draft_and_suggests_repos_without_automatic_adoption(self):
        pr = self.act("create_project", name="应用", repos="store-app,store-lib", mode="new")
        self.grant(self.reviewer, ["store-app", "store-lib"], pr["id"])
        doc = self.draft("订单需要登记取消结果\n\nAC-03 过期券", project=pr["id"], source=None)
        transferred = self.transfer(self.approve(self.analyze(doc)))
        target = transferred["review"]["target"]
        self.assertEqual(target["status"], "draft")
        args = dict(requirement=target["requirement"], version=1)
        result = self.act("preview_requirement_design", **args)
        self.assertEqual(result["items"][0]["proposed_repos"], ["store-app", "store-lib"])
        self.assertTrue(all(r["decision"] == "pending" for r in result["items"]))
        with self.assertRaises(PlatformError):
            self.act("start_delivery", **args)

        self.assertFalse(result["editable"])
        with self.assertRaisesRegex(PlatformError, "先确认"):
            self.act("review_requirement_item", **args, item=result["items"][0]["id"], expected_revision=0,
                     decision="adopted", repos=["store-app"])
        link = self.platform.view(self.owner)["document_links"][target["requirement"]+"/1"]
        self.act("confirm", **args, document_digest=link["confirmation"])
        with self.assertRaisesRegex(PlatformError, "审批需求设计"):
            self.act("start_delivery", **args)
        view = self.act("preview_requirement_design", **args)
        self.assertTrue(view["editable"])
        for item in view["items"]:
            view = self.act("review_requirement_item", **args, item=item["id"], expected_revision=view["revision"],
                            decision="adopted", repos=["store-app", "store-lib"],
                            catalog_sha256=(view.get("catalog") or {}).get("sha256"))
        view = self.act("save_requirement_design", **args, expected_revision=view["revision"],
                        dependencies="store-app:store-lib", compatibility="保留原查询结果", release="由外部 CI/CD 执行")
        approved = self.act("approve_requirement_design", **args, expected_revision=view["revision"],
                            plan_sha256=view["plan"]["sha256"])
        run = self.act("start_delivery", **args, design_sha256=approved["plan"]["sha256"])
        self.assertEqual({r["repo"] for r in run["tasks"]}, {"store-app", "store-lib"})
        self.assertEqual(run["document_origin"]["digest"], link["digest"])
        self.assertEqual(run["requirement_design"]["sha256"], approved["plan"]["sha256"])

    def test_new_document_version_refreshes_only_its_own_unconfirmed_draft(self):
        doc = self.draft("订单需要记录时间", source=None)
        target = self.transfer(self.approve(self.analyze(doc)))["review"]["target"]
        key = target["requirement"] + "/1"
        original = self.platform.view(self.owner)["document_links"][key]["confirmation"]
        changed = self.draft("订单需要记录时间和时区", source=None, document=doc["id"], expected_version=1)
        args = dict(requirement=target["requirement"], version=1)
        self.assertTrue(self.platform.view(self.owner)["document_links"][key]["requires_review"])
        with self.assertRaises(PlatformError):
            self.act("confirm", **args, document_digest=original)
        self.assertEqual(self.transfer(self.approve(self.analyze(changed)))["review"]["target"], target)
        world = self.platform.view(self.owner)
        revs = world["requirements"][target["requirement"]]["revisions"]
        self.assertEqual([r["source"] for r in revs], ["订单需要记录时间和时区"])
        with self.assertRaises(PlatformError):
            self.act("confirm", **args, document_digest=original)
        self.act("confirm", **args, document_digest=world["document_links"][key]["confirmation"])

    def test_title_only_change_refreshes_the_name_of_a_document_created_draft(self):
        doc = self.draft("保留首次受理时间", title="旧标题", source=None)
        target = self.transfer(self.approve(self.analyze(doc)))["review"]["target"]
        renamed = self.draft("保留首次受理时间", title="受理时间", source=None,
                             document=doc["id"], expected_version=1)
        self.assertEqual(self.transfer(self.approve(self.analyze(renamed)))["review"]["target"], target)
        req = self.platform.view(self.owner)["requirements"][target["requirement"]]
        self.assertEqual((req["title"], req["revisions"][0]["filename"]), ("受理时间", "受理时间.md"))

    def test_one_multiline_block_keeps_repo_proposals_on_their_own_source_lines(self):
        doc = self.draft(source=None, blocks=[{"type": "paragraph", "text": "\n- 订单受理\n- 库存释放"}])
        self.ai.side_effect = None
        self.ai.return_value = {"model": "local-qwen", "model_name": "fixture", "scenarios": [],
                                "tasks": [{"repo": repo, "block": 1, "line": n, "text": repo}
                                          for n, repo in enumerate(REPOS[:2], 2)]}
        target = self.transfer(self.approve(self.analyze(doc)))["review"]["target"]
        view = self.act("preview_requirement_design", requirement=target["requirement"], version=1)
        self.assertEqual([row["proposed_repos"] for row in view["items"]], [[REPOS[0]], [REPOS[1]]])

    def test_drawings_in_real_projects_enter_the_requirement_and_keep_their_review(self):
        from tests.test_document_blocks import diagram
        doc = self.draft(source=None, blocks=[diagram()])
        draft = self.transfer(self.approve(self.analyze(doc)))["review"]["target"]
        world = self.platform.view(self.owner)
        source = world["requirements"][draft["requirement"]]["revisions"][0]["source"]
        self.assertIn("n2 · 判断 · 过期？", source)
        self.assertIn("n2 → n3（是）", source)
        self.assertEqual(world["document_links"][draft["requirement"]+"/1"]["document"], doc["id"])

    def test_table_body_and_review_capture_exact_cell_text_without_exposing_the_other_project(self):
        table = {"type": "table", "text": "", "rows": [["场景", "预期结果"], ["AC-03", "只关闭绑定"]]}
        doc = self.draft(source=None, blocks=[table])
        target = self.transfer(self.approve(self.analyze(doc)))["review"]["target"]
        view = self.platform.view(self.owner)
        source = view["requirements"][target["requirement"]]["revisions"][0]["source"]
        self.assertEqual(source, "场景\t预期结果\nAC-03\t只关闭绑定")
        self.grant(self.reviewer, REPOS[:1])
        self.assertNotIn(target["requirement"], self.platform.view(self.reviewer)["requirements"])
        with self.assertRaises(PlatformError):
            self.act("get_document", self.reviewer, document=doc["id"])

    def test_existing_pending_sample_v2_is_linked_once_not_rewritten(self):
        self.act("demo_revision")
        doc = self.draft(**{"source": {"requirement": "REQ-042", "version": 2}})
        item = self.transfer(self.approve(self.analyze(doc)))
        self.assertEqual(item["review"]["target"]["version"], 2)
        self.assertEqual(len(self.platform.view(self.owner)["requirements"]["REQ-042"]["revisions"]), 2)
