"""Standalone local Qwen rehearsal with a three-repository business line and a separate reminder project.

Run python3 -B -m tests.project_repair_live in a managed lab workspace. Identities
and approvals are simulated. Both workflows use disposable registered Git repos.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic

from rdplatform import access, maintenance, manual_completion, model_transport, models, project_probe
from rdplatform import project_repair as repair
from rdplatform.domain import Actor, PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.tracked import RepoBinding
from tests import java_graph_live as source, project_probe_live as probe
from tests.decision_graph_live import OWNER, EDITOR, QA, ROLES
from tests.delivery_timing import measure
from tests.workspace_cleanup import cleanup_workspace


SOURCE = """final class Reminders {
    public static int cancel() {
        return refundDays();
    }
    static int refundDays() {
        return 14;
    }
    static boolean validAt(int days) {
        return days >= 0 && days <= refundDays();
    }
}
"""
FIXED = SOURCE.replace("14;", "7;")
# The v3 exercise starts from a real inclusive-boundary defect. Changing
# only the number of days fixes the static rule, not the executed reminder.
NEXT_SOURCE = FIXED.replace("days <=", "days <")
NEXT_CANDIDATE = NEXT_SOURCE.replace("7;", "5;")
NEXT_FIXED = FIXED.replace("7;", "5;")
REPO = "reminders"
FILE = "Reminders.java"
BEFORE = """# 业务规则
BR-01 退款时限为14天。
# 验收标准
- AC-21 按 BR-01 订单第十四天仍可提醒，第十五天不再提醒。"""
AFTER = """# 业务规则
BR-01 退款时限为7天。
# 验收标准
- AC-21 按 BR-01 订单第七天仍可提醒，第八天不再提醒。"""
LEAD = Actor("模拟售后负责人", "lab", "editor", "after-sales-lead")
TESTER = Actor("模拟售后测试", "lab", "editor", "after-sales-qa")


def _repository(root, *, next_version=False):
    path = root / REPO
    path.mkdir()
    GitWorkspace.git(path, "init", "--initial-branch=main", "--template=")
    (path / FILE).write_text(NEXT_SOURCE if next_version else SOURCE, encoding="utf-8")
    snapshots = (NEXT_CANDIDATE, NEXT_FIXED) if next_version else (FIXED,)
    digests = tuple(sha256(item.encode()).hexdigest() for item in snapshots)
    # No arbitrary generated text may be compiled. The independent RPC collector
    # checks this same Git object against the fixture again before running javac.
    check = ("from pathlib import Path\nimport hashlib\n"
             f"assert hashlib.sha256(Path({FILE!r}).read_bytes()).hexdigest() in {digests!r}\n")
    (path / "check.py").write_text(check, encoding="utf-8")
    GitWorkspace.git(path, "add", ".")
    GitWorkspace.git(path, "commit", "-m", "Reminders v2" if next_version else "Reminders v1")
    return RepoBinding(path, (sys.executable, "-B", "check.py"))


APPROVER = Actor("模拟售后审批人", "lab", "owner", "after-sales-reviewer")
GRANT = dict(kind="member", subject=LEAD.identity, repos=[REPO], write_repos=[REPO],
             environments={"test": ["read", "test"]})


def _target(root, app, product, *, next_version=False):
    maintenance.register_bootstrap(app.store, (OWNER, EDITOR, QA, APPROVER, LEAD, TESTER))
    app.tracked.repos["lab", REPO] = _repository(root, next_version=next_version)
    project = app.apply(APPROVER, "create_project", dict(name="门店售后提醒", mode="existing",
                        repos=REPO, product=product))["id"]
    app.apply(APPROVER, "set_access_grant", dict(project=project, **GRANT))
    app.apply(APPROVER, "set_access_grant", dict(project=project, kind="member", subject=TESTER.identity,
              repos=[REPO], environments={"test": ["read", "test"]}))
    for employee in app.apply(APPROVER, "configure_employees", {}):
        role = employee["role"]
        rights = {"测试": ["read", "test"], "研发": ["read"], "业务系统开发": ["read"]}.get(role)
        app.apply(APPROVER, "set_access_grant", dict(project=project, kind="employee",
                  subject=access.employee_id(employee), repos=[REPO],
                  write_repos=[REPO] if role == "业务系统开发" else [],
                  environments={"test": rights} if rights else {}))
    row = app.apply(LEAD, "create_requirement", dict(project=project, title="退款截止提醒", source=BEFORE))
    old = dict(requirement=row["id"], version=1)
    assert app.apply(LEAD, "confirm", old)["source"] == BEFORE
    return project, old


def _advance(app, editor, old, text):
    current = dict(requirement=old["requirement"], version=old["version"]+1)
    app.apply(editor, "revise", dict(requirement=current["requirement"], source=text))
    assert app.apply(editor, "confirm", current)["source"] == text
    return current


def _target_review(app, target, roles, drafts, *, next_version=False):
    final = len(drafts) == 4
    notes = dict(questions="核对售后提醒的截止日期和负天数。", rules="BR-01 退款时限为7天。",
                 decisions="第七天仍可提醒，次日停止提醒。", compatibility="保持提醒判定接口，仅调整时限。",
                 risks="验证负天数、首日、截止日与超期。" if not final else "跨项目时钟仍需独立复核。",
                 commits="待验收提交。", checks="等待售后测试核对提交。")
    if next_version:
        notes.update(rules="BR-01 退款时限为5天。", decisions="第五天仍可提醒，次日停止提醒。",
                     risks="重点核对售后提醒截止日的漏发和超期的误发。")
    for role in roles:
        actor = TESTER if role == "qa" else APPROVER if role == "engineering" else LEAD
        stage = app.apply(actor, "preview_team_outputs", target)["stages"][ROLES.index(role)]
        assert stage["role"] == role and stage["can_share"], stage["blocked"]
        if not final:
            draft = app.apply(actor, "draft_team_output", dict(**target, token=stage["token"], role=role))
            assert draft["model"] == models.QWEN_ID and draft["token"] == stage["token"]
            drafts[role] = draft["fields"]
        # Review narrative separately from the system-supplied plan and signed receipts.
        fields = dict(stage["suggestions"] if final else drafts[role])
        for k in fields:
            if k in ("commits", "checks"):
                fields[k] = stage["suggestions"][k] or notes[k]
            elif k in notes:
                fields[k] = notes[k]
            else:
                assert fields[k] == stage["suggestions"][k] and fields[k]
        board = app.apply(actor, "save_team_output", dict(**target, role=role, token=stage["token"],
                          expected_revision=stage["revision"], status="shared", fields=fields, reviewed=True))
        assert board["stages"][ROLES.index(role)]["history"][-1]["reviewed"]


def _design_target(app, target):
    sheet = app.apply(LEAD, "preview_requirement_design", target)
    for item in sheet["items"]:
        sheet = app.apply(LEAD, "review_requirement_item", dict(**target, expected_revision=sheet["revision"],
                          item=item["id"], decision="adopted", repos=[REPO],
                          catalog_sha256=sheet.get("catalog", {}).get("sha256")))
    draft = app.apply(LEAD, "save_requirement_design", dict(**target, expected_revision=sheet["revision"],
                      dependencies="", compatibility="保留提醒判断接口", release="沿用外部流水线"))
    plan = app.apply(APPROVER, "approve_requirement_design", dict(**target, expected_revision=draft["revision"],
                     plan_sha256=draft["plan"]["sha256"]))["plan"]
    assert plan["status"] == "approved" and [t["repo"] for t in plan["tasks"]] == [REPO]
    assert any("AC-21" in row["text"] and row["kind"] == "scenario" for row in plan["clauses"])
    run = app.apply(APPROVER, "start_delivery", dict(**target, design_sha256=plan["sha256"]))
    return plan, dict(run=run["key"], development_model=models.QWEN_ID, source_paths=FILE)


def _prepare_target(app, old, drafts, *, next_version=False):
    text = AFTER.replace("7天", "5天").replace("第七", "第五").replace("第八", "第六") if next_version else AFTER
    target = _advance(app, LEAD, old, text)
    _target_review(app, target, ROLES[:2], drafts, next_version=next_version)
    plan, form = _design_target(app, target)
    info = app.apply(LEAD, "preview_team_outputs", target)["implementation"]
    audit = app.apply(LEAD, "audit_rule_code", dict(**target, token=info["token"]))["implementation"]
    assert audit["status"] == "repair", audit
    row, = audit["findings"]
    assert (row["kind"], row["repo"], row["method"], row["line"]) == ("refund", REPO, "Reminders.refundDays", 6)
    assert (row["actual"], row["expected"]) == (("7", "5") if next_version else ("14", "7"))
    _target_review(app, target, ROLES[2:], drafts, next_version=next_version)
    return target, plan, form


def _finish_target(app, target, form, drafts, *, next_version=False, inspect_fault=False):
    run = app.view(APPROVER)["runs"][form["run"]]
    flow = run["workflow"]
    assert flow["status"] == "completed", flow["stages"]
    result, = run["validation"]
    assert result["passed"] and result["repo"] == REPO and result["returncode"] == 0
    path = app.tracked._repository("lab", REPO).path
    text = GitWorkspace.git(path, "show", result["commit"] + ":" + FILE, binary=True).stdout.decode()
    if inspect_fault:
        assert next_version and text == NEXT_CANDIDATE
    else:
        assert text == (NEXT_FIXED if next_version else FIXED)
    info = app.apply(TESTER, "preview_team_outputs", target)["implementation"]
    assert info["can_retest"]
    board = app.apply(TESTER, "retest_rule_code", dict(**target, token=info["token"]))
    verified = board["implementation"]
    assert verified["status"] == "verified"
    point, = verified["corrections"]
    assert point["commit"] == result["commit"] and point["actual"] == ("5" if next_version else "7")
    _target_review(app, target, ROLES[2:], drafts, next_version=next_version)
    return run, verified


def _history(app, project):
    row = app.apply(EDITOR, "create_requirement", dict(project=project, title=source.TITLE, source=source.SCOPE))
    base = dict(requirement=row["id"], version=1)
    assert app.apply(EDITOR, "confirm", base)["source"] == source.SCOPE
    second = _advance(app, EDITOR, base, source.SCOPE + "，冲突时保留错误码。")
    return _advance(app, EDITOR, second, source.PREVIOUS)


def _prepare_source(app, old, peer, controls, drafts, *, next_version=False):
    text = source.CURRENT.replace("7天", "5天").replace("第七", "第五") if next_version else source.CURRENT
    current = _advance(app, EDITOR, old, text)
    linked = app.apply(OWNER, "preview_team_outputs", current)["impact"]["changes"]
    neighbor, = next(r["related"] for r in linked if r["key"] == "refund")
    assert neighbor["cross_project"] and neighbor["requirement"] == peer["requirement"]
    assert neighbor["criteria"] == ["AC-21"] and neighbor["version"] == peer["version"]
    source._share(app, current, ROLES[:2], drafts, next_version=next_version)
    plan, key = source._design(app, current)
    form = dict(run=key, dependencies=source.DEPS, development_model=models.QWEN_ID,
                source_paths="\n".join(f"{r}:{p}" for r,p in source.FILES.items()))
    info = app.apply(OWNER, "preview_team_outputs", current)["implementation"]
    baseline = source._collect(app, info["runtime"]["challenge"], controls["baseline"], next_version=next_version)
    assert baseline["commits"] == {t["repo"]:t["baseline"] for t in plan["tasks"]}
    disputed = app.apply(OWNER, "audit_rule_code", dict(**current, token=info["token"]))["implementation"]
    assert disputed["status"] == "disputed" and not disputed["findings"]
    expected = dict(source.EXPECTED, refund="5") if next_version else source.EXPECTED
    prior = dict(source.PRIOR, refund="7") if next_version else source.PRIOR
    assert {r["kind"]: r["actual"] for r in disputed["runtime"]["static"]} == expected
    assert {r["kind"]: r["actual"] for r in disputed["locations"]} == prior
    choice = dict(**current, token=disputed["token"], reason="按新规修复三仓实际运行路径。")
    result = app.apply(OWNER, "resolve_runtime_rule", choice)["implementation"]
    assert result["status"] == "repair" and len(result["findings"]) == 3
    source._share(app, current, ROLES[2:], drafts, next_version=next_version)
    return current, plan, form, baseline


def _finish_source(app, current, form, controls, drafts, *, next_version=False):
    run = app.view(OWNER)["runs"][form["run"]]
    assert run["workflow"]["status"] == "completed", run["workflow"]["stages"]
    group = run["commit_group"]
    for role in ("integration_review", "integration_validation"):
        receipt = run[role]
        assert receipt["group"] == group["id"] and receipt["commits"] == group["commits"]
        assert receipt["passed"] and receipt["script_sha256"] == sha256(source._driver(controls).encode()).hexdigest()
    evidence = run["release_evidence"]
    assert len(evidence["contracts"]) == 4 and all(x["passed"] for x in evidence["contracts"])
    assert {r["id"] for r in evidence["scenarios"]} == {"AC-01", *source.AC.values()}
    assert all(r["review"] and r["test"] for r in evidence["scenarios"])
    info = app.apply(OWNER, "preview_team_outputs", current)["implementation"]
    candidate = source._collect(app, info["runtime"]["challenge"], controls["candidate"], next_version=next_version)
    assert candidate["group"] == group["id"]
    assert candidate["commits"] == {c["repo"]:c["commit"] for c in group["commits"]}
    result = app.apply(OWNER, "retest_rule_code", dict(**current, token=info["token"]))
    assert result["implementation"]["status"] == "verified"
    expected = dict(source.EXPECTED, refund="5") if next_version else source.EXPECTED
    assert {r["kind"]: r["actual"] for r in result["implementation"]["corrections"]} == expected
    source._share(app, current, ROLES[2:], drafts, next_version=next_version)
    return run, candidate


def _observe(calls, *, on_patch=None):
    def observe(model, body, reply):
        assert models.is_local(model) and model["runtime"] == "managed-qwen" and model["id"] == models.QWEN_ID
        operation = body["response_format"]["json_schema"]["name"]
        assert operation in {"team_draft", "rule_java", "source_edits"}
        if reply is None:
            text = body["messages"][-1]["content"]
            call = dict(operation=operation, model=model["id"], digest=sha256(text.encode()).hexdigest())
            if operation == "source_edits":
                data = json.loads(text)
                if "failed_commit" in data:
                    assert data["repository"] == REPO and data["path"] == FILE and data["criterion"] == "AC-21"
                    assert data["source"] == NEXT_CANDIDATE
                    assert all(item not in text for item in (*source.FILES.values(), "AC-04"))
                    call.update(repo=REPO, file=FILE, failed_commit=data["failed_commit"],
                                receipt=data["receipt_sha256"], examples=data["examples"], criterion=data["criterion"])
                    calls.append(call)
                    return
                row, = data["requirement"]["rule_repairs"]
                repo = row["repo"]
                assert repo in {*source.FILES, REPO} and "chain" not in row
                assert row["commit"] == data["git_baseline"] and list(data["files"]) == [row["path"]]
                if repo == REPO:
                    assert row["path"] == FILE and not data["requirement"].get("checked_dependencies")
                    assert not any(f in text for f in source.FILES.values())
                else:
                    assert row["path"] == source.FILES[repo] and FILE not in text
                call.update(repo=repo, file=row["path"], method=row["method"], line=row["line"], base=row["commit"])
            if operation == "team_draft":
                data = json.loads(text)
                call.update(role=data["role"], requirement=data["requirement"])
                other = source.TITLE if data["requirement"] == "退款截止提醒" else "退款截止提醒"
                assert other not in text
            calls.append(call)
        else:
            call = calls[-1]
            assert operation == call["operation"] and reply["usage"]["total_tokens"] > 0
            call.update(request=reply["id"], tokens=reply["usage"]["total_tokens"])
            print(operation, call.get("repo", call.get("role", "")), call["tokens"], file=sys.stderr)
            if "failed_commit" in call and on_patch:
                on_patch()
    return model_transport.observe_chat(observe)


def _start_both(app, origin, target, board):
    app.apply(OWNER, "start_workflow", origin)
    app.apply(APPROVER, "start_workflow", target)
    board.both("running")
    for _ in range(32):
        if not app.dispatch.tick():
            break
    for actor, form in ((OWNER, origin), (APPROVER, target)):
        flow = app.view(actor)["runs"][form["run"]]["workflow"]
        assert flow["status"] == "completed", flow["stages"]


class _Board:
    """Public projections for offline UI verification. All users and projects are ephemeral."""

    def __init__(self, app, current, peer):
        self.app = app
        self.refs = dict(source=current, target=peer)
        self.views, self.workspaces, self.actions, self.denied = {}, {}, [], {}

    def capture(self, key, actor=OWNER, result=None):
        side = key.split("_")[0]
        if result is None:
            result = self.app.apply(actor, "preview_team_outputs", self.refs[side])
        self.views[key] = result
        self.workspaces[key] = self.app.view(actor)
        if actor == LEAD:
            assert self.refs["source"]["requirement"] not in str((self.workspaces[key], result))
            assert all(not (p["source"] or p["receipts"] or p["challenge"]) for p in result.get("repairs", []))
        return result

    def both(self, stage):
        for side in self.refs:
            self.capture(side + "_" + stage)

    def row(self, key):
        row, = self.views[key]["repairs"]
        return row

    def form(self, key):
        row = self.row(key)
        return dict(self.refs[row["side"]], id=row["id"], token=row["token"])

    def send(self, before, action, after, actor=OWNER):
        row = self.row(before)
        assert action in row["actions"], (before, row)
        payload = self.form(before)
        result = self.app.apply(actor, action, payload)
        self.actions.append(dict(action=action, payload=payload, before=before, after=after))
        self.capture(after, actor, result)
        return self.row(after)

    def reject(self, label, actor, action, payload):
        self.denied[label] = source._deny(self.app, actor, action, payload)

    def approve(self, start):
        self.capture("source_ready")
        assert not self.capture("target_ready", LEAD).get("repairs")
        assert self.row("source_ready")["status"] == "available"
        invited = self.send("source_ready", repair.INVITE, "source_invited")
        assert invited["status"] == "invited"
        self.capture("target_invited", LEAD)
        self.reject("stale_invite", OWNER, repair.INVITE, self.form("source_ready"))
        self.reject("unaccepted", OWNER, "start_workflow", start)
        self.reject("wrong_project", EDITOR, repair.ACCEPT, self.form("target_invited"))
        self.reject("target_only", LEAD, "preview_team_outputs", self.refs["source"])
        row = self.send("target_invited", repair.ACCEPT, "target_active", LEAD)
        assert row["status"] == "active" and row["source"] is None
        self.reject("stale_accept", LEAD, repair.ACCEPT, self.form("target_invited"))
        self.capture("source_active")
        assert self.row("source_active")["target"]["status"] == "ready"

    def releases(self, stage="verified"):
        forms = {}
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, "lab")
            for side in self.refs:
                part = self.row("source_" + stage)[side]
                run = state["runs"][part["run"]]
                group = manual_completion._registered_group(state, run)
                forms[side] = manual_completion._form(db, state, run, OWNER, part["project"], group)
        return forms

    def check_completion(self, stage, forms):
        for side, form in forms.items():
            projected = self.workspaces[side+"_"+stage]["runs"][form["run"]]["completion"]
            assert not projected["current"]
            if stage == "passed":
                assert projected["confirmation"] == form, projected["reason"]
            else:
                assert projected["confirmation"] is None
                self.reject(side+"_"+stage, OWNER, "complete_delivery", form)


def _rpc(root, board, candidate, latest, repos):
    first = board.row("source_verified")
    assert first["status"] == "ready", first
    ticket = first["challenge"]
    assert ticket["source"]["commits"] == candidate["commits"]
    assert ticket["target"]["commits"] == {c["repo"]: c["commit"] for c in latest["commits"]}
    assert ticket["source"]["group"] == candidate["group"] and ticket["target"]["group"] == latest["group"]
    forms = board.releases()
    board.check_completion("verified", forms)
    board.reject("missing_rpc", OWNER, repair.VERIFY, board.form("source_verified"))
    board.capture("target_limited", LEAD)
    board.reject("limited_verification", LEAD, repair.VERIFY, board.form("target_limited"))
    skewed = probe.publish(root / "state", ticket, repos, root / REPO, clock_skew=1)
    assert not skewed["passed"]
    assert {r["id"] for r in skewed["results"] if not r["passed"]} == {"invalid", "deadline"}
    failed = board.send("source_verified", repair.VERIFY, "source_failed")
    assert failed["status"] == "failed" and failed["receipts"] == [skewed]
    board.capture("target_failed")
    failed_forms = board.releases()
    board.check_completion("failed", failed_forms)
    board.reject("stale_verify", OWNER, repair.VERIFY, board.form("source_verified"))
    retry = failed["challenge"]
    assert retry["attempt"] == 2 and retry["nonce"] != ticket["nonce"]
    assert all(retry[k] == ticket[k] for k in ("source", "target", "scope"))
    normal = probe.publish(root / "state", retry, repos, root / REPO)
    assert normal["passed"] and all(r["passed"] for r in normal["results"])
    done = board.send("source_failed", repair.VERIFY, "source_passed")
    assert done["status"] == "passed" and done["receipts"] == [skewed, normal]
    board.capture("target_passed")
    assert board.row("target_passed")["receipts"] == done["receipts"]
    board.capture("target_limited_passed", LEAD)
    board.reject("duplicate_verify", OWNER, repair.VERIFY, board.form("source_failed"))
    approved = board.releases()
    board.check_completion("passed", approved)
    for side in approved:
        assert approved[side] != forms[side] and approved[side] != failed_forms[side]
        board.reject(side+"_prior_form", OWNER, "complete_delivery", forms[side])
        board.reject(side+"_failed_form", OWNER, "complete_delivery", failed_forms[side])
    return approved


def _revoke(board, project, forms):
    board.app.apply(APPROVER, "revoke_access_grant", dict(project=project, kind="member", subject=LEAD.identity))
    board.both("revoked")
    assert board.row("source_revoked")["status"] == "stale"
    board.check_completion("revoked", forms)
    board.reject("revoked_target", LEAD, "preview_team_outputs", board.refs["target"])
    board.app.apply(APPROVER, "set_access_grant", dict(project=project, **GRANT))
    board.both("regranted")
    assert board.row("target_regranted")["status"] == "stale"
    board.check_completion("regranted", forms)
    board.reject("regranted_verify", OWNER, repair.VERIFY, board.form("source_failed"))


def deliver(root):
    started = monotonic()
    left, right, calls, phases = {}, {}, [], {}
    with measure() as setup:
        controls = dict(baseline=source._probe(source.SOURCE), candidate=source._probe(source.FIXED))
        app, sp, product = source._register(root, controls)
        tp, old = _target(root, app, product)
        early = _history(app, sp)
        project_probe.configure(root / "state", "lab", sp, tp, probe.CASES)
    clock = monotonic()

    def mark(label):
        nonlocal clock
        now = monotonic()
        phases[label] = round((now-clock)*1000, 3)
        print(label, phases[label], file=sys.stderr)
        clock = now

    with _observe(calls), measure() as timing:
        current, plan, first, baseline = _prepare_source(app, early, old, controls, left)
        mark("source_review")
        peer, design, second = _prepare_target(app, old, right)
        mark("target_review")
        board = _Board(app, current, peer)
        board.approve(first)
        mark("authorization")
        _start_both(app, first, second, board)
        board.both("review")
        mark("commits_and_integration")
        origin, candidate = _finish_source(app, current, first, controls, left)
        target, latest = _finish_target(app, peer, second, right)
        board.both("verified")
        mark("retest_review")
        repos = {r:root/r for r in source.FILES}
        reminders = {REPO: design["tasks"][0]["baseline"]}
        prior = probe.measure(baseline["commits"], reminders, repos, root / REPO, nonce="0"*64)
        mixed = probe.measure(candidate["commits"], reminders, repos, root / REPO, nonce="0"*64)
        for sample, pair in ((prior, [1, 1]), (mixed, [0, 1])):
            bad = {r["id"]:r["actual"] for r, c in zip(sample, probe.CASES, strict=True)
                   if r["actual"] != c["expected"]}
            assert bad == {"after":pair, "old_limit":pair}, bad
        mark("control_rpc")
        forms = _rpc(root, board, candidate, latest, repos)
        mark("fault_and_recovery")
    with measure() as checks:
        _revoke(board, tp, forms)
    approvals = {k:v for k,v in timing["counts"].items() if k in {"confirm", "save_team_output",
                 "review_requirement_item", "approve_requirement_design", "resolve_runtime_rule", "answer_assistance"}}
    approvals.update({a:sum(e["action"] == a for e in board.actions) for a in (repair.INVITE, repair.ACCEPT)})
    rounds = [run["workflow"]["round"] for run in (origin, target)]
    assert {r.get("repo") for r in calls if r["operation"] == "source_edits"} == set(repos) | {REPO}
    metrics = dict(simulated_reviews=approvals, interventions=sum(approvals.values()), real_human_reviews=None,
                   repairs=sum(n-1 for n in rounds), first_pass=rounds == [1, 1], rounds=rounds,
                   rpc_retries=len(board.row("source_passed")["receipts"])-1, injected_clock_skew_days=1,
                   model_calls=len(calls), elapsed_ms=timing["elapsed_ms"], phases=phases)
    return dict(project=sp, target_project=tp, current=current, peer=peer, plans=[plan, design],
                baseline=baseline, candidate=candidate, reminder=latest, controls=controls, prior=prior, mixed=mixed,
                calls=calls, views=board.views, workspaces=board.workspaces, actions=board.actions, denied=board.denied,
                simulated_controls={"reviewers":True, "completion":False, "production_release":False}, metrics=metrics,
                timing=timing, setup=setup, checks=checks, elapsed_ms=round((monotonic()-started)*1000, 3))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    sandbox = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(Path(sandbox.name)), ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)
