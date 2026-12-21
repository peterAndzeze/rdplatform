"""Local Qwen four-project rehearsal. Use only an isolated, authorized lab.

Run python3 -B -m tests.network_live. Projects, identities and sign-offs
are disposable. Submitted commits, local model calls and RPCs are real.
"""
from collections import Counter
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from threading import Barrier
from time import monotonic

from rdplatform import access, maintenance, manual_completion, models, model_transport
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests import project_autofix_live as prior, project_repair_live as pair
from tests.decision_graph_live import OWNER, ROLES
from tests.delivery_timing import measure
from tests.workspace_cleanup import cleanup_workspace

REPOS = ("orders", "stock", "settlement", "reminders")
PROJECTS = ("门店订单", "库存履约", "退款结算", "门店售后提醒")
TITLES = ("门店订单部分取消", "部分取消释放库存", "门店退款复核", "退款截止提醒")
REQUIRES = ((), (0,), (0,), (1, 2))
AC = ("AC-04", "AC-11", "AC-31", "AC-21")
PARAMETERS = ["days", "limit", "cancelled", "unit", "total"]
CLASSES = ("Orders", "Stock", "Settlement", "Reminders")
FILES = tuple(name+".java" for name in CLASSES)
VALUE = "ReminderValue.java"
HEAD = """final class %s {
    public static int cancel() {
        return refundDays();
    }
    static int refundDays() {
        return 5;
    }
"""
METHODS = ("""    static boolean eligible(int days, int cancelled, int total) {
        return days >= 0 && days <= refundDays() && cancelled > 0 && cancelled <= total;
    }
""", """    static int release(int days, boolean accepted, int cancelled) {
        return accepted && days <= refundDays() ? cancelled : 0;
    }
""", """    static int amount(int days, boolean accepted, int cancelled, int unit) {
        return accepted && days <= refundDays() ? Math.multiplyExact(cancelled, unit) : 0;
    }
""", """    static boolean validAt(int days, int limit, int cancelled) {
        return days >= 0 && days < limit && cancelled > 0;
    }
""")
VALUE_SOURCE = """final class ReminderValue {
    static int value(int unit, int total, int cancelled) {
        return unit * total;
    }
}
"""
SOURCE = [{file:(HEAD % name)+method+"}\n"} for name, method, file in zip(CLASSES, METHODS, FILES)]
SOURCE[-1][VALUE] = VALUE_SOURCE
CANDIDATE = [{k:v.replace("return 5;", "return 3;") for k,v in row.items()} for row in SOURCE]
FIXED = {FILES[-1]:CANDIDATE[-1][FILES[-1]].replace("days < limit", "days <= limit"),
         VALUE:VALUE_SOURCE.replace("unit * total", "unit * cancelled")}
EXPECT = ("取消件数须为正且不大于总件数，截止日当天仍可办理。",
          "仅在订单同意部分取消时释放本次取消数量。重复请求不得二次返还。",
          "订单同意后按单价和本次取消数量退款，重复提交只退一次。",
          "核对库存和结算后，截止日当天仍可提醒，取消件数为零不提醒。试算金额按本次取消数量计，未发出提醒也可试算。")
# Frozen acceptance examples. Columns are independent of the Java implementations.
CASES = [dict(id=key, inputs=[day, 3, n, unit, total], expected=[[ok], [stock], [refund], [notify, quote]])
         for key, day, n, unit, total, ok, stock, refund, notify, quote in (
             ("partial", 2, 3, 120, 5, 1, 3, 360, 1, 360),
             ("deadline", 3, 2, 200, 2, 1, 2, 400, 1, 400),
             ("both", 3, 2, 110, 6, 1, 2, 220, 1, 220),
             ("expired", 4, 2, 125, 2, 0, 0, 0, 0, 250),
             ("old", 5, 1, 100, 3, 0, 0, 0, 0, 100),
             ("negative", -1, 2, 85, 2, 0, 0, 0, 0, 170),
             ("zero", 0, 0, 150, 3, 0, 0, 0, 0, 0),
             ("free", 1, 1, 0, 4, 1, 1, 0, 1, 0),
             ("full", 0, 4, 55, 4, 1, 4, 220, 1, 220),
         )]
OWNERS = [OWNER]+[Actor(f"模拟负责人{i}", "lab", "owner", f"network-owner-{i}") for i in (1, 2, 3)]
EDITORS = [Actor(f"模拟需求{i}", "lab", "editor", f"network-editor-{i}") for i in range(4)]
TESTERS = [Actor(f"模拟测试{i}", "lab", "editor", f"network-qa-{i}") for i in range(4)]


