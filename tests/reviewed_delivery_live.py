"""Run three disposable managed deliveries with real local Qwen and simulated users.

Run with python3 -m tests.reviewed_delivery_live and the managed model configured for
workspace 'lab'. Only the initial broken proposals are fixtures. Never use a live DB.
"""

from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic

from rdplatform import access, maintenance, manual_completion, models, model_transport
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from rdplatform.tracked import RepoBinding
from tests.acceptance_scenarios import ATTENDANCE, CUSTOMER, FREIGHT


# Per repository: function, deliberately broken proposal, approved examples and
# independent checks. Neither the checks nor a replacement patch enter the model prompt.
SCENARIOS = [
    (FREIGHT, {
        "freight": ("shipping_fee", "def shipping_fee(amount):\n    return 0 if amount > 99 else 8",
                    [(99, 0), (98, 8)], [(100, 0), (12, 8)]),
        "packing": ("box_count", "def box_count(quantity):\n    return quantity // 6",
                    [(7, 2), (6, 1)], [(1, 1), (12, 2), (13, 3)])}),
    (ATTENDANCE, {
        "attendance": ("overtime", "def overtime(minutes):\n    return minutes - 480",
                       [(510, 30), (400, 0)], [(479, 0), (480, 0), (481, 1)]),
        "allowance": ("meal_tickets", "def meal_tickets(hours):\n    return (hours + 3) // 4",
                      [(8, 2), (7, 1)], [(3, 0), (4, 1), (13, 3)])}),
    (CUSTOMER, {
        "parking": ("parking_fee", "def parking_fee(minutes):\n    return 0 if minutes < 30 else 5",
                    [(30, 0), (31, 5)], [(1, 0), (29, 0), (45, 5), (101, 5)]),
        "rewards": ("earned_points", "def earned_points(yuan):\n    return (yuan + 9) // 10",
                    [(19, 1), (20, 2)], [(0, 0), (9, 0), (10, 1), (40, 4), (58, 5)])}),
]
OWNER = Actor("模拟复核人", "lab", "owner", "reviewer")
EDITOR = Actor("模拟产品经理", "lab", "editor", "author")


def denied(action):
    try:
        action()
    except PlatformError as error:
        assert error.status == 409, str(error)
        return error.status
    raise AssertionError("unexpected approval")


def verify_snapshot(app, stored, specs):
    group = stored["commit_group"]
    commits = {c["repo"]: c["commit"] for c in group["commits"]}
    values = [(repo, name, arg, expected) for repo, (name, _, _, pairs) in specs.items() for arg, expected in pairs]
    check = """
import json, runpy, sys
for repo, name, arg, expected in json.loads(sys.argv[1]):
    value = runpy.run_path(repo + "/service.py")[name](arg)
    assert type(value) is type(expected) and value == expected, (repo, name, arg)
"""
    with app.tracked.group_snapshot(OWNER.workspace, commits, group=group["id"], tasks=stored["tasks"]) as root:
        binding = RepoBinding(root, (sys.executable, "-I", "-B", "-c", check, json.dumps(values)), "独立抽验")
        code, _, _ = app.tracked.check_snapshot(binding, root, (), isolated=True)
        if code:
            raise AssertionError("reviewed examples passed but independent checks failed")
        return dict(additional_checks=len(values), files={repo: sha256((root/repo/"service.py").read_bytes()).hexdigest()
                                                          for repo in specs})


