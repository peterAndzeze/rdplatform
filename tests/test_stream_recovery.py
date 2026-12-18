"""A local restart or a successful POST alone cannot attest a cross-host takeover."""
from copy import deepcopy
import unittest

from rdplatform import stream_proof
from rdplatform.domain import PlatformError
from tests.test_stream_proof import STREAM, proof, seal

BIND = dict(cluster="orders-ha",provider="fulfilment",hosts={"a":"linux-a","b":"linux-b"})
SOURCE = dict(STREAM,recovery=BIND)


class ReconciliationTests(unittest.TestCase):
    def test_ambiguous_binding_does_not_enable_cross_host_attestation(self):
        stream_proof.check_binding(SOURCE,{"order.cancelled":[]})
        for bad in [dict(hosts={"a":"a","b":"a"}),dict(hosts={"x":"a","b":"b"}),
                    dict(hosts={"a":"only"}),dict(cluster="http://redis"),dict(token="private"),
                    dict(provider=None),dict(hosts={"a":{},"b":"b"})]:
            with self.subTest(bad=bad), self.assertRaises(PlatformError):
                stream_proof.check_binding(dict(STREAM,recovery=dict(BIND,**bad)),{"order.cancelled":[]})

    def record(self):
        from rdplatform.stream_effects import manifest
        ticket = dict(stream=SOURCE, workspace="lab",project="project",nonce="1"*64)
        p = proof(ticket)
        p["traces"] = {kind:c*32 for kind,c in zip(("refund","stock","coupon"),"abc")}
        seal(p)
        plan = [dict(kind=k,qty=q) for k,q in zip(("refund","release","refund","release","coupon"),(3,3,2,2,0))]
        m = manifest(stream_proof.business_scope(ticket),p["operation"],2,{"ledger":p["ledger"]},plan)
        rows = [dict(r,receipt=str(i+1)*32) for i,r in enumerate(m["rows"])]
        p["recovery"] = dict(cluster="orders-ha",provider="fulfilment",
                workers=[dict(node="a",host="linux-a",boot="d"*32),dict(node="b",host="linux-b",boot="e"*32)],
                masters=["a"*32,"b"*32],entries=["201-0","202-0"],claimed="201-0",
                pending=[1,1,0],faults=["interrupted","timeout","disconnect","not_sent"],
                retries=3, queries=10,writes=6, replay_writes=0,
                digest=m["digest"],rows=rows,matched=[r["receipt"] for r in rows])
        traces = {k:dict(trace=v,message=dict(channel=STREAM["channel"],broker=p)) for k,v in p["traces"].items()}
        traces["stock"].update(actual="cancelledQty",probe=dict(orderQty=5,cancelledQty=2))
        traces["coupon"]["probe"] = dict(result=0)
        return ticket,traces,p

    def test_recovery_requires_original_pending_entry_two_hosts_change_of_primary_and_five_matched_receipts(self):
        t,traces,p = self.record()
        stream_proof.verify(SOURCE,t,traces)
        self.assertEqual(len([v for k,v in stream_proof.identities(traces) if k=="effect_receipt"]),5)
        for path,value in [
                (("workers",1,"boot"),"d"*32),(("workers",0,"host"),"linux-b"),(("masters",1),"a"*32),
                (("entries",1),"201-0"),(("claimed",),"202-0"),(("pending",2),False),(("pending",1),0),
                (("rows",3,"qty"),True),(("rows",0,"qty"),4),(("rows",4,"qty"),1),(("rows",4,"key"),"a"*64),
                (("rows",0,"receipt"),"3"*32),(("rows",2,"url"),"private"),(("matched",1),"c"*32),
                (("cluster",),"other"),(("provider",),"other"),(("digest",),"b"*64),
                (("faults",),[]),(("retries",),0),(("writes",),5),(("queries",),0),(("replay_writes",),1)]:
            changed = deepcopy(traces)
            obj = changed["refund"]["message"]["broker"]["recovery"]
            for key in path[:-1]:
                obj=obj[key]
            obj[path[-1]]=value
            with self.subTest(path=path), self.assertRaises(PlatformError):
                stream_proof.verify(SOURCE,t,changed)
        with self.assertRaises(PlatformError):
            stream_proof.verify(SOURCE,dict(t,project="other"),traces)
        with self.assertRaises(PlatformError):
            stream_proof.verify(STREAM,dict(t,stream=STREAM),traces)
        del p["recovery"]
        with self.assertRaises(PlatformError):
            stream_proof.verify(SOURCE,t,traces)
