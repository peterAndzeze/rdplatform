"""Routes are attestations from the pinned runner, not browser or model input."""
from contextlib import nullcontext
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

from rdplatform import development, network_execution as engine, network_patch
from rdplatform.domain import PlatformError
from tests.test_proxy_repair import CALLERS, FILES, ROWS, ROUTES, INPUTS, AMOUNT, WINDOW
from tests.test_repair_feedback import MODEL, reply


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.group = dict(id="CG-"+"1"*64, commits=[dict(repo="returns",commit="c"*40)])
        node = dict(project="local", paths={"returns":sorted(FILES)}, bean_paths=sorted(CALLERS),
                    business_rule="按数量计费，截止日有效", criterion="AC-01",repair_mode="proxy")
        self.plan = dict(nodes=[node], parameters=list(INPUTS[0]), cases=[], trials=[], adapter="d"*64)
        self.ticket = dict(nonce="f"*64, nodes=[dict(project="local",group=self.group["id"])])
        self.rows = []
        for i,(args,r) in enumerate(zip(INPUTS,ROWS,strict=True)):
            case = dict(id="r"+str(i), inputs=list(args.values()))
            self.plan["cases"].append(dict(case,expected=[r["expected"]]))
            self.rows.append(dict(case,trace=str(i+1)*32,nonce=self.ticket["nonce"],
                                  actual=[r["actual"]], routes={"local":deepcopy(ROUTES)}))

    def test_static_and_runtime_resolve_the_same_two_targets_and_only_send_leaves(self):
        trial = engine.evaluate(self.db,self.plan,self.ticket,self.rows)
        self.assertTrue(engine._intact(trial))
        self.plan["trials"].append(trial)
        failure=engine._failure({},self.plan,self.group,project="local")
        config=dict(paths=sorted(FILES),model=development.model_descriptor(MODEL))
        network_patch.scope(config,self.group,failure)
        self.assertEqual(failure["routes"],ROUTES)
        wrong = deepcopy(failure)
        wrong["routes"][AMOUNT]["target"]="legacy.OldAmount"
        with self.assertRaises(PlatformError):
            network_patch.scope(config,self.group,wrong)
        answers = {AMOUNT:dict(method="cents",body="return price * units;"),
                   WINDOW:dict(method="test",body="return days <= last;")}
        with patch("rdplatform.model_transport.chat",return_value=reply(1,answers)) as chat:
            proposal, receipt = network_patch.propose(MODEL,failure,FILES,nullcontext,bean_callers=CALLERS)
        self.assertEqual([e["path"] for e in proposal["edits"]],sorted(FILES))
        self.assertNotIn("OldAmount",json.dumps(chat.call_args.args[1]))
        for detail in receipt["source_edits"]:
            self.assertEqual(detail["route"],ROUTES[detail["path"]])
        trial["routes"]["local"][AMOUNT]["proxy"]="direct"
        self.assertFalse(engine._intact(trial))
        self.assertEqual(failure["routes"],ROUTES)

    def test_no_incomplete_cross_project_or_inconsistent_binding(self):
        for change in [{"target":"other.Amount"},{"alternatives":[]},{"alternatives":["x.Unknown"]},
                       {"proxy":"bytecode"},{"method":"run()"},{"interface":None},{"source":"code"}]:
            rows=deepcopy(self.rows)
            for row in rows:
                row["routes"]["local"][AMOUNT].update(change)
            with self.subTest(change=change),self.assertRaises(PlatformError):
                engine.evaluate(self.db,self.plan,self.ticket,rows)
        for routes in ({},{"foreign":ROUTES},{"local":{}},{"local":ROUTES,"foreign":{}},None):
            with self.assertRaises(PlatformError):
                engine.evaluate(self.db,self.plan,self.ticket,[dict(r,routes=routes) for r in self.rows])
        self.rows[0]["routes"]["local"][AMOUNT]["proxy"]="direct"
        with self.assertRaises(PlatformError):
            engine.evaluate(self.db,self.plan,self.ticket,self.rows)

    def test_revalidation_refuses_dispatch_change_even_with_all_values_correct(self):
        trial=engine.evaluate(self.db,self.plan,self.ticket,self.rows)
        self.plan["trials"].append(trial)
        self.ticket["nonce"]="d"*64
        for i,row in enumerate(self.rows):
            row.update(trace=str(i+5)*32,nonce=self.ticket["nonce"],actual=[ROWS[i]["expected"]])
            row["routes"]["local"][AMOUNT]["proxy"]="direct"
        with self.assertRaises(PlatformError):
            engine.evaluate(self.db,self.plan,self.ticket,self.rows)
        for r in self.rows:
            r["routes"]["local"][AMOUNT]["proxy"]="jdk"
        self.assertTrue(engine.evaluate(self.db,self.plan,self.ticket,self.rows)["passed"])
