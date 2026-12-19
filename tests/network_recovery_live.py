"""Run a controlled full-guest crash, cold provider restart and competing replays."""

import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
import hmac
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import token_hex
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic, sleep

from rdplatform.domain import PlatformError
from rdplatform.network_recovery import RecoveryLedger, commands
from rdplatform.team_memory import digest


CLIENTS = 8
COPIES = 4
BATCHES = 4


def serve(cfg):
    ledger = RecoveryLedger(cfg["database"])
    root = Path(cfg["root"])
    items = {c["operation"]: c for c in cfg["items"]}
    controls = cfg["tokens"]
    rendezvous = Barrier(2, timeout=38)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            identity = next(
                (
                    key
                    for key, t in controls.items()
                    if hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + t)
                ),
                None,
            )
            if not identity or self.headers.get("Content-Length") != "0":
                return self.send_error(403)
            if self.path == "/ready":
                (root / identity).touch()
                rendezvous.wait()
                answer = {}
            else:
                parts = self.path.split("/")
                if len(parts) != 3:
                    return self.send_error(400)
                _, operation, project = parts
                command = items.get(operation)
                if not command or project not in command["effects"]:
                    return self.send_error(403)

                def allowed(workspace, product, peer, proof):
                    return (
                        identity in controls
                        and workspace == "lab"
                        and peer in cfg["projects"]
                        and product == cfg["product"]
                        and proof == cfg["proof"]
                    )

                try:
                    answer = ledger.post(command, project, authorize=allowed)
                except PlatformError as e:
                    return self.send_error(e.status)
                if identity == "original" and project == cfg["projects"][2]:
                    (root / "committed").touch()
                    Event().wait(75)
                    return
            data = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    ThreadingHTTPServer.request_queue_size = 64
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as api:
        (root / cfg["stage"]).write_text(str(api.server_port))
        api.serve_forever()


def frozen(data):
    (panel,) = data["views"]["orders_passed"]["networks"]
    (final,) = panel["receipts"]
    capture = data["measurements"][-1]
    ticket = capture["ticket"]
    assert ticket["phase"] == "formal" and ticket["scope"] == final["scope"]
    for n, node in zip(ticket["nodes"], panel["nodes"], strict=True):
        assert all(n[k] == node[k] for k in ("group", "run", "project", "criterion"))
        assert n["commits"] == {c["repo"]: c["commit"] for c in node["commits"]}
    for v, r in zip(capture["values"], final["results"], strict=True):
        assert v["nonce"] == ticket["nonce"]
        assert all(v[k] == r[k] for k in ("inputs", "trace", "actual", "id"))
    ids = [r["id"] for r in final["results"]]
    items = []
    for _ in range(BATCHES):
        items.extend(commands("lab", data["product"], panel, {k: token_hex(16) for k in ids}))
    assert len({c["operation"] for c in items}) == len(items)
    assert list(items[0]["effects"]) == [n["project"] for n in ticket["nodes"]]
    assert [list(n["commits"]) for n in ticket["nodes"]] == [
        ["orders"],
        ["stock"],
        ["settlement"],
        ["reminders"],
    ]
    return items, ticket["nodes"]


