"""Replay delayed, redelivered and stale inputs through a scoped service collector."""
from copy import deepcopy
import inspect
import io
import json
import sys
import unittest
from unittest.mock import patch

from rdplatform import rule_code, rule_java, rule_runtime
from rdplatform.domain import PlatformError
from tests import test_rule_runtime as fixture


CHANNELS = {"order.cancelled": ["edge", "coupon-api"]}


def sample(ticket, fixed=False):
    traces = fixture.capture(ticket, fixed)
    row = traces["coupon"]
    row["chain"][1]["transport"] = "consume"
    key, old = ("5", "6") if fixed else ("3", "4")
    row["message"] = dict(channel="order.cancelled", deliveries=[
        dict(id=key*32, seq=2, sent=101, received=130, status="applied", effects=1),
        dict(id=key*32, seq=2, sent=101, received=132, status="duplicate", effects=0),
        dict(id=old*32, seq=1, sent=100, received=145, status="stale", effects=0)])
    return traces


class Collector(unittest.TestCase):
    # Use real Git objects, an actual scoped project and a temporary platform database.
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
    publish = fixture.RuntimeReview.publish
    scan = fixture.RuntimeReview.scan

    def bind(self):
        self.start(configure=False)
        self.config = self.data_dir, self.owner.workspace, self.key, fixture.SERVICES
        rule_runtime.configure(*self.config, channels=CHANNELS)
        before = self.preview()["implementation"]
        self.ticket = before["runtime"]["challenge"]
        self.args = dict(**self.base, token=before["token"])

    def test_channel_registration_is_opt_in_and_cannot_downgrade_on_missing_events(self):
        self.assertIn("channels", inspect.signature(rule_runtime.configure).parameters)
        self.bind()
        self.assertEqual(self.ticket["channels"], CHANNELS)
        self.assertIsNone(self.preview(self.reader)["implementation"]["runtime"]["challenge"])
        with self.assertRaises(PlatformError):
            self.publish(fixture.capture(self.ticket))
        for pair in ([], ["edge","other"], ["edge","edge"], ["coupon-api","edge","edge"], [[],[]]):
            with self.subTest(pair=pair), self.assertRaises(PlatformError):
                rule_runtime.configure(*self.config, channels={"events":pair})
        events = sample(self.ticket)
        self.publish(events)
        rule_runtime.configure(*self.config)
        with self.assertRaises(PlatformError):
            self.publish(events)
        newer = self.preview()["implementation"]["runtime"]["challenge"]
        self.assertNotIn("channels", newer)
        with self.assertRaises(PlatformError):
            rule_runtime.publish(self.data_dir, newer, sample(newer))
        rule_runtime.publish(self.data_dir, newer, fixture.capture(newer))

    def test_retest_keeps_scenario_and_channel_but_needs_fresh_identifiers(self):
        row = sample({"commits":{"order":"a","stock":"b"}})["coupon"]
        def inputs(r):
            return rule_runtime.inputs([dict(r, kind="coupon")])
        repeated = deepcopy(row)
        repeated["message"]["deliveries"][2]["seq"] = 0
        self.assertNotEqual(inputs(row), inputs(repeated))
        repeated = deepcopy(row)
        repeated["message"]["channel"] = "wrong"
        self.assertNotEqual(inputs(row), inputs(repeated))
        for d in repeated["message"]["deliveries"]:
            d["received"] += 17
        repeated["message"]["channel"] = "order.cancelled"
        self.assertEqual(inputs(row), inputs(repeated))

    def test_reject_unbound_messages_counterfeit_retries_and_double_effects(self):
        self.bind()
        for i,key,value in [
            (0,"effects",True),(0,"effects",0),(0,"received",101),(0,"id","0"*32),
            (1,"effects",1),(1,"id","d"*32),(1,"seq",1),(1,"sent",102),(1,"received",110),
            (2,"seq",2),(2,"id","3"*32),(2,"status","duplicate"),(2,"effects",1),
            (2,"sent",103),(2,"payload","sensitive"),(2,"received",2**54)]:
            event = sample(self.ticket)
            event["coupon"]["message"]["deliveries"][i][key] = value
            with self.subTest(i=i,key=key), self.assertRaises(PlatformError):
                self.publish(event)
        for field,value in (("channel","unregistered"), ("raw","private"), ("deliveries",[])):
            event = sample(self.ticket)
            event["coupon"]["message"][field] = value
            with self.subTest(field=field), self.assertRaises(PlatformError):
                self.publish(event)
        for i in range(3):
            event = sample(self.ticket)
            event["coupon"]["message"]["deliveries"].pop(i)
            with self.assertRaises(PlatformError):
                self.publish(event)
        for via in ("rpc","dynamic","local"):
            event = sample(self.ticket)
            event["coupon"]["chain"][1]["transport"] = via
            with self.assertRaises(PlatformError):
                self.publish(event)
        rule_runtime.configure(*self.config, channels={"order.cancelled":["coupon-api","edge"]})
        ticket = self.preview()["implementation"]["runtime"]["challenge"]
        with self.assertRaises(PlatformError):
            rule_runtime.publish(self.data_dir,ticket,sample(ticket))

    def test_replayed_message_rejected_even_in_fresh_trace_after_key_rotation(self):
        self.bind()
        self.publish(sample(self.ticket))
        with self.app.store.transaction() as db:
            rule_runtime.consume(db,self.ticket,rule_runtime.read(db,self.ticket))
        rule_runtime.configure(*self.config, channels=CHANNELS)
        ticket = self.preview()["implementation"]["runtime"]["challenge"]
        changed = sample(ticket)
        changed["coupon"]["trace"] = "9"*32
        with self.assertRaisesRegex(PlatformError,"重复"):
            rule_runtime.publish(self.data_dir, ticket, changed)
            with self.app.store.transaction(write=False) as db:
                rule_runtime.read(db,ticket)

    @unittest.skipUnless(rule_java.java_command(), "JDK 17+")
    def test_cli_consumes_unordered_spans_and_retains_message_only_for_review(self):
        from rdplatform import rule_collector
        self.bind()
        events = sample(self.ticket)
        spans = rule_collector.to_spans(events,self.ticket)
        upload = dict(challenge=self.ticket,spans=[spans[-1],*reversed(spans)])
        data = io.TextIOWrapper(io.BytesIO(json.dumps(upload).encode()))
        with patch.object(sys,"argv",["rule_runtime","collect","--data",str(self.data_dir)]), \
                patch.object(sys,"stdin",data), patch("sys.stdout",io.StringIO()):
            rule_runtime.main()
        view = self.scan()
        self.assertEqual(view["status"],"disputed")
        self.assertEqual(view["locations"][0]["message"],events["coupon"]["message"])
        self.assertNotIn("order.cancelled",str(self.app.view(self.owner)))
        fixed = self.do(rule_code.RESOLVE,**self.base,token=view["token"],reason="按受理时刻修复")["implementation"]
        editable = rule_code.for_repository(fixed["findings"],dict(repo="stock",base=self.ticket["commits"]["stock"]),
                                            ["Coupons.java"])
        self.assertEqual(len(editable),1)
        self.assertNotIn("message",editable[0])
        self.assertNotIn("trace",editable[0])
        self.assertNotIn("probe",editable[0])

    def test_mixed_disconnected_or_conflicting_spans_cannot_supply_evidence(self):
        from rdplatform import rule_collector
        self.bind()
        for events in (sample(self.ticket),fixture.capture(self.ticket)):
            ticket = dict(self.ticket)
            if "message" not in events["coupon"]:
                del ticket["channels"]
            spans = rule_collector.to_spans(events,ticket)
            self.assertEqual(rule_collector.collect(ticket,list(reversed(spans))), events)
            for bad in [spans[:-1],spans[1:],spans+[dict(spans[0],line=90)],
                        [dict(spans[0],raw="sensitive"),*spans[1:]],
                        [dict(spans[0],nonce="a"*64),*spans[1:]],
                        [spans[0],dict(spans[1],parent="0"*16),*spans[2:]]]:
                with self.assertRaises(PlatformError):
                    rule_collector.collect(ticket,bad)

    def test_join_producer_and_consumer_telemetry_without_prebuilt_history(self):
        from rdplatform import rule_collector
        self.assertIn("events", inspect.signature(rule_collector.collect).parameters)
        self.bind()
        expected = sample(self.ticket)
        spans = rule_collector.to_spans(expected,self.ticket)
        msg = spans[1].pop("message")
        common = dict(channel=msg["channel"],trace=spans[0]["trace"],nonce=self.ticket["nonce"])
        sends = [dict(**common,event="send",span=spans[0]["span"],service="edge",id=d["id"],
                      sent=d["sent"],seq=d["seq"]) for d in reversed(msg["deliveries"][::2])]
        receipts = [dict(**common,event="receive",span=spans[1]["span"],service="coupon-api",
                         id=d["id"],attempt=i,received=d["received"],effects=d["effects"])
                    for i,d in enumerate(msg["deliveries"],1)]
        def collect(events):
            return rule_collector.collect(self.ticket, spans, events=events)
        self.assertEqual(collect([*reversed(receipts),*sends,sends[0],receipts[0]]),expected)
        for batch in [[], sends, receipts, [sends[0],*receipts], [*sends,*receipts[1:]],
                      [*sends,*receipts,dict(receipts[0],effects=0)], [*sends,*receipts,dict(sends[0],seq=3)]]:
            with self.assertRaises(PlatformError):
                collect(batch)
        for delta in [dict(span=spans[0]["span"]),dict(trace="a"*30),dict(payload="raw"),
                      dict(service="unknown"),dict(accepted=False),dict(channel="unbound"),
                      dict(nonce="1"*64),dict(attempt=3),dict(id="0"*32)]:
            with self.subTest(delta=delta), self.assertRaises(PlatformError):
                collect([*sends,receipts[0],dict(receipts[1],**delta),receipts[2]])
        self.publish(collect(sends+receipts))
