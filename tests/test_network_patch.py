"""Verify two simultaneous changes across Java files under one scoped receipt."""

from contextlib import nullcontext
from copy import deepcopy
from dataclasses import asdict
import json
import unittest
from unittest.mock import patch

from rdplatform import development, project_patch, workflow
from rdplatform.domain import PlatformError
from tests import test_project_patch as rpc


FILES = {
    "Amount.java": """class Amount {
    public static int amount(int price, int reserved, int used) {
        return price * reserved;
    }
}
""",
    "Window.java": """class Window {
    static int ttl() { return 8; }
    static boolean allowed(int age, int ttl, int used) {
        return age >= 0 && age < ttl && used > 0;
    }
}
""",
}
EXPECTED = {
    "Amount.java": FILES["Amount.java"].replace("price * reserved", "price * used"),
    "Window.java": FILES["Window.java"].replace("age < ttl", "age <= ttl"),
}
# Stable order, including the unchanged boolean and all allowed replacements.
CHOICES = dict(output_1="0_errors_B", output_2="0_errors_B")
FAILURE = dict(
    failure_kind="network_rpc",
    suite="project-network/v1",
    group="CG-" + "1" * 64,
    commits=[{"repo": "policy", "base": "a" * 40, "commit": "b" * 40}],
    digest="a" * 64,
    repo="policy",
    paths=sorted(FILES),
    criterion="AC-92",
    parameters=["age", "ttl", "used", "price", "reserved"],
    returncode=1,
    script_sha256="d" * 64,
    skill=dict(id="rule-a", version=1, guidance="复核边界，区分原始数量与有效数量。"),
    examples=[
        dict(inputs=[-1, 8, 1, 90, 2], actual=[0, 180], expected=[0, 90]),
        dict(inputs=[0, 8, 0, 15, 2], actual=[0, 30], expected=[0, 0]),
        dict(inputs=[7, 8, 3, 4, 3], actual=[1, 12], expected=[1, 12]),
        dict(inputs=[8, 8, 2, 4, 3], actual=[0, 12], expected=[1, 8]),
        dict(inputs=[9, 8, 1, 2, 2], actual=[0, 4], expected=[0, 2]),
    ],
)