@dataclass(frozen=True)
class Scenario:
    sources: list
    candidates: list
    fixes: dict
    cases: list
    expect: tuple
    old: int
    days: int
    errors: set
    driver: str
    repair_mode: str = "candidate"


V6 = Scenario(SOURCE,CANDIDATE,{3:FIXED},CASES,EXPECT,5,3,
              {"partial","deadline","both","old","zero"},"NetworkOrders")


def _repository(path, i, scenario):
    path.mkdir()
    GitWorkspace.git(path, "init", "--initial-branch=main", "--template=")
    for name, body in scenario.sources[i].items():
        (path/name).write_text(body, encoding="utf-8")
    # Only exact rehearsed source trees may reach the Java compiler. Contract
    # checks below use runtime values from the actual Git objects.
    hashes = [{k: sha256(v.encode()).hexdigest() for k, v in scenario.candidates[i].items()}]
    if i in scenario.fixes:
        approved = scenario.fixes[i]
        if scenario.repair_mode == "source":
            assert set(approved) == set(scenario.candidates[i])
            hashes.append(approved)
        else:
            hashes.append({k: sha256(v.encode()).hexdigest() for k, v in approved.items()})
    check = ("from pathlib import Path\nimport hashlib\n"
             "actual = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path('.').glob('*.java')}\n"
             f"assert actual in {hashes!r}\n")
    (path/"check.py").write_text(check, encoding="utf-8")
    GitWorkspace.git(path, "add", ".")
    GitWorkspace.git(path, "commit", "-m", f"{scenario.old}-day refund baseline")
    return RepoBinding(path, (sys.executable, "-B", "check.py"))


def _text(i, days, scenario=V6):
    return f"# 业务规则\nBR-01 退款时限为{days}天。\n# 验收标准\n- {AC[i]} 按 BR-01 核对{TITLES[i]}。{scenario.expect[i]}"


def _setup(root, scenario=V6):
    bindings = {("lab", repo):_repository(root/repo, i, scenario) for i,repo in enumerate(REPOS)}
    app = Platform(root/"state", bindings)
    maintenance.register_bootstrap(app.store, (*OWNERS, *EDITORS, *TESTERS))
    product = app.apply(OWNER, "register_product", dict(name="门店履约", purpose="门店售后与取消", projects=[]))
    projects, history = [], []
    for i,repo in enumerate(REPOS):
        owner = OWNERS[i]
        pid = app.apply(owner, "create_project", dict(name=PROJECTS[i], mode="existing", repos=repo,
                        product=product["id"]))["id"]
        projects.append(pid)
        for editor in (EDITORS[i], TESTERS[i]):
            app.apply(owner, "set_access_grant", dict(project=pid, kind="member", subject=editor.identity,
                      repos=[repo], write_repos=[repo] if editor == EDITORS[i] else [],
                      environments={"test":["read", "test"]}))
        for worker in app.apply(owner, "configure_employees", {}):
            role = worker["role"]
            perms = {"测试":["read", "test"], "研发":["read"], "业务系统开发":["read"]}.get(role)
            app.apply(owner, "set_access_grant", dict(project=pid, kind="employee",
                      subject=access.employee_id(worker), repos=[repo],
                      write_repos=[repo] if role == "业务系统开发" else [],
                      environments={"test":perms} if perms else {}))
        versions = ((30, 21, 14, 7, 5), (5,), (5,), (14, 7, 5))[i]
        if versions[-1] != scenario.old:
            versions += (scenario.old,)
        row = app.apply(EDITORS[i], "create_requirement", dict(project=pid, title=TITLES[i], source=_text(i, versions[0], scenario)))
        old = dict(requirement=row["id"], version=1)
        app.apply(EDITORS[i], "confirm", old)
        for days in versions[1:]:
            old = pair._advance(app, EDITORS[i], old, _text(i, days, scenario))
        history.append(old)
    return app, product["id"], projects, history


