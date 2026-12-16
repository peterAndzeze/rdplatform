import unittest
from copy import deepcopy

from rdplatform import requirement_design, requirement_review
from tests import test_requirement_impact as fixture


class MigrationPreviewTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.RequirementImpactTests()
        self.f.setUp()
        for version in self.f.req["revisions"]:
            number = version["number"]
            version["source"] = f"# 规则\n- BR-01: Upstream v{number}\n# 验收\n- AC-01: Display"
            items = requirement_review.public(self.f.req, version, self.f.project, None)["items"]
            self.f.sheets[str(number)]["decisions"] = {
                row["id"]: {"decision": "adopted", "repos": [repo]}
                for row, repo in zip(items, ["stock", "orders"])
            }
            self.f.set_plan(number, "a", ["stock"])
        self.f.req["active"] = 1
        self.old = self.f.start_recorded_run(1)
        self.old["requirement_design"] = deepcopy(self.f.sheets["1"]["plan"])
        self.old["status"] = "tracked_started"
        self.old.pop("commit_group")
        self.old.pop("remote_delivery")
        self.old["tasks"][0].update(id="T-01", change=None)
        task = self.old["tasks"][1]
        task.update(id="T-02")
        commit = task["change"]["commit"]
        task["change"].update(repo="stock", base=task["base"],
                              candidate_ref=f"refs/ai-rd/{self.f.owner.workspace}/{self.old['key']}/{commit}")

    def preview(self, actor=None):
        return self.f.preview(impact=True, actor=actor)["impact"].get("migration")

    def rows(self):
        return {r["repo"]: r for r in self.preview()["repositories"]}

    def test_live_tasks_and_candidate_are_only_projected_and_changes_reach_downstream(self):
        snapshot = deepcopy(self.f.state)
        self.assertEqual(self.preview()["status"], "active")
        rows = self.rows()
        self.assertEqual(rows["stock"]["task"], "T-02")
        self.assertEqual(rows["stock"]["state"], "candidate")
        self.assertEqual(rows["stock"]["commit"], "d" * 64)
        self.assertEqual(rows["stock"]["action"], "change")
        self.assertEqual(rows["orders"]["state"], "pending")
        self.assertEqual(rows["orders"]["action"], "retest")
        self.assertIn("stock → orders", rows["orders"]["reason"])
        self.assertEqual(self.f.state, snapshot)
        self.old["status"] = "superseded"
        self.assertEqual(self.preview()["status"], "archived")

    def test_no_unearned_remove_or_reuse_when_current_revision_is_partial(self):
        self.f.sheets["2"]["decisions"].clear()
        for _ in range(2):
            self.assertEqual({r["action"] for r in self.rows().values()}, {"pending"})
            self.f.sheets["2"].pop("plan", None)
        self.assertEqual(self.rows()["stock"]["state"], "candidate")

    def test_removed_and_unchanged_repos_are_not_automatically_carried_forward(self):
        sheet = self.f.sheets["2"]
        next(iter(sheet["decisions"].values())).update(decision="dismissed", repos=[])
        self.f.set_plan(2, "a", [])
        self.assertEqual(self.rows()["stock"]["action"], "remove")
        self.assertEqual(self.rows()["orders"]["action"], "change")
        self.f.req["revisions"][1]["source"] = self.f.req["revisions"][0]["source"]
        items = requirement_review.public(self.f.req, self.f.req["revisions"][1], self.f.project, None)["items"]
        sheet["decisions"] = {row["id"]: {"decision": "adopted", "repos": [repo]}
                              for row, repo in zip(items, ["stock", "orders"])}
        self.f.set_plan(2, "a", ["stock"])
        self.assertEqual({r["action"] for r in self.rows().values()}, {"review"})
        sheet["plan"]["compatibility"] = "New compatibility policy"
        sheet["plan"]["sha256"] = requirement_design._digest({
            k: v for k, v in sheet["plan"].items() if k not in ("sha256", "status")})
        self.assertEqual({r["action"] for r in self.rows().values()}, {"change"})

    def test_missing_authority_or_mismatched_frozen_inputs_cannot_expose_candidates(self):
        grant = {"repos": ["orders", "stock"], "environments": {}}
        self.f.state["access"] = {"grants": {fixture.PROJECT: {"member": {self.f.reader.identity: grant}}}}
        self.assertIsNone(self.preview(actor=self.f.reader))
        grant["environments"]["test"] = ["read"]
        self.assertIsNotNone(self.preview(actor=self.f.reader))
        grant["environments"].clear()
        self.assertIsNone(self.preview(actor=self.f.reader))
        self.old["requirement_design"]["release"] = "Wrong design"
        self.assertNotIn("d" * 64, str(self.preview()))

    def test_bad_reference_or_mixed_object_formats_do_not_count_as_candidates(self):
        change = self.old["tasks"][1]["change"]
        change["candidate_ref"] += "-other"
        self.assertEqual(self.rows()["stock"]["state"], "unverified")
        self.assertIsNone(self.rows()["stock"]["commit"])
        change.pop("candidate_ref")
        change["commit"] = "a" * 40
        self.assertEqual(self.rows()["stock"]["state"], "unverified")
        self.assertIsNone(self.rows()["stock"]["commit"])
