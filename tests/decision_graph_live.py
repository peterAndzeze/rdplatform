"""Isolated end-to-end rule impact exercise with managed local Qwen.

Run python3 -B -m tests.decision_graph_live. User accounts, reviews and the
manual baseline confirmation are simulated. Git commits, execution, model
calls, API guards and checks use the real local platform in an empty directory.
"""
import ast
from hashlib import sha256
import json
import sys
import tempfile
from time import monotonic

from rdplatform import acceptance_examples, access, maintenance, model_transport, models
from rdplatform.decision_ontology import policy_key
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.decision_learning_live import OWNER, EDITOR, _observe, _setup, _stored, verify_snapshot
from tests.delivery_timing import measure
from tests.workspace_cleanup import cleanup_workspace


TITLE = "门店订单部分取消"
SUBJECT = "门店部分取消"
ATTRIBUTE = "受理时限"
POLICY = policy_key(SUBJECT, ATTRIBUTE)
REPOS = ["orders", "notice"]
ROLES = ["intake", "product", "engineering", "qa"]
QA = Actor("模拟测试负责人", OWNER.workspace, "editor", "qa-reviewer")


def document(version):
    hours = 24 if version == 1 else 36
    extra = "" if version == 1 else "每笔办理另发一条取件提醒。"
    rows = [f"# {TITLE}", "## orders", "从下单起算，含截止点，时限内可受理返回1，超时返回0。",
            "## notice", "每笔办理记录通过短信和站内信各通知一次。" + extra, "## 验收标准",
            f"- AC-01 {SUBJECT}的{ATTRIBUTE}为{hours}小时。订单仓 orders 的 service.py 中 can_accept，间隔为{hours}小时时应返回1。",
            "- AC-02 订单仓 orders 的 service.py 中 can_accept，间隔为49小时时应返回0。",
            "- AC-03 通知仓 notice 的 service.py 中 message_count，记录数为3时应返回6。",
            "- AC-04 通知仓 notice 的 service.py 中 message_count，记录数为1时应返回2。"]
    if version == 2:
        rows.extend(["- AC-05 通知仓 notice 的 service.py 中 pickup_count，记录数为3时应返回3。",
                     "- AC-06 通知仓 notice 的 service.py 中 pickup_count，记录数为5时应返回5。"])
    return "\n".join(rows)


def _new(app, project, title, source):
    req = app.apply(EDITOR, "create_requirement", dict(project=project, title=title, source=source))
    base = dict(requirement=req["id"], version=1)
    assert app.apply(OWNER, "confirm", base)["source"] == source
    return base


def _approve(app, base):
    hours = 24 if base["version"] == 1 else 36
    draft = app.apply(EDITOR, "generate_acceptance_cases", base)
    assert draft["status"] == "pending" and not draft["clarifications"], draft
    item, = draft["discovery"]
    assert item["key"] == POLICY and item["status"] == "resolved" and item["criterion"] == "AC-01"
    targets = [("orders", "can_accept", hours, 1), ("orders", "can_accept", 49, 0),
               ("notice", "message_count", 3, 6), ("notice", "message_count", 1, 2)]
    if base["version"] == 2:
        targets.extend([("notice", "pickup_count", 3, 3), ("notice", "pickup_count", 5, 5)])
    for row, (repo, method, arg, expected) in zip(draft["cases"], targets, strict=True):
        assert (row["repo"], row["function"]) == (repo, method)
        assert json.dumps([row["args"], row["expected"]]) == json.dumps([[arg], expected]), row
    approved = app.apply(OWNER, "review_acceptance_cases", dict(**base, token=draft["token"],
                         decision="approve", note="模拟负责人核对新旧受理边界和独立的通知验收项。"))
    assert approved["status"] == "approved" and approved["cases"] == draft["cases"]
    return app.apply(OWNER, "start_delivery", base)["key"]


