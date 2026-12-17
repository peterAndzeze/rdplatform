"""Trusted local RPC evidence is separate from a member's review request."""
from copy import deepcopy
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from rdplatform import manual_completion, rule_code, rule_java
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from tests import test_rule_code as fixture


GATE = """final class Gateway {
    public static boolean cancel(long acceptedAt,long paidAt,long expiresAt) {
        return Coupons.returnCoupon(acceptedAt,paidAt,expiresAt);
    }
    public static String send(Client client) {
        return client.send();
    }
}
interface Client { String send(); }
"""
COUPON = """final class Coupons {
    static boolean returnCoupon(long acceptedAt,long paidAt,long expiresAt) {
        return acceptedAt < expiresAt;
    }
    static boolean receive(Port port,long acceptedAt,long paidAt,long expiresAt) {
        return port.returnCoupon(acceptedAt,paidAt,expiresAt);
    }
}
interface Port { boolean returnCoupon(long a,long p,long e); }
final class Effective implements Port {
    public boolean returnCoupon(long acceptedAt,long paidAt,long expiresAt) {
        return paidAt < expiresAt;
    }
}
"""
SERVICES = {"edge":["order"], "coupon-api":["stock"]}


def capture(ticket, fixed=False):
    parts = [("entry","edge","order","Gateway.java","Gateway.send",6),
             ("rpc","coupon-api","stock","Coupons.java","Coupons.receive",6),
             ("dynamic","coupon-api","stock","Coupons.java","Effective.returnCoupon",12)]
    chain = []
    for i, (via,service,repo,path,method,line) in enumerate(parts, 1):
        chain.append(dict(span=str(i)*16, parent=chain[-1]["span"] if chain else "", service=service,
                          repo=repo, path=path, method=method, line=line, commit=ticket["commits"][repo], transport=via))
    return dict(coupon=dict(trace=("b" if fixed else "a")*32, actual="acceptedAt" if fixed else "paidAt", chain=chain,
                       probe=dict(acceptedAt=99,paidAt=101,expiresAt=100,result=1 if fixed else 0)))


