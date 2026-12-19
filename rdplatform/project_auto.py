"""Operator-bound cross-service trials. A trial can start work but cannot approve a release."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from secrets import token_hex
from time import time

from . import (access, business_gates, dispatch_maintenance, maintenance, manual_completion, project_probe,
               project_repair as link, quality_gates, release_evidence, rule_code, team_memory)
from .development import source_paths
from .domain import PlatformError, activity, now
from .models import QWEN_ID

SIDES = link.SIDES
LEASE = 180


def _registration(db, collector):
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_auto_sources'").fetchone():
        return None
    row = db.execute("SELECT adapter FROM project_auto_sources WHERE collector=?", (collector,)).fetchone()
    return row[0] if row else None


def _plan(state, part):
    run = state["runs"][part["run"]]
    design = run.get("requirement_design") or {}
    if design.get("status") != "approved" or run.get("kind") != "tracked":
        return
    bases = {t["repo"]:t["base"] for t in run["tasks"]}
    if not bases or bases != {t["repo"]:t["baseline"] for t in design["tasks"]}:
        return
    paths = {repo:set() for repo in bases}
    for row in rule_code.repairs(state, run):
        path = row["path"]
        if (bases.get(row["repo"]) != row["commit"] or not path.endswith(".java")
                or path.endswith(("Test.java", "Tests.java")) or not path.strip() == path):
            return
        paths[row["repo"]].add(path)
    items = []
    for task in design["tasks"]:
        local = sorted(paths[task["repo"]])
        try:
            if list(source_paths("\n".join(local))) != local:
                return
        except PlatformError:
            return
        items.append(dict(repo=task["repo"], paths=local, requires=list(task["requires"])))
    return items


def _plans(state, pair):
    return {s:_plan(state, pair[s]) for s in SIDES}


def authorized(db, state, pair):
    plan = pair.get("automation")
    if not plan:
        return True
    if plan["adapter"] != _registration(db, pair["collector"]) or plan["plans"] != _plans(state, pair):
        return False
    for side, identity in plan["owners"].items():
        part = pair[side]
        if (identity.get("role") != "owner" or not identity.get("registered")
                or not access.execution_allowed(db, state, identity, part["project"], **link._scope(state, part, write=True))
                or link._pin(db, state, link._member(state, identity), part) != plan["pins"][side]):
            return False
    return True


def offer(db, state, pair):
    if not pair.get("accepted") or not link._idle(state, pair):
        return
    registration = _registration(db, pair["collector"])
    if not registration:
        return
    cases = link._collector(db, state, pair)["cases"]
    if not all(len(c["expected"]) == 2 for c in cases):
        return
    plans = _plans(state, pair)
    if all(plans.values()):
        return dict(adapter=registration, plans=plans, phase="available", owners={}, pins={}, trials=[])


def project(db, state, actor, pair, side, dual, status, actions):
    plan = pair.get("automation") or (status == "active" and offer(db, state, pair))
    if not plan:
        return None
    visible = SIDES if dual else (side,)
    phase = "stale" if status == "stale" else plan["phase"]
    reason = plan.get("reason", "")
    if phase not in {"stale", "passed"} and any(
            (state["runs"][pair[s]["run"]].get("workflow") or {}).get("status") == "blocked" for s in SIDES):
        phase, reason = "blocked", "项目内交付已阻塞，请排查执行与检查回执"
    if phase == "passed" and status != "passed":
        phase, reason = "stale", "正式核验依据发生变化，请重新核对"
    if (dual and status == "active" and phase in ("available", "authorizing")
            and actor.role == "owner" and side not in plan["owners"] and link._can_test(state, actor, pair)):
        actions.append(link.AUTOMATE)
    return dict(phase=phase if dual or phase == "stale" else "limited",
                plans={s:deepcopy(plan["plans"][s]) for s in visible},
                approved={s:s in plan["owners"] for s in visible},
                repair_side=plan.get("repair_side","") if dual else "",
                reason=reason if dual else "",
                trials=[dict(deepcopy(t["result"]), groups=t["groups"]) for t in plan["trials"]] if dual else [])


def approve(platform, db, state, actor, pair, side):
    from .platform import authorize_action
    owner = maintenance.check_actor(db, actor, owner=True, registered=True)
    plan = pair.get("automation") or offer(db, state, pair)
    if not plan or not platform.project_coordinator.available(pair, plan):
        raise PlatformError("本机未就绪，不能启动自动计划", 409)
    part = pair[side]
    plan["pins"][side] = link._pin(db, state, owner, part)
    plan["owners"][side] = link._authority(db, state, owner, part)
    plan["phase"] = "authorizing"
    pair["automation"] = plan
    if not link._valid(db, state, pair):
        raise PlatformError("自动计划授权或版本已失效", 403)
    if len(plan["owners"]) != len(SIDES):
        return
    # Both startups and both initiator snapshots belong to one transaction.
    for s in SIDES:
        signer = maintenance.check_actor(db, link._member(state, plan["owners"][s]), owner=True, registered=True)
        items = plan["plans"][s]
        files = [((item["repo"]+":") if len(items)>1 else "")+path for item in items for path in item["paths"]]
        key = pair[s]["run"]
        run = platform.tracked.find(state, key)
        payload = dict(run=key, development_model=QWEN_ID, source_paths="\n".join(files), deploy_to_test=False)
        authorize_action(state, signer, "start_workflow", payload)
        rule_code.guard_delivery(db, state, run)
        with platform.tracked.validation_slot(state["workspace"], key) as slot:
            if slot is None:
                raise PlatformError("当前交付正在核验，暂时无法启动自动计划", 409)
            platform._start_workflow(db, state, signer, run, payload)
    plan.update(phase="running", started=now())


def _adapter(entry):
    """Load a self-contained, operator-installed script once. The browser supplies no path or command."""
    fields = {"workspace", "source_project", "target_project", "script", "sha256"}
    if (not isinstance(entry, dict) or set(entry) != fields
            or not all(isinstance(v, str) for v in entry.values())):
        raise ValueError("自动采集器配置字段无效")
    return script_runner(entry["script"], entry["sha256"])


def script_runner(script_path, expected):
    """Freeze reviewed local code for either a pair or an entire network."""
    if not isinstance(script_path, str) or not isinstance(expected, str):
        raise ValueError("采集器路径和摘要无效")
    path = Path(script_path)
    if not path.is_absolute() or path.suffix != ".py" or path.is_symlink() or not path.is_file():
        raise ValueError("请指定受信本机采集器的绝对路径")
    with path.open("rb") as stream:
        script = stream.read(64001)
    if not script or len(script) > 64000 or sha256(script).hexdigest() != expected:
        raise ValueError("采集器文件与已审摘要不匹配")

    def measure(ticket):
        with TemporaryDirectory() as folder:
            frozen = Path(folder)/"measure.py"
            frozen.write_bytes(script)
            with (Path(folder)/"results").open("w+b") as output:
                subprocess.run([sys.executable, "-I", "-B", str(frozen)], cwd=folder,
                               input=project_probe._json(ticket).encode(), stdout=output,
                               stderr=subprocess.DEVNULL, timeout=120, check=True,
                               env={"HOME":folder,"PATH":"/usr/bin:/bin","LANG":"en_US.UTF-8"})
                output.seek(0)
                raw = output.read(128001)
                if len(raw) > 128000:
                    raise ValueError("实测响应过大")
                return json.loads(raw.decode("utf-8"), object_pairs_hook=project_probe._unique)
    return measure


class Coordinator:
    def __init__(self, platform):
        from .project_network import Network
        self.network = Network(platform)
        self.store = platform.store
        self.runners = {}

    def configure(self, setting):
        """Reconcile the supervisor's allowlist atomically. Removal invalidates running plans."""
        entries = json.loads(setting, object_pairs_hook=project_probe._unique)
        if not isinstance(entries, list) or len(entries) > 100:
            raise ValueError("请配置最多 100 对项目")
        runners = {}
        with self.store.transaction() as db:
            if not entries and not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_auto_sources'").fetchone():
                return
            db.execute("CREATE TABLE IF NOT EXISTS project_auto_sources(collector TEXT PRIMARY KEY,adapter TEXT NOT NULL)")
            for entry in entries:
                runner = _adapter(entry)
                workspace = entry["workspace"]
                binding = project_probe.source(db, workspace, entry["source_project"], entry["target_project"])
                if not binding or binding["id"] in runners:
                    raise ValueError("请核对跨项目采集计划与绑定方向")
                key = binding["id"]
                old = _registration(db, key) or ""
                prefix = entry["sha256"]+"."
                revision = old if old.startswith(prefix) else prefix+token_hex(16)
                runners[key] = (revision, workspace, runner)
            db.execute("DELETE FROM project_auto_sources")
            db.executemany("INSERT INTO project_auto_sources VALUES(?,?)",
                           [(key,entry[0]) for key,entry in runners.items()])
        self.runners = runners

    def register(self, workspace, source_project, target_project, runner):
        """Trusted application startup, never an API parameter. Rebinding invalidates previous approvals."""
        if not callable(runner):
            raise ValueError("需要本机测试适配器")
        adapter = token_hex(32)
        with self.store.transaction() as db:
            binding = project_probe.source(db, workspace, source_project, target_project)
            if not binding:
                raise ValueError("请先配置有方向的跨项目采集计划")
            db.execute("CREATE TABLE IF NOT EXISTS project_auto_sources(collector TEXT PRIMARY KEY,adapter TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO project_auto_sources VALUES(?,?)", (binding["id"], adapter))
        self.runners[binding["id"]] = (adapter, workspace, runner)

    def available(self, pair, plan):
        entry = self.runners.get(pair["collector"])
        return entry and entry[0] == plan["adapter"]

    def _claim(self, client_id=None):
        for workspace in {r[1] for r in self.runners.values()}:
            # Read outside the writer slot. Idle dispatch cycles should not compete
            # with the transactions that publish actual Git and review evidence.
            with self.store.transaction(write=False) as db:
                state = self.store.load(db, workspace) or {}
                pending = [p["id"] for p in state.get(link.LEDGER, {}).values()
                           if _eligible(p) and self.available(p, p["automation"]) and _potential(state, p)]
            for key in pending:
                with self.store.transaction() as db:
                    if client_id and dispatch_maintenance.paused(db, client_id):
                        return
                    state = self.store.load(db, workspace)
                    pair = state.get(link.LEDGER, {}).get(key)
                    if not pair or not _eligible(pair) or not self.available(pair, pair["automation"]):
                        continue
                    auto = pair["automation"]
                    material = _material(db, state, pair)
                    if not material:
                        continue
                    if auto.get("lease"):
                        if auto.get("recovered"):
                            _block(auto, "采集进程两次未按时返回，请检查服务状态")
                            auto.pop("lease")
                            auto.pop("until")
                            self.store.save(db, workspace, state)
                            continue
                        auto["recovered"] = True
                    binding = link._collector(db, state, pair)
                    ticket = project_probe.challenge(binding, workspace, material)
                    auto.update(phase="verifying" if auto["trials"] and auto["trials"][-1]["result"]["passed"]
                                else "probing", lease=token_hex(16), until=time()+LEASE)
                    self.store.save(db, workspace, state)
                    return workspace, key, auto["lease"], ticket, self.runners[binding["id"]][2]

    def tick(self, *, client_id=None):
        if self.network.tick(client_id=client_id):
            return True
        if not self.runners or not (job := self._claim(client_id)):
            return False
        workspace, key, lease, ticket, runner = job
        try:
            results = runner(deepcopy(ticket))
        except Exception:
            # Adapter diagnostics may contain credentials or arbitrary upstream text.
            results = None
        with self.store.transaction() as db:
            state = self.store.load(db, workspace) or {}
            pair = state.get(link.LEDGER, {}).get(key)
            auto = (pair or {}).get("automation", {})
            if auto.get("lease") != lease or auto["until"] <= time():
                return True
            final = auto["phase"] == "verifying"
            auto.pop("lease")
            auto.pop("until")
            auto.pop("recovered", None)
            material = _material(db, state, pair)
            binding = link._collector(db, state, pair)
            if not material or not self.available(pair, auto):
                _block(auto, "联调期间授权、复核或提交发生变化，结果已丢弃")
            else:
                try:
                    record = project_probe.archive_automatic(db, binding, material, ticket, results)
                except (PlatformError, TypeError, ValueError, OverflowError):
                    _block(auto, "实测缺失、过期或与提交不符，请检查本机采集器和授权")
                else:
                    _advance(db, state, pair, binding, ticket, record, final)
            title = {"repairing":"跨服务预验失败，已退回责任项目", "review":"预验通过，等待研发和测试复核",
                     "passed":"自动组合核验通过"}.get(auto["phase"],"自动联调暂停，需复核")
            for s in SIDES:
                part = pair[s]
                activity(state, title, part["requirement"], part["run"], actor=link._member(state, auto["owners"][s]))
            self.store.save(db, workspace, state)
        return True


