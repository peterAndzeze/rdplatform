"""Local-only Java impact exercise. Run python3 -B -m tests.java_graph_live.

All projects, repositories, people and reviews are disposable simulations.
The managed Qwen requests, Git commits, checks and JVM observations are real.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import select
import subprocess
import sys
import tempfile
from time import monotonic

from rdplatform import access, maintenance, manual_completion, models, model_transport, rule_java, rule_runtime
from rdplatform.domain import PlatformError
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.tracked import IntegrationBinding, RepoBinding
from tests import test_contract_journey as catalog
from tests.decision_graph_live import OWNER, EDITOR, QA, ROLES
from tests.delivery_timing import measure
from tests.workspace_cleanup import cleanup_workspace

TITLE = "门店订单部分取消"
RULES = """BR-01 退款时限为7天。
BR-02 券状态以首次受理时间为准。
BR-03 库存释放数量为本次取消数量。"""
OLD = """BR-01 退款时限为14天。
BR-02 券状态以支付回执时间为准。
BR-03 库存释放数量为整单数量。"""
SCOPE = """# 验收标准
- AC-01 POST /orders/cancel 五件取消三件，返回剩余两件"""
PREVIOUS = SCOPE + """
- AC-02 按 BR-03 核对 order.cancelled 五件取消三件返还五件。
- AC-03 按 BR-02 核对回执超时则不再返还。
- AC-04 按 BR-01 核对第十四天可办理次日拒绝。
# 业务规则
""" + OLD
CURRENT = SCOPE + """
- AC-02 按 BR-03 核对 order.cancelled 五件取消三件仅返还三件。
- AC-03 按 BR-02 核对首次受理时券仍有效即使回执超时仍可使用。
- AC-04 按 BR-01 核对第七天可办理次日拒绝。
# 业务规则
""" + RULES
DEPS = "orders:stock\nstore:orders"
FILES = dict(store="Store.java", orders="Orders.java", stock="Inventory.java")
SERVICES = {"store-gateway": ["store"], "order-engine": list(FILES)}
EXPECTED = dict(stock="cancelledQty", coupon="acceptedAt", refund="7")
PRIOR = dict(stock="orderQty", coupon="paidAt", refund="14")
AC = dict(stock="AC-02", coupon="AC-03", refund="AC-04")
SOURCE = {
    "store": """final class Store {
    public static boolean cancel(int orderQty, int cancelledQty, long acceptedAt, long paidAt, long expiresAt) {
        return Orders.cancel(orderQty, cancelledQty, acceptedAt, paidAt, expiresAt);
    }
    static int refundDays() {
        return 7;
    }
    static boolean refundable(int age, int deadline) {
        return age >= 0 && age <= deadline;
    }
    public static int send(Channel channel) throws Exception {
        return channel.exchange();
    }
}
interface Channel { int exchange() throws Exception; }
interface Refund { int refundDays(); }
final class RefundRule implements Refund {
    public int refundDays() {
        return 14;
    }
}
""",
    "orders": """final class Orders {
    static boolean cancel(int orderQty, int cancelledQty, long acceptedAt, long paidAt, long expiresAt) {
        int days = Store.refundDays();
        int units = Inventory.release(orderQty, cancelledQty);
        return returnCoupon(acceptedAt, paidAt, expiresAt);
    }
    static boolean returnCoupon(long acceptedAt, long paidAt, long expiresAt) {
        return acceptedAt < expiresAt;
    }
    static int remaining(int orderQty, int cancelledQty) {
        return orderQty - cancelledQty;
    }
    static int receive(String kind, Refund time, Stock stock, Coupon coupon, int orderQty, int cancelledQty,
                       long acceptedAt, long paidAt, long expiresAt) {
        if (kind.equals("refund")) return time.refundDays();
        if (kind.equals("stock")) return stock.release(orderQty, cancelledQty);
        boolean valid = coupon.returnCoupon(acceptedAt, paidAt, expiresAt);
        return valid ? 1 : 0;
    }
}
interface Coupon { boolean returnCoupon(long acceptedAt, long paidAt, long expiresAt); }
final class CouponRule implements Coupon {
    public boolean returnCoupon(long acceptedAt, long paidAt, long expiresAt) {
        return paidAt < expiresAt;
    }
}
""",
    "stock": """final class Inventory {
    static int release(int orderQty, int cancelledQty) {
        return cancelledQty;
    }
}
interface Stock { int release(int orderQty, int cancelledQty); }
final class StockRule implements Stock {
    public int release(int orderQty, int cancelledQty) {
        return orderQty;
    }
}
""",
}
# Execution allow-list. Never compile an unchecked response or a user's repository.
FIXED = dict(store=SOURCE["store"].replace("return 14;", "return 7;"),
             orders=SOURCE["orders"].replace("paidAt <", "acceptedAt <"),
             stock=SOURCE["stock"].replace("return orderQty;", "return cancelledQty;"))


# A separate legacy snapshot for the five-day iteration. The displayed
# policy is up to date, but actual service calls still return seven days.
NEXT_SOURCE = dict(SOURCE, store=SOURCE["store"].replace("return 7;", "return 5;").replace("return 14;", "return 7;"))
NEXT_FIXED = dict(FIXED, store=FIXED["store"].replace("return 7;", "return 5;"))


def _probe(sources, *, next_version=False):
    """Only this pair of known snapshots can be executed, even after model changes."""
    if sources not in ((NEXT_SOURCE, NEXT_FIXED) if next_version else (SOURCE, FIXED)):
        raise ValueError("unrecognized Git snapshot")
    java = Path(rule_java.java_command())
    driver = Path(__file__).with_name("JavaGraphRpc.java")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for repo, text in sources.items():
            (root / FILES[repo]).write_text(text, encoding="utf-8")
        config = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      text=True, env={"HOME": folder, "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"})
        subprocess.run([java.with_name("javac"), "-proc:none", "-g", "-d", ".", *FILES.values(), driver],
                       check=True, timeout=30, **config)
        jvm = [java, "-Xmx96m", "-XX:ActiveProcessorCount=2", "-Djava.net.preferIPv4Stack=true"]
        args = ["v5"] if next_version else []
        with subprocess.Popen([*jvm, "JavaGraphRpc", *args], **config) as client:
            try:
                if not select.select([client.stdout], [], [], 20)[0]:
                    raise TimeoutError("client startup")
                ready = client.stdout.readline().strip()
                if not re.fullmatch(r"127\.0\.0\.1:\d{1,5} \d{1,5}", ready):
                    raise ValueError("unexpected loopback address: " + ready)
                address, port = ready.split()
                debug = f"-agentlib:jdwp=transport=dt_socket,server=n,suspend=y,address={address},timeout=10000"
                service = subprocess.run([*jvm, debug, "JavaGraphRpc", port], timeout=25, **config)
                output, _ = client.communicate(timeout=15)
                assert not client.returncode and not service.returncode, output + service.stdout
            finally:
                if client.poll() is None:
                    client.kill()
    raw = output.splitlines()
    records, scenarios = raw[:5], dict(row.split() for row in raw[5:])
    assert set(scenarios) == {"AC-01", *AC.values()} and set(scenarios.values()) <= {"true", "false"}
    assert len({row.split()[1] for row in records}) == 5
    return dict(records=records, scenarios={k:v == "true" for k,v in scenarios.items()},
                hashes={r:sha256(s.encode()).hexdigest() for r,s in sources.items()},
                driver=sha256(driver.read_bytes()).hexdigest())


def _traces(sample, commits):
    traces = {}
    for record in sample["records"][:3]:
        kind, trace, result, arguments, *frames = record.split()
        keys = {"refund": (), "stock": ("orderQty", "cancelledQty"),
                "coupon": ("acceptedAt", "paidAt", "expiresAt")}[kind]
        probe = dict(zip(keys, json.loads(arguments), strict=True))
        probe["result"] = int(result)
        chain = []
        for frame, via in zip(frames, ("entry", "rpc", "dynamic"), strict=True):
            path, method, line = frame.split(":")
            repo, = [r for r,p in FILES.items() if path == p]
            chain.append(dict(repo=repo, path=path, commit=commits[repo], method=method, line=int(line),
                              service="store-gateway" if not chain else "order-engine", transport=via,
                              span=secrets.token_hex(8), parent=chain[-1]["span"] if chain else ""))
        traces[kind] = dict(trace=trace, actual=rule_runtime.observed(kind, probe), probe=probe, chain=chain)
    return traces


def _driver(samples):
    # The registered check sandbox cannot run a JVM. Require an exact match to
    # independent JDI measurements. Both Git groups are also re-probed at runtime.
    controls = [(s["hashes"], s["scenarios"]) for s in samples.values()]
    return f"""from pathlib import Path
