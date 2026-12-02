"""Project-scoped evolution of release triage from persisted deployment evidence."""

import json
import logging
from hashlib import sha256

from .domain import PlatformError, activity, entity, now
from .release_skill_cases import CASES


LOGGER = logging.getLogger(__name__)
ENVIRONMENTS = {"test": "test_environments", "preproduction": "preproduction_environments"}
TERMINAL = {"passed", "failed", "rolled_back", "rollback_failed"}
RULES = {"retain_restored", "restore_healthy"}
ENGINE = "release-triage/v1"


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _accepted(receipt, group):
    checks = receipt.get("checks") or []
    return isinstance(group, str) and bool(group) and receipt.get("group") == group and (
        receipt.get("passed") is True and bool(checks) and all(
            type(check.get("returncode")) is int and check["returncode"] == 0 for check in checks)
    )


def _failed(receipt, group):
    return receipt.get("group") == group and receipt.get("passed") is False and (
        bool(receipt.get("error")) or any(
            type(check.get("returncode")) is int and check["returncode"] != 0
            for check in receipt.get("checks") or [])
    )


def _signal(release):
    receipt = release.get("acceptance") or {}
    group = release["group"]["id"]
    if not _failed(receipt, group):
        return None
    rollback = release.get("rollback") or {}
    if not rollback.get("target") or rollback["target"] == release.get("id"):
        return None
    restored = rollback.get("group")
    proof = rollback.get("receipt") or {}
    if release["status"] == "rolled_back" and rollback.get("passed") is True:
        if _accepted(proof, restored):
            return "retain_restored"
    if release["status"] == "rollback_failed" and rollback.get("passed") is False:
        if (proof and restored and _failed(proof, restored)) or (not proof and rollback.get("error")):
            return "restore_healthy"
    return None


def _decision(release, rules):
    if release["status"] == "passed" and _accepted(release.get("acceptance") or {}, release["group"]["id"]):
        return "verified"
    found = _signal(release)
    return found if found in rules else "manual_review"


def _ledger(state, project):
    return state.setdefault("release_skills", {}).setdefault(project, {
        "active_version": "baseline", "policy": "review", "versions": {}, "evaluations": {}, "history": [],
    })


def _project(state, payload):
    project = payload.get("project")
    entity(state["projects"], project, "项目")
    return project


def _active(ledger):
    identifier = ledger["active_version"]
    version = ledger["versions"].get(identifier)
    if (version and version["engine"] == ENGINE
            and version["artifact_sha256"] == _digest([ENGINE, version["rules"]])):
        return identifier, version["rules"]
    return "baseline", []


def assess(ledger, environment, release):
    identifier, rules = _active(ledger)
    return {"decision": _decision(release, rules), "version": identifier, "environment": environment,
            "release": release["id"], "group": release["group"]["id"], "at": now()}


def _evaluate(version, previous):
    rows = [{"id": key, "title": title, "expected": expected, "baseline": _decision(proof, previous),
             "candidate": _decision(proof, version["rules"])} for key, title, proof, expected in CASES]
    baseline = sum(row["baseline"] == row["expected"] for row in rows)
    candidate = sum(row["candidate"] == row["expected"] for row in rows)
    no_regression = all(row["baseline"] != row["expected"] or row["candidate"] == row["expected"] for row in rows)
    eligible = candidate > baseline and no_regression and version["signal"] in RULES and sum(
        row["expected"] == version["signal"] and row["candidate"] == row["expected"] and
        row["baseline"] != row["expected"] for row in rows
    ) >= 2
    return {"id": "EV-" + version["id"], "suite_sha256": _digest(CASES),
            "artifact_sha256": version["artifact_sha256"], "cases": rows, "baseline_passed": baseline,
            "candidate_passed": candidate, "eligible": eligible, "at": now()}


def _employee(state, release):
    run = state["runs"].get(release["run"], {})
    return next((step["assignee"]["name"] for step in run.get("workflow", {}).get("stages", [])
                 if step["id"] == "review" and step.get("assignee")), "发布复盘")


def observe(state, project, environment, release):
    ledger = _ledger(state, project)
    if release["status"] not in TERMINAL:
        return ledger
    if "triage" not in release:
        release["triage"] = assess(ledger, environment, release)
    _consider(state, project, environment, release, ledger)
    return ledger


def _consider(state, project, environment, release, ledger):
    signal = _signal(release)
    baseline, rules = _active(ledger)
    if not signal or signal in rules:
        return
    expanded = sorted([*rules, signal])
    suite = _digest(CASES)
    existing = next((version for version in ledger["versions"].values()
                     if version["base_version"] == baseline and version["rules"] == expanded
                     and version["engine"] == ENGINE and version["status"] != "obsolete"
                     and ledger["evaluations"][version["evaluation"]]["suite_sha256"] == suite), None)
    if existing:
        if existing["status"] == "review" and ledger["policy"] == "automatic":
            _activate(state, project, ledger, existing)
        return

    identifier = f"v{len(ledger['versions']) + 1}"
    source = {"environment": environment, "release": release["id"], "run": release["run"],
              "group": release["group"]["id"], "signal": signal, "employee": _employee(state, release),
              "at": release.get("finished_at") or now(),
              "receipt_sha256": _digest([release.get("acceptance"), release.get("rollback")])}
    version = {"id": identifier, "base_version": baseline, "engine": ENGINE, "rules": expanded, "source": source,
               "signal": signal, "artifact_sha256": _digest([ENGINE, expanded]), "created_at": now()}
    evaluation = _evaluate(version, rules)
    version.update(evaluation=evaluation["id"], status="review" if evaluation["eligible"] else "rejected")
    ledger["versions"][identifier] = version
    ledger["evaluations"][evaluation["id"]] = evaluation
    activity(state, "真实部署回执触发 Skill 评测", f"{project} · {identifier} · {evaluation['id']}", release["run"])
    if evaluation["eligible"] and ledger["policy"] == "automatic":
        _activate(state, project, ledger, version)