def _execute(app, key, version, snapshots=None):
    app.apply(OWNER, "start_workflow", dict(run=key, development_model=models.QWEN_ID,
              source_paths="orders:service.py\nnotice:service.py"))
    for _ in range(24):
        if not app.dispatch.tick():
            break
        if snapshots:
            current, views, workspaces = snapshots
            stored = _stored(app, key)
            if "failure" not in views and stored["workflow"]["repairs"]:
                views["failure"] = app.apply(OWNER, "preview_team_outputs", current)
                workspaces["failure"] = app.view(OWNER)
    run = _stored(app, key)
    flow = run["workflow"]
    status = app.view(OWNER)["runs"][key]
    gate = status["business_gate"]
    assert flow["status"] == "completed" and gate["status"] == "passed", (flow["stages"], gate)
    assert not flow.get("assistance_records")
    group = run["commit_group"]
    for receipt in (run["integration_review"], run["integration_validation"], gate["history"][-1]):
        assert receipt["passed"] and receipt["group"] == group["id"] and receipt["commits"] == group["commits"]
    assert all(x["passed"] for x in gate["history"][-1]["results"])
    repairs = sum(bool(r.get("fixed_group")) for r in flow["repairs"])
    assert repairs == len(gate["history"]) - 1 == flow["round"] - 1
    for failure, old, fixed in zip(flow["repairs"], gate["history"][:-1], gate["history"][1:], strict=True):
        assert failure["prior_group"]["id"] == old["group"] and not old["passed"]
        assert failure["fixed_group"]["id"] == fixed["group"] and failure["status"] == "passed"
        affected = {r["repo"] for r in old["results"] if not r["passed"]}
        assert {r["repo"] for r in old["commits"] if r not in fixed["commits"]} == affected
    commits = {x["repo"]: x["commit"] for x in group["commits"]}
    assert set(commits) == set(REPOS)
    controls = ((23, 1), (24, 1), (25, int(version == 2)), (35, int(version == 2)),
                (36, int(version == 2)), (37, 0))
    cases = {"orders": ("can_accept", None, None, controls),
             "notice": ("message_count", None, None, ((0, 0), (4, 8)))}
    hidden = verify_snapshot(app, run, cases)
    locations = {}
    with app.tracked.group_snapshot(OWNER.workspace, commits, group=group["id"], tasks=run["tasks"]) as root:
        for repo, (method, *_) in cases.items():
            source = (root / repo / "service.py").read_text(encoding="utf-8")
            node, = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == method]
            digest = sha256(ast.get_source_segment(source, node).encode()).hexdigest()
            locations[repo] = dict(repo=repo, commit=commits[repo], path="service.py", method=method,
                                   line=node.lineno, sha256=digest)
    return dict(key=key, workflow=flow["id"], repairs=repairs, rounds=flow["round"], group=group, locations=locations,
                review=run["integration_review"], test=run["integration_validation"], controls=controls,
                cases=run["business_policy"]["plan"]["cases"], history=gate["history"], **hidden)


def _promote(app, key):
    run = app.view(OWNER)["runs"][key]
    app.apply(OWNER, "complete_delivery", run["completion"]["confirmation"])
    source = app.view(OWNER)["runs"][key]["managed_baseline"]["deployment"]
    assert source.startswith("MC-")
    request = app.apply(EDITOR, "request_managed_baseline", dict(run=key, deployment=source))
    assert request["status"] == "pending" and request["repositories"] == run["commit_group"]["commits"]
    approved = app.apply(OWNER, "approve_managed_baseline", dict(run=key, baseline_request=request["id"]))
    assert approved["status"] == "approved" and approved["decided_by"]["id"] != approved["requested_by"]["id"]
    return approved


def _prior_result(app, old, key):
    """Run the new approved suite on the previous Git group, outside the reported workflow."""
    run = _stored(app, key)
    plan = run["business_policy"]["plan"]
    commits = {x["repo"]: x["commit"] for x in old["group"]["commits"]}
    assert {t["repo"]: t["base"] for t in run["tasks"]} == commits
    with app.tracked.group_snapshot(OWNER.workspace, commits, group=old["group"]["id"], tasks=run["tasks"]) as root:
        receipt = acceptance_examples.execute(app.tracked, root, plan)
    failed = [x["id"] for x in receipt["results"] if not x["passed"]]
    assert failed == ["AC-01", "AC-05", "AC-06"], receipt
    return dict(group=old["group"]["id"], commits=commits, script_sha256=plan["script_sha256"],
                rule_failures=failed[:1], missing_new_notice_cases=failed[1:], **receipt)


