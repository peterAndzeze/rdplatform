import unittest
from copy import deepcopy
from hashlib import sha256

from rdplatform import remote_pr, requirement_design, requirement_review
from rdplatform.domain import Actor, PlatformError


PROJECT = "P-IMPACT"
REQUIREMENT = "REQ-IMPACT"
ORDERS = {"kind": "remote", "id": "1" * 64, "branch": "main"}
STOCK = {"kind": "remote", "id": "2" * 64, "branch": "main"}


class RequirementImpactTests(unittest.TestCase):
    def setUp(self):
        self.owner = Actor("Owner", "impact-workspace", "owner")
        self.reader = Actor("Reader", self.owner.workspace, "viewer")
        self.req = {"id": REQUIREMENT, "project": PROJECT, "active": 2, "revisions": [
            {"number": 1, "source": "# 规则\n- BR-01: Preserve old receipts\n- BR-02: Push all stock records\n\n"
                                    "# 验收\n- AC-03: Full cancellation only\n- AC-04: Return a receipt"},
            {"number": 2, "source": "# 规则\n- BR-01: Preserve old receipts\n- BR-05: Use a separate audit notice\n\n"
                                    "# 验收\n- AC-03: Accept partial cancellation\n- AC-04: Return a receipt"},
        ]}
        self.project = {"id": PROJECT, "repos": [{"name": "orders"}, {"name": "stock"}]}
        self.sheets = {}
        self.state = {"workspace": self.owner.workspace, "projects": {PROJECT: self.project},
                      "requirements": {REQUIREMENT: self.req}, "requirement_reviews": {REQUIREMENT: self.sheets},
                      "runs": {}}
        for version in self.req["revisions"]:
            number = version["number"]
            rows = requirement_review.public(self.req, version, self.project, None)["items"]
            decisions = {row["id"]: {"decision": "adopted", "repos": ["orders", "stock"]
                         if "Push all stock" in row["text"] else ["orders"]} for row in rows}
            self.sheets[str(number)] = {"revision": 2, "decisions": decisions}
        self.set_plan(1, "a", ["stock"])
        self.set_plan(2, "b", [])

    def set_plan(self, version, order_base, requires):
        number = str(version)
        sheet = self.sheets[number]
        version_row = self.req["revisions"][version - 1]
        items = requirement_review.public(self.req, version_row, self.project, sheet)["items"]
        tasks = [{"repo": "orders", "baseline": order_base * 40, "requires": requires,
                  "items": [row["id"] for row in items if "orders" in row["repos"]], "git_source": ORDERS}]
        if requires:
            tasks.append({"repo": "stock", "baseline": "c" * 64, "requires": [],
                          "items": [row["id"] for row in items if "stock" in row["repos"]], "git_source": STOCK})
        clause_fields = ("id", "kind", "text", "start_line", "end_line", "repos", "note")
        details = {"requirement": REQUIREMENT, "version": version, "based_on": 1,
                   "source_sha256": sha256(version_row["source"].encode()).hexdigest(), "tasks": tasks,
                   "clauses": [{field: row[field] for field in clause_fields} for row in items],
                   "compatibility": "Keep prior receipts", "release": "Use verified head"}
        sheet["plan"] = {**details, "status": "approved", "sha256": requirement_design._digest(details)}

    def start_recorded_run(self, version):
        key = f"{REQUIREMENT.lower()}-v{version}"
        tasks, publications, policy, ci_targets = [], [], {}, []
        for item in self.sheets[str(version)]["plan"]["tasks"]:
            repo, base, source = item["repo"], item["baseline"], item["git_source"]
            commit = ("d" if version == 1 else "e") * len(base)
            tasks.append({"repo": repo, "base": base, "change": {"commit": commit}, "git_source": source})
            publication = {"repo": repo, "repository": f"example/{repo}", "target": "main", "base": base,
                           "commit": commit, "branch": f"candidate/{self.owner.workspace}/{key}/{commit}",
                           "pull": 10 + version, "at": "2026-12-08T08:55:00+00:00"}
            publications.append(publication)
            policy[repo] = {"source": source, "repository": f"example/{repo}", "target": "main",
                            "branch_prefix": "candidate", "workflows": [19]}
            ci_targets.append({**publication, "runs": [{"id": 101, "workflow_id": 19, "run_attempt": 2,
                               "head_sha": commit, "head_branch": publication["branch"], "status": "completed",
                               "conclusion": "success"}]})
        bundle = remote_pr.bundled(self.owner.workspace, key, tasks, publications)
        ci = {"group": bundle["group"], "repositories": ci_targets, "at": "2026-12-08T08:58:00+00:00"}
        run = {"key": key, "version": version, "kind": "tracked", "requirement": REQUIREMENT, "tasks": tasks,
               "status": "superseded" if version == 1 else "tracked_verified", "remote_delivery": bundle,
               "workflow": {"development": {"remote_pr": policy}, "stages": [],
                            "history": [{"round": 1, "stages": [{"id": "review", "status": "completed", "remote_ci": ci}]}]}}
        if len(tasks) > 1:
            run["commit_group"] = bundle["group"]
        self.state["runs"][key] = run
        return run

    def preview(self, version=2, actor=None, **options):
        return requirement_design.preview(self.state, actor or self.owner,
                                          {"requirement": REQUIREMENT, "version": version, **options})

    def test_opt_in_projects_adopted_rules_scenarios_and_scoped_plan_deltas(self):
        self.assertNotIn("impact", self.preview())
        impact = self.preview(impact=True).get("impact")
        self.assertIsNotNone(impact)
        self.assertEqual((impact["previous_version"], impact["current_version"]), (1, 2))
        clauses = impact["clauses"]
        self.assertIn("BR-05", clauses["added"][0]["text"])
        self.assertIn("BR-02", clauses["removed"][0]["text"])
        scenario = clauses["changed"][0]
        self.assertEqual(scenario["after"]["kind"], "scenario")
        self.assertIn("Full cancellation", scenario["before"]["text"])
        self.assertIn("partial cancellation", scenario["after"]["text"])
        self.assertEqual(clauses["unchanged"], 2)
        repos = impact["repositories"]
        self.assertEqual(repos["affected"], ["orders", "stock"])
        self.assertEqual(repos["removed"][0]["repo"], "stock")
        before, after = repos["changed"][0]["before"], repos["changed"][0]["after"]
        self.assertEqual((before["baseline"], before["requires"]), ("a" * 40, ["stock"]))
        self.assertEqual((after["baseline"], after["requires"]), ("b" * 40, []))

    def test_open_reviews_and_missing_or_stale_plans_leave_explicit_gaps(self):
        items = requirement_review.public(self.req, self.req["revisions"][1], self.project, self.sheets["2"])["items"]
        changed = next(item for item in items if "AC-03" in item["text"])
        del self.sheets["2"]["decisions"][changed["id"]]
        self.sheets["2"]["plan"]["status"] = "draft"
        impact = self.preview(impact=True).get("impact")
        self.assertIsNotNone(impact)
        self.assertEqual(impact["designs"]["current"], "stale")
        self.assertFalse(impact["repositories"]["removed"])
        self.assertFalse(impact["clauses"]["changed"])
        self.assertFalse(any("AC-03" in row["text"] for row in impact["clauses"]["removed"]))
        self.assertTrue(any("核对" in message for message in impact["gaps"]))
        del self.sheets["2"]["plan"]
        result = self.preview(impact=True)["impact"]
        self.assertEqual(result["designs"]["current"], "missing")
        self.assertEqual(result["delivery"]["current"]["status"], "missing")
        self.assertFalse(result["delivery"]["current"]["prs"])

    def test_historical_pr_and_ci_are_pinned_to_complete_recorded_groups_and_source(self):
        past = self.start_recorded_run(1)
        current = self.start_recorded_run(2)
        impact = self.preview(impact=True).get("impact")
        self.assertIsNotNone(impact)
        old = impact["delivery"]["previous"]
        self.assertEqual((old["run"], old["status"]), (past["key"], "recorded"))
        published = old["prs"][0]
        self.assertEqual((published["repository"], published["pull"], published["source"]), ("example/orders", 11, ORDERS))
        self.assertEqual(published["ci"][0]["checks"][0]["run_attempt"], 2)
        pr = impact["delivery"]["current"]["prs"][0]
        self.assertEqual((pr["base"], pr["commit"], pr["pull"]), ("b" * 40, "e" * 40, 12))
        stage = current["workflow"]["history"][0]["stages"][0]
        stage["remote_ci"]["repositories"][0]["runs"][0]["head_sha"] = "f" * 40
        result = self.preview(impact=True)["impact"]
        self.assertFalse(result["delivery"]["current"]["prs"][0]["ci"])
        self.assertTrue(any("CI" in message for message in result["gaps"]))
        past["remote_delivery"]["repositories"].pop()
        result = self.preview(impact=True)["impact"]
        self.assertEqual(result["delivery"]["previous"]["status"], "unrecorded")
        self.assertFalse(result["delivery"]["previous"]["prs"])
        current["workflow"]["development"]["remote_pr"]["orders"]["source"] = STOCK
        self.assertFalse(self.preview(impact=True)["impact"]["delivery"]["current"]["prs"])

    def test_verified_commit_status_in_version_impact_is_not_an_actions_attempt(self):
        run = self.start_recorded_run(2)
        run["release_policy"] = {"design": "approved"}
        target = run["workflow"]["history"][0]["stages"][0]["remote_ci"]["repositories"][0]
        required = {"context": "receipt-ci", "creator_id": 32}
        run["workflow"]["development"]["remote_pr"][target["repo"]].update(workflows=[], required_status=required)
        target.update(runs=[], status={**required, "id": 99, "sha": target["commit"], "state": "success"})
        delivery = self.preview(impact=True)["impact"]["delivery"]["current"]
        self.assertTrue(delivery["has_acceptance"])
        pr = next(pr for pr in delivery["prs"] if pr["repo"] == target["repo"])
        self.assertEqual(pr["ci"][0]["checks"], [])
        self.assertEqual(pr["ci"][0]["commit_status"], target["status"])
        target["status"]["sha"] = target["base"]
        self.assertNotIn("commit_status", str(self.preview(impact=True)["impact"]["delivery"]))

    def test_scenario_trace_requires_matching_frozen_design_and_authorized_pr_group(self):
        for version in (1, 2):
            run = self.start_recorded_run(version)
            run["requirement_design"] = deepcopy(self.sheets[str(version)]["plan"])
        def traces():
            return self.preview(impact=True)["impact"]["scenarios"]
        rows = traces()
        self.assertEqual([(r["version"], r["reason"]) for r in rows],
                         [(1, "changed"), (1, "retest"), (2, "changed"), (2, "retest")])
        self.assertEqual(rows[0]["targets"][0]["pull"], 11)
        self.assertEqual(rows[2]["targets"][0]["pull"], 12)
        self.assertNotIn("stock", [row["repo"] for row in rows[0]["targets"]])
        run["requirement_design"]["release"] = "a different design"
        self.assertIsNone(traces()[2]["targets"][0]["pull"])
        run["requirement_design"] = deepcopy(self.sheets["2"]["plan"])
        run["remote_delivery"]["repositories"][0]["commit"] = "f" * 40
        self.assertIsNone(traces()[2]["targets"][0]["pull"])
        self.state["access"] = {"grants": {PROJECT: {"member": {self.reader.identity:
                                 {"repos": ["stock", "orders"], "environments": {}}}}}}
        limited = self.preview(actor=self.reader, impact=True)["impact"]["scenarios"]
        self.assertTrue(all(t["pull"] is None for row in limited for t in row["targets"]))

    def test_upstream_rule_change_reaches_unchanged_scenarios_through_dependencies_only(self):
        for version in self.req["revisions"]:
            version["source"] = "# 规则\n- BR-01: Upstream " + str(version["number"]) + "\n# 验收\n- AC-01: Display"
            sheet = self.sheets[str(version["number"])]
            rows = requirement_review.public(self.req, version, self.project, None)["items"]
            sheet["decisions"] = {row["id"]: {"decision": "adopted", "repos": [repo]}
                                  for row, repo in zip(rows, ["stock", "orders"])}
            self.set_plan(version["number"], "a", ["stock"])
        impact = self.preview(impact=True)["impact"]
        self.assertEqual(impact["repositories"]["affected"], ["stock"])
        self.assertEqual(impact["downstream"], ["orders"])
        self.assertEqual([r["reason"] for r in impact["scenarios"]], ["retest", "retest"])
        self.assertEqual(impact["scenarios"][1]["targets"][0]["path"], ["stock", "orders"])
        for sheet in self.sheets.values():
            sheet["revision"] += 1
        self.assertFalse(self.preview(impact=True)["impact"]["scenarios"])

    def test_current_grants_gate_prs_and_historical_scope(self):
        self.start_recorded_run(1)
        self.start_recorded_run(2)
        grant = {"repos": ["orders", "stock"], "environments": {}}
        self.state["access"] = {"grants": {PROJECT: {"member": {self.reader.identity: grant}}}}
        impact = self.preview(actor=self.reader, impact=True).get("impact")
        self.assertIsNotNone(impact)
        self.assertEqual(impact["delivery"]["previous"], {"run": None, "status": "restricted", "prs": []})
        self.assertEqual(impact["designs"]["previous"], "approved")
        grant["repos"] = ["orders"]
        with self.assertRaises(PlatformError) as forbidden:
            self.preview(actor=self.reader, impact=True)
        self.assertEqual(forbidden.exception.status, 403)
        self.project["repos"].pop()
        grant["environments"] = {"test": ["read"]}
        restricted = self.preview(actor=self.reader, impact=True)["impact"]
        self.assertEqual(restricted["delivery"]["previous"], {"run": None, "status": "restricted", "prs": []})
        self.assertEqual(restricted["delivery"]["current"]["status"], "recorded")
        self.assertEqual(restricted["designs"]["previous"], "restricted")
        self.assertNotIn("stock", str(restricted))

    def test_ci_archive_keeps_failed_and_passed_attempts_for_exact_pr_group_only(self):
        run = self.start_recorded_run(2)
        publication, = run["remote_delivery"]["repositories"]
        receipt = {"repo": "orders", "group": run["remote_delivery"]["group"]["id"], "id": 101,
                   "pull": publication["pull"], "head": publication["commit"], "branch": publication["branch"],
                   "workflow_id": 19, "channels": ["actions_api", "webhook"]}
        self.state["delivery_improvements"] = {run["key"]: {"ci_attempts": {
            "failed": {**receipt, "run_attempt": 1, "conclusion": "failure"},
            "passed": {**receipt, "run_attempt": 2, "conclusion": "success"},
            "unverified": {**receipt, "run_attempt": 3, "conclusion": "failure", "channels": ["webhook"]},
            "unrelated": {**receipt, "run_attempt": 4, "conclusion": "failure", "pull": 999},
        }}}
        checks = self.preview(impact=True)["impact"]["delivery"]["current"]["prs"][0]["ci"]
        attempts = next(check["checks"] for check in checks if check["stage"] == "archive")
        self.assertEqual([(row["run_attempt"], row["conclusion"]) for row in attempts], [(2, "success"), (1, "failure")])

    def test_review_opt_in_returns_the_new_revision_impact_from_the_same_write(self):
        sheet = self.sheets["2"]
        del sheet["plan"]
        view = self.preview(impact=True)
        target = next(item for item in view["items"] if "BR-05" in item["text"])
        self.state["activity"] = []
        updated = requirement_design.change(None, self.state, self.owner, requirement_design.REVIEW,
                                            {"impact": True, "requirement": REQUIREMENT, "version": 2,
                                             "expected_revision": view["revision"], "item": target["id"],
                                             "decision": "dismissed", "note": "Move to a separate iteration"})
        self.assertEqual(updated["revision"], view["revision"] + 1)
        self.assertFalse(updated["impact"]["clauses"]["added"])
        self.assertEqual(updated, self.preview(impact=True))

    def test_readback_does_not_mutate_state_and_requires_boolean_opt_in(self):
        snapshot = deepcopy(self.state)
        self.assertIsNotNone(self.preview(version=1, impact=True).get("impact"))
        self.assertEqual(self.state, snapshot)
        with self.assertRaises(PlatformError) as invalid:
            self.preview(impact=1)
        self.assertEqual(invalid.exception.status, 400)
