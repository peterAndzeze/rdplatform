"""A checked proposal must remain tied to the exact review, authorization and source."""

import tempfile
import unittest
from unittest.mock import patch

from rdplatform import document_decisions, iteration, maintenance, requirement_design
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.workspace_cleanup import cleanup_workspace


class DocumentDecisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        self.platform = Platform(temp.name, tracked_repos={})
        self.author = Actor("起草人", "document-decisions", "owner", "author")
        self.peer = Actor("文档评审", self.author.workspace, "editor", "peer")
        self.product = Actor("产品经理", self.author.workspace, "editor", "product")
        self.viewer = Actor("观察员", self.author.workspace, "viewer", "observer")
        maintenance.register_bootstrap(self.platform.store, [self.author, self.peer, self.product, self.viewer])
        self.repos = ["billing", "messages", "legacy"]
        self.project = self.act("create_project", name="商户账单", repos=",".join(self.repos), mode="new")["id"]
        for user in (self.peer, self.product, self.viewer):
            self.grant(user, self.repos)
        self.blocks = [{"type": "heading1", "text": "结算"},
                       {"type": "bullet", "text": "账单日生成账单。"},
                       {"type": "bullet", "text": "账单尽快通知。"},
                       {"type": "bullet", "text": "AC-07 账单生成成功。"}]
        self.suggestion = dict(model="local-qwen", model_name="fixture", review_protocol=1,
                               rules=[dict(block=2, text="账单日生成账单。", repo="legacy"),
                                      dict(block=3, text="账单尽快通知。")],
                               questions=[dict(block=3, text="通知时限？", excerpt="账单尽快通知。")],
                               scenarios=[dict(id="AC-07", text="账单生成成功。", block=4, repo="billing")],
                               tasks=[dict(repo="legacy", block=2), dict(repo="messages", block=3)])
        fake = patch("rdplatform.document_analysis.analyze", return_value=self.suggestion)
        fake.start()
        self.addCleanup(fake.stop)
        self.transfer()
        self.decisions = [dict(decision="adopted", repos=["billing"], note="以财务账期为准"),
                          dict(decision="adopted", repos=["messages"], note=""),
                          dict(decision="dismissed", repos=[], note="重复的建议")]
        self.answers = [dict(decision="answered", note="出单后 10 分钟内完成")]

    def act(self, operation, user=None, **kwargs):
        return self.platform.apply(user or self.author, operation, kwargs)

    def grant(self, user, repos):
        self.act("set_access_grant", project=self.project, kind="member", subject=user.identity,
                 repos=repos, environments={})

    def transfer(self, **overrides):
        doc = self.act("save_document", **(dict(title="账单通知", project=self.project, expected_version=0,
                                              blocks=self.blocks) | overrides))
        self.doc = dict(document=doc["id"], version=doc["version"])
        review = self.act("analyze_document", **self.doc)["review"]
        proof = dict(**self.doc, digest=review["digest"], comment_revision=doc["comment_revision"])
        self.act("approve_document", self.peer, **proof)
        target = self.act("transfer_document", **proof)["review"]["target"]
        self.req = dict(requirement=target["requirement"], version=target["version"])
        self.link = self.read()
        self.base = {**self.req, "document_digest": self.link["confirmation"]}

    def read(self):
        return self.platform.view(self.author)["document_links"]["{requirement}/{version}".format(**self.req)]

    def check(self, user=None, **overrides):
        return self.act("review_document_suggestions", user or self.product, **(self.base | dict(
            expected_revision=0, decisions=self.decisions, answers=self.answers) | overrides))

    def test_require_authorized_confirmation_of_the_entire_current_review(self):
        for extra in ({}, {"check_revision": 0}, {"check_revision": 1}):
            with self.assertRaisesRegex(PlatformError, "核对"):
                self.act("confirm", **self.base, **extra)
        self.assertFalse(self.read().get("requires_review"))
        facts = self.link["facts"]
        self.assertEqual([(r["kind"], r["start_line"], r["proposed_repos"]) for r in facts],
                         [("rule", 2, ["legacy"]), ("rule", 3, ["messages"]), ("scenario", 4, ["billing"])])
        self.assertEqual(facts[2]["id"], "AC-07")
        result = self.check()
        self.assertEqual(result["reviewed_by"], {"id": "product", "name": "产品经理"})
        self.assertEqual(result["revision"], 1)
        self.assertEqual(self.read()["check"], result)
        self.assertNotIn("check_subject", self.read())
        self.assertEqual(self.read()["facts"], facts)
        with self.assertRaises(PlatformError):
            self.check()
        replaced = self.check(expected_revision=1)
        for extra in ({}, {"check_revision": 1}, {"check_revision": True}):
            with self.assertRaises(PlatformError):
                self.act("confirm", **self.base, **extra)
        self.act("confirm", **self.base, check_revision=replaced["revision"])
        with self.assertRaises(PlatformError):
            self.check(expected_revision=2)

    def next_document(self):
        self.check()
        self.act("confirm", **self.base, check_revision=1)
        self.blocks[0]["text"] = "结算二期"
        self.transfer(document=self.doc["document"], expected_version=1)
        self.assertEqual(self.req["version"], 2)

    def test_prior_assignments_are_hints_only_and_require_continuous_authorization(self):
        self.decisions[2] = dict(decision="adopted", repos=["billing", "messages"], note="")
        self.suggestion["scenarios"][0]["repo"] = "legacy"
        self.next_document()
        facts = self.link["facts"]
        self.assertEqual(facts[0]["prior"], {"version": 1, "repos": ["billing"]})
        self.assertEqual(facts[2]["prior"], {"version": 1, "repos": ["billing", "messages"]})
        self.assertEqual(facts[2]["proposed_repos"], ["legacy"])
        self.assertNotIn("check", self.link)
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.author.workspace)
            self.assertNotIn("prior", str(state["document_links"]))
        with self.assertRaises(PlatformError):
            self.act("confirm", **self.base, check_revision=1)
        self.grant(self.product, ["billing"])
        self.grant(self.product, self.repos)
        self.assertNotIn("prior", str(self.read()["facts"]))

    def test_prior_excludes_changed_dismissed_and_reopened_sources(self):
        self.blocks[1]["text"] = self.suggestion["rules"][0]["text"] = "月末生成账单。"
        self.next_document()
        facts = self.link["facts"]
        self.assertNotIn("prior", facts[0])
        self.assertEqual(facts[1]["prior"]["repos"], ["messages"])
        self.assertNotIn("prior", facts[2])
        self.act("add_document_comment", **self.doc, text="请复查通知规则")
        self.assertNotIn("prior", str(self.read()["facts"]))

    def test_prior_excludes_ambiguous_repeat_in_new_draft(self):
        self.blocks.append(self.blocks[2].copy())
        self.suggestion["rules"].append(dict(self.suggestion["rules"][1], block=5))
        self.next_document()
        facts = self.link["facts"]
        self.assertIn("prior", facts[0])
        self.assertNotIn("prior", facts[1])
        self.assertNotIn("prior", facts[2])

    def test_prior_requires_same_source_unique_previous_clause_and_in_scope_repositories(self):
        self.next_document()
        req_id = self.req["requirement"]
        with self.platform.store.transaction(write=False) as db:
            state = self.platform.store.load(db, self.author.workspace)
            old = state["document_links"][f"{req_id}/1"]
            current = state["document_links"][f"{req_id}/2"]

            def hints():
                return document_decisions.prior_assignments(db, state, state["requirements"][req_id], current)

            self.assertIn("prior", hints()[0])
            self.assertNotIn("prior", current["facts"][0])
            old["check"]["decisions"][0]["repos"] = ["billing", "foreign"]
            self.assertNotIn("prior", hints()[0])
            old["facts"][0] = dict(old["facts"][1])
            self.assertNotIn("prior", hints()[1])
            old["facts"][0]["text"] = "不重复"
            self.assertIn("prior", hints()[1])
            old["document"] = "DOC-other"
            self.assertNotIn("prior", hints()[1])

    def test_incomplete_answers_foreign_repos_injected_notes_and_empty_decisions_fail_closed(self):
        invalid = [dict(answers=[]), dict(answers=None), dict(answers=[dict(decision="answered", note="   ")]),
                   dict(answers=[dict(decision="dismissed", note="\0")]), dict(answers=[dict(decision="accepted", note="无")]),
                   dict(answers=[dict(decision="answered", note="x"*501)]), dict(decisions=[]),
                   dict(decisions=[{}]*3), dict(expected_revision=False), dict(document_digest="another"),
                   dict(version=True), dict(spoofed_checker="reviewer")]
        for bad in [dict(repos=[]), dict(repos=["foreign"]), dict(repos=["billing", "billing"]),
                    dict(repos=[{}]), dict(reviewed_by="fake"), dict(decision=[]), dict(decision="pending"),
                    dict(decision="dismissed"), dict(decision="dismissed", repos=[], note="")]:
            invalid.append(dict(decisions=[self.decisions[0] | bad, *self.decisions[1:]]))
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(PlatformError):
                self.check(**payload)
        self.assertNotIn("check", self.read())

    def test_revoked_and_regranted_authority_comment_or_new_transfer_expires_decision(self):
        with self.assertRaises(PlatformError):
            self.check(self.viewer)
        self.grant(self.product, ["billing"])
        with self.assertRaises(PlatformError):
            self.check()
        self.grant(self.product, self.repos)
        self.check()
        self.grant(self.product, ["billing"])
        self.grant(self.product, self.repos)
        with self.assertRaises(PlatformError):
            self.act("confirm", **self.base, check_revision=1)
        self.assertTrue(self.read()["check_stale"])
        self.check(self.author, expected_revision=1)
        self.act("add_document_comment", **self.doc, text="核对通知期限")
        self.assertTrue(self.read()["requires_review"])
        with self.assertRaises(PlatformError):
            self.check(expected_revision=2)
        with self.assertRaises(PlatformError):
            self.act("confirm", **self.base, check_revision=2)
        self.assertEqual(self.read()["check"]["revision"], 2)

    def test_revised_document_invalidates_checks_and_stale_forms(self):
        self.check()
        old = self.base
        self.transfer(document=self.doc["document"], expected_version=1, title="月账单")
        self.assertNotIn("check", self.read())
        self.assertNotEqual(self.base["document_digest"], old["document_digest"])
        with self.assertRaises(PlatformError):
            self.check(**old)
        self.check()
        with self.assertRaises(PlatformError):
            self.act("confirm", **old, check_revision=1)
        self.grant(self.peer, ["billing"])
        self.grant(self.peer, self.repos)
        with self.assertRaises(PlatformError):
            self.act("confirm", **self.base, check_revision=1)
        with self.assertRaises(PlatformError):
            self.check(expected_revision=1)

    def test_human_corrections_and_answers_travel_to_selected_tasks_only_after_design_approval(self):
        self.check()
        confirmed = self.act("confirm", **self.base, check_revision=1)
        self.assertNotIn("10 分钟", confirmed["source"])
        sheet = self.act("preview_requirement_design", **self.req)
        self.assertEqual([row["proposed_repos"] for row in sheet["items"]], [["billing"], ["messages"], []])
        self.assertTrue(all(row["decision"] == "pending" for row in sheet["items"]))
        self.assertIn("10 分钟", str(sheet["items"][1]["document_notes"]))
        self.assertNotIn("10 分钟", str(sheet["items"][0]))
        with self.assertRaises(PlatformError):
            self.act("start_delivery", **self.req)
        for row in sheet["items"]:
            repos = row["proposed_repos"] or ["billing"]
            sheet = self.act("review_requirement_item", **self.req, item=row["id"], decision="adopted",
                             repos=repos, expected_revision=sheet["revision"])
        plan = self.act("save_requirement_design", **self.req, expected_revision=sheet["revision"],
                        dependencies="messages:billing", compatibility="兼容旧消息", release="走外部流水线")
        self.assertEqual([task["repo"] for task in plan["plan"]["tasks"]], ["billing", "messages"])
        self.assertNotIn("重复的建议", str(plan["plan"]))
        self.assertIn("10 分钟", str(plan["plan"]["clauses"][1]["document_notes"]))
        self.act("approve_requirement_design", **self.req, expected_revision=plan["revision"],
                 plan_sha256=plan["plan"]["sha256"])
        run = self.act("start_delivery", **self.req, design_sha256=plan["plan"]["sha256"])
        world = self.platform.view(self.author)
        delivery = requirement_design.delivery_requirement(world, run)["source"]
        billing, messages = delivery.split("## messages")
        self.assertNotIn("10 分钟", billing)
        self.assertIn("以财务账期为准", billing)
        self.assertIn("出单后 10 分钟内完成", messages)
        self.assertNotIn("重复的建议", messages)

    def test_clarification_change_blocks_previous_candidate_reuse_only_in_affected_repo(self):
        clause = dict(kind="rule", text="通知", note="", repos=["messages"])
        before = {"clauses": [dict(clause, document_notes=["五分钟"])]}
        after = {"clauses": [dict(clause, document_notes=["半小时"])]}
        self.assertNotEqual(iteration._scope(before, "messages"), iteration._scope(after, "messages"))
        self.assertEqual(iteration._scope(before, "billing"), iteration._scope(after, "billing"))

    def test_rule_scope_beats_task_anchors_even_for_a_deliberate_abstention(self):
        self.suggestion["rule_repos"] = [["billing", "messages"], []]
        self.transfer()
        self.assertEqual([r["proposed_repos"] for r in self.link["facts"]], [["billing", "messages"], [], ["billing"]])

    def test_question_rejected_with_reason_is_not_a_design_instruction(self):
        self.check(answers=[dict(decision="dismissed", note="本次不处理")])
        self.act("confirm", **self.base, check_revision=1)
        plan = self.act("preview_requirement_design", **self.req)
        self.assertNotIn("本次不处理", str(plan))