class RuntimeReview(unittest.TestCase):
    setUp = fixture.RuleCodeTests.setUp
    do = fixture.RuleCodeTests.do
    team = fixture.RuleCodeTests.team
    grant = fixture.RuleCodeTests.grant
    project = fixture.RuleCodeTests.project
    authorize_team = fixture.RuleCodeTests.authorize_team
    preview = fixture.RuleCodeTests.preview

    def commit(self, repo, source):
        path = Path(self.path)/repo
        filename = "Gateway.java" if repo == "order" else "Coupons.java"
        (path/filename).write_text(COUPON if self.bootstrap and repo=="stock" else source)
        GitWorkspace.git(path, "add", filename)
        return fixture.RuleCodeTests.commit(self, repo, "print('checked')\n")

    def start(self, configure=True):
        from rdplatform import rule_runtime
        self.runtime = rule_runtime
        self.setup_project(GATE)
        self.data_dir = self.app.store.path.parent
        if not configure:
            return
        self.runtime.configure(self.data_dir, self.owner.workspace, self.key, SERVICES)
        self.before = self.preview()["implementation"]
        self.ticket = self.before["runtime"]["challenge"]
        self.args = dict(**self.base,token=self.before["token"])

    def setup_project(self, source):
        # The parent helper creates the second repo with a placeholder.
        self.bootstrap = True
        fixture.RuleCodeTests.setup_project(self, source)
        self.bootstrap = False

    def publish(self, events=None):
        self.runtime.publish(self.data_dir, self.ticket, events or capture(self.ticket))

    def scan(self):
        with patch.object(rule_code,"_select",return_value=({"coupon":"acceptedAt"},{})):
            return self.do(rule_code.SCAN, **self.args)["implementation"]

    @unittest.skipUnless(rule_java.java_command(),"JDK 17+")
    def test_enabling_runtime_after_static_scan_rechecks_the_static_baseline(self):
        self.start(configure=False)
        self.args = dict(**self.base, token=self.preview()["implementation"]["token"])
        self.assertEqual(self.scan()["status"],"matched")
        self.runtime.configure(self.data_dir, self.owner.workspace, self.key, SERVICES)
        view = self.preview()["implementation"]
        self.assertEqual(view["status"],"stale")
        self.args["token"] = view["token"]
        self.ticket = view["runtime"]["challenge"]
        self.publish()
        self.assertEqual(self.scan()["status"],"disputed")
        with self.assertRaises(PlatformError):
            self.publish()

    def test_missing_evidence_cannot_be_replaced_by_member_input_or_a_legacy_scan(self):
        self.start()
        self.assertEqual((self.ticket["requirement"],self.ticket["version"]), (self.base["requirement"],1))
        self.assertIsNone(self.preview(self.reader)["implementation"]["runtime"]["challenge"])
        self.assertIsNone(self.preview(self.writer)["implementation"]["runtime"]["challenge"])
        for payload in (self.args, dict(self.args, chains=capture(self.ticket))):
            with self.assertRaises(PlatformError), patch("rdplatform.model_transport.chat",side_effect=AssertionError):
                self.do(rule_code.SCAN,**payload)
        with self.assertRaisesRegex(PlatformError,"运行"):
            self.do("start_workflow",run=self.run)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db,self.owner.workspace)
            self.assertTrue(rule_code.blocks_completion(db,state,state["runs"][self.run]))

    def test_service_scope_trace_shape_and_commit_pinning(self):
        self.start()
        for index,key,bad in [(0,"repo","other"),(1,"service","untrusted"),(2,"parent","3"*16),(2,"span","1"*16),
                              (1,"transport","local"),(2,"transport","rpc"),(1,"commit","9"*40),
                              (0,"parent","1"*16),(1,"line",True),(1,"line",-1),(1,"payload","private")]:
            event = capture(self.ticket)
            event["coupon"]["chain"][index][key] = bad
            with self.subTest(key=key), self.assertRaises(PlatformError):
                self.publish(event)
        with self.assertRaises(PlatformError):
            self.runtime.publish(self.data_dir,dict(self.ticket,project="other"),capture(self.ticket))

    @unittest.skipUnless(rule_java.java_command(),"JDK 17+")
    def test_disabled_branch_cannot_be_used_as_dynamic_call_site(self):
        files = [dict(repo="order",path="Gateway.java",commit="a"*40,source=GATE),
                 dict(repo="stock",path="Coupons.java",commit="b"*40,
                      source=COUPON.replace("return port.", "if (false) return port.")
                                   .replace("expiresAt);", "expiresAt); return false;"))]
        evidence = capture(dict(commits={"order":"a"*40,"stock":"b"*40}))
        result = rule_java.inspect(files,{"coupon":"acceptedAt"},traces=evidence)
        self.assertTrue(result["limited"])
        self.assertFalse(result.get("executed"))

    def test_numeric_observations_must_distinguish_competing_implementations(self):
        from rdplatform import rule_runtime
        received = dict(acceptedAt=99,paidAt=101,expiresAt=100,result=0)
        qty = dict(orderQty=5,cancelledQty=2,result=2)
        for kind,probe,want in [("refund",{"result":7},"7"), ("coupon",received,"paidAt"),
                                ("stock",qty,"cancelledQty")]:
            self.assertEqual(rule_runtime.observed(kind,probe),want)
        for kind,probe in [("refund",{}),("refund",{"result":False}),("refund",{"result":-1}),
                          ("stock",dict(qty,orderQty=2)),("stock",dict(qty,result=4)),("stock",dict(qty,raw="pay")),
                          ("coupon",dict(received,paidAt=98)),("coupon",dict(received,acceptedAt=100)),
                          ("coupon",dict(received,result=2))]:
            with self.subTest(kind=kind,probe=probe), self.assertRaises(PlatformError):
                rule_runtime.observed(kind,probe)

    def test_collector_rejects_claim_without_a_discriminating_result(self):
        self.start()
        for change in (None,{},dict(result=1,acceptedAt=99,paidAt=101,expiresAt=100)):
            event=capture(self.ticket)
            if change is None:
                event["coupon"].pop("probe")
            else:
                event["coupon"]["probe"]=change
            with self.assertRaises(PlatformError):
                self.publish(event)

    def test_expired_tampered_swapped_or_rotated_source_is_rejected(self):
        self.start()
        self.publish()
        with patch("rdplatform.rule_runtime.time.time",return_value=time.time()+3600), self.assertRaises(PlatformError):
            self.scan()
        with self.app.store.transaction() as db:
            db.execute("UPDATE runtime_receipts SET signature=?",("0"*64,))
        with self.assertRaises(PlatformError):
            self.scan()
        self.runtime.configure(self.data_dir, self.owner.workspace, self.key, SERVICES)
        self.assertNotEqual(self.ticket,self.preview()["implementation"]["runtime"]["challenge"])
        with self.assertRaises(PlatformError):
            self.scan()
        with self.assertRaises(PlatformError):
            self.publish()

    @unittest.skipUnless(rule_java.java_command(),"JDK 17+")
    def test_valid_signature_does_not_authorize_unrelated_method_or_return_value(self):
        self.start()
        for key,value in (("line",3),("method","Coupons.returnCoupon"),("actual","acceptedAt")):
            entry = capture(self.ticket)
            row = entry["coupon"]
            (row if key=="actual" else row["chain"][-1])[key] = value
            if key=="actual":
                row["probe"]["result"]=1
            self.publish(entry)
            with self.subTest(key=key), self.assertRaises(PlatformError):
                self.scan()

    @unittest.skipUnless(rule_java.java_command(),"JDK 17+")
    def test_static_green_dynamic_fault_requires_bound_decision_and_new_group_trace(self):
        self.start()
        self.publish()
        view = self.scan()
        self.assertEqual(view["status"],"disputed")
        self.assertEqual(view["runtime"]["static"][0]["actual"],"acceptedAt")
        self.assertEqual(view["locations"][0]["method"],"Effective.returnCoupon")
        self.assertFalse(view["findings"])
        self.assertNotIn("Effective.returnCoupon",str(self.app.view(self.owner)))
        with self.assertRaisesRegex(PlatformError,"裁决"):
            self.do("tracked_commit",run=self.run,repo="order",commit="1"*40)
        args = dict(**self.base,token=view["token"],reason="按已批准的首次受理时间修复动态实现")
        for actor, reason in ((self.reader,args["reason"]),(self.owner," ")):
            with self.assertRaises(PlatformError):
                self.do("resolve_runtime_rule", actor, **dict(args,reason=reason))
        resolved = self.do("resolve_runtime_rule", **args)["implementation"]
        self.assertEqual(resolved["status"],"repair")
        self.assertEqual(resolved["findings"][0]["replacement"],"        return acceptedAt < expiresAt;")
        with self.assertRaises(PlatformError):
            self.do("resolve_runtime_rule", **args)
        for repo,source in (("order",GATE+"\n"),("stock",COUPON.replace("paidAt <","acceptedAt <"))):
            self.do("tracked_commit",run=self.run,repo=repo,commit=self.commit(repo,source))
        with self.app.store.transaction() as db:
            state = self.app.store.load(db,self.owner.workspace)
            run = state["runs"][self.run]
            group = manual_completion._registered_group(state,run)
            joint = dict(group=group["id"],commits=group["commits"],script_sha256="1"*64,passed=True,returncode=0)
            run.update(commit_group=group,integration=dict(sha256="1"*64),
                       integration_review=joint,integration_validation=joint.copy())
            self.app.store.save(db,self.owner.workspace,state)
        ready = self.preview()["implementation"]
        self.ticket = ready["runtime"]["challenge"]
        self.assertEqual(self.ticket["group"],group["id"])
        retest = dict(**self.base,token=ready["token"])
        with self.assertRaises(PlatformError):
            self.do(rule_code.RETEST,**retest)
        fixed = capture(self.ticket,True)
        fixed["coupon"]["trace"]="a"*32
        self.publish(fixed)
        with self.assertRaises(PlatformError):
            self.do(rule_code.RETEST,**retest)
        changed = capture(self.ticket,True)
        changed["coupon"]["probe"]["acceptedAt"]=98
        self.publish(changed)
        with self.assertRaisesRegex(PlatformError, "输入"):
            self.do(rule_code.RETEST,**retest)
        self.publish(capture(self.ticket,True))
        final = self.do(rule_code.RETEST,**retest)["implementation"]
        self.assertEqual(final["status"],"verified")
        self.assertEqual(final["corrections"][0]["trace"],"b"*32)
        self.assertTrue(final["runtime"]["candidate_static"])
        self.runtime.configure(self.data_dir, self.owner.workspace, self.key, SERVICES)
        self.assertEqual(self.preview()["implementation"]["status"],"stale")
