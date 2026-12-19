"""Fresh v5 × v3 exercise of automatic cross-project repair and a single-project code fault.

Run python3 -B -m tests.project_autofix_live with a managed local Qwen on lab.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic
from unittest.mock import patch

from rdplatform import project_probe, project_repair as repair
from rdplatform.git_workspace import GitWorkspace
from tests import java_graph_live as source, project_repair_live as previous, project_probe_live as probe
from tests.decision_graph_live import OWNER, EDITOR
from tests.delivery_timing import measure
from tests.project_repair_live import APPROVER, FILE, LEAD, REPO
from tests.workspace_cleanup import cleanup_workspace


def _setup(root):
    # This is a separate lab snapshot. The seven-day runtime still has two
    # other unresolved rules (whole-order restock and late coupon delivery).
    controls = dict(baseline=source._probe(source.NEXT_SOURCE, next_version=True),
                    candidate=source._probe(source.NEXT_FIXED, next_version=True))
    assert controls["baseline"]["scenarios"] == {"AC-01": True, "AC-02": False, "AC-03": False, "AC-04": False}
    assert all(controls["candidate"]["scenarios"].values())
    app, sp, product = source._register(root, controls, next_version=True)
    tp, old = previous._target(root, app, product, next_version=True)
    old = previous._advance(app, LEAD, old, previous.AFTER)
    early = previous._history(app, sp)
    early = previous._advance(app, EDITOR, early, source.PREVIOUS.replace("十四", "七").replace("14天", "7天"))
    assert early["version"] == 4 and old["version"] == 2
    project_probe.configure(root / "state", "lab", sp, tp, probe.NEXT_CASES)
    return app, sp, tp, controls, early, old


def _runner(root, records):
    repos = {r:root/r for r in source.FILES}

    def run(ticket):
        started = monotonic()
        values = probe.measure(ticket["source"]["commits"], ticket["target"]["commits"], repos,
                               root / REPO, nonce=ticket["nonce"], next_version=True)
        records.append(dict(ticket=ticket, values=values, elapsed_ms=round((monotonic()-started)*1000, 3)))
        return values
    return run


def _prepare(app, early, old, controls, left, right, mark):
    current, plan, first, baseline = previous._prepare_source(app, early, old, controls, left, next_version=True)
    mark("source_review")
    peer, design, second = previous._prepare_target(app, old, right, next_version=True)
    mark("target_review")
    board = previous._Board(app, current, peer)
    assert current["version"] == 5 and peer["version"] == 3
    board.approve(first)
    mark("authorization")
    return board, [plan, design], baseline, first, second


def _check_failed(board):
    for side in board.refs:
        assert not board.workspaces[side+"_failed"]["runs"][board.row(side+"_failed")[side]["run"]]["completion"]["confirmation"]


def _control(root, board, controls, drafts, first, second, runner, mark):
    app = board.app
    previous._start_both(app, first, second, board)
    board.both("review")
    mark("commits_and_integration")
    _, candidate = previous._finish_source(app, board.refs["source"], first, controls, drafts[0], next_version=True)
    _, reminder = previous._finish_target(app, board.refs["target"], second, drafts[1],
                                          next_version=True, inspect_fault=True)
    board.both("verified")
    mark("retest_review")
    measures = board.row("source_verified")["challenge"]
    forms = board.releases()
    board.check_completion("verified", forms)
    failure = project_probe.publish(root / "state", measures, runner(measures))
    assert not failure["passed"]
    assert {r["id"] for r in failure["results"] if not r["passed"]} == {"deadline"}
    failed = board.send("source_verified", repair.VERIFY, "source_failed")
    board.capture("target_failed")
    assert failed["status"] == "failed" and failed["receipts"] == [failure]
    _check_failed(board)
    board.check_completion("failed", board.releases())
    mark("manual_verification")
    return candidate, reminder


def _delegate(board, first, second):
    row = board.row("source_active")
    plans = row["automation"]["plans"]
    assert {t["repo"]:t["paths"] for t in plans["source"]} == {k:[v] for k,v in source.FILES.items()}
    assert plans["target"] == [dict(repo=REPO, paths=[FILE], requires=[])]
    assert {t["repo"]:t["requires"] for t in plans["source"]} == dict(stock=[], orders=["stock"], store=["orders"])
    approved = board.send("source_active", repair.AUTOMATE, "source_planned")
    assert approved["automation"]["approved"] == {"source": True, "target": False}
    assert not board.app.dispatch.tick()
    board.capture("target_pending", APPROVER)
    board.capture("target_limited_pending", LEAD)
    for form in (first, second):
        assert not board.workspaces["target_pending"]["runs"][form["run"]].get("workflow")
    board.reject("direct_start", OWNER, "start_workflow", first)
    board.reject("limited_start", LEAD, repair.AUTOMATE, board.form("target_limited_pending"))
    board.reject("stale_plan", OWNER, repair.AUTOMATE, board.form("source_active"))
    accepted = board.send("target_pending", repair.AUTOMATE, "target_started", APPROVER)
    assert accepted["automation"]["approved"] == {"source": True, "target": True}
    board.reject("duplicate_start", APPROVER, repair.AUTOMATE, board.form("target_pending"))
    board.both("running")
    assert all(board.workspaces["source_running"]["runs"][f["run"]]["workflow"] for f in (first, second))


def _until(board, stop):
    """Observe the production dispatch queue. Never call patch or trial handlers ourselves."""
    for _ in range(32):
        if not board.app.dispatch.tick():
            break
        view = board.app.apply(OWNER, "preview_team_outputs", board.refs["source"])
        auto = view["repairs"][0]["automation"]
        if stop(auto):
            return
    before = board.app.apply(OWNER, "preview_team_outputs", board.refs["source"])["repairs"][0]
    runs = board.app.view(OWNER)["runs"]
    for s in board.refs:
        wf = runs[before[s]["run"]]["workflow"]
        print(s, wf["status"], str(wf["stages"])[-600:], file=sys.stderr)
    raise AssertionError(("did not reach expected state", before["automation"]))


def _observe_failure(board, records):
    board.both("failed")
    board.capture("target_limited_failed", LEAD)
    row = board.row("source_failed")
    assert row["status"] == "waiting" and not row["challenge"] and not row["receipts"]
    assert row["automation"]["repair_side"] == "target"
    failure, = row["automation"]["trials"]
    assert not failure["passed"] and {r["id"] for r in failure["results"] if not r["passed"]} == {"deadline"}
    assert row["automation"]["trials"] == board.row("target_failed")["automation"]["trials"]
    limited = board.row("target_limited_failed")["automation"]
    assert not limited["trials"] and "source" not in limited["plans"] and "source" not in limited["approved"]
    assert len(records) == 1
    _check_failed(board)
    board.reject("manual_override", OWNER, repair.VERIFY, board.form("source_failed"))
    board.reject("limited_override", LEAD, repair.VERIFY, board.form("target_limited_failed"))
    board.reject("duplicate_plan", APPROVER, repair.AUTOMATE, board.form("target_pending"))
    return failure


def _execute(board, controls, drafts, first, second, calls, records, mark):
    _delegate(board, first, second)
    mark("automatic_plans")
    _until(board, lambda auto: len(auto["trials"]) == 1)
    failure = _observe_failure(board, records)
    mark("initial_failure")
    before = board.releases("failed")
    board.check_completion("failed", before)
    _until(board, lambda auto: auto["phase"] == "review")
    board.both("review")
    assert not board.row("source_review")["receipts"]
    first_trial, retest = board.row("source_review")["automation"]["trials"]
    assert first_trial == failure and retest["passed"] and len(records) == 2
    assert first_trial["groups"]["source"] == retest["groups"]["source"]
    assert first_trial["groups"]["target"] != retest["groups"]["target"]
    failed_ticket, repaired_ticket = (r["ticket"] for r in records)
    assert failed_ticket["source"]["commits"] == repaired_ticket["source"]["commits"]
    assert failed_ticket["target"]["commits"] != repaired_ticket["target"]["commits"]
    patch, = [c for c in calls if "failed_commit" in c]
    assert patch["failed_commit"] == failed_ticket["target"]["commits"][REPO] and patch["receipt"] == failure["digest"]
    assert patch["examples"] == [dict(inputs=r["inputs"], actual=r["actual"][1], expected=r["expected"][1])
                                 for r in failure["results"]]
    assert not board.app.dispatch.tick() and len(records) == 2
    board.check_completion("review", board.releases("review"))
    mark("autofix_retest")
    _, candidate = previous._finish_source(board.app, board.refs["source"], first, controls, drafts[0], next_version=True)
    board.both("source_reviewed")
    assert not board.app.dispatch.tick() and len(records) == 2
    board.check_completion("source_reviewed", board.releases("source_reviewed"))
    _, reminder = previous._finish_target(board.app, board.refs["target"], second, drafts[1], next_version=True)
    board.both("verified")
    board.capture("target_limited", LEAD)
    row = board.row("source_verified")
    assert row["status"] == "ready" and not row["challenge"] and not row["receipts"]
    forms = board.releases()
    board.check_completion("verified", forms)
    board.reject("preempt_verify", OWNER, repair.VERIFY, board.form("source_verified"))
    board.reject("start_again_verified", OWNER, "start_workflow", first)
    board.reject("replan_verified", APPROVER, repair.AUTOMATE, board.form("target_verified"))
    board.reject("limited_verification", LEAD, repair.VERIFY, board.form("target_limited"))
    mark("retest_review")
    _until(board, lambda auto: auto["phase"] == "passed")
    board.both("passed")
    board.capture("target_limited_passed", LEAD)
    done = board.row("source_passed")
    assert done["status"] == "passed" and len(records) == 3
    assert done["receipts"] == board.row("target_passed")["receipts"]
    final, = done["receipts"]
    assert final["passed"] and final["results"] == retest["results"] and final["digest"] != retest["digest"]
    for side in board.refs:
        assert records[2]["ticket"][side] == repaired_ticket[side]
        assert done[side]["group"] == repaired_ticket[side]["group"] == retest["groups"][side]
    assert not board.app.dispatch.tick() and len(records) == 3
    approved = board.releases()
    board.check_completion("passed", approved)
    for side in approved:
        for label, old in (("prior", forms), ("failed", before)):
            assert approved[side] != old[side]
            board.reject(side+"_"+label+"_form", OWNER, "complete_delivery", old[side])
    mark("formal_verification")
    return candidate, reminder


def _trees(root, commits):
    return {repo:GitWorkspace.git(root / repo, "rev-parse", commit+"^{tree}", local_only=True).stdout.strip()
            for repo, commit in commits.items()}


def _check_snapshots(root, baseline, plans, records):
    bases = {**baseline["commits"], REPO:plans[1]["tasks"][0]["baseline"]}
    trees = dict(baseline=_trees(root, bases))
    for i, row in enumerate(records):
        ticket = row["ticket"]
        commits = {**ticket["source"]["commits"], **ticket["target"]["commits"]}
        trees["trial_" + str(i+1)] = _trees(root, commits)
        assert set(commits) == set(bases)
        for repo, commit in commits.items():
            changed = GitWorkspace.git(root / repo, "diff", "--name-only", bases[repo], commit, local_only=True)
            assert changed.stdout.splitlines() == [FILE if repo == REPO else source.FILES[repo]]
        for case, result in zip(probe.NEXT_CASES, row["values"], strict=True):
            assert result["inputs"] == case["inputs"] and result["nonce"] == ticket["nonce"]
            assert result["actual"] == ([1, 0] if case["id"] == "deadline" and i == 0 else case["expected"])
    assert len({r["ticket"]["nonce"] for r in records}) == len(records)
    assert len({v["trace"] for r in records for v in r["values"]}) == 7 * len(records)
    return trees


def _commits(root):
    result = {}
    for repo in (*source.FILES, REPO):
        objects = GitWorkspace.git(root / repo, "cat-file", "--batch-all-objects", "--batch-check",
                                   local_only=True).stdout.splitlines()
        result[repo] = sorted(line.split()[0] for line in objects if line.split()[1] == "commit")
    return result


def _interrupt(board, first, second, records, calls, before, root, tp):
    for _ in range(10):
        if not board.app.dispatch.tick():
            break
    board.both("revoked")
    assert board.row("source_revoked")["status"] == "stale"
    board.reject("revoked_target", LEAD, "preview_team_outputs", board.refs["target"])
    board.app.apply(APPROVER, "set_access_grant", dict(project=tp, **previous.GRANT))
    for _ in range(10):
        if not board.app.dispatch.tick():
            break
    board.both("regranted")
    after = _commits(root)
    assert before and before == after
    assert len(records) == 1 and sum("failed_commit" in c for c in calls) == 1
    for s, form in (("source", first), ("target", second)):
        key = s + "_regranted"
        row = board.row(key)
        run = board.workspaces[key]["runs"][form["run"]]
        assert row["status"] == "stale" and not row["actions"] and not row["receipts"]
        assert not run["completion"]["confirmation"]
        if s == "target":
            assert run["workflow"]["status"] == "blocked"
        board.reject(key, OWNER, "start_workflow", form)
    board.reject("regranted_plan", APPROVER, repair.AUTOMATE, board.form("target_pending"))
    return after


@contextmanager
def _operations(app, log):
    """Observe successful simulated actions, excluding dispatch ticks, previews and denied submissions."""
    apply, collect, publish = app.apply, source._collect, project_probe.publish

    def accepted(actor, action, payload):
        result = apply(actor, action, payload)
        if not action.startswith("preview_"):
            log.append(action)
        return result

    def runtime(*args, **kwargs):
        result = collect(*args, **kwargs)
        log.append("runtime_collection")
        return result

    def manual(*args, **kwargs):
        result = publish(*args, **kwargs)
        log.append("manual_rpc_capture")
        return result

    with (patch.object(app, "apply", accepted), patch.object(source, "_collect", runtime),
          patch.object(project_probe, "publish", manual)):
        yield


def _metrics(board, mode, timing, phases, calls, records, log, first_failure):
    counts = timing["counts"]
    actions = Counter(log)
    reviews = {k:actions[k] for k in ("confirm", "save_team_output", "review_requirement_item",
               "approve_requirement_design", "resolve_runtime_rule", "answer_assistance",
               repair.INVITE, repair.ACCEPT, repair.AUTOMATE)}
    assert len(calls) == sum(n for k,n in counts.items() if k.startswith("model."))
    assert actions["start_workflow"] == (2 if mode == "manual" else 0)
    assert actions[repair.VERIFY] == actions["manual_rpc_capture"] == int(mode == "manual")
    assert actions["runtime_collection"] == actions["retest_rule_code"] == 2
    rounds = []
    for side in board.refs:
        key = side + ("_passed" if mode == "auto" else "_failed")
        run = board.workspaces[key]["runs"][board.row(key)[side]["run"]]
        rounds.append(run["workflow"]["round"])
    passes = [sum(v["actual"] == c["expected"] for v,c in zip(record["values"], probe.NEXT_CASES, strict=True))
              for record in records]
    return dict(simulated_reviews=reviews, simulated_operations=dict(actions), interventions=len(log),
                operations_to_first_failure=first_failure, review_count=sum(reviews.values()),
                real_human_reviews=None, rounds=rounds, repairs=sum(r-1 for r in rounds),
                patch_calls=sum("failed_commit" in c for c in calls), first_pass=passes[0] == len(probe.NEXT_CASES),
                model_calls=len(calls), model_tokens=sum(c["tokens"] for c in calls),
                model_ms=round(sum(t for k,t in timing["stage_ms"].items() if k.startswith("model.")), 3),
                rpc_passes=passes, elapsed_ms=timing["elapsed_ms"], phases=phases)


def deliver(root, *, mode="auto"):
    started = monotonic()
    calls, phases, records = [], {}, []
    left, right = {}, {}
    with measure() as setup:
        app, sp, tp, controls, early, old = _setup(root)
        runner = _runner(root, records)
        if mode != "manual":
            app.project_coordinator.register("lab", sp, tp, runner)
    log, marks = [], {}
    clock = monotonic()

    def mark(label):
        nonlocal clock
        now = monotonic()
        marks[label] = len(log)
        phases[label] = round((now-clock)*1000, 3)
        print(label, phases[label], file=sys.stderr)
        clock = now

    def revoke():
        app.apply(APPROVER, "revoke_access_grant", dict(project=tp, kind="member", subject=LEAD.identity))

    with (previous._observe(calls, on_patch=revoke if mode == "revoke" else None),
          measure() as timing, _operations(app, log)):
        board, plans, baseline, first, second = _prepare(app, early, old, controls, left, right, mark)
        if mode == "manual":
            candidate, reminder = _control(root, board, controls, [left, right], first, second, runner, mark)
        elif mode == "revoke":
            _delegate(board, first, second)
            _until(board, lambda auto: len(auto["trials"]) == 1)
            _observe_failure(board, records)
            before = _commits(root)
            after = _interrupt(board, first, second, records, calls, before, root, tp)
            return dict(mode=mode, calls=calls, before=before, after=after, denied=board.denied,
                        views=board.views, workspaces=board.workspaces, measurements=records)
        else:
            candidate, reminder = _execute(board, controls, [left, right], first, second, calls, records, mark)
    point = marks["manual_verification" if mode == "manual" else "initial_failure"]
    metrics = _metrics(board, mode, timing, phases, calls, records, log, point)
    with measure() as checks:
        trees = _check_snapshots(root, baseline, plans, records)
        if mode != "manual":
            previous._revoke(board, tp, board.releases())

    return dict(mode=mode, simulated_actions=log, action_counts=marks, project=sp, target_project=tp, current=board.refs["source"], peer=board.refs["target"],
                plans=plans, baseline=baseline, candidate=candidate, reminder=reminder, controls=controls,
                calls=calls, views=board.views, workspaces=board.workspaces, actions=board.actions, denied=board.denied,
                simulated_controls={"reviewers":True, "completion":False, "production_release":False},
                metrics=metrics, checks=checks, trees=trees, timing=timing, setup=setup, phases=phases, measurements=records,
                elapsed_ms=round((monotonic()-started)*1000, 3))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--manual", action="store_const", const="manual", dest="mode")
    modes.add_argument("--revoke", action="store_const", const="revoke", dest="mode")
    args = parser.parse_args()
    sandbox = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(Path(sandbox.name), mode=args.mode or "auto"),
                         ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)