def _draft(app, actor, base, stage, calls):
    role = stage["role"]

    def observe(model, body, response):
        assert models.is_local(model) and model["runtime"] == "managed-qwen" and model["id"] == models.QWEN_ID
        assert body["response_format"]["json_schema"]["name"] == "team_draft"
        if response is None:
            brief = json.loads(body["messages"][-1]["content"])
            assert "message_count" not in str(brief) and "pickup_count" not in str(brief)
            context = brief["decision_impact"]
            rule, = context["changes"]
            assert rule["before"] == "24小时" and rule["value"] == "36小时"
            assert context["action"] and rule["criteria"] == ["AC-01", "AC-02"]
            if role in {"engineering", "qa"}:
                point, = rule["locations"]
                assert point["method"] == "can_accept" and point["repo"] == "orders"
                assert [row["id"] for row in rule["cases"]] == rule["criteria"]
                assert "commit" not in point
            else:
                assert not {"locations", "cases"}.intersection(rule)
            calls.append(dict(operation="team_draft", role=role, model=model["id"], impact=context))
        else:
            assert response["usage"]["total_tokens"] > 0
            calls[-1].update(request=response["id"], tokens=response["usage"]["total_tokens"])
            print(json.dumps({k: v for k, v in calls[-1].items() if k != "impact"}), file=sys.stderr, flush=True)

    with model_transport.observe_chat(observe, require_authorization=True):
        answer = app.apply(actor, "draft_team_output", dict(**base, role=role, token=stage["token"]))
    assert answer["role"] == role and answer["model"] == models.QWEN_ID and answer["token"] == stage["token"]
    return answer["fields"]


def _review(app, base, views, workspaces, start, end, snapshot, drafts, calls):
    if snapshot == "reviewed":
        board = app.apply(OWNER, "preview_team_outputs", base)
        views["before"] = board
        workspaces["before"] = app.view(OWNER)
    # Simulated reviewers check the stage's own suggestions against the changed scope.
    notes = dict(questions="已核对受理时限与提醒范围。", decisions="按本版受理时限执行，含截止点。",
                 rules=f"{SUBJECT}的{ATTRIBUTE}为36小时。", commits="待提交后核对双仓回执。",
                 compatibility="保留通知计数，新增取件提醒。", checks="待按相同提交组复验。",
                 risks="复核24小时后至36小时的订单与原通知回归。")
    for i in range(start, end):
        role = ROLES[i]
        actor = QA if role == "qa" else OWNER
        board = app.apply(actor, "preview_team_outputs", base)
        stage = board["stages"][i]
        assert stage["role"] == role and stage["can_share"], stage
        if role not in drafts:
            drafts[role] = _draft(app, actor, base, stage, calls)
        # On the post-run review use the new signed receipts, not planned results.
        fields = {k: drafts[role][k] or v or notes[k] for k, v in stage["suggestions"].items()}
        for field in ("changes", "acceptance", "tasks", "scenarios", "commits", "checks"):
            if field in fields:
                fields[field] = stage["suggestions"][field] or notes[field]
        if role == "product":
            fields["rules"] = notes["rules"]
        if snapshot == "after" and role == "qa":
            fields["risks"] = notes["risks"] + "本组已按回执复验，其他边界仍需按业务范围回归。"
        board = app.apply(actor, "save_team_output", dict(**base, role=role, fields=fields,
                          token=stage["token"], expected_revision=stage["revision"], status="shared", reviewed=True))
        assert board["stages"][i]["status"] == "shared"
    views[snapshot] = app.apply(OWNER, "preview_team_outputs", base)
    workspaces[snapshot] = app.view(OWNER)


def _grant(app, grant):
    app.apply(OWNER, "set_access_grant", dict(**grant, repos=REPOS, environments={"test": ["read", "test"]}))