def _review(app, i, ref, roles, drafts, scenario):
    final = len(drafts) == 4
    notes = dict(questions="核对取消资格、数量与截止日期。", rules=f"BR-01 退款时限为{scenario.days}天。",
                 decisions=scenario.expect[i], compatibility="保留既有调用接口，按已审时限调整。",
                 risks="需复验截止时点、金额、重复请求和跨项目调用。",
                 commits="待提交后核验。", checks="等待测试复核。")
    for role in roles:
        actor = {"engineering":OWNERS[i], "qa":TESTERS[i]}.get(role, EDITORS[i])
        stage = app.apply(actor, "preview_team_outputs", ref)["stages"][ROLES.index(role)]
        assert stage["role"] == role and stage["can_share"], stage["blocked"]
        if not final:
            draft = app.apply(actor, "draft_team_output", dict(**ref, token=stage["token"], role=role))
            assert draft["model"] == models.QWEN_ID and draft["token"] == stage["token"]
            drafts[role] = draft["fields"]
        fields = dict(stage["suggestions"] if final else drafts[role])
        for k in fields:
            if k in ("commits", "checks"):
                fields[k] = stage["suggestions"][k] or notes[k]
            elif k in notes:
                fields[k] = notes[k]
            else:
                assert fields[k] == stage["suggestions"][k] and fields[k]
        board = app.apply(actor, "save_team_output", dict(**ref, role=role, token=stage["token"],
                          expected_revision=stage["revision"], status="shared", fields=fields, reviewed=True))
        assert board["stages"][ROLES.index(role)]["history"][-1]["reviewed"]


def _prepare(app, i, old, drafts, scenario=V6):
    ref = pair._advance(app, EDITORS[i], old, _text(i, scenario.days, scenario))
    _review(app, i, ref, ROLES[:2], drafts, scenario)
    sheet = app.apply(EDITORS[i], "preview_requirement_design", ref)
    for item in sheet["items"]:
        sheet = app.apply(EDITORS[i], "review_requirement_item", dict(**ref, expected_revision=sheet["revision"],
                          item=item["id"], decision="adopted", repos=[REPOS[i]],
                          catalog_sha256=sheet.get("catalog", {}).get("sha256")))
    draft = app.apply(EDITORS[i], "save_requirement_design", dict(**ref, expected_revision=sheet["revision"],
                      dependencies="", compatibility="保留原有接口", release="沿用外部流水线"))
    plan = app.apply(OWNERS[i], "approve_requirement_design", dict(**ref, expected_revision=draft["revision"],
                     plan_sha256=draft["plan"]["sha256"]))["plan"]
    assert plan["status"] == "approved" and [t["repo"] for t in plan["tasks"]] == [REPOS[i]]
    run = app.apply(OWNERS[i], "start_delivery", dict(**ref, design_sha256=plan["sha256"]))
    info = app.apply(EDITORS[i], "preview_team_outputs", ref)["implementation"]
    audit = app.apply(EDITORS[i], "audit_rule_code", dict(**ref, token=info["token"]))["implementation"]
    assert audit["status"] == "repair", audit
    row, = audit["findings"]
    assert (row["kind"], row["repo"], row["method"], row["line"]) == ("refund", REPOS[i], CLASSES[i]+".refundDays", 6)
    assert (row["actual"], row["expected"]) == (str(scenario.old), str(scenario.days))
    _review(app, i, ref, ROLES[2:], drafts, scenario)
    return ref, plan, run["key"]


SIGN = "authorize_project_network"
APPROVE = "approve_network_skill"
ROLLBACK = "rollback_network_skill"


