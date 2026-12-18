"""Validation of the controlled crash/reclaim drill, independent of Redis access."""
import hashlib
import json
import re

from . import team_evidence
from .domain import PlatformError

_KEYS = {"engine","channel","group","scope","operation","traces","ledger","totals",
         "pending","restart","overlap","attempts"}
_STEP = {"entry","id","seq","node","boot","status","ack","effects"}
_COUNTERS = {"refunds","releases","decisions","units","vouchers"}


def _check(value, message="消费组、重启记录或幂等账本与本次采集单不符，请重新采集"):
    if not value:
        raise PlatformError(message, 409)


def _identifier(value):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{32}",value) and value!="0"*32


def _name(value):
    return (isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}",value)
            and not team_evidence._SENSITIVE.search(value))


def check_binding(stream, channels):
    _check(isinstance(stream,dict) and set(stream)-{"recovery"}=={"channel","group","nodes"})
    _check(_name(stream["channel"]) and stream["channel"] in (channels or {}) and _name(stream["group"]))
    nodes = stream["nodes"]
    _check(isinstance(nodes,list) and 3<=len(nodes)<=64 and all(map(_name,nodes))
           and len(nodes)==len(set(nodes)), "请登记独立的中断、接管和竞争节点")

    if "recovery" in stream:
        r = stream["recovery"]
        _check(isinstance(r,dict) and set(r)=={"cluster","provider","hosts"})
        _check(_name(r["cluster"]) and _name(r["provider"]))
        hosts = r["hosts"]
        _check(isinstance(hosts,dict) and 2 <= len(hosts) <= len(nodes)
               and all(k in nodes and _name(v) for k,v in hosts.items())
               and len(set(hosts.values()))==len(hosts), "请为消费节点登记不同主机")


def business_scope(ticket):
    """Host identities and ticket nonces change. The business namespace must not."""
    stream = ticket["stream"]
    key = [ticket["workspace"],ticket["project"],stream["channel"],stream["group"],stream["recovery"]["provider"]]
    return hashlib.sha256(json.dumps(key,separators=(",",":")).encode()).hexdigest()


def _reconciliation(ticket, proof):
    from .stream_effects import manifest
    binding = ticket["stream"]["recovery"]
    r = proof["recovery"]
    required = {"cluster","provider","workers","masters","entries","claimed","pending","faults",
                "queries","writes","replay_writes","retries","digest","rows","matched"}
    _check(isinstance(r,dict) and r.keys()==required)
    _check(all(r[k]==binding[k] for k in ("cluster","provider")))
    workers, masters, entries = r["workers"], r["masters"], r["entries"]
    _check(all(isinstance(a,list) and len(a)==2 for a in (workers,masters,entries)))
    for w in workers:
        _check(isinstance(w,dict) and w.keys()=={"node","host","boot"} and _identifier(w["boot"])
               and _name(w["node"]) and _name(w["host"]) and binding["hosts"].get(w["node"])==w["host"])
    _check(all(workers[0][k]!=workers[1][k] for k in workers[0]), "需由其他主机恢复消费")
    _check(all(map(_identifier,masters)) and masters[0]!=masters[1], "未核实主节点切换")
    _check(all(isinstance(e,str) and re.fullmatch(r"[1-9][0-9]{0,19}-(?:0|[1-9][0-9]{0,19})",e) for e in entries))
    _check(r["claimed"]==entries[0] and tuple(map(int,entries[0].split("-")))<tuple(map(int,entries[1].split("-"))))
    _check(r["pending"]==[1,1,0] and all(type(n) is int for n in r["pending"]))
    _check(r["faults"]==["interrupted","timeout","disconnect","not_sent"])
    _check(all(type(r[k]) is int and 0<=r[k]<=2**53-1 for k in ("retries","queries","writes","replay_writes")))
    _check(r["retries"]>=3 and r["writes"]==6 and r["queries"]>=5 and r["replay_writes"]==0)
    # AC-10 exercises two cancellations, not five interchangeable effects.
    t = proof["totals"]
    _check(set(proof["traces"])=={"stock","refund","coupon"} and t["units"] in (5,10))
    a,b = (3,2) if t["units"]==5 else (5,5)
    plan = [dict(kind=k,qty=q) for k,q in zip(("refund","release","refund","release","coupon"),
                                             (3,a,2,b,t["vouchers"]))]
    expected = manifest(business_scope(ticket),proof["operation"],proof["attempts"][0]["seq"],
                        {"ledger":proof["ledger"]},plan)
    rows = r["rows"]
    _check(isinstance(rows,list) and len(rows)==5 and r["digest"]==expected["digest"])
    for row,want in zip(rows,expected["rows"],strict=True):
        _check(isinstance(row,dict) and type(row.get("qty")) is int and _identifier(row.get("receipt"))
               and row==dict(want,receipt=row["receipt"]), "业务明细与幂等计划不符")
    _check(r["matched"]==[row["receipt"] for row in rows] and len(set(r["matched"]))==5,
           "外部业务接口对账不一致")