def _check_graph(views, workspaces, original, repaired, other, unrelated):
    # Workspace notifications must progress with signed roles without duplicates.
    for key, expected in (("changed", ROLES), ("before", ROLES[2:]), ("reviewed", []),
                          ("receipt", ROLES[2:]), ("after", [])):
        team, = workspaces[key]["product_teams"]
        pending = [row["role"] for row in team["reviews"]
                   if row["requirement"] == views[key]["requirement"] and row["version"] == 2]
        assert sorted(pending) == sorted(expected), (key, pending, expected)
    before = views["before"]["impact"]
    change, = before["changes"]
    assert change["key"] == POLICY and change["before"] == "24小时" and change["value"] == "36小时"
    assert [r["requirement"] for r in change["related"]] == [other["requirement"]]
    assert unrelated["requirement"] not in str(before)
    assert change["criteria"] == ["AC-01", "AC-02"]
    assert [row["id"] for row in change["cases"]] == change["criteria"]
    anchor, = change["code"]
    assert all(original["locations"]["orders"][k] == anchor[k] for k in ("repo", "path", "method", "commit", "line"))
    assert [r["role"] for r in before["roles"]] == ROLES
    planned = views["reviewed"]["impact"]
    assert all(r["status"] == "reviewed" for r in planned["roles"])
    assert planned["status"] == "repair" and not planned["feedback"]["reusable"]
    if repaired["repairs"]:
        blocked = views["failure"]["impact"]
        assert not blocked["feedback"]["reusable"]
        assert blocked["feedback"]["passed"] == sum(r["passed"] for r in repaired["history"][0]["results"])
        assert blocked["feedback"]["group"] == repaired["history"][0]["group"]
        assert {r["id"] for r in repaired["history"][0]["results"] if not r["passed"]} == set(
            blocked["feedback"]["failed"])
    pending = views["receipt"]["impact"]
    assert not pending["feedback"]["reusable"]
    final = views["after"]["impact"]
    assert all(r["status"] == "reviewed" for r in final["roles"])
    assert all(r["status"] == "passed" for r in final["changes"][0]["cases"])
    assert final["status"] == "learned" and final["feedback"]["reusable"]
    assert final["feedback"]["group"] == repaired["group"]["id"]
    assert final["feedback"]["repairs"] == repaired["repairs"]


def _reuse(app, project, current, repaired, qa_grant):
    title = "订单工作台展示取消进度"
    source = "\n".join([f"# {title}", "## 验收标准",
                        f"- AC-21 {SUBJECT}的{ATTRIBUTE}沿用原标准。订单仓 orders 的 service.py 中 can_accept，间隔为30小时时应返回1。",
                        "- AC-22 订单仓 orders 的 service.py 中 can_accept，间隔为40小时时应返回0。"])
    assert "36" not in source and "24" not in source
    calls = []
    with _observe(calls):
        base = _new(app, project, title, source)
        draft = app.apply(EDITOR, "generate_acceptance_cases", base)
        item, = draft["discovery"]
        assert item["key"] == POLICY and item["status"] == "resolved" and not draft["clarifications"], item
        assert "memory" in calls[-1]["evidence"]
        ref, = [x for x in item["evidence"] if x["kind"] == "memory"]
        assert "交付复验" in ref["label"] and ref["group"] == repaired["group"]["id"]
        assert ref["text"] == f"{SUBJECT}的{ATTRIBUTE}为36小时。"
        failures = {case["id"] for h in repaired["history"][:-1] for case in h["results"] if not case["passed"]}
        assert all(r["group"] == repaired["group"]["id"] and r["method"] == "can_accept"
                   and r["failed_group"] in {h["group"] for h in repaired["history"][:-1]}
                   for r in ref["regressions"])
        assert {r["id"] for r in ref["regressions"]} == failures.intersection({"AC-01", "AC-02"}), ref
        app.apply(OWNER, "revoke_access_grant", qa_grant)
        _grant(app, qa_grant)
        lost = app.apply(OWNER, "preview_team_outputs", current)["impact"]
        assert not lost["feedback"]["reusable"]
        try:
            app.apply(OWNER, "review_acceptance_cases", dict(**base, decision="approve", token=draft["token"]))
        except PlatformError as error:
            assert error.status == 409
        else:
            raise AssertionError("an old review survived revocation of the testing approver")
        regenerated = app.apply(EDITOR, "generate_acceptance_cases", base)
        fresh, = regenerated["discovery"]
        assert "memory" not in calls[-1]["evidence"] and fresh["status"] == "ask", fresh
        assert regenerated["clarifications"]
    return dict(**base, source=source, item=item, calls=calls, stale_review=409, revoked=fresh)


