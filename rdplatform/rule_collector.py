"""Local, transport-neutral service span assembly. No raw requests or network listener."""
import json

from .domain import PlatformError

SITE = {"service", "repo", "path", "method", "line", "commit", "transport", "span", "parent"}
ENVELOPE = {"nonce", "trace", "policy"}


def _require(ok):
    if not ok:
        raise PlatformError("采集批次不符、链路缺失或同一调用出现冲突，请检查服务导出", 409)


def to_spans(traces, challenge):
    """Reference exporter. Independent services can emit their own subset of these records."""
    rows = []
    for kind,item in traces.items():
        for index,hop in enumerate(item["chain"]):
            row = dict(hop, policy=kind, trace=item["trace"], nonce=challenge["nonce"])
            if hop["transport"] == "consume":
                row["message"] = item["message"]
            if index == len(item["chain"])-1:
                row.update(actual=item["actual"], probe=item["probe"])
            rows.append(row)
    return rows


def _unique(table, key, value):
    """Retransmitted telemetry is not a new invocation or business delivery."""
    try:
        encoded = json.dumps(value,sort_keys=True,allow_nan=False)
    except (ValueError,TypeError,RecursionError):
        _require(False)
    if key not in table:
        table[key] = encoded
        return True
    _require(table[key] == encoded)
    return False


def _deliveries(challenge, traces, events):
    """Join separately exported producer and consumer events, even when received out of order."""
    _require(isinstance(events,list) and 0<len(events)<=384)
    batches = {}
    for item in traces.values():
        chain = item["chain"]
        targets = [i for i,h in enumerate(chain) if h["transport"]=="consume"]
        _require(len(targets)==1 and targets[0]>0)
        i = targets[0]
        batches[item["trace"]] = (chain[i-1],chain[i],{}, {})
    common = {"event","trace","nonce","span","service","channel","id"}
    seen = {}
    for e in events:
        _require(isinstance(e,dict) and all(isinstance(e.get(k),str) for k in common))
        tid, key, channel = e["trace"], e["id"], e["channel"]
        _require(e["nonce"]==challenge["nonce"] and tid in batches)
        producer, consumer, sent, received = batches[tid]
        _require(challenge["channels"].get(channel)==[producer["service"],consumer["service"]])
        send = e["event"]=="send"
        _require(send or e["event"]=="receive")
        site = producer if send else consumer
        _require((site["service"],site["span"])==(e["service"],e["span"]))
        numbers = {"sent","seq"} if send else {"attempt","received","effects"}
        _require(e.keys()==common|numbers and all(type(e[k]) is int for k in numbers))
        index = key if send else e["attempt"]
        if _unique(seen,(tid,e["event"],index),e):
            (sent if send else received)[index] = e
    for item in traces.values():
        _,_,sent,received = batches[item["trace"]]
        _require(0<len(received)<=32 and sorted(received)==list(range(1,len(received)+1)))
        channels = {e["channel"] for e in [*sent.values(),*received.values()]}
        _require(len(channels)==1 and set(sent)=={e["id"] for e in received.values()})
        handled, rows = set(), []
        for attempt in sorted(received):
            e = received[attempt]
            key = e["id"]
            publication = sent[key]
            status = "applied" if not rows else "duplicate" if key in handled else "stale"
            rows.append(dict(id=key,sent=publication["sent"],seq=publication["seq"],received=e["received"],
                             effects=e["effects"],status=status))
            handled.add(key)
        item["message"] = dict(channel=channels.pop(),deliveries=rows)


def collect(challenge, spans, *, events=None, broker=None):
    """Follow parent links, never arrival order. Reject ambiguous forks and partial exports."""
    _require(isinstance(challenge,dict) and isinstance(challenge.get("nonce"),str)
             and isinstance(challenge.get("policies"),list) and isinstance(spans,list) and 0<len(spans)<=192)
    paths, traces, identifiers = {}, {}, {}
    for span in spans:
        _require(isinstance(span,dict) and SITE | ENVELOPE <= span.keys())
        kind, tid, sid, parent = (span[k] for k in ("policy","trace","span","parent"))
        _require(all(isinstance(x,str) for x in (kind,tid,sid,parent)) and sid and
                 span["nonce"] == challenge["nonce"] and kind in challenge["policies"]
                 and traces.setdefault(kind,tid) == tid)
        if not _unique(identifiers,(tid,sid),span):
            continue
        children = paths.setdefault(kind,{})
        _require(parent not in children and len(children)<16)
        children[parent] = span
    _require(sorted(paths)==sorted(challenge["policies"]) and len(set(traces.values()))==len(paths))
    result = {}
    for kind, children in paths.items():
        item = dict(trace=traces[kind],chain=[])
        parent = ""
        while children:
            _require(parent in children)
            span = children.pop(parent)
            keys = SITE | ENVELOPE
            if span["transport"] == "consume" and events is None:
                _require("message" not in item and "message" in span)
                keys.add("message")
                item["message"] = span["message"]
            if not children:
                keys.update(("actual","probe"))
            _require(span.keys() == keys)
            item["chain"].append({k:span[k] for k in SITE})
            parent = span["span"]
        if events is None:
            _require(("message" in item)==bool(challenge.get("channels")))
        item.update(actual=span["actual"],probe=span["probe"])
        result[kind] = item
    if events is not None:
        _require(isinstance(challenge.get("channels"),dict))
        _deliveries(challenge,result,events)
    if broker is not None:
        _require(challenge.get("stream") and isinstance(broker,dict))
        for row in result.values():
            _require(isinstance(row.get("message"),dict) and "broker" not in row["message"])
            row["message"] = dict(row["message"],broker=broker)
    return result
