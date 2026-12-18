"""A scoped message history alone cannot prove a durable execution."""
from copy import deepcopy
import hashlib
import json
import unittest

from rdplatform import rule_runtime, rule_collector, rule_code, rule_java
from rdplatform.domain import PlatformError
from tests import test_rule_collector as telemetry
from tests import test_rule_runtime as fixture

STREAM = dict(channel="order.cancelled", group="store", nodes=["a","b","c"])


def seal(proof):
    obj = {k:proof[k] for k in ("operation","traces","totals")}
    proof["ledger"] = hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def proof(ticket):
    rows = []
    for entry, mid, node, boot, phase in (
            (1,1,"a",1,"interrupted"), (1,1,"b",2,"applied"), (2,1,"c",3,"duplicate"),
            (1,1,"a",4,"recovered"), (3,2,"a",4,"duplicate"), (4,3,"a",4,"stale")):
        rows.append(dict(entry=f"1000-{entry}", id=str(mid+4)*32, seq=1 if phase=="stale" else 2,
                         node=node, boot=str(boot)*32, status=phase, ack=phase not in {"applied","interrupted"},
                         effects=int(phase=="applied")))
    p = dict(engine="redis-streams", channel=STREAM["channel"], group="store", scope=ticket["nonce"],
             operation="9"*32, traces={"coupon":"a"*32}, pending=0, overlap=True, restart=True,
             totals=dict(refunds=2,releases=2,decisions=1,units=5,vouchers=0), attempts=rows)
    seal(p)
    return p