class _Board:
    def __init__(self, app, refs, projects, runs, scenario=V6):
        self.scenario = scenario
        self.app, self.refs, self.projects, self.runs = app, refs, projects, runs
        self.views, self.workspaces, self.actions, self.denied = {}, {}, [], {}
        self.starts, self.races = [], []

    def capture(self, i, stage, actor=None, result=None):
        actor = actor or OWNERS[i]
        key = REPOS[i]+"_"+stage
        info = result or self.app.apply(actor, "preview_team_outputs", self.refs[i])
        view = self.app.view(actor)
        self.views[key], self.workspaces[key] = info, view
        row, = info["networks"]
        if actor.role != "owner":
            assert row["limited"] and not (row["actions"] or row["trials"] or row["receipts"] or row["skill"])
            own, = row["nodes"]
            assert not own["requires"] and own["project"] == self.projects[i]
            assert all(r["requirement"] not in str((info,view)) for j,r in enumerate(self.refs) if i!=j)
        return row

    def row(self, key):
        row, = self.views[key]["networks"]
        return row

    def form(self, key):
        row = self.row(key)
        return dict(**self.refs[self.projects.index(row["side"])], id=row["id"], token=row["token"])

    def send(self, i, action, stage, after):
        key = REPOS[i]+"_"+stage
        row = self.row(key)
        assert action in row["actions"], (key, action, row["actions"], row["reason"])
        form = self.form(key)
        result = self.app.apply(OWNERS[i], action, form)
        self.actions.append(dict(action=action, before=key, after=REPOS[i]+"_"+after, payload=form))
        return self.capture(i, after, result=result)

    def deny(self, label, actor, action, form):
        assert label not in self.denied
        try:
            self.app.apply(actor, action, form)
        except PlatformError as exc:
            assert exc.status in (400,403,404,409), exc
            self.denied[label] = dict(status=exc.status, reason=str(exc))
            return
        raise AssertionError(f"{label} unexpectedly succeeded")

    def start(self, i):
        return dict(run=self.runs[i], development_model=models.QWEN_ID, source_paths="\n".join(sorted(self.scenario.sources[i])))

    def authorize(self):
        row = self.capture(0,"ready")
        assert row["phase"] == "available" and [n["level"] for n in row["nodes"]] == [1,2,2,3]
        self.capture(3,"limited",EDITORS[3])
        self.deny("unrelated", EDITORS[3], "preview_team_outputs", self.refs[0])
        self.deny("single_project", EDITORS[3], SIGN, self.form("reminders_limited"))
        self.deny("extra_path", OWNER, SIGN, dict(self.form("orders_ready"), paths=["Hidden.java"]))
        self.send(0,SIGN,"ready","pending")
        self.deny("old_form", OWNER, SIGN,self.form("orders_ready"))
        self.capture(1,"proxy",OWNER)
        self.deny("same_owner", OWNER,SIGN,self.form("stock_proxy"))
        for i in (1,2,3):
            self.capture(i,"pending")
            self.deny("not_authorized_"+REPOS[i],OWNERS[i],"start_workflow",self.start(i))
            assert not self.app.project_coordinator.network.tick()
            assert not any(self.app.view(OWNER)["runs"][key].get("workflow") for key in self.runs)
            self.send(i,SIGN,"pending","running" if i == 3 else "approved")
        assert self.capture(0,"running")["phase"] == "running"
        self.deny("manual_override",OWNERS[3],"start_workflow",self.start(3))
        self.deny("duplicate_signature",OWNERS[3],SIGN,self.form("reminders_pending"))

    def gate(self, phase, *, passed=False):
        state = self.app.view(OWNER)
        forms = []
        with self.app.store.transaction(write=False) as db:
            snapshot = self.app.store.load(db,"lab")
            for pid,key in zip(self.projects,self.runs,strict=True):
                run = snapshot["runs"][key]
                group = manual_completion._registered_group(snapshot,run)
                forms.append(manual_completion._form(db,snapshot,run,OWNER,pid,group))
        for repo,key,form in zip(REPOS,self.runs,forms,strict=True):
            completion = state["runs"][key]["completion"]
            assert not completion["current"]
            if passed:
                assert completion["confirmation"] == form, completion["reason"]
            else:
                assert not completion["confirmation"]
                self.deny(phase+"_"+repo,OWNER,"complete_delivery",form)
        return forms

    def develop(self):
        for _ in range(64):
            runs = self.app.view(OWNER)["runs"]
            status = [(runs[r].get("workflow") or {}).get("status") for r in self.runs]
            for i,current in enumerate(status):
                if current and REPOS[i] not in self.starts:
                    assert all(status[j]=="completed" for j in REQUIRES[i]), status
                    self.starts.append(REPOS[i])
            if status == ["completed"]*4:
                assert self.starts[0]=="orders" and self.starts[-1]=="reminders"
                return
            if "blocked" in status or not self.app.dispatch.tick():
                for i,key in enumerate(self.runs):
                    flow = runs[key].get("workflow")
                    if flow and flow["status"] != "completed":
                        print(REPOS[i],str(flow["stages"])[-1200:],file=sys.stderr)
                raise AssertionError((status,self.capture(0,"blocked")["reason"]))
        raise AssertionError("development queue never drained")

    def race(self, label, records):
        gate = Barrier(12, timeout=15)
        def tick(_):
            gate.wait()
            return self.app.project_coordinator.network.tick()

        before = len(records)
        with ThreadPoolExecutor(max_workers=12) as pool:
            attempts = list(pool.map(tick, range(12)))
        self.races.append(dict(phase=label,attempts=len(attempts),claims=sum(attempts),measurements=len(records)-before))
        assert sum(attempts)==1 and len(records)==before+1, self.races