def _history(rows, allowed):
    # Recovery has to finish the original pending entry. A separate copy
    # committing successfully does not clear that pending entry.
    _check(isinstance(rows,list) and len(rows)==6)
    seen, entries, epochs, acks = {}, {}, {}, set()
    for row in rows:
        _check(isinstance(row,dict) and row.keys()==_STEP)
        mid, key = row["id"], row["entry"]
        _check(_identifier(mid) and _identifier(row["boot"]) and row["node"] in allowed)
        _check(isinstance(key,str) and re.fullmatch(r"[1-9][0-9]{0,19}-(?:0|[1-9][0-9]{0,19})", key))
        _check(type(row["ack"]) is bool and type(row["seq"]) is int and 0<row["seq"]<=2**53-1)
        _check(type(row["effects"]) is int and row["effects"]==int(row["status"]=="applied"),
               "检测到重复生效或遗漏的业务操作")
        _check(seen.setdefault(mid,row["seq"])==row["seq"] and entries.setdefault(key,mid)==mid)
        _check(epochs.setdefault(row["boot"],row["node"])==row["node"] and key not in acks)
        if row["ack"]:
            acks.add(key)
    interrupted, committed, competitor, resumed, duplicate, stale = rows
    _check([r["status"] for r in rows[:4]]==["interrupted","applied","duplicate","recovered"])
    _check(not interrupted["ack"] and not committed["ack"] and competitor["ack"] and resumed["ack"])
    _check(interrupted["entry"]==committed["entry"]==resumed["entry"]!=competitor["entry"])
    _check(interrupted["id"]==competitor["id"])
    _check(len({r["node"] for r in rows[:3]})==3 and resumed["node"]==interrupted["node"])
    _check(resumed["boot"]!=interrupted["boot"] and set(entries)==acks)
    for row in (duplicate, stale):
        _check(row["ack"] and row["boot"]==resumed["boot"] and row["id"]!=committed["id"])
    _check(duplicate["status"]=="duplicate" and duplicate["seq"]==committed["seq"])
    _check(stale["status"]=="stale" and stale["seq"]<committed["seq"])
    _check(len(entries)==4)
    order = [tuple(map(int,k.split("-"))) for k in entries]
    _check(order==sorted(order))


def verify(stream, ticket, traces):
    """A single persisted result covers every business trace in this batch."""
    _check(stream==ticket.get("stream"))
    records = [item["message"].get("broker") for item in traces.values()]
    if not stream:
        _check(not any("broker" in item["message"] for item in traces.values()))
        return
    keys = _KEYS | {"recovery"} if "recovery" in stream else _KEYS
    _check(records and all(isinstance(record,dict) and record.keys()==keys for record in records))
    proof = records[0]
    _check(proof["engine"]=="redis-streams" and proof["group"]==stream["group"])
    _check(proof["channel"]==stream["channel"] and
           all(t["message"]["channel"]==stream["channel"] for t in traces.values()))
    _check(proof["scope"]==ticket["nonce"] and _identifier(proof["operation"]))
    _check(proof["traces"]=={kind:t["trace"] for kind,t in traces.items()})
    _check(proof["restart"] is True and proof["overlap"] is True
           and type(proof["pending"]) is int and proof["pending"]==0)
    _history(proof["attempts"],stream["nodes"])
    totals = proof["totals"]
    _check(isinstance(totals,dict) and totals.keys()==_COUNTERS
           and all(type(n) is int and 0<=n<=2**53-1 for n in totals.values()))
    # The controlled input has two partial cancellations and one final coupon decision.
    _check(totals["refunds"]==totals["releases"]==2 and totals["decisions"]==1 and totals["vouchers"]<=1)
    if "stock" in traces:
        stock = traces["stock"]
        multiplier = totals["releases"] if stock["actual"]=="orderQty" else 1
        _check(totals["units"]==stock["probe"]["orderQty"]*multiplier)
    if "coupon" in traces:
        _check(totals["vouchers"]==traces["coupon"]["probe"]["result"])
    payload = {k:proof[k] for k in ("operation","traces","totals")}
    encoded = json.dumps(payload, sort_keys=True, separators=(",",":")).encode()
    _check(proof["ledger"]==hashlib.sha256(encoded).hexdigest())
    if "recovery" in stream:
        _reconciliation(ticket,proof)
    # Compare serialized types too, so a bool cannot replace a count in a sibling trace.
    _check(len({json.dumps(r,sort_keys=True) for r in records})==1)


def identities(traces):
    for item in traces.values():
        broker = item.get("message",{}).get("broker")
        if broker:
            yield "operation",broker["operation"]
            for receipt in broker.get("recovery",{}).get("matched",[]):
                yield "effect_receipt",receipt
            for identifier in sorted({a["id"] for a in broker["attempts"]}):
                yield "stream_message",identifier
            break
