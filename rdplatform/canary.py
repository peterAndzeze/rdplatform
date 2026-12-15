"""Deterministic, candidate-only monitoring for ordered test releases."""

from copy import deepcopy
from datetime import datetime

from .domain import now


_WEIGHTS = (10, 50)
_WINDOW = 20
_LIMIT_MS = 1000
_TIMEOUT = 300


def policy():
    return {"weights": list(_WEIGHTS), "window_size": _WINDOW, "timeout_seconds": _TIMEOUT,
            "max_ms": _LIMIT_MS, "max_errors": 0}


def _window(weight, at):
    return {"weight": weight, "total": 0, "candidate": 0, "errors": 0, "max_ms": 0, "started_at": at}


def begin():
    return {"state": "observing", "weight": _WEIGHTS[0], "windows": [_window(_WEIGHTS[0], now())]}


def _time(value):
    parsed = datetime.fromisoformat(value)
    if not value.endswith("+00:00") or parsed.isoformat(timespec="seconds") != value:
        raise ValueError("Invalid receipt timestamp")
    return parsed


def _timed_out(window, at):
    elapsed = (_time(at) - _time(window["started_at"])).total_seconds()
    return elapsed < 0 or elapsed >= _TIMEOUT


def _candidate(window):
    # The offset is persisted as total, including control traffic, across restarts.
    return window["total"] % (100 // window["weight"]) == 0


def _valid_window(row, weight, *, open_window, stopped):
    keys = _window(weight, None).keys()
    if not open_window:
        keys = keys | {"closed_at"}
    if type(row) is not dict or row.keys() != keys:
        return False
    if any(type(row[k]) is not int or row[k] < 0 for k in ("weight", "total", "candidate", "errors", "max_ms")):
        return False
    count, step = row["total"], 100 // weight
    if (row["weight"] != weight or count > _WINDOW or row["errors"] > 1
            or row["candidate"] != (count + step - 1) // step
            or (not count and (row["errors"] or row["max_ms"]))):
        return False
    if row["errors"] or row["max_ms"] > _LIMIT_MS:
        if not stopped or (count - 1) % step != 0:
            return False
    start = _time(row["started_at"])
    if open_window:
        return count < _WINDOW
    if _time(row["closed_at"]) < start:
        return False
    if stopped and count < _WINDOW:
        return True
    return count == _WINDOW and not _timed_out(row, row["closed_at"])


def valid(data):
    """Reject impossible transitions and type-coerced or incomplete stored counters."""
    try:
        state, windows = data["state"], data["windows"]
        if type(windows) is not list or not 1 <= len(windows) <= len(_WEIGHTS):
            return False
        stopped = state == "stopped"
        keys = {"state", "weight", "windows"}
        if stopped:
            keys.add("alert")
        if data.keys() != keys or type(data["weight"]) is not int:
            return False
        expected = {"observing": _WEIGHTS[len(windows) - 1], "passed": 100, "stopped": 0}
        if data["weight"] != expected[state] or (state == "passed" and len(windows) != len(_WEIGHTS)):
            return False
        for i, row in enumerate(windows):
            last = i == len(windows) - 1
            if not _valid_window(row, _WEIGHTS[i], open_window=last and state == "observing", stopped=last and stopped):
                return False
            if i and row["started_at"] != windows[i - 1]["closed_at"]:
                return False
        if stopped:
            alert = data["alert"]
            if (type(alert) is not dict or alert.keys() != {"at", "reason"}
                    or type(alert["reason"]) is not str or not alert["reason"].strip()):
                return False
            last = windows[-1]
            if last["total"] == _WINDOW:
                return len(windows) == len(_WEIGHTS) and _time(alert["at"]) >= _time(last["closed_at"])
            return alert["at"] == last["closed_at"]
        return True
    except (KeyError, TypeError, ValueError):
        return False


def expired(data):
    return data["state"] == "observing" and _timed_out(data["windows"][-1], now())


def choose(data):
    """Only a valid, unexpired observation window may send a candidate request."""
    return (valid(data) and data["state"] == "observing" and not expired(data)
            and _candidate(data["windows"][-1]))


def _stop(result, reason, at):
    window = result["windows"][-1]
    at = max(at, window.get("closed_at", window["started_at"]))
    window.setdefault("closed_at", at)
    result.update(state="stopped", weight=0, alert={"at": at, "reason": reason})
    return result


def stop(data, reason):
    if not valid(data) or type(reason) is not str or not reason.strip():
        raise ValueError("Invalid canary stop")
    result = deepcopy(data)
    return result if data["state"] == "stopped" else _stop(result, reason, now())


def observe(data, status, elapsed_ms):
    """Count one completed dispatch. Preserve the first failure and halt immediately."""
    if (not valid(data) or data["state"] != "observing" or type(status) is not int
            or not 100 <= status <= 599 or type(elapsed_ms) is not int or elapsed_ms < 0):
        raise ValueError("Invalid canary observation")
    result, at = deepcopy(data), now()
    windows = result["windows"]
    row = windows[-1]
    if _timed_out(row, at):
        return _stop(result, "灰度观察窗口超时或时钟回拨，停止扩量", at)
    selected = _candidate(row)
    row["total"] += 1
    if selected:
        row["candidate"] += 1
        row["max_ms"] = max(row["max_ms"], elapsed_ms)
        if not 200 <= status < 300:
            row["errors"] += 1
            return _stop(result, f"候选版本返回 HTTP {status}，停止扩量", at)
        if elapsed_ms > _LIMIT_MS:
            return _stop(result, f"候选请求耗时 {elapsed_ms} ms，超过 {_LIMIT_MS} ms，停止扩量", at)
    if row["total"] == _WINDOW:
        row["closed_at"] = at
        if len(windows) == len(_WEIGHTS):
            result.update(state="passed", weight=100)
        else:
            result["weight"] = _WEIGHTS[len(windows)]
            windows.append(_window(result["weight"], at))
    return result