def _observe(calls, revoke=None, scenario=V6, failed_job=None):
    def observe(model, body, reply):
        assert models.is_local(model) and model["runtime"] == "managed-qwen" and model["id"] == models.QWEN_ID
        operation = body["response_format"]["json_schema"]["name"]
        assert operation in {"source_edits","team_draft","rule_java"}
        if reply is None:
            text = body["messages"][-1]["content"]
            call = dict(operation=operation, model=model["id"], digest=sha256(text.encode()).hexdigest())
            if operation == "source_edits":
                data = json.loads(text)
                if "business_rule" in data:
                    # The diagnostic request omits Git identifiers. Bind it to the signed
                    # failed job independently, without injecting metadata into the prompt.
                    assert scenario.repair_mode == "source" and callable(failed_job)
                    assert set(data) == {"business_rule", "skill", "files"}
                    i, = (i for i in scenario.fixes if set(scenario.fixes[i]) == set(data["files"]))
                    job = failed_job(i)
                    assert job["repo"] == REPOS[i] and job["paths"] == sorted(data["files"])
                    assert job["parameters"] == PARAMETERS and job["criterion"] == AC[i]
                    assert job["skill"] == data["skill"]
                    assert job["business_rule"] == data["business_rule"] == f"按 BR-01 核对{TITLES[i]}。{scenario.expect[i]}"
                    assert body["max_tokens"] == 950 and body["temperature"] == 0
                    assert '"enum"' not in json.dumps(body["response_format"])
                    for j, peer in enumerate(scenario.sources):
                        if i != j:
                            assert AC[j] not in text and not any(k in text for k in peer)
                    for path, target in data["files"].items():
                        assert target["method"] in scenario.candidates[i][path]
                        assert not {"choices", "scorecard", "alternatives", "proposal"} & target.keys()
                    call.update(repo=REPOS[i], max_tokens=body["max_tokens"], failed_commit=job["commits"][0]["commit"],
                                files=job["paths"], examples=job["examples"], receipt=job["digest"], skill=job["skill"],
                                business_rule=data["business_rule"], diagnostics=data["files"])
                elif "failed_commit" in data:
                    assert scenario.repair_mode == "candidate"
                    i = REPOS.index(data["repository"])
                    assert i in scenario.fixes and data["files"] == scenario.candidates[i]
                    assert data["paths"] == sorted(scenario.fixes[i]) and data["criterion"] == AC[i]
                    for j, peer in enumerate(scenario.sources):
                        if i != j:
                            assert AC[j] not in text and not any(k in text for k in peer)
                    call.update(repo=REPOS[i],max_tokens=body["max_tokens"], failed_commit=data["failed_commit"], files=data["paths"],
                                examples=data["examples"], receipt=data["receipt_sha256"], skill=data["skill"])
                else:
                    row, = data["requirement"]["rule_repairs"]
                    i = REPOS.index(row["repo"])
                    assert row["commit"] == data["git_baseline"] and set(data["files"]) == set(scenario.sources[i])
                    assert row["path"] == FILES[i] and not data["requirement"].get("checked_dependencies")
                    call.update(repo=REPOS[i], files=list(data["files"]), base=row["commit"])
            if operation == "team_draft":
                data = json.loads(text)
                call.update(role=data["role"], requirement=data["requirement"])
            calls.append(call)
            return
        call = calls[-1]
        assert call["operation"]==operation and reply["usage"]["total_tokens"]>0
        if "business_rule" in call:
            response = json.loads(reply["choices"][0]["message"]["content"])
            assert isinstance(response, dict) and sorted(response) == call["files"]
            for change in response.values():
                assert isinstance(change, dict) and set(change) == {"method", "body"}
                assert all(isinstance(v, str) and v.strip() for v in change.values())
            call["source_response"] = response
        call.update(request=reply["id"],tokens=reply["usage"]["total_tokens"])
        print(operation,call.get("repo",call.get("role","")),call["tokens"],file=sys.stderr,flush=True)
        if "failed_commit" in call and revoke:
            revoke()
    return model_transport.observe_chat(observe)