class LocalProposals(unittest.TestCase):
    def setUp(self):
        self.assertTrue(project_patch.is_rpc({"failure": FAILURE}))
        from rdplatform import network_patch

        self.propose = network_patch.propose

    def proposal(self, choices, *, files=FILES, failure=FAILURE):
        reply = dict(
            id="net-1", choices=[dict(finish_reason="stop", message=dict(content=json.dumps(choices)))]
        )
        with patch("rdplatform.model_transport.chat", return_value=reply) as chat:
            proposal, info = self.propose(rpc.MODEL, failure, files, nullcontext)
        self.assertEqual(info["request"], "net-1")
        self.assertIs(chat.call_args.kwargs["authorize"], nullcontext)
        payload = json.loads(chat.call_args.args[1]["messages"][-1]["content"])
        self.assertEqual(payload["files"], files)
        self.assertEqual(payload["receipt_sha256"], failure["digest"])
        self.assertEqual(payload["failed_commit"], "b" * 40)
        self.assertEqual(payload["examples"], failure["examples"])
        self.assertEqual(payload["skill"], failure["skill"])
        for key, hint in payload["choices"].items():
            codes = payload["scorecard"][key]
            self.assertEqual(list(codes), ["A","B"])
            schema = chat.call_args.args[1]["response_format"]["json_schema"]["schema"]
            self.assertEqual(schema["properties"][key]["enum"],
                             [f"{count}_errors_{code}" for code, count in codes.items()])
            self.assertEqual(codes[choices[key][-1]], 0)
            self.assertGreater(codes["A"], 0)
            self.assertEqual(list(hint["replay"]),hint["alternatives"])
        rule = next(t for t in payload["choices"].values() if t["method"] == "allowed")
        self.assertEqual(rule["failure"]["arguments"]["age"], 8)
        self.assertEqual(rule["failure"]["arguments"]["ttl"], 8)
        self.assertIn("age", rule["failure"]["comparison"])
        self.assertEqual(set(p["path"] for p in proposal["edits"]), set(files))
        self.assertEqual(len(proposal["edits"]), len(files))
        return {e["path"]: files[e["path"]].replace(e["old"], e["new"]) for e in proposal["edits"]}

    def test_columns_match_replayed_behaviour_not_path_order_and_reverse_rules(self):
        self.assertEqual(self.proposal(CHOICES), EXPECTED)
        reverse = deepcopy(FAILURE)
        reverse["skill"] = None
        for row in reverse["examples"]:
            row["actual"], row["expected"] = row["expected"][::-1], row["actual"][::-1]
        answers = dict(output_1="0_errors_B", output_2="0_errors_B")
        self.assertEqual(self.proposal(answers, files=EXPECTED, failure=reverse), FILES)

    def test_repairs_boolean_connector_and_arithmetic_operator_without_domain_names(self):
        files = {
            "Fee.java": "class Fee { static int fee(int rate, int rebate) { return rate + rebate; } }",
            "Check.java": "class Check { static boolean both(int a, int b) { return a>0 || b>0; } }",
        }
        rows = [
            dict(inputs=[1, 0, 9, 2], actual=[1, 11], expected=[0, 7]),
            dict(inputs=[0, 1, 5, 0], actual=[1, 5], expected=[0, 5]),
            dict(inputs=[1, 1, 6, 1], actual=[1, 7], expected=[1, 5]),
            dict(inputs=[0, 0, 8, 3], actual=[0, 11], expected=[0, 5]),
        ]
        issue = dict(FAILURE, paths=sorted(files), parameters=["a", "b", "rate", "rebate"], examples=rows)
        response = dict(
            id="second",
            choices=[
                dict(
                    finish_reason="stop",
                    message=dict(content=json.dumps(dict(output_1="0_errors_B", output_2="0_errors_A"))),
                )
            ],
        )
        with patch("rdplatform.model_transport.chat", return_value=response):
            proposal, _ = self.propose(rpc.MODEL, issue, files, nullcontext)
        self.assertEqual(
            {edit["path"]: edit["new"] for edit in proposal["edits"]},
            {
                "Fee.java": "class Fee { static int fee(int rate, int rebate) { return rate - rebate; } }",
                "Check.java": "class Check { static boolean both(int a, int b) { return a>0 && b>0; } }",
            },
        )

    def test_application_classes_and_test_sources_remain_distinct(self):
        from rdplatform import network_patch

        for name in (
            "Inventory.java",
            "Unit.java",
            "Limit.java",
            "Credit.java",
            "src/main/java/com/site/Team.java",
        ):
            self.assertTrue(network_patch.editable_path(name), name)
        for name in (
            "XTest.java",
            "Xtests.java",
            "XSpec.java",
            "XIT.java",
            "TestX.java",
            "X/JAVA/TestMain.java",
            "src/test/java/Example.java",
            "src/testFixtures/java/Main.java",
            "FIXTURES/Examples.java",
            "src/integrationTest/java/Amount.java",
            "src/IT/Window.java",
            "src/__tests__/a.java",
            "../Other.java",
            "/Other.java",
            "x/y.py",
            "",
            None,
        ):
            self.assertFalse(network_patch.editable_path(name), name)

    def test_distinguishes_domain_class_suffix_from_a_java_integration_test(self):
        files = {"Unit.java": FILES["Amount.java"], "Window.java": FILES["Window.java"]}
        self.assertEqual(
            self.proposal(CHOICES, files=files, failure=dict(FAILURE, paths=sorted(files)))["Unit.java"],
            EXPECTED["Amount.java"],
        )

    def test_no_partial_patch_or_opaque_code_and_no_weakening_of_other_guards(self):
        for choices in (
            dict(output_1=CHOICES["output_1"]),
            dict(CHOICES, output_3="extra"),
            dict(CHOICES, output_1="A"),
            dict(CHOICES, output_1="1_errors_A"),
            dict(CHOICES, output_1="0_errors_A"),
            dict(CHOICES, output_2="1_errors_B"),
            dict(CHOICES, output_2="A"),
            dict(CHOICES, output_2="C"),
            dict(CHOICES, output_2="used"),
            dict(CHOICES, output_2="reserved"),
            dict(CHOICES, output_1="strict_upper_bound"),
            dict(CHOICES, output_2="price * used; other()"),
            dict(CHOICES, output_1="age >= 0 || age <= ttl && used > 0"),
            dict(CHOICES, output_1="true"),
            dict(CHOICES, output_2=8),
        ):
            with self.subTest(choices=choices), self.assertRaises(development.RepairPatchError):
                self.proposal(choices)

    def test_invalid_or_unattributable_observations_cannot_reach_model(self):
        def replace_row(index, **kw):
            failure = deepcopy(FAILURE)
            failure["examples"][index].update(kw)
            return failure

        overflow = 2**30
        for failure, files, model in (
            (FAILURE, FILES, dict(rpc.MODEL, provider="chat", base_url="https://invalid.example")),
            (FAILURE, FILES, dict(rpc.MODEL, runtime="external")),
            (FAILURE, {"Amount.java": FILES["Amount.java"]}, rpc.MODEL),
            (FAILURE, {**FILES, "Test.java": FILES["Amount.java"]}, rpc.MODEL),
            (FAILURE, {**FILES, "Amount.java": FILES["Amount.java"] * 2}, rpc.MODEL),
            (FAILURE, {**FILES, "Amount.java": "/*" + FILES["Amount.java"] + "*/"}, rpc.MODEL),
            (
                FAILURE,
                {**FILES, "Amount.java": FILES["Amount.java"].replace("price * reserved", "price + 3")},
                rpc.MODEL,
            ),
            (replace_row(0, actual=[1, 180]), FILES, rpc.MODEL),
            (replace_row(0, actual=[False, 180]), FILES, rpc.MODEL),
            (replace_row(3, expected=[0, 8]), FILES, rpc.MODEL),
            (replace_row(3, expected=[1, 99]), FILES, rpc.MODEL),
            (replace_row(3, inputs=[8, 8, 2, overflow, 3]), FILES, rpc.MODEL),
            (replace_row(3, inputs=[8, 8, 2, 4]), FILES, rpc.MODEL),
            (replace_row(3, inputs=FAILURE["examples"][2]["inputs"]), FILES, rpc.MODEL),
            (dict(FAILURE, parameters=["age"] * 5), FILES, rpc.MODEL),
        ):
            with (
                self.subTest(files=tuple(files), model=model["runtime"]),
                patch("rdplatform.model_transport.chat") as chat,
            ):
                with self.assertRaises(PlatformError):
                    self.propose(model, failure, files, nullcontext)
                chat.assert_not_called()


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(project_patch.is_rpc({"failure": FAILURE}))
        fixture = rpc.DispatchTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.flow, self.record = fixture.flow, fixture.run_record
        self.db, self.state = fixture.db, fixture.state
        self.flow["development"]["paths"] = list(FILES)
        self.record["tasks"][0]["change"]["files"] = ["Window.java"]
        self.failure = dict(
            FAILURE, repo="order", commits=fixture.group["commits"], group=fixture.group["id"]
        )
        # The independent network checker owns the full set of other projects' private groups.
        self.bind = self.enterContext(patch("rdplatform.network_patch.bound", return_value=True))

    def queue(self, **kw):
        return project_patch.queue(self.db, self.state, self.record, dict(self.failure, **kw))

    def test_sibling_rejection_never_partially_starts_an_authorized_worker(self):
        stale = deepcopy(self.record)
        stale["key"] += "-another"
        stale["workflow"]["committer"]["generation"] += 1
        before = deepcopy(self.record)
        with self.assertRaises(PlatformError):
            project_patch.queue_batch(
                self.db, self.state, [(self.record, self.failure), (stale, self.failure)]
            )
        self.assertTrue(self.bind.called)
        self.assertEqual(self.record, before)
        self.assertNotIn("repairs", self.flow)

    def test_receipt_lease_and_worker_identity_remain_pinned(self):
        self.assertTrue(self.queue())
        self.assertTrue(self.bind.call_args.kwargs["queuing"])
        (repair,) = self.flow["repairs"]
        self.assertEqual(repair["number"], 1)
        self.assertTrue(workflow._repair_authorized(self.db, self.state, self.record, repair))
        self.record["requirement_design"].update(compatibility="", clauses=[])
        self.record["requirement_design"]["tasks"][0]["items"] = []
        stage = self.flow["stages"][1]
        stage["assignee"] = self.flow["history"][0]["stages"][1]["assignee"]
        job = workflow.Dispatcher._lease(self.state, self.record, stage)
        child = workflow.StageJob(**json.loads(json.dumps(asdict(job))))
        self.assertIs(workflow.Dispatcher._leased_run(self.state, child), self.record)
        child.snapshot["repair"]["failure"]["skill"]["version"] = 2
        self.assertIsNone(workflow.Dispatcher._leased_run(self.state, child))
        self.bind.return_value = False
        self.assertFalse(workflow._repair_authorized(self.db, self.state, self.record, repair))
        with self.assertRaises(PlatformError):
            self.queue()

    def test_scope_mismatch_tests_and_tampered_skill_do_not_get_queued(self):
        for updates in (
            dict(paths=["Window.java"]),
            dict(paths=["Window.java", "Other.java"]),
            dict(paths=["Amount.java", "Amount.java"]),
            dict(repo="other"),
            dict(script_sha256=""),
            dict(commits=[]),
            dict(criterion=""),
            dict(digest=""),
            dict(returncode=True),
            dict(skill=dict(id="s", version=True, guidance="bad")),
            dict(skill=dict(FAILURE["skill"], extra="file")),
            dict(notes="extra instruction"),
        ):
            with self.subTest(change=updates), self.assertRaises(PlatformError):
                self.queue(**updates)
        for path in (
            "src/test/java/Utils.java",
            "OtherTest.java",
            "Tests.java",
            "WindowIT.java",
            "../Other.java",
        ):
            self.flow["development"]["paths"] = sorted(["Amount.java", path])
            with self.subTest(path=path), self.assertRaises(PlatformError):
                self.queue(paths=self.flow["development"]["paths"])
        self.flow["development"]["paths"] = list(FILES)
        self.flow["committer"]["generation"] += 1
        with self.assertRaises(PlatformError):
            self.queue()
        self.assertNotIn("repairs", self.flow)