def _record(ledger, event, version, actor=None):
    ledger["history"].append({"event": event, "version": version, "at": now(),
                              "actor": actor.identity if actor else "项目自动启用策略"})


def _activate(state, project, ledger, version, actor=None):
    active, _ = _active(ledger)
    if active == version["id"]:
        return
    evaluation = ledger["evaluations"].get(version["evaluation"], {})
    if (version["status"] not in {"review", "rolled_back"} or version["base_version"] != active
            or version["engine"] != ENGINE or not evaluation.get("eligible")
            or evaluation.get("artifact_sha256") != _digest([ENGINE, version["rules"]])
            or evaluation.get("suite_sha256") != _digest(CASES)):
        raise PlatformError("当前候选或评测已失效，请以生效版本重新复盘")
    for previous in ledger["versions"].values():
        if previous["status"] == "active":
            previous["status"] = "inactive"
        elif previous["status"] == "review" and previous["id"] != version["id"]:
            previous["status"] = "obsolete"
    version["status"] = "active"
    ledger["active_version"] = version["id"]
    _record(ledger, "启用", version["id"], actor)
    activity(state, "发布复盘 Skill 已启用", f"{project} · {version['id']}", version["source"]["run"], actor=actor)


def activate(state, actor, payload):
    project = _project(state, payload)
    ledger = _ledger(state, project)
    version = entity(ledger["versions"], payload.get("version"), "Skill 版本")
    _activate(state, project, ledger, version, actor)
    return ledger


def rollback(state, actor, payload):
    project = _project(state, payload)
    ledger = _ledger(state, project)
    active, _ = _active(ledger)
    if active == "baseline" or active != payload.get("version"):
        raise PlatformError("生效版本已变化，请刷新后重新选择")
    version = ledger["versions"][active]
    fallback = version["base_version"]
    previous = ledger["versions"].get(fallback)
    if previous and previous["engine"] != ENGINE:
        raise PlatformError("上一版本需要重新评测")
    version["status"] = "rolled_back"
    if previous:
        previous["status"] = "active"
    for candidate in ledger["versions"].values():
        if candidate["status"] == "review" and candidate["base_version"] != fallback:
            candidate["status"] = "obsolete"
    ledger["active_version"] = fallback
    _record(ledger, "回退", fallback, actor)
    activity(state, "发布复盘 Skill 已回退", f"{project} · {fallback}", version["source"]["run"], actor=actor)
    return ledger


def set_policy(state, actor, payload):
    project = _project(state, payload)
    policy = payload.get("policy")
    if policy not in ("review", "automatic"):
        raise PlatformError("请选择人工审批或评测通过后自动启用", 400)
    ledger = _ledger(state, project)
    if policy != ledger["policy"]:
        ledger["policy"] = policy
        _record(ledger, "更新启用策略", ledger["active_version"], actor)
    return ledger


def replay(state, actor, payload):
    run = entity(state["runs"], payload.get("run"), "交付")
    environment = payload.get("environment")
    if not isinstance(environment, str) or environment not in ENVIRONMENTS or run.get("kind") != "tracked":
        raise PlatformError("请选择真实测试或预发布环境", 400)
    project = state["requirements"][run["requirement"]]["project"]
    env = state.get(ENVIRONMENTS[environment], {}).get(project, {})
    release = entity(env.get("releases", {}), payload.get("release"), "部署记录")
    if release["run"] != run["key"]:
        raise PlatformError("部署记录不属于当前交付", 404)
    if release["status"] not in TERMINAL:
        raise PlatformError("部署完成后才能复盘")
    ledger = _ledger(state, project)
    result = assess(ledger, environment, release)
    observe(state, project, environment, release)
    ledger["last_replay"] = result
    activity(state, "复盘真实部署", f"{project} · {result['version']} · {release['id']}", run["key"], actor=actor)
    return {"project": project, **result}


def _pending(state):
    for environment, key in ENVIRONMENTS.items():
        for project, env in state.get(key, {}).items():
            for release in env["releases"].values():
                if release["status"] in TERMINAL and "triage" not in release:
                    return project, environment, release
    return None


class EvolutionWorker:
    def __init__(self, store):
        self.store = store

    def tick(self):
        with self.store.transaction(write=False) as db:
            candidates = [workspace for workspace in self.store.workspaces(db)
                          if _pending(self.store.load(db, workspace)) is not None]
        for workspace in candidates:
            with self.store.transaction() as db:
                state = self.store.load(db, workspace)
                pending = _pending(state)
                if pending is not None:
                    observe(state, *pending)
                    self.store.save(db, workspace, state)
                    return True
        return False

    def serve(self, stopped):
        while not stopped.is_set():
            try:
                worked = self.tick()
            except Exception:
                LOGGER.exception("发布复盘后台处理失败")
                worked = False
            stopped.wait(0.05 if worked else 0.4)