def _finish(board, i, drafts, record):
    app,ref = board.app, board.refs[i]
    run = app.view(OWNERS[i])["runs"][board.runs[i]]
    check, = run["validation"]
    commit = record["ticket"]["nodes"][i]["commits"][REPOS[i]]
    assert check["passed"] and check["returncode"] == 0 and check["commit"] == commit
    info = app.apply(TESTERS[i],"preview_team_outputs",ref)["implementation"]
    assert info["can_retest"], info["blocked"]
    result = app.apply(TESTERS[i],"retest_rule_code",dict(**ref, token=info["token"]))["implementation"]
    assert result["status"] == "verified"
    point, = result["corrections"]
    assert point["commit"] == commit and point["actual"] == str(board.scenario.days)
    _review(app,i,ref,ROLES[2:],drafts,board.scenario)


def _commits(root):
    result = {}
    for repo in REPOS:
        rows = GitWorkspace.git(root/repo, "cat-file", "--batch-all-objects", "--batch-check",
                                local_only=True).stdout.splitlines()
        result[repo] = sorted(line.split()[0] for line in rows if line.split()[1] == "commit")
    return result


def _interrupt(board, root, records, calls, grant):
    before = _commits(root)
    for _ in range(8):
        if not board.app.dispatch.tick():
            break
    assert board.capture(0,"revoked")["phase"] == "stale"
    repo = REPOS[board.projects.index(grant["project"])]
    board.app.apply(OWNER,"set_access_grant",dict(**grant,repos=[repo],write_repos=[repo],
                    environments={"test":["read"]}))
    for _ in range(8):
        if not board.app.dispatch.tick():
            break
    after = _commits(root)
    assert before == after and len(records) == 1 and len([c for c in calls if "failed_commit" in c])==1
    for i,repo in enumerate(REPOS):
        row = board.capture(i,"regranted")
        assert row["phase"]=="stale" and not row["receipts"] and not row["actions"]
        board.deny("regranted_start_"+repo,OWNERS[i],"start_workflow",board.start(i))
    board.gate("regranted")
    return dict(before=before,after=after)


def _assert_receipts(root, plans, records, scenario):
    assert len(records)==3
    first, second, formal = records
    assert [r["ticket"]["phase"] for r in records] == ["trial","trial","formal"]
    assert len({r["ticket"]["nonce"] for r in records})==3
    assert len({v["trace"] for r in records for v in r["values"]}) == 3*len(scenario.cases)
    assert second["ticket"]["nodes"] == formal["ticket"]["nodes"]
    diffs = {}
    for i,(before,after) in enumerate(zip(first["ticket"]["nodes"], second["ticket"]["nodes"],strict=True)):
        repo = REPOS[i]
        old,new = before["commits"][repo], after["commits"][repo]
        assert (old != new) == (before["group"] != after["group"]) == (i in scenario.fixes)
        base = plans[i]["tasks"][0]["baseline"]
        def changed(left,right):
            return GitWorkspace.git(root/repo,"diff","--name-only",left,right,local_only=True).stdout.splitlines()
        assert changed(base,old) == [FILES[i]]
        diffs[repo] = changed(old,new)
        assert diffs[repo] == sorted(scenario.fixes.get(i,{}))
    return diffs