def _metrics(clock, run):
    counts = clock["counts"]
    approvals = {k: counts[k] for k in ("confirm", "save_team_output", "review_acceptance_cases",
                 "complete_delivery", "request_managed_baseline", "approve_managed_baseline",
                 "answer_assistance") if k in counts}
    return dict(simulated_reviews=approvals, interventions=sum(approvals.values()),
                additional_answers=counts.get("answer_assistance", 0), real_human_reviews=None,
                code_repairs=run["repairs"], attempts=len(run["history"]), first_pass=run["history"][0]["passed"],
                elapsed_ms=clock["elapsed_ms"], model_calls=sum(v for k, v in counts.items() if k.startswith("model.")))


def deliver(path):
    started = monotonic()
    views, workspaces, drafts = {}, {}, {}
    v1calls, v2calls = [], []
    with measure() as setup:
        app = Platform(path, tracked_repos={})
        project = _setup(app, dict(repo="orders", service=TITLE))
        # Only engineering and test drafters may see implementation and check locations.
        for person in app.apply(OWNER, "configure_employees", {}):
            if person["role"] in {"研发", "业务系统开发"}:
                app.apply(OWNER, "set_access_grant", dict(project=project, kind="employee",
                          subject=access.employee_id(person), repos=REPOS, environments={"test": ["read"]},
                          write_repos=REPOS if person["role"] == "业务系统开发" else []))
        maintenance.register_bootstrap(app.store, (OWNER, EDITOR, QA))
        qa_grant = dict(project=project, kind="member", subject=QA.identity)
        _grant(app, qa_grant)
        app.apply(OWNER, "set_access_grant", dict(project=project, kind="member", subject=EDITOR.identity,
                  repos=REPOS, environments={"test": ["read", "request"]}))
    with _observe(v1calls), measure() as t1:
        first = _new(app, project, TITLE, document(1))
        original = _execute(app, _approve(app, first), 1)
        promotion = _promote(app, original["key"])
    with measure() as fixture:
        other = _new(app, project, "店员受理时钟", f"{SUBJECT}的{ATTRIBUTE}为24小时。")
        unrelated = _new(app, project, "取件时钟", "到店自提的受理时限为24小时。")
    with _observe(v2calls), measure() as t2:
        current = dict(first, version=2)
        app.apply(EDITOR, "revise", dict(requirement=first["requirement"], source=document(2)))
        assert app.apply(OWNER, "confirm", current)["source"] == document(2)
        views["changed"] = app.apply(OWNER, "preview_team_outputs", current)
        workspaces["changed"] = app.view(OWNER)
        _review(app, current, views, workspaces, 0, 2, "products", drafts, v2calls)
        key = _approve(app, current)
        try:
            app.apply(OWNER, "start_workflow", dict(run=key, development_model=models.QWEN_ID,
                      source_paths="orders:service.py\nnotice:service.py"))
        except PlatformError as error:
            assert error.status == 409 and "复核" in str(error), error
        else:
            raise AssertionError("a rule change started without engineering and QA review")
        assert not _stored(app, key).get("workflow")
        prior = _prior_result(app, original, key)
        _review(app, current, views, workspaces, 2, 4, "reviewed", drafts, v2calls)
        repaired = _execute(app, key, 2, (current, views, workspaces))
        assert repaired["locations"]["notice"]["sha256"] == original["locations"]["notice"]["sha256"]
        assert repaired["locations"]["orders"]["sha256"] != original["locations"]["orders"]["sha256"]
        app = Platform(path, tracked_repos={})
        views["receipt"] = app.apply(OWNER, "preview_team_outputs", current)
        workspaces["receipt"] = app.view(OWNER)
        _review(app, current, views, workspaces, 2, 4, "after", drafts, v2calls)
    _check_graph(views, workspaces, original, repaired, other, unrelated)
    with measure() as probes:
        feedback = _reuse(app, project, current, repaired, qa_grant)
    assert list(drafts) == ROLES
    return dict(project=project, drafts=drafts, setup_workspace=setup,
                original=dict(**original, calls=v1calls, timing=t1),
                promotion=promotion, blocked_before_review=409, prior=prior, repaired=dict(**repaired, calls=v2calls, timing=t2),
                current=current, related=other, unrelated=unrelated, views=views, workspaces=workspaces,
                feedback=dict(**feedback, timing=probes), setup_controls=fixture,
                simulated_controls={"reviewers": True, "completion": True, "production_release": False},
                metrics=dict(original=_metrics(t1, original), repaired=_metrics(t2, repaired)),
                elapsed_ms=round((monotonic()-started)*1000, 3))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    sandbox = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(sandbox.name), ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)
