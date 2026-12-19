"""Durable, operator-controlled effect sink for cross-host network acceptance.

Trusted controllers derive operations from the full network panel. Workers
only select registered operations. Business keys never depend on host, boot,
Git SHA or trace. The manifest binds all branches before any effect commits.
"""

from contextlib import closing
from copy import deepcopy
import json
from secrets import token_hex
import sqlite3

from .domain import PlatformError
from .project_probe import _name, _vector
from .team_memory import digest


def _require(ok):
    if not ok:
        raise PlatformError("操作、项目提交组或业务回执不一致，禁止续写", 409)


def _snapshot(command):
    data = deepcopy(command)
    _require(
        type(data) is dict
        and data.keys() == {"workspace", "product", "operation", "proof", "inputs", "effects"}
    )
    _require(
        _name(data["workspace"])
        and _name(data["product"])
        and _name(data["operation"], r"[0-9a-f]{32}")
        and int(data["operation"], 16)
        and _name(data["proof"], r"[0-9a-f]{64}")
        and _vector(data["inputs"])
    )
    rows = data["effects"]
    _require(
        type(rows) is dict
        and 3 <= len(rows) <= 16
        and all(_name(p) and _vector(v) for p, v in rows.items())
    )
    return data


def commands(workspace, product, panel, operations):
    """Bind stable business IDs to a trusted, current, fully approved panel.

    Digests detect drift, not authenticity. Never accept a panel from a worker.
    The effect service must recheck live grants and the proof on every request.
    """
    try:
        _require(panel["phase"] == "passed" and panel["limited"] is False)
        nodes = panel["nodes"]
        groups = {}
        for node in nodes:
            project = node["project"]
            refs = node["commits"]
            _require(project not in groups and node["approved"] is True and refs)
            groups[project] = "CG-" + digest([workspace, node["run"], refs])
            _require(groups[project] == node["group"])
        (final,) = panel["receipts"]
        trial = panel["trials"][-1]
        for record in (trial, final):
            _require(
                record["digest"] == digest({k: v for k, v in record.items() if k != "digest"})
                and record["passed"] is True
                and record["groups"] == groups
            )
        _require(final["scope"] != trial["scope"])
        traces = [r["trace"] for data in (trial, final) for r in data["results"]]
        _require(
            len(set(traces)) == len(traces)
            and all(_name(t, r"[0-9a-f]{32}") and int(t, 16) for t in traces)
        )
        rows = final["results"]
        _require(
            rows
            and {r["id"] for r in rows} == operations.keys()
            and len(rows) == len(set(operations.values()))
        )
        result = []
        for old, row in zip(trial["results"], rows, strict=True):
            _require(
                old["trace"] != row["trace"]
                and digest(row) == digest(dict(old, trace=row["trace"]))
                and row["passed"] is True
                and digest(row["actual"]) == digest(row["expected"])
            )
            effects = dict(zip(groups, row["actual"], strict=True))
            result.append(
                _snapshot(
                    dict(
                        workspace=workspace,
                        product=product,
                        operation=operations[row["id"]],
                        proof=final["digest"],
                        inputs=row["inputs"],
                        effects=effects,
                    )
                )
            )
        return result
    except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
        raise PlatformError("缺少完整的验收与提交凭据", 409) from exc


class RecoveryLedger:
    """Store the effect and its receipt in one local transaction on the sink.

    This database lives only on the service, never on a shared network mount
    or a worker. The row *is* the business posting in this acceptance sink.
    No external payment, stock or messaging calls are performed here.
    """

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS network_manifest (
                    operation TEXT PRIMARY KEY, payload TEXT NOT NULL, posted TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS network_effects (
                    operation TEXT, project TEXT, value TEXT NOT NULL, receipt TEXT NOT NULL UNIQUE,
                    PRIMARY KEY(operation,project));
            """)

    def post(self, command, project, *, authorize):
        _require(_name(project))
        return self._apply(command, project, authorize)[project]

    def reconcile(self, command, *, authorize):
        return self._apply(command, None, authorize)

    def _apply(self, command, project, authorize):
        data = _snapshot(command)
        scope = data["workspace"], data["product"]
        key = digest([*scope, data["operation"]])
        expected = data["effects"]
        _require(project is None or project in expected)
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if not all(authorize(*scope, p, data["proof"]) is True for p in expected):
                raise PlatformError("项目授权或交付依据已失效", 403)
            row = db.execute(
                "SELECT payload,posted FROM network_manifest WHERE operation=?", (key,)
            ).fetchone()
            seen = {}
            for p, value, ticket in db.execute(
                "SELECT project,value,receipt FROM network_effects WHERE operation=?", (key,)
            ):
                _require(
                    p in expected and value == json.dumps(expected[p]) and _name(ticket, r"[0-9a-f]{32}")
                )
                seen[p] = dict(value=expected[p], receipt=ticket)
            if row:
                _require(row == (digest(data), digest(seen)))
            else:
                _require(not seen)
            if project is None:
                _require(seen.keys() == expected.keys())
            elif project not in seen:
                receipt = token_hex(16)
                db.execute(
                    "INSERT INTO network_effects VALUES(?,?,?,?)",
                    (key, project, json.dumps(expected[project]), receipt),
                )
                seen[project] = dict(value=expected[project], receipt=receipt)
                db.execute(
                    """INSERT INTO network_manifest VALUES(?,?,?)
                    ON CONFLICT(operation) DO UPDATE SET posted=excluded.posted""",
                    (key, digest(data), digest(seen)),
                )
            return seen


def registered(platform, actor, network_id, operations):
    """Trusted operator entry point. Refuse stale or partial project projections."""
    from . import maintenance, project_network, project_repair

    with platform.store.transaction() as db:
        user = maintenance.check_actor(db, actor, owner=True, registered=True)
        state = platform.store.load(db, user.workspace)
        plan = (state or {}).get(project_network.LEDGER, {}).get(network_id)
        if not plan or not project_network.completion_allowed(db, state, plan):
            raise PlatformError("跨项目授权或正式验收未通过", 403)
        if not any(o["id"] == user.identity for o in plan["owners"].values()) or not all(
            project_repair._may(state, user, n) for n in plan["nodes"]
        ):
            raise PlatformError("需要签署人及所有项目权限", 403)
        panel = project_network._public(db, state, user, plan, plan["nodes"][0]["project"])
        return commands(user.workspace, plan["product"], panel, operations)