def _eligible(pair):
    a = pair.get("automation", {})
    return (not pair.get("cancelled") and a.get("phase") in ("running","probing","repairing","review","verifying")
            and a.get("until",0) <= time())


def _potential(state, pair):
    return all((state["runs"].get(pair[s]["run"],{}).get("workflow") or {}).get("status") == "completed"
               for s in SIDES)


def _groups(material):
    return {s:material[s]["group"] for s in SIDES}


def _material(db, state, pair):
    auto = pair["automation"]
    if (not _potential(state, pair) or not link._valid(db, state, pair)
            or set(auto["owners"]) != set(SIDES) or not pair.get("accepted")):
        return
    if auto["phase"] in ("review", "verifying"):
        return link._material(db, state, pair)

    parts, proofs = {}, []
    for s in SIDES:
        part = pair[s]
        run = state["runs"][part["run"]]
        proof = rule_code._proof(state, run)
        if (not proof or run["status"] != "tracked_verified" or run.get("validation_error")
                or not release_evidence.eligible(run) or not business_gates.valid_policy(state, run)
                or not quality_gates.deployment_passed(run)
                or manual_completion._failed_check(state, run, {"id":proof["group"],"commits":proof["commits"]})):
            return
        parts[s] = dict(project=part["project"], run=part["run"], group=proof["group"],
                        commits={c["repo"]:c["commit"] for c in proof["commits"]}, criteria=part["criteria"])
        proofs.append(proof)
    if auto["trials"]:
        # Only one attributed project may move after a failed trial.
        last, = auto["trials"]
        if last["result"]["passed"] or [s for s in SIDES if last["groups"][s] != parts[s]["group"]] != [auto.get("repair_side")]:
            return
    scope = team_memory.digest(["trial",pair["epoch"],pair["seals"],pair["accepted"],auto["adapter"],
                                auto["owners"],auto["plans"],proofs,auto["trials"]])
    return dict(parts,scope=scope,attempt=len(auto["trials"])+1)