def business(command):
    order, stock, refund, reminder = command["effects"].values()
    # Refund/stock quotes on rejected orders are not real postings.
    if len(stock) == len(refund) == 2:
        assert all(v[0] in (0, 1) for v in (order, stock, refund, reminder))
        return [order[0], stock[0] * command["inputs"][2], refund[0] * refund[1], reminder[0]]
    assert len(stock) == len(refund) == 1
    return [order[0], stock[0], refund[0], reminder[0]]


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def drill(data, launcher):
    items, nodes = frozen(data)
    items.sort(key=lambda c: business(c)[2], reverse=True)
    first = items[0]
    assert business(first)[2] > 0
    projects = list(first["effects"])
    started = monotonic()
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory()))
        db = root / "recovery.db"

        def process(argv, name):
            out = stack.enter_context((root / (name + ".log")).open("wb"))
            child = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT)
            stack.callback(stop, child)
            return child

        def log(name):
            return (root / (name + ".log")).read_text(errors="replace").splitlines()

        def wait(name, checks):
            deadline = monotonic() + 45
            while (
                not (root / name).exists() or not (root / name).stat().st_size and name.endswith(".port")
            ):
                for key, proc in checks.items():
                    if proc.poll() is not None or monotonic() > deadline:
                        raise RuntimeError(key, name, log(key)[-12:])
                sleep(0.025)

        def service(stage, secrets):
            cfg = dict(
                root=str(root),
                database=str(db),
                stage=stage + ".port",
                items=items,
                product=first["product"],
                proof=first["proof"],
                tokens=secrets,
                projects=projects,
            )
            config = root / (stage + ".json")
            config.write_text(json.dumps(cfg))
            proc = process(
                [sys.executable, "-B", "-m", "tests.network_recovery_live", "--serve", str(config)],
                stage,
            )
            wait(cfg["stage"], {stage: proc})
            return proc, int((root / cfg["stage"]).read_text())

        def boot(worker, host, port, token):
            target = root / (worker + "-src")
            target.mkdir()
            shutil.copy(Path(__file__).with_name("network_recovery_worker.py"), target)
            cfg = dict(
                port=port,
                token=token,
                projects=projects,
                lead=worker != "restarted",
                operations=[c["operation"] for c in items],
                copies=COPIES,
                clients=CLIENTS,
            )
            (target / "worker.json").write_text(json.dumps(cfg))
            return process(
                [
                    sys.executable,
                    "-B",
                    str(launcher),
                    "--name",
                    host,
                    "--ports",
                    str(port),
                    "--src",
                    str(target),
                    "--",
                    "network_recovery_worker.py",
                ],
                worker,
            )

        def postings():
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
                return conn.execute("SELECT project,receipt FROM network_effects").fetchall()

        old = token_hex(32)
        api, port = service("before", dict(original=old))
        a = boot("original", "orders-a", port, old)
        wait("committed", dict(original=a, before=api))
        prior = dict(postings())
        assert set(prior) == set(projects[:3]) and a.poll() is None
        stop(a)
        stop(api)
        assert a.returncode == api.returncode == -9
        assert dict(postings()) == prior
        switch = monotonic()
        fresh = {k: token_hex(32) for k in ("takeover", "restarted")}
        peer, newport = service("after", fresh)
        with closing(HTTPConnection("127.0.0.1", newport, timeout=5)) as client:
            client.request(
                "POST",
                "/" + first["operation"] + "/" + projects[3],
                headers={"Authorization": "Bearer " + old},
            )
            assert client.getresponse().status == 403
        b = boot("takeover", "orders-b", newport, fresh["takeover"])
        wait("takeover", dict(takeover=b, after=peer))
        recovered = round(1000 * (monotonic() - switch))
        takeover = dict(postings())
        assert len(postings()) == 4 and set(prior.items()) < set(takeover.items())
        replay = boot("restarted", "orders-a", newport, fresh["restarted"])
        for proc, name in ((b, "takeover"), (replay, "restarted")):
            if proc.wait(timeout=90) != 0:
                raise RuntimeError(name, log(name)[-10:], log("after")[-10:])
        stop(peer)
        boots, results = {}, []
        for name in ("original", "takeover", "restarted"):
            (line,) = [s for s in log(name) if s.startswith("RECOVERY_BOOT ")]
            _, host, boot_id = line.split()
            assert host == ("orders-b" if name == "takeover" else "orders-a")
            boots[name] = dict(host=host, boot=boot_id)
            if name != "original":
                (report,) = [
                    json.loads(s.split(" ", 1)[1]) for s in log(name) if s.startswith("RECOVERY_DONE ")
                ]
                assert report["host"] == host and report["boot"] == boot_id
                results.append(report)
        assert len({v["boot"] for v in boots.values()}) == 3
        ledger = RecoveryLedger(db)

        def allowed(w, p, k, proof):
            return w == "lab" and p == first["product"] and k in projects and proof == first["proof"]

        receipts, stored = {}, []
        for item in items:
            rows = ledger.reconcile(item, authorize=allowed)
            receipts[item["operation"]] = {p: r["receipt"] for p, r in rows.items()}
            stored.append(dict(item, effects={p: rows[p]["value"] for p in projects}))
        assert receipts[first["operation"]] == takeover
        assert len(postings()) == 4 * len(items) == len({r[1] for r in postings()})
        assert all(r["receipts"] == digest(receipts) for r in results)
        for cfg, status in ((dict(proof="f" * 64), 403), (dict(inputs=[66]), 409)):
            try:
                ledger.post(dict(first, **cfg), projects[0], authorize=allowed)
            except PlatformError as ex:
                assert ex.status == status
            else:
                raise AssertionError("unexpected write")
        totals = [sum(col) for col in zip(*map(business, stored))]
        assert totals == [sum(col) for col in zip(*map(business, items))]
        assert len(postings()) == len(receipts) * 4
        attempts = sum(v["attempts"] for v in results) + len(prior)
        assert attempts == len(postings()) * 2 * COPIES + 7
        return dict(
            scope="two-linux-guests-one-physical-host",
            product=first["product"],
            nodes=nodes,
            proof=first["proof"],
            boots=boots,
            original_exit=a.returncode,
            sink_exit=api.returncode,
            prior=prior,
            takeover=takeover,
            recovery_ms=recovered,
            workers=results,
            business=dict(zip(["accepted", "released", "refund_fen", "reminded"], totals)),
            clients_per_guest=CLIENTS,
            batches=BATCHES,
            operations=len(items),
            attempts=attempts,
            unique_effects=len(postings()),
            receipts=digest(receipts),
            stale_token=403,
            proof_changed=403,
            changed_input=409,
            elapsed_ms=round(1000 * (monotonic() - started)),
        )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions")
    parser = argparse.ArgumentParser()
    for name in ("serve", "evidence", "launcher"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    if args.serve:
        serve(json.loads(args.serve.read_bytes()))
    else:
        raw = args.evidence.read_bytes()
        print(
            json.dumps(
                dict(drill(json.loads(raw), args.launcher), source=sha256(raw).hexdigest()), indent=2
            )
        )
