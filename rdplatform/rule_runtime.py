"""Local collector boundary. Only the operator can bind a source or ingest spans.

Workspace APIs can request and consume evidence, never choose a trace file,
register a service, or supply the contents of a collector receipt.
"""
from contextlib import closing, contextmanager
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time

from . import access, rule_collector, stream_proof, team_evidence
from .domain import PlatformError


TTL = 900
LIMIT = 128_000
VALUES = {"refund": r"[1-9][0-9]{0,4}", "stock": "orderQty|cancelledQty", "coupon": "paidAt|acceptedAt"}
FIELDS = rule_collector.SITE


def _check(ok, message="运行回执与授权范围或调用链不符，请重新采集"):
    if not ok:
        raise PlatformError(message, 409)


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",",":"), allow_nan=False)


def _mac(key, data):
    return hmac.digest(key, data.encode("utf-8"), "sha256").hex()


def _identifier(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


@contextmanager
def _local(data_dir):
    path = (Path(data_dir)/"platform.sqlite3").resolve()
    _check(path.is_file(), "未找到本机平台数据库")
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def configure(data_dir, workspace, project, services, *, channels=None, stream=None):
    """Bind/rotate a project-specific trusted local source, outside the web process."""
    with _local(data_dir) as db:
        raw = db.execute("SELECT state FROM workspace WHERE id=?", (workspace,)).fetchone()
        state = json.loads(raw[0]) if raw else None
        _check(state and project in state["projects"], "未找到此空间和项目")
        _check(any(project in t["projects"] for t in state.get("product_teams",{}).values()), "请先为项目关联产品团队")
        repos = set(access.project_repositories(state["projects"][project]))
        _check(isinstance(services, dict) and 2 <= len(services) <= 64)
        for name, scope in services.items():
            _check(_identifier(name, r"[A-Za-z][A-Za-z0-9_.-]{0,79}") and not team_evidence._SENSITIVE.search(name))
            _check(isinstance(scope, list) and scope and all(isinstance(r, str) and r in repos for r in scope))
        if channels is not None:
            _check(isinstance(channels,dict) and 1 <= len(channels) <= 64)
            for channel, pair in channels.items():
                _check(_identifier(channel,r"[A-Za-z][A-Za-z0-9_.-]{0,99}")
                       and not team_evidence._SENSITIVE.search(channel))
                _check(isinstance(pair,list) and len(pair)==2 and pair[0]!=pair[1]
                       and all(isinstance(s,str) and s in services for s in pair))
        if stream is not None:
            stream_proof.check_binding(stream,channels)
        db.execute("""CREATE TABLE IF NOT EXISTS runtime_sources(
            workspace TEXT, project TEXT, source TEXT, services TEXT, secret BLOB,
            PRIMARY KEY(workspace,project))""")
        db.execute("""CREATE TABLE IF NOT EXISTS runtime_receipts(
            nonce TEXT PRIMARY KEY, payload TEXT NOT NULL, signature TEXT NOT NULL, expires INTEGER NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_consumed (fingerprint TEXT PRIMARY KEY)")
        if "channels" not in {r[1] for r in db.execute("PRAGMA table_info(runtime_sources)")}:
            db.execute("ALTER TABLE runtime_sources ADD COLUMN channels TEXT")
        if "stream" not in {r[1] for r in db.execute("PRAGMA table_info(runtime_sources)")}:
            db.execute("ALTER TABLE runtime_sources ADD COLUMN stream TEXT")
        db.execute("""INSERT OR REPLACE INTO runtime_sources
                      (workspace,project,source,services,secret,channels,stream) VALUES (?,?,?,?,?,?,?)""",
                   (workspace,project,secrets.token_hex(16),_json(services),secrets.token_bytes(32),
                    _json(channels) if channels else None, _json(stream) if stream else None))


def source(db, workspace, project):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_sources'").fetchone():
        return None
    cursor = db.execute("SELECT * FROM runtime_sources WHERE workspace=? AND project=?", (workspace,project))
    row = cursor.fetchone()
    if row:
        values = dict(zip((col[0] for col in cursor.description),row))
        return dict(id=values["source"], services=json.loads(values["services"]), key=values["secret"],
                    channels=json.loads(values.get("channels") or "{}"), stream=json.loads(values.get("stream") or "null"))


def challenge(binding, workspace, project, run, facts, token, receipt):
    commits = {t["repo"]:t["base"] for t in run["tasks"]}
    if receipt:
        commits = {c["repo"]:c["commit"] for c in receipt["commits"]}
    ticket = dict(workspace=workspace, project=project, source=binding["id"], run=run["key"],
                  requirement=run["requirement"], version=run["version"],
                  phase="candidate" if receipt else "baseline", policies=sorted(facts), commits=commits,
                  group=receipt["group"] if receipt else "", scope=hashlib.sha256(token.encode()).hexdigest())
    if binding.get("channels"):
        ticket["channels"] = binding["channels"]
    if binding.get("stream"):
        ticket["stream"] = binding["stream"]
    return dict(ticket, nonce=_mac(binding["key"], "task:"+_json(ticket)))


def inputs(rows):
    values = {}
    for row in rows:
        fields = {k:v for k,v in row["probe"].items() if k!="result"}
        if "message" in row:
            msg = row["message"]
            fields["channel"] = msg["channel"]
            if "broker" in msg:
                broker = msg["broker"]
                fields["group"] = broker["group"]
                if "recovery" in broker:
                    recovery = broker["recovery"]
                    fields["recovery"] = [recovery["cluster"],recovery["provider"],recovery["faults"],
                                          [(w["node"],w["host"]) for w in recovery["workers"]]]
                fields["attempts"] = [(r["node"],r["seq"],r["status"]) for r in broker["attempts"]]
            fields["scenario"] = [(d["seq"],d["status"],d["effects"]) for d in msg["deliveries"]]
        values[row["kind"]] = fields
    return values


def observed(kind, probe):
    """Only store bounded synthetic measurements. An ambiguous probe proves nothing."""
    keys = {"refund": {"result"}, "stock": {"result","orderQty","cancelledQty"},
            "coupon": {"result","acceptedAt","paidAt","expiresAt"}}
    _check(isinstance(probe,dict) and set(probe)==keys.get(kind) and
           all(type(n) is int and 0 <= n <= 2**53-1 for n in probe.values()))
    result = probe["result"]
    if kind == "refund":
        _check(1 <= result <= 99999)
        return str(result)
    if kind == "stock":
        _check(0 < probe["cancelledQty"] < probe["orderQty"])
        selected = [k for k in ("orderQty","cancelledQty") if probe[k]==result]
    else:
        _check(result in (0,1))
        selected = [k for k in ("acceptedAt","paidAt") if int(probe[k] < probe["expiresAt"]) == result]
    _check(len(selected)==1, "实测值无法唯一确定规则，请选用能区分两种口径的测试输入")
    return selected[0]


def _message(message, channels, route, identifiers):
    """One controlled operation, redelivery and an older version arriving after it."""
    _check(isinstance(message,dict) and set(message)-{"broker"}=={"channel","deliveries"})
    channel, deliveries = message["channel"], message["deliveries"]
    _check(isinstance(channel,str) and channels.get(channel)==route, "消息通道与登记的生产和消费服务不符")
    _check(isinstance(deliveries,list) and 3<=len(deliveries)<=32)
    seen, retries, stale = {}, False, False
    last = 0
    for i,d in enumerate(deliveries):
        _check(isinstance(d,dict) and set(d)=={"id","seq","sent","received","status","effects"})
        key = d["id"]
        _check(_identifier(key,r"[a-f0-9]{32}") and key!="0"*32 and key not in identifiers)
        _check(all(type(d[k]) is int and 0<d[k]<=2**53-1 for k in ("seq","sent","received")))
        seq, sent, received = d["seq"], d["sent"], d["received"]
        _check(received>=max(sent,last))
        last = received
        if i == 0:
            _check(received>sent, "需提供实测延迟")
            applied, latest, published = key, seq, sent
            status = "applied"
        elif key in seen:
            _check(seen[key]==(seq,sent))
            retries |= key==applied
            status = "duplicate"
        else:
            _check(seq<latest and sent<=published)
            stale = True
            status = "stale"
        _check(status==d["status"] and type(d["effects"]) is int and d["effects"]==int(i==0),
               "消息存在重复生效或处理顺序不符，不能作为通过依据")
        seen[key] = seq,sent
    _check(retries and stale, "请补齐重投和旧消息晚到的实测记录")
    identifiers.update(seen)


def _validate(binding, ticket, traces):
    _check(binding and ticket.get("source")==binding["id"])
    raw = {k:v for k,v in ticket.items() if k != "nonce"}
    _check(_identifier(ticket.get("nonce"),r"[a-f0-9]{64}") and
           hmac.compare_digest(ticket["nonce"],_mac(binding["key"], "task:"+_json(raw))))
    _check(isinstance(traces,dict) and set(traces)==set(ticket["policies"]))
    channels = binding.get("channels") or {}
    _check(ticket.get("channels",{}) == channels)
    fields = {"trace","actual","chain","probe"}
    if channels:
        fields.add("message")
    seen, identifiers = set(), set()
    for kind, item in traces.items():
        _check(isinstance(item,dict) and set(item)==fields)
        route = []
        trace, chain = item["trace"], item["chain"]
        _check(_identifier(trace,r"[a-f0-9]{32}") and trace!="0"*32 and trace not in seen)
        seen.add(trace)
        _check(kind in VALUES and _identifier(item["actual"],VALUES[kind]))
        _check(observed(kind,item["probe"]) == item["actual"], "运行返回值与声明的判定字段不符")
        _check(isinstance(chain,list) and 3 <= len(chain) <= 16)
        ids, parent, service, modes = set(), "", "", set()
        for hop in chain:
            _check(isinstance(hop,dict) and set(hop)==FIELDS)
            _check(all(isinstance(hop[k],str) for k in FIELDS-{"line"}))
            _check(type(hop["line"]) is int and 1 <= hop["line"] <= 192_000)
            _check(_identifier(hop["span"],r"[a-f0-9]{16}") and hop["span"]!="0"*16
                   and hop["span"] not in ids and hop["parent"]==parent)
            _check(hop["repo"] in binding["services"].get(hop["service"],[])
                   and ticket["commits"].get(hop["repo"])==hop["commit"])
            _check(0 < len(hop["method"]) <= 350 and 0 < len(hop["path"]) <= 600
                   and hop["path"].endswith(".java") and hop["path"].isprintable()
                   and not team_evidence._SENSITIVE.search(hop["path"]+" "+hop["method"]))
            via = hop["transport"]
            if not parent:
                _check(via=="entry")
            else:
                _check(via in {"rpc","consume","dynamic","local"}
                       and (via in {"rpc","consume"}) == (service!=hop["service"]))
                if via=="consume":
                    _check(channels and not route)
                    route = [service,hop["service"]]
            modes.add(via)
            ids.add(hop["span"])
            parent, service = hop["span"], hop["service"]
        _check("dynamic" in modes and len({h["repo"] for h in chain})>1)
        if channels:
            _message(item["message"],channels,route,identifiers)
        else:
            _check("rpc" in modes)
    if channels:
        stream_proof.verify(binding.get("stream"),ticket,traces)


def publish(data_dir, ticket, traces):
    """Called by a trusted local collector. No raw request or response bodies are stored."""
    _check(isinstance(ticket,dict) and all(isinstance(ticket.get(k),str) for k in ("workspace","project")))
    with _local(data_dir) as db:
        binding = source(db,ticket["workspace"],ticket["project"])
        _validate(binding,ticket,traces)
        _check(not db.execute("SELECT 1 FROM runtime_consumed WHERE fingerprint=?", (ticket["nonce"],)).fetchone(),
               "采集单已归档，不能再次使用")
        issued = int(time.time())
        body = _json(dict(ticket=ticket,traces=traces,issued=issued))
        _check(len(body.encode()) <= LIMIT)
        db.execute("DELETE FROM runtime_receipts WHERE expires<=?",(issued,))
        db.execute("INSERT OR REPLACE INTO runtime_receipts VALUES (?,?,?,?)",
                   (ticket["nonce"],body,_mac(binding["key"],"receipt:"+body),issued+TTL))


def _fingerprints(ticket, traces):
    for kind,identifier in stream_proof.identities(traces):
        value = _json([ticket["workspace"],ticket["project"],kind,identifier])
        yield (hashlib.sha256(value.encode()).hexdigest(),)
    for entry in traces.values():
        value = _json([ticket["workspace"], ticket["project"], entry["trace"]])
        yield (hashlib.sha256(value.encode()).hexdigest(),)
        for mid in sorted({d["id"] for d in entry.get("message",{}).get("deliveries",[])}):
            value = _json([ticket["workspace"],ticket["project"],"message",mid])
            yield (hashlib.sha256(value.encode()).hexdigest(),)


def read(db, ticket):
    binding = source(db,ticket["workspace"],ticket["project"])
    row = db.execute("SELECT payload,signature FROM runtime_receipts WHERE nonce=?", (ticket["nonce"],)).fetchone()
    _check(row and binding, "缺少本轮运行回执，请按采集单补齐后重试")
    body, signature = row
    _check(isinstance(body,str) and len(body)<=LIMIT and _identifier(signature,r"[0-9a-f]{64}")
           and hmac.compare_digest(_mac(binding["key"],"receipt:"+body),signature))
    payload = json.loads(body)
    _check(payload["ticket"]==ticket and 0 <= time.time()-payload["issued"] < TTL, "运行回执已过期或提交组不符，请重新采集")
    _validate(binding,ticket,payload["traces"])
    for key in _fingerprints(ticket,payload["traces"]):
        _check(not db.execute("SELECT 1 FROM runtime_consumed WHERE fingerprint=?", key).fetchone(),
               "检测到重复的运行链路，请按本轮提交重新执行")
    return dict(traces=payload["traces"], collected=payload["issued"], digest=hashlib.sha256(body.encode()).hexdigest())


def consume(db, ticket, captured):
    _check(read(db,ticket)==captured, "采集回执已变更，请刷新后重新核对")
    db.executemany("INSERT INTO runtime_consumed VALUES (?)",
                   [(ticket["nonce"],), *_fingerprints(ticket,captured["traces"])])
    db.execute("DELETE FROM runtime_receipts WHERE nonce=?", (ticket["nonce"],))


def main():
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="本机受信采集器管理，仅限平台运维身份")
    parser.add_argument("action", choices=("configure","publish","collect"))
    parser.add_argument("--data", required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(LIMIT+1)
        _check(len(raw)<=LIMIT)
        form = json.loads(raw)
        _check(isinstance(form,dict))
        if args.action=="configure":
            _check(set(form)<={"workspace","project","services","channels","stream"})
            configure(args.data,form["workspace"],form["project"],form["services"],
                      channels=form.get("channels"),stream=form.get("stream"))
        elif args.action=="collect":
            _check({"challenge","spans"} <= set(form) <= {"challenge","spans","events","broker"})
            traces = rule_collector.collect(form["challenge"],form["spans"],events=form.get("events"),
                                            broker=form.get("broker"))
            publish(args.data,form["challenge"],traces)
        else:
            _check(set(form)=={"challenge","traces"})
            publish(args.data,form["challenge"],form["traces"])
    except (PlatformError, KeyError, TypeError, ValueError, RecursionError) as exc:
        parser.error(str(exc) if isinstance(exc,PlatformError) else "采集输入格式错误")
    print("本机采集来源已绑定" if args.action=="configure" else "已登记本轮运行回执")


if __name__ == "__main__":
    main()