def _execute(board, root, drafts, plans, calls, records, mark, revoke):
    scenario = board.scenario
    board.authorize()
    mark("authorization")
    board.develop()
    board.race("initial_trial",records)
    failed = board.capture(0,"failed")
    print("trial",failed["phase"],failed["reason"],file=sys.stderr)
    assert failed["phase"]=="repairing"
    if len(scenario.fixes)==1:
        assert failed["repair_project"]==board.projects[3]
    else:
        assert failed["repair_projects"]==[board.projects[i] for i in scenario.fixes]
        for i in scenario.fixes:
            board.capture(i,"failed")
    assert not failed["receipts"] and failed["skill"]["failures"]==1 and not failed["skill"]["successes"]
    first, = failed["trials"]
    assert {v["id"] for v in first["results"] if not v["passed"]}==scenario.errors
    board.capture(3,"failed")
    board.capture(3,"limited_failed",EDITORS[3])
    before = board.gate("failed")
    board.deny("unverified_skill",OWNER,APPROVE,board.form("orders_failed"))
    mark("initial_failure")
    if revoke:
        return _interrupt(board, root, records, calls, revoke)
    board.develop()
    board.race("repair_trial",records)
    retest = board.capture(0,"review")
    assert retest["phase"]=="review" and not retest["receipts"]
    assert retest["trials"][0] == first and retest["trials"][1]["passed"]
    patches = [c for c in calls if "failed_commit" in c]
    assert sorted(c["repo"] for c in patches)==sorted(REPOS[i] for i in scenario.fixes)
    for patch in patches:
        i = REPOS.index(patch["repo"])
        assert patch["receipt"]==first["digest"]
        assert patch["failed_commit"] == records[0]["ticket"]["nodes"][i]["commits"][REPOS[i]]
        assert patch["examples"] == [dict(inputs=v["inputs"],actual=v["actual"][i],expected=v["expected"][i])
                                     for v in first["results"]]
        board.capture(i,"review")
    assert not board.app.dispatch.tick()
    board.gate("review")
    board.capture(3,"review")
    mark("autofix_retest")
    for i in range(4):
        _finish(board,i,drafts[i],records[1])
        if i<3:
            assert not board.app.dispatch.tick() and len(records)==2
            if i==2:
                board.capture(0,"partial_review")
                board.gate("partial_review")
    board.capture(0,"verified")
    forms = board.gate("verified")
    mark("reviews")
    board.race("formal",records)
    done = board.capture(0,"passed")
    assert done["phase"]=="passed" and done["skill"]["status"]=="review"
    assert done["skill"]["successes"]==done["skill"]["failures"]==1
    final, = done["receipts"]
    assert final["passed"] and final["groups"]==retest["trials"][1]["groups"]
    assert final["digest"]!=retest["trials"][1]["digest"]
    board.capture(3,"passed")
    board.capture(3,"limited_passed",EDITORS[3])
    assert not board.app.dispatch.tick() and len(records)==3
    approved = board.gate("passed",passed=True)
    for i,repo in enumerate(REPOS):
        assert approved[i]!=before[i] and approved[i]!=forms[i]
        board.deny("old_"+repo,OWNER,"complete_delivery",before[i])
        board.deny("pretrial_"+repo,OWNER,"complete_delivery",forms[i])
    mark("formal_verification")
    return dict(diffs=_assert_receipts(root,plans,records,scenario))


def _skill(board, grant, *, reuse=None):
    board.deny("unauthorized_skill",EDITORS[3],APPROVE,board.form("reminders_limited_passed"))
    active = board.send(0,APPROVE,"passed","enabled")
    assert active["skill"]["status"]=="active"
    board.deny("stale_approval",OWNER,APPROVE,board.form("orders_passed"))
    if reuse:
        reuse(active["skill"])
        board.capture(0,"enabled")
    restored = board.send(0,ROLLBACK,"enabled","rolled_back")
    assert restored["skill"]["status"]=="rolled_back"
    board.deny("stale_rollback",OWNER,ROLLBACK,board.form("orders_enabled"))
    board.app.apply(OWNER,"revoke_access_grant",grant)
    assert board.capture(0,"revoked")["phase"]=="stale"
    board.gate("revoked")
    repo = REPOS[board.projects.index(grant["project"])]
    board.app.apply(OWNER,"set_access_grant",dict(**grant,repos=[repo],write_repos=[repo],
                    environments={"test":["read"]}))
    assert board.capture(0,"regranted")["phase"]=="stale"
    board.gate("regranted")


def _source_trees(scenario, calls):
    from rdplatform.source_repair import _sites, _validated_edit

    verified = {}
    for i, digests in scenario.fixes.items():
        row, = (c for c in calls if c.get("repo") == REPOS[i] and "source_response" in c)
        files = scenario.candidates[i]
        failure = dict(paths=row["files"], examples=row["examples"], parameters=PARAMETERS)
        sites = _sites(files, failure)
        tree = {}
        for path, site in sites.items():
            answer = row["source_response"][path]
            tree[path], _ = _validated_edit(files[path], site, answer, row["examples"])
        assert {k: sha256(v.encode()).hexdigest() for k, v in tree.items()} == digests
        verified[i] = tree
    return verified