def final_ready(pair, parts):
    auto = pair.get("automation")
    if not auto:
        return True
    trials = auto["trials"]
    return bool(auto["phase"] in ("review","verifying","passed","blocked") and trials
                and trials[-1]["result"]["passed"] and trials[-1]["groups"] == _groups(parts)
                and all(t["digest"] == team_memory.digest([t["groups"],t["result"]]) for t in trials))


def _block(auto, reason):
    auto.update(phase="blocked",reason=reason)


def _advance(db, state, pair, binding, ticket, result, final):
    auto = pair["automation"]
    groups = _groups(ticket)
    if final:
        result["groups"] = groups
        pair["receipts"].append(dict(result=result,scope=ticket["scope"],digest=team_memory.digest(result),
                                     authority=deepcopy(auto["owners"])))
        if result["passed"]:
            auto.update(phase="passed",finished=now())
            if side := auto.get("repair_side"):
                repair = state["runs"][pair[side]["run"]]["workflow"]["repairs"][-1]
                repair.update(status="passed",completed_at=now())
        else:
            _block(auto, "终审后跨服务结果不一致，请核对环境与新一轮修复范围")
        return
    auto["trials"].append(dict(groups=groups, result=result,digest=team_memory.digest([groups,result])))
    if result["passed"]:
        auto.update(phase="review")
        return
    if len(auto["trials"]) > 1:
        _block(auto, "自动返修已达一次，复验仍有差异，请人工复核")
        return
    mismatches = {(s,row[s+"_ac"]) for row in result["results"] for i,s in enumerate(SIDES)
                  if row["actual"][i] != row["expected"][i]}
    if len(mismatches) != 1:
        _block(auto, "无法唯一定位责任项目或条款，请人工核对")
        return
    side, ac = mismatches.pop()
    plan = auto["plans"][side]
    if len(plan) != 1 or len(plan[0]["paths"]) != 1:
        _block(auto, "涉及多个仓库或文件，不能自动确定修改范围")
        return
    i = SIDES.index(side)
    examples = [dict(inputs=row["inputs"],expected=row["expected"][i],actual=row["actual"][i])
                for row in result["results"] if row[side+"_ac"] == ac]
    run = state["runs"][pair[side]["run"]]
    group = manual_completion._registered_group(state,run)
    failure = dict(failure_kind="project_rpc", suite="project-rpc/v1", group=group["id"], commits=group["commits"],
                   digest=result["digest"], repo=plan[0]["repo"], path=plan[0]["paths"][0],
                   criterion=ac, examples=examples, returncode=1, script_sha256=team_memory.digest(binding["cases"]))
    from . import project_patch
    try:
        project_patch.queue(db,state,run,failure)
    except PlatformError:
        _block(auto, "无法在原授权内安全返修，请复核失败项与代码范围")
        return
    auto.update(phase="repairing",repair_side=side)