def deliver(directory, source, specs):
    repos = list(specs)
    calls, fixtures = [], []
    started = monotonic()

    def initial(model, requirement, base, files, **kwargs):
        repo = requirement["repository"]
        assert not requirement.get("repair") and repo not in fixtures and set(files) == {"service.py"}
        fixtures.append(repo)
        original = files["service.py"]
        proposal = original.rstrip() + "\n\n\n" + specs[repo][1] + "\n"
        return {"edits": [dict(path="service.py", old=original, new=proposal)]}, {"request": "fixture-" + repo}

    def observe(model, body, response):
        assert models.is_local(model) and model["runtime"] == "managed-qwen" and model["id"] == models.QWEN_ID
        operation = body["response_format"]["json_schema"]["name"]
        assert operation in ("acceptance_examples", "source_edits")
        if response is None:
            repo = None
            if operation == "source_edits":
                payload = json.loads(body["messages"][-1]["content"])
                repo = payload["repository"]
                assert repo in repos and all(specs[other][0] not in str(payload) for other in repos if other != repo)
            calls.append(dict(operation=operation, repo=repo, model=model["id"]))
        else:
            assert response["usage"]["total_tokens"] > 0
            calls[-1].update(request=response["id"], usage=response["usage"])

    app = Platform(directory, tracked_repos={}, development_proposal=initial)
    maintenance.register_bootstrap(app.store, (OWNER, EDITOR))

    def op(action, actor=OWNER, **payload):
        return app.apply(actor, action, payload)

    def stored():
        with app.store.transaction(write=False) as db:
            return app.store.load(db, OWNER.workspace)["runs"][key]

    title = source.splitlines()[0].removeprefix("# ")
    project = op("create_project", name=title, mode="new", repos=",".join(repos))["id"]
    op("set_access_grant", project=project, kind="member", subject=EDITOR.identity, repos=repos,
       environments={"test": ["read"]})
    for person in op("configure_employees"):
        op("set_access_grant", project=project, kind="employee", subject=access.employee_id(person),
           repos=repos, write_repos=repos if person["role"] == "业务系统开发" else [],
           environments={"test": ["test"]} if person["role"] == "测试" else {})
    rid = op("create_requirement", project=project, title=title, source=source)["id"]
    base = dict(requirement=rid, version=1)
    op("confirm", **base)
    report = dict(**base, title=title, identities="simulated", review="simulated", initial="fixture",
                  source_sha256=sha256(source.encode()).hexdigest(), calls=calls, production_release=False)
    with model_transport.observe_chat(observe, require_authorization=True):
        draft = op("generate_acceptance_cases", EDITOR, **base)
        assert draft["status"] == "pending" and len(calls) == 1
        report["pending_denied"] = denied(lambda: op("start_delivery", **base))
        wanted = [(repo, name, [arg], expected) for repo, (name, _, pairs, _) in specs.items()
                  for arg, expected in pairs]
        actual = [(c["repo"], c["function"], c["args"], c["expected"]) for c in draft["cases"]]
        # Business-only text does not prescribe the service bindings. The reviewer
        # may correct them but must not change a single generated argument or result.
        report.update(generated=draft["cases"], reviews=[])
        candidates = []
        for row, extracted, target in zip(draft["cases"], actual, wanted, strict=True):
            assert json.dumps(extracted[2:]) == json.dumps(target[2:]), extracted
            for field, value in zip(("repo", "function"), target):
                if row[field] != value:
                    assert source == CUSTOMER, extracted
                    report["reviews"].append(dict(id=row["id"], field=field, before=row[field], after=value))
            candidates.append(dict(row, repo=target[0], function=target[1]))
        approval = op("review_acceptance_cases", **base, token=draft["token"], decision="approve",
                      note="模拟复核，逐条核对原文、仓库、方法与期望", cases=candidates)
        assert approval["status"] == "approved" and approval["cases"] == candidates
        report.update(cases=approval["cases"], reviewed=approval["token"])
        key = op("start_delivery", **base)["key"]
        op("start_workflow", run=key, development_model=models.QWEN_ID,
           source_paths="\n".join(r + ":service.py" for r in repos), dependencies=repos[1]+":"+repos[0])
        stale = None
        for _ in range(18):
            if not app.dispatch.tick():
                break
            view = app.view(OWNER)["runs"][key]
            gate = view["business_gate"]
            if gate["history"] and not stale:
                first = gate["history"][0]
                assert not first["passed"] and gate["status"] == "repairing"
                assert {r["repo"] for r in first["results"] if not r["passed"]} == set(repos)
                assert view["completion"]["confirmation"] is None and len(calls) == 1
                with app.store.transaction(write=False) as db:
                    state = app.store.load(db, OWNER.workspace)
                    run = state["runs"][key]
                    stale = manual_completion._form(db, state, run, OWNER, project, run["commit_group"])
                report["failure_denied"] = denied(lambda: op("complete_delivery", **stale))
        final = app.view(OWNER)["runs"][key]
        gate = final["business_gate"]
        if gate["status"] != "passed":
            print(json.dumps(dict(calls=calls, gate=gate, flow=final["workflow"]["stages"]),
                             ensure_ascii=False), file=sys.stderr)
            raise AssertionError("repair did not pass")
        assert fixtures == repos and final["workflow"]["status"] == "completed"
        assert {c["repo"] for c in calls if c["operation"] == "source_edits"} == set(repos)
        report.update(rounds=len(final["workflow"]["repairs"]), history=gate["history"])
        first, last = gate["history"][0], gate["history"][-1]
        assert first["group"] != last["group"] == final["commit_group"]["id"]
        assert first["plan_sha256"] == last["plan_sha256"] and first["script_sha256"] == last["script_sha256"]
        for before, after in zip(first["commits"], last["commits"], strict=True):
            assert before["repo"] == after["repo"] and before["base"] == after["base"]
            assert before["commit"] != after["commit"]
        for row in gate["history"]:
            assert all(row["template"][s]["passed"] and row["template"][s]["group"] == row["group"]
                       for s in ("review", "test"))
        assert all(r["passed"] for r in last["results"])
        report.update(verify_snapshot(app, stored(), specs))
        report["stale_denied"] = denied(lambda: op("complete_delivery", **stale))
        record = op("complete_delivery", **final["completion"]["confirmation"])
        assert record["group"] == final["commit_group"]
        report.update(group=record["group"], simulated_completion=True, elapsed=round(monotonic()-started, 2))
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions for verification")
    for document, repositories in SCENARIOS:
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(deliver(Path(tmp), document, repositories), ensure_ascii=False), flush=True)