def _round(root, app, product, projects, history, *, revoke=False, scenario=V6):
    from tests import network_rpc_live
    drafts,refs,plans,runs = [{} for _ in REPOS],[],[],[]
    calls,records,log,marks,phases = [],[],[],{},{}
    dev, = [w for w in app.apply(OWNER,"configure_employees",{}) if w["role"]=="业务系统开发"]
    grant = dict(project=projects[max(scenario.fixes)],kind="employee",subject=access.employee_id(dev))

    def runner(ticket):
        approved = scenario.fixes
        if scenario.repair_mode == "source":
            # The fixture only knows reviewed SHA-256 digests. Reconstruct each file
            # from the actual response, then compare to the independently read Git blob.
            approved = _source_trees(scenario, calls) if records else {}
        return network_rpc_live.measure(ticket,root,projects,records,repos=REPOS,sources=scenario.sources,
                                        initial=scenario.candidates,corrected=approved,
                                        frozen=scenario.cases,driver=scenario.driver)

    def drop():
        app.apply(OWNER,"revoke_access_grant",grant)

    start = monotonic()

    def mark(label):
        nonlocal start
        marks[label] = len(log)
        phases[label] = round((monotonic()-start)*1000,3)
        print(label,phases[label],file=sys.stderr,flush=True)
        start = monotonic()

    def failed_job(i):
        snapshot = board.workspaces["orders_failed"]["runs"][runs[i]]
        repair, = snapshot["workflow"]["repairs"]
        return repair["failure"]

    with (measure() as timing, prior._operations(app,log), _observe(calls,drop if revoke else None,scenario,failed_job)):
        for i,repo in enumerate(REPOS):
            ref,plan,key = _prepare(app,i,history[i],drafts[i],scenario)
            refs.append(ref)
            plans.append(plan)
            runs.append(key)
            mark(repo+"_review")
        nodes = [dict(**ref,project=projects[i],requires=[projects[k] for k in REQUIRES[i]],
                      criterion=AC[i],paths={REPOS[i]:sorted(scenario.sources[i])}) for i,ref in enumerate(refs)]
        assert scenario.repair_mode in {"candidate", "source"}
        options = {"repair_mode": "source"} if scenario.repair_mode == "source" else {}
        app.project_coordinator.network.register("lab",product,nodes,scenario.cases,runner,parameters=PARAMETERS,**options)
        board = _Board(app,refs,projects,runs,scenario)
        proof = _execute(board,root,drafts,plans,calls,records,mark,grant if revoke else None)
    data = dict(refs=refs,nodes=nodes,plans=plans,product=product,calls=calls,measurements=records,
                actions=board.actions,views=board.views,workspaces=board.workspaces,denied=board.denied,
                simulated_actions=log,phases=phases,action_counts=marks,timing=timing,races=board.races,
                starts=board.starts,simulated_controls=dict(reviewers=True,completion=False,production_release=False),
                **proof)
    if not revoke:
        counts = Counter(log)
        rounds = [board.workspaces["orders_passed"]["runs"][key]["workflow"]["round"] for key in runs]
        assert rounds == [1+int(i in scenario.fixes) for i in range(4)] and marks["autofix_retest"]==marks["initial_failure"]
        assert len(calls) == len({c["request"] for c in calls}) == 24+len(scenario.fixes)
        reviews = {k:counts[k] for k in ("confirm","save_team_output","review_requirement_item",
                                        "approve_requirement_design",SIGN)}
        data["metrics"] = dict(simulated_reviews=reviews, review_count=sum(reviews.values()), real_human_reviews=None,
                               rounds=rounds,repairs=sum(r-1 for r in rounds),interventions=len(log),
                               simulated_operations=dict(counts),model_calls=len(calls),first_pass=False,
                               model_tokens=sum(c["tokens"] for c in calls),
                               model_ms=round(sum(t for k,t in timing["stage_ms"].items() if k.startswith("model.")),3),
                               elapsed_ms=round(sum(phases.values()),3),
                               rpc_passes=[sum(v["actual"]==c["expected"] for v,c in zip(r["values"],scenario.cases,strict=True))
                                           for r in records])
        assert data["metrics"]["rpc_passes"] == [len(scenario.cases)-len(scenario.errors)]+[len(scenario.cases)]*2
    return data,board,grant


def deliver(root, *, revoke=False, scenario=V6):
    start = monotonic()
    app,product,projects,history = _setup(root,scenario)
    data,board,grant = _round(root,app,product,projects,history,revoke=revoke,scenario=scenario)
    if not revoke:
        _skill(board,grant)
    data["elapsed_ms"] = round((monotonic()-start)*1000,3)
    return data


def main(scenario):
    import argparse
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revoke",action="store_true")
    args = parser.parse_args()
    sandbox = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(Path(sandbox.name),revoke=args.revoke,scenario=scenario),ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)


if __name__=="__main__":
    main(V6)