class DurableReview(unittest.TestCase):
    setUp = fixture.RuntimeReview.setUp
    do = fixture.RuntimeReview.do
    team = fixture.RuntimeReview.team
    grant = fixture.RuntimeReview.grant
    project = fixture.RuntimeReview.project
    authorize_team = fixture.RuntimeReview.authorize_team
    preview = fixture.RuntimeReview.preview
    commit = fixture.RuntimeReview.commit
    setup_project = fixture.RuntimeReview.setup_project
    start = fixture.RuntimeReview.start
    scan = fixture.RuntimeReview.scan

    def bind(self):
        self.start(configure=False)
        self.config = self.data_dir,self.owner.workspace,self.key,fixture.SERVICES
        rule_runtime.configure(*self.config,channels=telemetry.CHANNELS,stream=STREAM)
        view = self.preview()["implementation"]
        self.ticket = view["runtime"]["challenge"]
        self.args = dict(**self.base,token=view["token"])
        self.events = telemetry.sample(self.ticket)
        self.proof = proof(self.ticket)

    def publish(self,broker):
        records = deepcopy(self.events)
        if broker is not None:
            records["coupon"]["message"]["broker"] = broker
        rule_runtime.publish(self.data_dir,self.ticket,records)

    def test_legacy_binding_does_not_advertise_or_accept_stream(self):
        self.start()
        self.assertNotIn("stream",self.ticket)
        with self.assertRaises(PlatformError):
            rule_runtime.publish(self.data_dir,self.ticket,telemetry.sample(self.ticket))
        rule_runtime.configure(self.data_dir,self.owner.workspace,self.key,fixture.SERVICES,channels=telemetry.CHANNELS)
        ticket = self.preview()["implementation"]["runtime"]["challenge"]
        records = telemetry.sample(ticket)
        records["coupon"]["message"]["broker"] = proof(ticket)
        with self.assertRaises(PlatformError):
            rule_runtime.publish(self.data_dir,ticket,records)

    def test_mixed_scope_or_downgrade_cannot_be_signed(self):
        self.bind()
        self.assertEqual(self.ticket["stream"],STREAM)
        self.assertIsNone(self.preview(self.reader)["implementation"]["runtime"]["challenge"])
        for bad in (dict(nodes=["a","a","c"]),dict(group="other group"),dict(channel="unknown"),
                    dict(nodes=["a",None,"b"]),dict(socket="/tmp/unsafe")):
            with self.subTest(config=bad), self.assertRaises(PlatformError):
                rule_runtime.configure(*self.config,channels=telemetry.CHANNELS,stream=dict(STREAM,**bad))
        with self.assertRaises(PlatformError):
            self.publish(None)
        for key,value in (("engine","fake"),("group","other"),("channel","other"),("scope","0"*64),
                          ("overlap",1),("restart",False),("pending",False),("pending",1),
                          ("traces",{"coupon":"b"*32}),("ledger","0"*64),("raw","secret")):
            with self.subTest(field=key),self.assertRaises(PlatformError):
                self.publish(dict(self.proof,**{key:value}))
        self.publish(self.proof)
        rule_runtime.configure(*self.config,channels=telemetry.CHANNELS)
        with self.assertRaises(PlatformError):
            self.scan()

    def test_scenario_cannot_replace_a_recovery_step_or_add_an_unrelated_entry(self):
        self.bind()
        for change in ("extra","reorder","same_boot"):
            p = deepcopy(self.proof)
            steps = p["attempts"]
            if change=="extra":
                steps.append(dict(steps[-1],entry="1000-5",id="8"*32))
            elif change=="reorder":
                steps[4]["id"],steps[5]["id"] = steps[5]["id"],steps[4]["id"]
                steps[4]["status"],steps[5]["status"] = "stale","duplicate"
                steps[4]["seq"],steps[5]["seq"] = 1,2
            else:
                steps[2]["boot"] = steps[1]["boot"]
            with self.subTest(change=change),self.assertRaises(PlatformError):
                self.publish(p)

    def test_ack_ownership_competition_restart_and_counters_are_checked(self):
        self.bind()
        for i,key,value in ((0,"ack",True),(1,"effects",0),(1,"effects",True),(1,"id","c"*32),
                            (2,"entry","1000-1"),(2,"status","applied"),(2,"node","b"),(2,"node","d"),
                            (3,"entry","1000-2"),(3,"boot","1"*32),(3,"ack",False),(3,"seq",True),
                            (4,"boot","2"*32),(4,"effects",1),(4,"id","5"*32),(5,"seq",2),
                            (5,"entry","bogus"),(5,"raw","other")):
            p=deepcopy(self.proof)
            p["attempts"][i][key]=value
            with self.subTest(index=i,key=key),self.assertRaises(PlatformError):
                self.publish(p)
        for key,v in (("decisions",True),("decisions",2),("vouchers",1),("refunds",4),("releases",-1)):
            p=deepcopy(self.proof)
            p["totals"][key]=v
            seal(p)
            with self.subTest(total=key),self.assertRaises(PlatformError):
                self.publish(p)
        self.publish(self.proof)

    @unittest.skipUnless(rule_java.java_command(),"JDK 17+")
    def test_collect_ledger_and_scope_restricted_repairs(self):
        self.bind()
        spans=rule_collector.to_spans(self.events,self.ticket)
        records=rule_collector.collect(self.ticket,spans,broker=self.proof)
        rule_runtime.publish(self.data_dir,self.ticket,records)
        disputed=self.scan()
        self.assertEqual(disputed["runtime"]["stream"],STREAM)
        self.assertEqual(disputed["locations"][0]["message"]["broker"],self.proof)
        with self.assertRaises(PlatformError):
            self.do("start_workflow",run=self.run)
        fixed=self.do(rule_code.RESOLVE,**self.base,token=disputed["token"],reason="按首次受理时刻返券")["implementation"]
        scoped=rule_code.for_repository(fixed["findings"],dict(repo="stock",base=self.ticket["commits"]["stock"]),
                                        ["Coupons.java"])
        self.assertEqual(len(scoped),1)
        self.assertNotIn("message",scoped[0])
        self.assertNotIn(self.proof["operation"],str(self.app.view(self.owner)))
        self.assertNotIn(self.proof["ledger"],str(self.app.view(self.reader)))
        with self.assertRaises(PlatformError):
            self.publish(self.proof)