import hashlib, json, runpy, sys
from types import SimpleNamespace
manifest = Path(sys.argv[1])
data = json.loads(manifest.read_text())
files = {FILES!r}
repos = data["repositories"]
assert set(repos) == set(files)
hashes = {{k:hashlib.sha256((manifest.parent / v["path"] / files[k]).read_bytes()).hexdigest()
          for k,v in repos.items()}}
scenarios, = [results for known, results in {controls!r} if hashes == known]
# Check the registered order route and notification adapters in the same checkout.
modules = {{k: runpy.run_path(str(manifest.parent / v["path"] / "api.py")) for k,v in repos.items()}}
routes, listeners, notices = {{}}, {{}}, []
bus = SimpleNamespace(subscribe=lambda k, fn: listeners.update({{k: fn}}), publish=lambda k, n: listeners[k](n))
router = SimpleNamespace(post=lambda url: lambda fn: routes.setdefault(url, fn))
modules["stock"]["register"](bus, notices)
modules["orders"]["register"](router, bus)
remaining = modules["store"]["send"](SimpleNamespace(post=lambda url, units: routes[url](units)))
scenarios["AC-01"] &= remaining == 2
scenarios["AC-02"] &= notices == [3]
rows = [dict(id=k, passed=v) for k,v in scenarios.items()]
print(json.dumps(dict(group=data["group"], scenarios=rows)))
"""


def _register(root, samples, *, next_version=False):
    bindings = {}
    for repo, source in (NEXT_SOURCE if next_version else SOURCE).items():
        path = root / repo
        path.mkdir()
        GitWorkspace.git(path, "init", "--initial-branch=main", "--template=")
        (path / FILES[repo]).write_text(source, encoding="utf-8")
        # Same catalog and OpenAPI adapters as the platform contract suite.
        (path / "api.py").write_text(catalog.SOURCES[repo], encoding="utf-8")
        digest = samples["candidate"]["hashes"][repo]
        check = ("from pathlib import Path\nimport hashlib\n"
                 f"assert hashlib.sha256(Path({FILES[repo]!r}).read_bytes()).hexdigest() == {digest!r}\n")
        (path / "check.py").write_text(check, encoding="utf-8")
        if repo == "orders":
            (path / "openapi.json").write_text(json.dumps(catalog.spec()), encoding="utf-8")
        if repo == "store":
            (path / "joint.py").write_text(_driver(samples), encoding="utf-8")
        GitWorkspace.git(path, "add", ".")
        GitWorkspace.git(path, "commit", "-m", "Store cancellation v4 runtime" if next_version else "Store cancellation v2 runtime")
        bindings["lab", repo] = RepoBinding(path, (sys.executable, "-B", "check.py"))
    preset = {("lab", frozenset(FILES)): IntegrationBinding("store", "joint.py", TITLE)}
    app = Platform(root / "state", bindings, integration_bindings=preset)
    maintenance.register_bootstrap(app.store, (OWNER, EDITOR, QA))
    product = app.apply(OWNER, "register_product", dict(name="门店履约", purpose="门店售后与取消", projects=[]))
    project = app.apply(OWNER, "create_project", dict(name="门店订单", mode="existing",
                        repos=",".join(FILES), product=product["id"]))["id"]
    for repo in FILES:
        info = dict(project=project, repo=repo)
        scan = app.apply(OWNER, "preview_service_catalog", info)
        app.apply(OWNER, "review_service_catalog", dict(**info, expected_revision=scan["revision"],
                  proof=scan["proof"], owner="履约组", environment="联调", data_scope="订单行",
                  selected=[r["id"] for r in scan["candidates"]]))
    for employee in app.apply(OWNER, "configure_employees", {}):
        role = employee["role"]
        rights = {"测试": ["read", "test"], "研发": ["read"], "业务系统开发": ["read"]}.get(role)
        app.apply(OWNER, "set_access_grant", dict(project=project, kind="employee",
                  subject=access.employee_id(employee), repos=list(FILES),
                  write_repos=list(FILES) if role == "业务系统开发" else [],
                  environments={"test": rights} if rights else {}))
    for actor in (QA, EDITOR):
        app.apply(OWNER, "set_access_grant", dict(project=project, kind="member", subject=actor.identity,
                  repos=list(FILES), environments={"test": ["read", "test"] if actor == QA else ["read"]}))
    rule_runtime.configure(root / "state", "lab", project, SERVICES)
    return app, project, product["id"]


def _history(app, project, product):
    def create(pid, title, source):
        req = app.apply(OWNER, "create_requirement", dict(project=pid, title=title, source=source))
        assert app.apply(OWNER, "confirm", dict(requirement=req["id"], version=1))["source"] == source
        return req["id"]

    sibling = app.apply(OWNER, "create_project", dict(name="门店售后提醒", mode="existing",
                        repos="reminders", product=product))["id"]
    other = app.apply(OWNER, "create_project", dict(name="网店售后", mode="existing", repos="online"))["id"]
    rule = "# 业务规则\nBR-01 退款时限为14天。\n# 验收标准\n- AC-21 按 BR-01 在截止前发送售后提醒。"
    linked = create(sibling, "退款截止提醒", rule)
    outside = create(other, "网店到期提醒", rule)
    unrelated = create(sibling, "取件提醒", "BR-11 取件时限为7天。\n- AC-11 按 BR-11 发送提醒。")
    current = create(project, TITLE, SCOPE)
    app.apply(EDITOR, "revise", dict(requirement=current, source=PREVIOUS))
    assert app.apply(OWNER, "confirm", dict(requirement=current, version=2))["source"] == PREVIOUS
    return dict(requirement=current, version=3), dict(project=sibling, linked=linked, outside=outside, unrelated=unrelated)


def _design(app, base):
    sheet = app.apply(EDITOR, "preview_requirement_design", base)
    for item in sheet["items"]:
        repos = (["orders", "store"] if "AC-01" in item["text"] else
                 ["orders", "stock"] if "AC-02" in item["text"] else list(FILES))
        sheet = app.apply(EDITOR, "review_requirement_item", dict(**base, expected_revision=sheet["revision"],
                          item=item["id"], catalog_sha256=sheet["catalog"]["sha256"], decision="adopted", repos=repos))
    draft = app.apply(EDITOR, "save_requirement_design", dict(**base, expected_revision=sheet["revision"],
                      dependencies=DEPS, compatibility="保留原接口与错误码", release="沿用外部流水线"))
    plan = app.apply(OWNER, "approve_requirement_design", dict(**base, expected_revision=draft["revision"],
                     plan_sha256=draft["plan"]["sha256"]))["plan"]
    assert plan["status"] == "approved" and len(plan["tasks"]) == 3
    run = app.apply(OWNER, "start_delivery", dict(**base, design_sha256=plan["sha256"]))
    return plan, run["key"]


def _collect(app, ticket, control, *, next_version=False):
    assert set(ticket["commits"]) == set(FILES)
    sources = {}
    for repo, commit in ticket["commits"].items():
        binding = app.tracked._repository("lab", repo)
        sources[repo] = GitWorkspace.git(binding.path, "show", commit + ":" + FILES[repo], binary=True).stdout.decode()
    measured = _probe(sources, next_version=next_version)
    for field in ("hashes", "driver", "scenarios"):
        assert measured[field] == control[field]
    traces = _traces(measured, ticket["commits"])
    assert not {e["trace"] for e in traces.values()}.intersection(row.split()[1] for row in control["records"])
    rule_runtime.publish(app.store.path.parent, ticket, traces)
    return dict(**measured, traces=traces, commits=ticket["commits"], group=ticket["group"])


def _observe(calls):
    def observe(model, body, reply):
        assert models.is_local(model) and model["runtime"] == "managed-qwen" and model["id"] == models.QWEN_ID
        operation = body["response_format"]["json_schema"]["name"]
        assert operation in {"team_draft", "rule_java", "source_edits"}
        if reply is None:
            text = body["messages"][-1]["content"]
            call = dict(operation=operation, model=model["id"], digest=sha256(text.encode()).hexdigest())
            if operation == "source_edits":
                data = json.loads(text)
                req = data["requirement"]
                row, = req["rule_repairs"]
                repo = req["repository"]
                assert repo == row["repo"] and "chain" not in row
                assert row["commit"] == data["git_baseline"] and list(data["files"]) == [FILES[repo]]
                call.update(repo=repo, file=row["path"], method=row["method"], line=row["line"], base=row["commit"])
            if operation == "team_draft":
                data = json.loads(text)
                call.update(role=data["role"], context=data["decision_impact"])
            calls.append(call)
        else:
            call = calls[-1]
            assert operation == call["operation"] and reply["usage"]["total_tokens"] > 0
            call.update(request=reply["id"], tokens=reply["usage"]["total_tokens"])
            print(operation, call.get("repo", call.get("role", "")), call["tokens"], file=sys.stderr)
    return model_transport.observe_chat(observe)


def _share(app, current, roles, drafts, *, next_version=False):
    # Simulated signers confirm the policy and correct any generated commentary.
    # Never let a proposed sentence supply a commit, trace, or test verdict.
    final = len(drafts) == 4
    day = "五" if next_version else "七"
    notes = dict(questions=f"核对第{day}日截止、首次受理时的券有效性与当次取消件数。",
                 decisions="退款含截止日。券在受理时有效即可，恰好过期不返还。仅释放当次取消件数。",
                 rules=RULES.replace("7天", "5天") if next_version else RULES,
                 compatibility="保留原接口与消息，按确认的三条规则修复实际执行路径。",
                 commits="待三仓提交后核对研发联调回执。", checks="等待同组测试回执和动态路径复验。",
                 risks="需复测截止次日、券恰好到期及部分取消。" if not final else "限本次门店样例，未覆盖生产流量。")
    for role in roles:
        actor = {"engineering": OWNER, "qa": QA}.get(role, EDITOR)
        stage = app.apply(actor, "preview_team_outputs", current)["stages"][ROLES.index(role)]
        assert stage["role"] == role and stage["can_share"], stage["blocked"]
        if not final:
            draft = app.apply(actor, "draft_team_output", dict(**current, token=stage["token"], role=role))
            assert draft["model"] == models.QWEN_ID and draft["token"] == stage["token"]
            drafts[role] = draft["fields"]
        fields = dict(stage["suggestions"] if final else drafts[role])
        for k in fields:
            if k in ("commits", "checks"):
                fields[k] = stage["suggestions"][k] or notes[k]
            elif k in notes:
                # Keep model advice corroborated by the plan or missing-receipt warning.
                if not final and k in ("compatibility", "risks") and fields[k] == stage["suggestions"][k]:
                    fields[k] += "。" + notes[k]
                else:
                    fields[k] = notes[k]
            else:
                assert fields[k] == stage["suggestions"][k] and fields[k]
        board = app.apply(actor, "save_team_output", dict(**current, role=role, token=stage["token"],
                          expected_revision=stage["revision"], status="shared", fields=fields, reviewed=True))
        entry = board["stages"][ROLES.index(role)]["history"][-1]
        assert entry["reviewed"] and entry["status"] == "shared"


def _deny(app, actor, action, payload):
    try:
        app.apply(actor, action, payload)
    except PlatformError as exc:
        assert exc.status in (403, 404, 409), exc
        return dict(status=exc.status, reason=str(exc))
    raise AssertionError(f"{action} was not blocked")


def _execute(app, form, script):
    app.apply(OWNER, "start_workflow", form)
    for _ in range(20):
        if not app.dispatch.tick():
            break
    run = app.view(OWNER)["runs"][form["run"]]
    flow = run["workflow"]
    assert flow["status"] == "completed", flow["stages"]
    group = run["commit_group"]
    assert {row["repo"] for row in group["commits"]} == set(FILES)
    assert all(row["commit"] != row["base"] for row in group["commits"])
    for role in ("integration_review", "integration_validation"):
        proof = run[role]
        assert proof["group"] == group["id"] and proof["commits"] == group["commits"]
        assert proof["passed"] and proof["script_sha256"] == sha256(script.encode()).hexdigest()
    evidence = run["release_evidence"]
    assert len(evidence["contracts"]) == 4 and all(x["passed"] for x in evidence["contracts"])
    assert {r["id"] for r in evidence["scenarios"]} == {"AC-01", *AC.values()}
    assert all(r["review"] and r["test"] for r in evidence["scenarios"])
    assert not run["completion"]["confirmation"]
    return run


def _check_impact(views, related, baseline, candidate, calls):
    for key, signed in (("changed", 0), ("products", 2), ("before", 2), ("reviewed", 4),
                        ("pending", 2), ("receipt", 2), ("after", 4)):
        impact = views[key]["impact"]
        assert [r["role"] for r in impact["roles"] if r["status"] == "reviewed"] == ROLES[:signed], key
        assert related["unrelated"] not in str(impact) and related["outside"] not in str(impact)
        if key in ("before", "reviewed", "pending"):
            assert impact["java"] and not impact["feedback"]["verified"]
    final = views["after"]["impact"]
    feedback = final["feedback"]
    assert final["status"] == "verified" and feedback["verified"] and not feedback["reusable"]
    assert feedback["scenario_receipts"] and feedback["passed"] == feedback["total"] == 3
    assert feedback["group"] == candidate["group"]
    assert {r["key"] for r in final["changes"]} == set(AC)
    for row in final["changes"]:
        kind = row["key"]
        assert row["criteria"] == [AC[kind]]
        case, = row["cases"]
        assert case["id"] == AC[kind] and case["status"] == "passed"
        if kind == "refund":
            edge, = row["related"]
            assert edge["cross_project"] and edge["project"] == related["project"]
            assert edge["requirement"] == related["linked"] and edge["criteria"] == ["AC-21"]
        else:
            assert not row["related"]
        for locations, snapshot in ((row["code"], baseline), (row["corrections"], candidate)):
            assert sorted(e["mode"] for e in locations) == ["runtime", "static"]
            runtime, = [e for e in locations if e["mode"] == "runtime"]
            observed = snapshot["traces"][kind]["chain"]
            assert len(observed) == 3
            for hop, measured in zip(runtime["chain"], observed, strict=True):
                assert all(measured[k] == v for k,v in hop.items())
            for point in locations:
                assert all(snapshot["commits"][h["repo"]] == h["commit"] for h in point["chain"])
    typed = [c["context"] for c in calls if c["operation"] == "team_draft"]
    assert len(typed) == 4
    for n, context in enumerate(typed):
        assert len(context["changes"]) == 3 and related["linked"] not in str(context)
        for item in context["changes"]:
            if n < 2:
                assert not {"locations", "cases"}.intersection(item)
            else:
                assert item["locations"] and item["cases"] and "commit" not in str(item["locations"])


def deliver(root):
    started = monotonic()
    views, workspaces, drafts, calls, denied = {}, {}, {}, [], {}
    with measure() as setup:
        controls = dict(baseline=_probe(SOURCE), candidate=_probe(FIXED))
        assert controls["baseline"]["scenarios"] == {"AC-01": True, **dict.fromkeys(AC.values(), False)}
        assert all(controls["candidate"]["scenarios"].values())
        app, project, product = _register(root, controls)
        current, related = _history(app, project, product)
        grant = dict(project=related["project"], kind="member", subject=EDITOR.identity)
        for actor in (EDITOR, QA):
            app.apply(OWNER, "set_access_grant", dict(project=related["project"], kind="member",
                      subject=actor.identity, repos=["reminders"], environments={"test": ["read"]}))
        peer = dict(requirement=related["linked"], version=1)

    def capture(name, base=current, actor=OWNER):
        board = app.apply(actor, "preview_team_outputs", base)
        views[name], workspaces[name] = board, app.view(actor)
        return board

    phase_ms = {}
    last = monotonic()

    def mark(stage):
        nonlocal last
        ending = monotonic()
        phase_ms[stage] = round((ending-last)*1000, 3)
        last = ending

    with _observe(calls), measure() as timing:
        app.apply(EDITOR, "revise", dict(requirement=current["requirement"], source=CURRENT))
        assert app.apply(OWNER, "confirm", current)["source"] == CURRENT
        capture("changed")
        _share(app, current, ROLES[:2], drafts)
        capture("products")
        mark("requirements_product")
        plan, key = _design(app, current)
        form = dict(run=key, dependencies=DEPS, development_model=models.QWEN_ID,
                    source_paths="\n".join(f"{r}:{p}" for r,p in FILES.items()))
        info = capture("ready")["implementation"]
        assert info["can_scan"]
        mark("design")
        baseline = _collect(app, info["runtime"]["challenge"], controls["baseline"])
        assert baseline["commits"] == {t["repo"]: t["baseline"] for t in plan["tasks"]}
        args = dict(**current, token=info["token"])
        app.apply(OWNER, "audit_rule_code", args)
        disputed = capture("disputed")["implementation"]
        assert disputed["status"] == "disputed" and not disputed["findings"]
        assert {r["kind"]: r["actual"] for r in disputed["runtime"]["static"]} == EXPECTED
        assert {r["kind"]: r["actual"] for r in disputed["locations"]} == PRIOR
        denied["disputed"] = _deny(app, OWNER, "start_workflow", form)
        choice = dict(**current, token=disputed["token"], reason="按本版规则修复实际运行的三个动态实现，保留静态预览。")
        app.apply(OWNER, "resolve_runtime_rule", choice)
        before = capture("before")["implementation"]
        assert before["status"] == "repair" and len(before["findings"]) == 3
        denied["no_signatures"] = _deny(app, OWNER, "start_workflow", form)
        assert denied["no_signatures"]["status"] == 409 and "复核" in denied["no_signatures"]["reason"]
        mark("baseline_audit")
        _share(app, current, ROLES[2:], drafts)
        capture("reviewed")
        mark("engineering_qa")
        run = _execute(app, form, _driver(controls))
        group = run["commit_group"]
        info = capture("pending")["implementation"]
        assert info["can_retest"]
        mark("commits_joint_checks")
        with app.store.transaction(write=False) as db:
            state = app.store.load(db, "lab")
            release = manual_completion._form(db, state, state["runs"][key], OWNER, project, group)
        denied["no_retest"] = _deny(app, OWNER, "complete_delivery", release)
        candidate = _collect(app, info["runtime"]["challenge"], controls["candidate"])
        assert candidate["group"] == group["id"]
        assert candidate["commits"] == {c["repo"]:c["commit"] for c in group["commits"]}
        result = app.apply(OWNER, "retest_rule_code", dict(**current, token=info["token"]))
        assert result["implementation"]["status"] == "verified"
        assert {r["kind"]: r["actual"] for r in result["implementation"]["corrections"]} == EXPECTED
        capture("receipt")
        mark("candidate_retest")
        denied["replay"] = _deny(app, OWNER, "retest_rule_code", dict(**current, token=info["token"]))
        denied["no_final_review"] = _deny(app, OWNER, "complete_delivery", release)
        assert "复核" in denied["no_final_review"]["reason"]
        _share(app, current, ROLES[2:], drafts)
        capture("after")
        mark("final_review")
        assert workspaces["after"]["runs"][key]["completion"]["confirmation"] == release

    with measure() as checks:
        _check_impact(views, related, baseline, candidate, calls)
        neighbor = capture("peer", peer)
        back, = neighbor["incoming"]
        assert back["project"] == project and back["requirement"] == current["requirement"]
        assert back["version"] == current["version"] and back["criteria"] == ["AC-04"]
        assert back["target_criteria"] == ["AC-21"] and back["target_line"] == 2
        assert not neighbor["implementation"] and not any(s["revision"] for s in neighbor["stages"])
        assert current["requirement"] not in str(neighbor["stages"])
        old = capture("granted", actor=EDITOR)
        assert related["linked"] in str(old["impact"])
        app.apply(OWNER, "revoke_access_grant", grant)
        denied["peer"] = _deny(app, EDITOR, "preview_team_outputs", peer)
        restricted = capture("restricted", actor=EDITOR)
        assert related["linked"] not in str(restricted)
        stale = dict(**current, role="intake", token=old["stages"][0]["token"])
        denied["stale_form"] = _deny(app, EDITOR, "draft_team_output", stale)
        assert denied["stale_form"]["status"] == 409
        app.apply(OWNER, "complete_delivery", release)
        capture("done")
        assert workspaces["done"]["runs"][key]["completion"]["current"]["group"] == group
        app.apply(OWNER, "revoke_access_grant", dict(project=project, kind="member", subject=QA.identity))
        revoked = capture("revoked")
        assert not revoked["impact"]["feedback"]["verified"] and revoked["implementation"]["status"] == "stale"
        assert not capture("peer_restricted", peer, actor=QA).get("incoming")
    approvals = {k:v for k,v in timing["counts"].items() if k in {"confirm", "save_team_output",
                 "review_requirement_item", "approve_requirement_design", "resolve_runtime_rule", "answer_assistance"}}
    metrics = dict(simulated_reviews=approvals, interventions=sum(approvals.values()), real_human_reviews=None,
                   additional_answers=approvals.get("answer_assistance", 0), model_calls=len(calls),
                   repairs=run["workflow"]["round"]-1, first_pass=run["workflow"]["round"] == 1,
                   elapsed_ms=timing["elapsed_ms"], phases=phase_ms, baseline_findings=len(before["findings"]),
                   simulated_design_entries=timing["counts"]["save_requirement_design"],
                   simulated_completion=checks["counts"]["complete_delivery"])
    assert metrics["model_calls"] == sum(v for k,v in timing["counts"].items() if k.startswith("model."))
    assert {r.get("repo") for r in calls if r["operation"] == "source_edits"} == set(FILES)
    return dict(project=project, current=current, related=related, plan=plan, run=key, group=group,
                baseline=baseline, candidate=candidate, controls=controls, drafts=drafts, calls=calls,
                receipts={k:run[k] for k in ("integration_review", "integration_validation", "release_evidence")},
                views=views, workspaces=workspaces, denied=denied, metrics=metrics, timing=timing,
                simulated_controls={"reviewers": True, "completion": True, "production_release": False},
                setup=setup, checks=checks, elapsed_ms=round((monotonic()-started)*1000, 3))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    sandbox = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(Path(sandbox.name)), ensure_ascii=False))
    finally:
        cleanup_workspace(sandbox)
