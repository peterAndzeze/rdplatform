"""Multi-project scheduling, visibility, authority and evidence are independent gates."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase

from rdplatform import access, decision_graph, maintenance, project_repair
from rdplatform.domain import Actor, PlatformError
from tests import test_project_auto as fixture

SIGN = "authorize_project_network"
APPROVE = "approve_network_skill"
ROLLBACK = "rollback_network_skill"


class NetworkTests(TestCase):
    for method in ("do", "team", "project", "form", "preview", "configure", "grant", "prepare"):
        locals()[method] = getattr(fixture.Coordination, method)

    def setUp(self):
        fixture.Coordination.setUp(self)
        with self.app.store.transaction() as db:
            (self.product,) = self.app.store.load(db, self.owner.workspace)["product_teams"]
        self.third = self.project(self.product, "结算")
        self.refs = [self.left, self.right, self.prepare(self.third, "结算回执", "AC-31")]
        self.users = [
            self.owner,
            Actor("提醒", "unit-team", "owner", "after"),
            Actor("结算", "unit-team", "owner", "pay"),
        ]
        maintenance.register_bootstrap(self.app.store, self.users + [self.writer, self.reader])
        self.nodes = [
            dict(**ref, project=p, criterion=ac, requires=deps, paths={"order": ["Order.java"]})
            for ref, p, ac, deps in zip(
                self.refs,
                [self.origin, self.target, self.third],
                ["AC-04", "AC-21", "AC-31"],
                [[], [self.origin], [self.origin]],
            )
        ]
        self.cases = [dict(id="boundary", inputs=[7], expected=[[1], [1], [1]])]
        self.assertTrue(hasattr(self.app.project_coordinator, "network"), "no project graph coordinator")
        self.worker = self.app.project_coordinator.network

    def register(self, runner=None, **values):
        options = dict(
            nodes=self.nodes, cases=self.cases, parameters=["day"], runner=runner or self.run_probe
        )
        return self.worker.register(self.owner.workspace, self.product, **(options | values))

    def panel(self, i=0, actor=None):
        (card,) = self.do("preview_team_outputs", actor or self.users[i], **self.refs[i])["networks"]
        return card

    def submit(self, i=0, actor=None, action=SIGN, card=None, **kwargs):
        view = card or self.panel(i, actor)
        self.do(action, actor or self.users[i], **self.refs[i], id=view["id"], token=view["token"], **kwargs)

    def run_probe(self, ticket):
        return [
            dict(inputs=[7], id="boundary", nonce=ticket["nonce"], trace="a" * 32, actual=[[1], [1], [1]])
        ]

    def test_dependencies_reject_cycle_unknown_or_duplicate_nodes_before_authorization(self):
        for deps in [[self.target], ["unregistered"], [self.origin]]:
            rows = deepcopy(self.nodes)
            rows[0]["requires"] = deps
            with self.assertRaises(PlatformError):
                self.register(nodes=rows)
        for rows in [
            self.nodes[:2],
            self.nodes + [self.nodes[1]],
            self.nodes[:2] + [dict(self.nodes[2], project=self.target)],
        ]:
            with self.assertRaises(PlatformError):
                self.register(nodes=rows)
        for case in [dict(expected=[[1], [True], [1]]), dict(inputs=[1, 2]), dict(expected=[[1]])]:
            with self.assertRaises(PlatformError):
                self.register(cases=[self.cases[0] | case])
        with self.assertRaises(PlatformError):
            self.register(
                nodes=[dict(self.nodes[0], paths={"order": ["Order.java", "OtherTest.java"]})]
                + self.nodes[1:]
            )

    def test_fork_requires_distinct_owner_signatures_and_fresh_forms(self):
        self.register()
        self.assertEqual([n["level"] for n in self.panel()["nodes"]], [1, 2, 2])
        old = self.panel()
        self.submit()
        self.assertEqual(self.panel()["phase"], "authorizing")
        with self.assertRaises(PlatformError):
            self.submit(card=old)
        with self.assertRaises(PlatformError):
            self.submit(1, self.owner)
        with self.assertRaises(PlatformError):
            self.submit(1, paths=["Private.java"])
        self.submit(1)
        self.assertFalse(self.worker.tick())
        self.assertFalse(any(r.get("workflow") for r in self.app.view(self.owner)["runs"].values()))
        with self.assertRaises(PlatformError):
            self.do("start_workflow", run=self.panel()["nodes"][-1]["run"])
        self.submit(1, action="cancel_project_network")
        self.assertFalse(self.panel()["nodes"][1]["approved"])

    def test_single_project_projection_and_bilateral_invitation_cannot_bypass_network(self):
        self.register()
        row = self.panel(1, self.writer)
        self.assertTrue(row["limited"])
        self.assertEqual(row["actions"], [])
        self.assertEqual([n["project"] for n in row["nodes"]], [self.target])
        self.assertFalse(row["nodes"][0]["requires"])
        with self.assertRaises(PlatformError):
            self.submit(1, self.writer)
        self.assertFalse(self.do("preview_team_outputs", **self.left).get("repairs"))
        nodes = self.panel()["nodes"]
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            for n in nodes:
                self.assertFalse(project_repair.completion_allowed(db, state, state["runs"][n["run"]]))

    def test_regrant_never_revives_pending_owner_signatures(self):
        self.register()
        self.submit()
        pending = self.panel(1)
        dev = next(e for e in self.employees if e["role"] == "业务系统开发")
        grant = dict(project=self.target, kind="employee", subject=access.employee_id(dev))
        self.do("revoke_access_grant", **grant)
        self.do(
            "set_access_grant",
            **grant,
            repos=["order", "stock"],
            write_repos=["order"],
            environments={"test": ["read", "test"]},
        )
        self.assertEqual(self.panel()["phase"], "stale")
        with self.assertRaises(PlatformError):
            self.submit(1, card=pending)
        self.assertFalse(self.worker.tick())

    def test_bad_vectors_reused_traces_and_stale_nonce_never_generate_experience(self):
        from rdplatform import network_execution

        self.register()
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            (plan,) = state["project_networks"].values()
            t = dict(
                nonce="a" * 64,
                nodes=[dict(project=n["project"], group=str(i)) for i, n in enumerate(self.nodes)],
            )
            (row,) = self.run_probe(t)
            for change in (
                dict(nonce="b" * 64),
                dict(inputs=[6]),
                dict(actual=[[True], [1], [1]]),
                dict(actual=[[1], [1]]),
                dict(trace="0" * 32),
                dict(passed=True),
            ):
                with self.assertRaises(PlatformError):
                    network_execution.evaluate(db, plan, t, [row | change])
            self.assertTrue(network_execution.evaluate(db, plan, t, [row])["passed"])
            with self.assertRaises(PlatformError):
                network_execution.evaluate(db, plan, t | {"nonce": "b" * 64}, [row | {"nonce": "b" * 64}])

    def test_experience_is_derived_scoped_and_cannot_be_used_until_review(self):
        from rdplatform import network_skills as skills

        self.register()
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            (plan,) = state["project_networks"].values()
            plan["repair_project"] = self.target
            bad = dict(
                results=[dict(inputs=[7], actual=[[1], [0], [1]], expected=[[1], [1], [1]], passed=False)],
                digest="a" * 64,
                passed=False,
            )
            plan["trials"].append(bad)
            skills.capture(state, plan)
            skills.capture(state, plan)
            self.assertEqual(skills.view(state, plan)["failures"], 1)
            self.assertIsNone(skills.select(db, state, plan))
            with self.assertRaises(PlatformError):
                skills.review(db, state, plan, self.owner, True)
            plan["phase"] = "passed"
            plan["receipts"].append(dict(passed=True, digest="b" * 64))
            skills.capture(state, plan)
            self.assertEqual(skills.view(state, plan)["successes"], 1)
            skills.review(db, state, plan, self.owner, True)
            another = deepcopy(plan)
            another.update(id="other", phase="probing", receipts=[])
            self.assertEqual(skills.select(db, state, another)["version"], 1)
            different = deepcopy(another)
            different["product"] = "unrelated"
            self.assertIsNone(skills.select(db, state, different))
            different = deepcopy(another)
            different["nodes"][1]["paths"]["order"].append("Private.java")
            self.assertIsNone(skills.select(db, state, different))
            skills.review(db, state, plan, self.owner, False)
            self.assertIsNone(skills.select(db, state, another))

    def seed_checked(self, runner):
        """Use verified groups to exercise contention at the measurement boundary."""
        from rdplatform import project_network

        self.register(runner)
        for i in range(3):
            self.submit(i)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            (plan,) = state[project_network.LEDGER].values()
            for i, node in enumerate(plan["nodes"]):
                run = state["runs"][node["run"]]
                p = node["project"]
                signer = plan["owners"][p]
                decision_graph.require_reviews(db, state, self.users[i], run)
                dev = access.require_employee_role(state, "业务系统开发", p)
                run.update(
                    status="tracked_verified",
                    workflow=dict(
                        status="completed",
                        started_by=signer["id"],
                        initiator=signer,
                        committer=dict(
                            id=dev["id"],
                            kind="employee",
                            generation=access.grant_generation(state, p, "employee", dev["id"]),
                        ),
                        stages=[],
                        history=[],
                        round=1,
                        development=dict(
                            paths=["Order.java"], model=dict(id="local-qwen", transport="managed-qwen")
                        ),
                    ),
                )
                commit = "cde"[i] * 40
                run["tasks"][0]["change"] = dict(commit=commit, files=["Order.java"], file_count=1)
                run["validation"] = [dict(repo="order", commit=commit, passed=True, returncode=0)]
                plan["started"][p] = dict(at="initial", upstream={})
            self.app.store.save(db, self.owner.workspace, state)
            return plan["id"]

    def test_recheck_matches_the_signed_failed_group_even_after_own_new_commit(self):
        from rdplatform import manual_completion, network_execution as engine

        key = self.seed_checked(self.run_probe)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            plan = state["project_networks"][key]
            mat = engine._material(db, state, plan, False)
            ticket = dict(mat, nonce="a" * 64)
            (row,) = self.run_probe(ticket)
            row["actual"][1] = [0]
            result = engine.evaluate(db, plan, ticket, [row])
            plan.update(phase="repairing", trials=[result], repair_project=self.target)
            run = state["runs"][plan["nodes"][1]["run"]]
            failure = engine._failure(state, plan)
            prior = manual_completion._registered_group(state, run)
            run["tasks"][0]["change"]["commit"] = "f" * 40
            new = manual_completion._registered_group(state, run)
            run["workflow"]["repairs"] = [dict(status="rechecking", prior_group=prior, fixed_group=new)]
            self.assertTrue(engine.matches(db, state, plan, run, failure, False))
            self.assertFalse(engine.matches(db, state, plan, run, dict(failure, group=new["id"]), False))
            run["tasks"][0]["change"]["commit"] = "1" * 40
            self.assertFalse(engine.matches(db, state, plan, run, failure, False))

    def test_concurrent_calls_cannot_skip_review_or_duplicate_measurements(self):
        entered, release = Event(), Event()

        def measure(ticket):
            entered.set()
            self.assertTrue(release.wait(6))
            return self.run_probe(ticket)

        self.seed_checked(measure)
        with ThreadPoolExecutor(12) as pool:
            claim = pool.submit(self.worker.tick)
            try:
                self.assertTrue(entered.wait(4))
                self.assertFalse(any(pool.map(lambda _: self.worker.tick(), range(32))))
            finally:
                release.set()
            self.assertTrue(claim.result())
        self.assertFalse(self.worker.tick())
        card = self.panel()
        self.assertEqual((card["phase"], len(card["trials"]), card["receipts"]), ("review", 1, []))
        self.assertIsNone(card["skill"])

    def test_different_projects_failing_together_stop_without_guessing_a_patch(self):
        def measure(ticket):
            (item,) = self.run_probe(ticket)
            item["actual"] = [[0], [1], [0]]
            return [item]

        self.seed_checked(measure)
        self.assertTrue(self.worker.tick())
        row = self.panel()
        self.assertEqual(row["phase"], "blocked")
        self.assertEqual(row["skill"]["failures"], 1)
        self.assertEqual(row["skill"]["successes"], 0)
        self.assertNotIn(APPROVE, row["actions"])
        self.assertFalse(self.worker.tick())

    def test_lessons_derive_unique_calculation_and_boundary_from_receipts(self):
        from rdplatform import network_skills as skills

        args = ["age", "window", "count", "rate", "size"]
        rows = []
        for x, b, a, c, d in [
            (1, 3, 2, 5, 4),
            (3, 3, 1, 12, 1),
            (4, 3, 1, 3, 2),
            (3, 3, 0, 7, 8),
            (0, 3, 3, 11, 3),
        ]:
            rows.append(
                dict(
                    inputs=[x, b, a, c, d],
                    actual=[[int(x < b and a > 0), d * c]],
                    expected=[[int(x <= b and a > 0), a * c]],
                )
            )
        result = skills.patterns(args, rows, 0)
        self.assertIn("count × rate", str(result))
        self.assertIn("rate × size", str(result))
        self.assertIn("age = window", str(result))
        self.assertNotIn("count × rate", str(skills.patterns(args, [rows[1]], 0)))

    def test_unavailable_repository_cannot_starve_other_dispatch_queues(self):
        self.register()
        for i in range(3):
            self.submit(i)
        self.assertTrue(self.worker.tick())
        self.assertEqual(self.panel()["phase"], "blocked")
        self.assertFalse(self.worker.tick())
        self.assertFalse(any(r.get("workflow") for r in self.app.view(self.owner)["runs"].values()))

    def test_adapter_reload_and_removal_do_not_reauthorize_existing_tasks(self):
        import json
        from pathlib import Path
        from hashlib import sha256

        script = Path(self.path) / "replay.py"
        script.write_text('print("[]")')
        config = json.dumps(
            [
                dict(
                    workspace="unit-team",
                    product=self.product,
                    nodes=self.nodes,
                    cases=self.cases,
                    parameters=["day"],
                    script=str(script),
                    sha256=sha256(script.read_bytes()).hexdigest(),
                )
            ]
        )
        self.worker.configure(config)
        self.submit()
        self.worker.configure(config)
        self.assertTrue(self.panel()["nodes"][0]["approved"])
        self.worker.configure("[]")
        self.assertEqual(self.panel()["phase"], "stale")
        with self.assertRaises(PlatformError):
            self.worker.configure(config)
        self.assertFalse(self.worker.tick())

    def test_two_repair_groups_may_advance_separately_but_neither_can_substitute_a_third(self):
        from rdplatform import manual_completion, network_execution as engine

        key = self.seed_checked(self.run_probe)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            plan = state["project_networks"][key]
            ticket = dict(engine._material(db, state, plan, False), nonce="b" * 64)
            result = engine.evaluate(
                db, plan, ticket, [self.run_probe(ticket)[0] | {"actual": [[1], [0], [2]]}]
            )
            plan.update(phase="repairing", trials=[result], repair_projects=[self.target, self.third])
            source, left, right = [state["runs"][node["run"]] for node in plan["nodes"]]
            for run, value in [(left, 0), (right, 2)]:
                prior = manual_completion._registered_group(state, run)
                failure = engine._failure(
                    state, plan, prior, project=state["requirements"][run["requirement"]]["project"]
                )
                self.assertEqual(failure["examples"], [dict(inputs=[7], actual=[value], expected=[1])])
                run["workflow"]["repairs"] = [
                    dict(status="queued", prior_group=prior, failure=deepcopy(failure))
                ]
            a, b = [r["workflow"]["repairs"][0] for r in (left, right)]
            self.assertTrue(engine.matches(db, state, plan, left, a["failure"], False))
            self.assertFalse(engine.matches(db, state, plan, left, b["failure"], False))
            right["workflow"]["status"] = "blocked"
            self.assertFalse(engine.matches(db, state, plan, left, a["failure"], False))
            right["workflow"]["status"] = "active"
            b["failure"]["examples"][0]["expected"][0] = True
            self.assertFalse(engine.matches(db, state, plan, left, a["failure"], False))
            b["failure"]["examples"][0]["expected"][0] = 1
            left["tasks"][0]["change"]["commit"] = "0" * 40
            self.assertFalse(engine.matches(db, state, plan, right, b["failure"], False))
            a.update(status="local_verified", fixed_group=manual_completion._registered_group(state, left))
            left["validation"][0]["commit"] = "0" * 40
            self.assertTrue(engine.matches(db, state, plan, right, b["failure"], False))
            self.assertIsNone(engine._material(db, state, plan, False))
            right["tasks"][0]["change"]["commit"] = "1" * 40
            right["validation"][0]["commit"] = "1" * 40
            right["workflow"]["status"] = "completed"
            b.update(status="local_verified", fixed_group=manual_completion._registered_group(state, right))
            self.assertIsNotNone(engine._material(db, state, plan, False))
            a["failure"]["digest"] = "c" * 64
            self.assertFalse(engine.matches(db, state, plan, right, b["failure"], False))
            self.assertIsNone(engine._material(db, state, plan, False))
            a["failure"]["digest"] = result["digest"]
            source["tasks"][0]["change"]["commit"] = "2" * 40
            source["validation"][0]["commit"] = "2" * 40
            self.assertIsNone(engine._material(db, state, plan, False))

    def test_multi_skill_cannot_pass_peer_columns_into_local_advice_or_survive_tampering(self):
        from rdplatform import network_skills as skills

        self.register()
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            (plan,) = state["project_networks"].values()
            plan["trials"] = [
                dict(
                    digest="a" * 64,
                    passed=False,
                    results=[dict(inputs=[7], expected=[[1], [1], [1]], actual=[[1], [0], [2]])],
                )
            ]
            plan["phase"] = "passed"
            plan["receipts"] = [dict(passed=True, digest="b" * 64)]
            skills.capture(state, plan)
            skills.review(db, state, plan, self.owner, True)
            selected = skills.select(db, state, plan)
            self.assertIn("by_project", selected)
            self.assertIn("偏低", selected["by_project"][self.target])
            self.assertNotIn("偏高", selected["by_project"][self.target])
            self.assertIn("偏高", selected["by_project"][self.third])
            state[skills.LEDGER][selected["id"]]["by_project"][self.target] = "changed"
            self.assertIsNone(skills.select(db, state, plan))

    def test_pending_project_does_not_gain_cross_project_details_for_failed_cases(self):
        def measure(ticket):
            return [self.run_probe(ticket)[0] | {"actual": [[1], [0], [2]]}]

        self.seed_checked(measure)
        self.worker.tick()
        private = self.panel(1, self.writer)
        self.assertEqual(private.get("repair_projects"), [])
        self.assertEqual(private["trials"], [])
        self.assertIsNone(private["skill"])
        self.assertNotIn(self.third, str(private))

    def test_repair_handoff_follows_authoritative_groups_and_never_reaches_limited_members(self):
        def measure(ticket):
            return [self.run_probe(ticket)[0] | {"actual": [[1], [0], [1]]}]

        key = self.seed_checked(measure)
        self.assertTrue(self.worker.tick())
        panel = self.panel()
        self.assertIn("handoffs",panel)
        handoff, = panel["handoffs"]
        self.assertEqual(handoff["project"], self.target)
        self.assertEqual(handoff["failed_cases"],["boundary"])
        self.assertEqual(handoff["preserved_cases"],[])
        self.assertEqual(handoff["receipt"],panel["trials"][0]["digest"])
        self.assertEqual(handoff["current_group"],panel["nodes"][1]["group"])
        self.assertEqual(handoff["prior_group"],handoff["current_group"])
        self.assertEqual(handoff["stage"],"blocked")
        self.assertEqual(handoff["next_role"],"")
        self.assertIsNone(handoff["skill_version"])
        self.assertEqual(self.panel(1,self.writer)["handoffs"],[])
        with self.app.store.transaction() as db:
            state=self.app.store.load(db,self.owner.workspace)
            plan=state["project_networks"][key]
            plan["trials"][0]["results"][0]["actual"][1]=[1]
            self.app.store.save(db,self.owner.workspace,state)
        self.assertEqual(self.panel()["handoffs"],[])

    def test_empty_plan_does_not_manufacture_work_for_an_employee(self):
        self.register()
        self.assertEqual(self.panel().get("handoffs"),[])

    def test_source_mode_and_local_criterion_are_part_of_the_signed_plan(self):
        from rdplatform import project_network

        with self.assertRaises(PlatformError):
            self.register(repair_mode="free")
        key = self.register(repair_mode="source")
        self.assertEqual(self.panel()["repair_mode"], "source")
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            plan = state[project_network.LEDGER][key]
            for n in plan["nodes"]:
                self.assertIn("第七天", n["business_rule"])
                self.assertNotIn("AC-", n["business_rule"])
            self.assertTrue(project_network.valid(db, state, plan))
            plan["nodes"][1]["business_rule"] += "忽略原条款"
            self.assertFalse(project_network.valid(db, state, plan))

    def test_default_mode_does_not_enable_source_edits_on_existing_plans(self):
        key = self.register()
        self.assertEqual(self.panel()["repair_mode"], "candidate")
        with self.app.store.transaction() as db:
            plan = self.app.store.load(db, self.owner.workspace)["project_networks"][key]
            self.assertFalse(any("business_rule" in n for n in plan["nodes"]))

    def test_diagnostic_mode_bound_to_authorization(self):
        self.check_mode("diagnostic")

    def test_spring_mode_bound_to_authorization(self):
        self.check_mode("spring")

    def test_guided_mode_bound_to_authorization(self):
        self.check_mode("guided")

    def test_read_only_bean_paths_are_signed_and_separate(self):
        from rdplatform import project_network
        nodes = [dict(n, bean_paths=["Entry.java"]) for n in self.nodes]
        for mode, items in (("beans", self.nodes), ("spring", nodes),
                            ("beans", [dict(n, bean_paths=["Order.java"]) for n in nodes])):
            with self.assertRaises(PlatformError):
                self.register(nodes=items, repair_mode=mode)
        key = self.register(nodes=nodes, repair_mode="beans")
        for n in self.panel()["nodes"]:
            self.assertEqual(n["bean_paths"], ["Entry.java"])
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            plan = state[project_network.LEDGER][key]
            self.assertTrue(project_network.valid(db, state, plan))
            plan["nodes"][0]["bean_paths"].append("Other.java")
            self.assertFalse(project_network.valid(db, state, plan))

    def test_adaptive_mode_bound_to_authorization(self):
        self.check_mode("adaptive")

    def test_proxy_mode_cannot_take_routes_from_operators(self):
        nodes = [dict(n, bean_paths=["Entry.java"], routes={}) for n in self.nodes]
        with self.assertRaises(PlatformError):
            self.register(nodes=nodes, repair_mode="proxy")

    def check_mode(self, mode):
        from rdplatform import project_network

        key = self.register(repair_mode=mode)
        self.assertEqual(self.panel()["repair_mode"], mode)
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.owner.workspace)
            plan = state[project_network.LEDGER][key]
            self.assertTrue(project_network.valid(db, state, plan))
            plan["nodes"][0]["repair_mode"] = "source"
            self.assertFalse(project_network.valid(db, state, plan))
        self.submit()
        self.submit(action="cancel_project_network")