class GuardedCalculations(unittest.TestCase):
    def test_preserves_guards_and_rebate_while_locating_the_wrong_quantity(self):
        from rdplatform import network_patch

        guarded = FILES["Amount.java"].replace(
            "price * reserved", "used > 0 && used <= reserved ? price * reserved - 0 : 0"
        )
        guarded = guarded.replace("int used)", "int used, int rebate)").replace(" - 0 ", " - rebate ")
        failure = deepcopy(FAILURE)
        failure["parameters"].append("rebate")
        for row, before, after in zip(failure["examples"], (179, 0, 11, 11, 3), (89, 0, 11, 7, 1)):
            row["inputs"].append(1)
            row["actual"][1], row["expected"][1] = before, after
        files = dict(FILES, **{"Amount.java": guarded})
        targets, _ = network_patch._targets(files, failure)
        amount = targets["output_2"]
        self.assertEqual(guarded[slice(*amount.anchor)], "reserved")
        self.assertEqual(amount.hints["failure"]["candidate_values"]["used"], 89)
        for bad in (
            "used != 0 ? price * reserved - rebate : 1",
            "price * reserved - rebate / 2",
            "price * reserved - rebate + 1",
            "call(price)",
        ):
            with self.assertRaises(PlatformError):
                network_patch._targets(
                    dict(
                        files,
                        **{
                            "Amount.java": guarded.replace(
                                "used > 0 && used <= reserved ? price * reserved - rebate : 0", bad
                            )
                        },
                    ),
                    failure,
                )

    def test_no_intermediate_overflow_hidden_by_a_later_discount(self):
        from rdplatform import network_patch

        value = network_patch._evaluate(
            ["count", "*", "rate", "-", "fee"], {"count": 2**30, "rate": 2, "fee": 10}
        )
        self.assertIsNone(value)
        self.assertEqual(
            network_patch._evaluate(["count", "*", "rate", "-", "fee"], {"count": 5, "rate": 2, "fee": 3}), 7
        )

    def test_selection_hints_distinguish_accidental_matches_on_one_input(self):
        from rdplatform import network_patch

        targets, _ = network_patch._targets(FILES, FAILURE)
        proof = targets["output_2"].hints["failure"]
        self.assertIn("replay_matches", proof)
        self.assertEqual(proof["replay_matches"]["used"], 5)
        self.assertLess(proof["replay_matches"]["price"], 5)

    def test_boolean_and_amount_replays_separate_unfixed_rows_from_regressions(self):
        from rdplatform import network_patch

        targets, _ = network_patch._targets(FILES, FAILURE)
        self.assertIn("replay", targets["output_1"].hints)
        limits = targets["output_1"].hints["replay"]
        self.assertEqual(limits["strict_upper_bound"], {"unfixed": 1, "regressions": 0})
        self.assertEqual(limits["inclusive_upper_bound"], {"unfixed": 0, "regressions": 0})
        amounts = targets["output_2"].hints["replay"]
        self.assertEqual(amounts["price"], {"unfixed": 4, "regressions": 1})
        self.assertEqual(amounts["used"], {"unfixed": 0, "regressions": 0})

    def test_compound_predicate_replays_mixed_evidence_without_reordering_or_dropping_a_choice(self):
        from rdplatform import network_patch

        samples = [dict(a=1,b=0),dict(a=0,b=1),dict(a=1,b=1),dict(a=0,b=0)]
        self.assertTrue(hasattr(network_patch, "_replay"))
        result = network_patch._replay(
            ["a", ">", "0", "||", "b", ">", "0"], 3, {"any":"||","all":"&&"},
            samples, [1,1,1,0], [0,0,1,0]
        )
        self.assertEqual(list(result), ["any", "all"])
        self.assertEqual(result["any"], {"unfixed": 2, "regressions": 0})
        self.assertEqual(result["all"], {"unfixed": 0, "regressions": 0})

    def test_strict_lower_threshold_rejects_equality_even_with_a_helpful_skill(self):
        from rdplatform import network_patch

        reverse = deepcopy(FAILURE)
        files = {**FILES, "Window.java": FILES["Window.java"].replace("age < ttl", "age >= ttl")}
        for row, actual, expected in zip(reverse["examples"],[0,0,0,1,1],[0,0,0,0,1],strict=True):
            row["actual"][0],row["expected"][0]=actual,expected
        targets,_ = network_patch._targets(files,reverse)
        self.assertIn("replay",targets["output_1"].hints)
        self.assertEqual(targets["output_1"].hints["replay"]["strict_lower_bound"]["unfixed"],0)
        self.assertEqual(targets["output_1"].hints["replay"]["inclusive_lower_bound"]["unfixed"],1)
