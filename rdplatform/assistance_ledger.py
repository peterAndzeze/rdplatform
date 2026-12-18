"""Reconcile complete Spring service receipts at durable, lease-fenced boundaries."""
from copy import deepcopy
from hashlib import sha256
import json
from uuid import uuid4

from . import spring_sandbox
from .domain import PlatformError

KEY = "test_reconciliation"
INVALID = "服务对账凭据缺失、变化或顺序不一致，已停止续跑。"


def current(run):
    return run["workflow"].get(KEY)


def _digest(data):
    payload = {k: v for k, v in data.items() if k != "digest"}
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _cases(run):
    return run["business_policy"]["plan"]["cases"]


def progress(run):
    if data := current(run):
        return dict(checked=len(data["results"]), total=len(_cases(run)),
                    repos=list(dict.fromkeys(r["repo"] for r in data["results"])))


def boundary(run, item):
    return next(i for i, c in enumerate(_cases(run)) if c["criterion"] == item["criterion"])


def verify(run, scope):
    data = current(run)
    if not scope or data["scope"] != scope or data["digest"] != _digest(data):
        return False
    cases, rows, ids = _cases(run), data["results"], data["operations"]
    size = len(spring_sandbox.FAULTS)
    if (set(ids) != set(spring_sandbox.FAULTS) or len(set(ids.values())) != size
            or len(rows) > len(cases) or len(rows) % size
            or (data["inflight"] and (len(rows) == len(cases) or data["inflight"] != cases[len(rows)]["repo"]))):
        return False
    return (all(spring_sandbox.validate_evidence(c, r) and r["evidence"]["operation_id"] == ids[c["fault"]]
                for c, r in zip(cases, rows))
            and spring_sandbox.independent_services(rows))


def allow_recovery(data):
    """One retry per sealed boundary, never one for an unaccounted external effect."""
    offset = len(data["results"])
    if data["inflight"] or data.get("recovered_at_count") == offset:
        return False
    data["recovered_at_count"] = offset
    data["digest"] = _digest(data)
    return True


def open_book(run, scope, template):
    data = current(run)
    if data is None:
        if not scope or not template or not template["integration"]["passed"]:
            raise PlatformError(INVALID)
        data = dict(scope=scope, template=deepcopy(template), results=[], inflight=None,
                    operations={fault:str(uuid4()) for fault in spring_sandbox.FAULTS})
        data["digest"] = _digest(data)
        run["workflow"][KEY] = data
    if data["inflight"] or not verify(run, scope):
        raise PlatformError(INVALID)
    return data


def write(run, previous, repo, rows, limit):
    data = current(run)
    cases = _cases(run)
    offset = len(data["results"])
    size = len(spring_sandbox.FAULTS)
    if (data["digest"] != previous or offset + size > limit or limit > len(cases)
            or repo != cases[offset]["repo"]):
        raise PlatformError(INVALID)
    if rows is None:
        if data["inflight"]:
            raise PlatformError(INVALID)
        data["inflight"] = repo
    else:
        if data["inflight"] != repo or len(rows) != size:
            raise PlatformError(INVALID)
        data["results"].extend(deepcopy(rows))
        data["inflight"] = None
    data["digest"] = _digest(data)
    if not verify(run, data["scope"]):
        raise PlatformError(INVALID)
    return data["digest"]


class Book:
    """Worker-local cursor. Every transition compares against the durable cursor."""

    def __init__(self, data, limit, persist):
        self.results = deepcopy(data["results"])
        self.operations = data["operations"].copy()
        self.template = deepcopy(data["template"])
        self.limit = limit
        self._persist = persist
        self._digest = data["digest"]
        self._repo = None

    def begin(self, repo):
        self._digest = self._persist(self._digest, repo, None, self.limit)
        self._repo = repo

    def commit(self, rows):
        self._digest = self._persist(self._digest, self._repo, rows, self.limit)
        self.results.extend(rows)
        self._repo = None
