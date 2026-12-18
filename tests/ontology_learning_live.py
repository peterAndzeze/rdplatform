"""Exercise project decision reuse with real managed Qwen and disposable two-repo projects.

Run with python3 -B -m tests.ontology_learning_live. No model stubs or external
services. Answers, reviews, identity changes and the day past expiry are simulated.
Each arm verifies signed approval records, Git commits, receipts and withheld tests.
"""
from datetime import timedelta
import json
from pathlib import Path
import re
import shutil
import tempfile
from unittest.mock import patch

from rdplatform import assistance_memory, maintenance
from rdplatform.decision_ontology import policy_key
from rdplatform.domain import PlatformError
from rdplatform.platform import Platform
from tests.decision_learning_live import EDITOR, OWNER, _check, _document, _execute, _observe, _probes, _setup
from tests.delivery_timing import measure
from tests.workspace_cleanup import cleanup_workspace


# Policy oracles and counterexamples stay in this harness. The platform receives
# only the document until a real waiting checkpoint requests the owner's answer.
SCENARIOS = (
    dict(subject="馆外借阅", attribute="册数上限", other="馆内借阅",
         repo="library", service="借阅", function="can_borrow",
         titles=("图书馆柜台借阅登记", "自助终端借书校验"),
         clauses=("馆外借阅的册数上限沿用原标准。", "馆外借阅的册数上限按现行规定执行。"),
         rule="借阅册数不超过上限时允许借出并返回1，超出时返回0。",
         measure="借阅册数", unit="本", examples=((5, 1), (11, 0)), seed_examples=((3, 1), (10, 0)),
         threshold="7本", checks=((6, 1), (7, 1), (8, 0)),
         answer="馆外借阅的册数上限为7本。", alternate="馆外借阅的册数上限为8本。"),
    dict(subject="团体参观", attribute="成团人数下限", other="研学参观",
         repo="museum", service="参观", function="can_form_group",
         titles=("博物馆团队预约", "展厅现场组团"),
         clauses=("团体参观的成团人数下限沿用原标准。", "团体参观按现行成团人数下限执行。"),
         rule="参观人数达到下限即成团，成团返回1，未成团返回0。",
         measure="参观人数", unit="人", examples=((16, 1), (8, 0)), seed_examples=((18, 1), (6, 0)),
         threshold="12人", checks=((11, 0), (12, 1), (13, 1)),
         answer="团体参观的成团人数下限为12人。", alternate="团体参观的成团人数下限为15人。"),
    dict(subject="设备返厂", attribute="登记时限", other="设备返修",
         repo="factory", service="返厂", function="can_register",
         titles=("返厂接收单录入", "维修站批量登记"),
         clauses=("设备返厂的登记时限沿用原标准。", "设备返厂沿用原登记时限。"),
         rule="从签收起算，含截止点，时限内可登记返回1，超时返回0。",
         measure="间隔", unit="小时", examples=((30, 1), (55, 0)), seed_examples=((20, 1), (60, 0)),
         threshold="36小时", checks=((35, 1), (36, 1), (37, 0)),
         answer="设备返厂的登记时限为36小时。", alternate="设备返厂的登记时限为48小时。"),
)


def _with_key(scenario):
    return dict(scenario, topic=policy_key(scenario["subject"], scenario["attribute"]))


def _verify_item(item, scenario):
    assert item["key"].startswith("policy-") and item["key"] == scenario["topic"]
    assert item["topic"] == scenario["attribute"]
    policy = item["policy"]
    assert all(policy[k] == scenario[k] for k in ("subject", "attribute", "unit")), policy
    assert policy["relation"] == scenario["attribute"][-2:] and not policy["condition"]
    if item["status"] == "ask":
        assert scenario["attribute"] in item["question"] and scenario["threshold"] not in item["question"]


def _arm(path, project, scenario, arm, expiry):
    calls = []
    reuse = arm == "learned"
    variant = "seed" if arm == "seed" else "target"
    with _observe(calls), measure() as timing:
        run = _execute(path, project, scenario, variant, reuse=reuse, expiry=expiry)
    item = run["item"]
    _verify_item(item, scenario)
    assert [c["operation"] for c in calls[:2]] == ["acceptance_examples", "ambiguity_scan"]
    assert ("memory" in calls[1]["evidence"]) == reuse
    assert {c["repo"] for c in calls[2:]} == {scenario["repo"], "notice"}
    for call in calls[2:]:
        assert call["operation"] == "source_edits" and call["method_sha256"]
        if call["repo"] == "notice":
            assert not call["decisions"]
            continue
        decision, = call["decisions"]
        required = dict(criterion=item["criterion"], topic=scenario["attribute"], value=scenario["threshold"])
        optional = {k: item["policy"][k] for k in ("subject", "relation")}
        assert required.items() <= decision.items() <= (required | optional).items(), decision
    assert run["additional_checks"] == len(scenario["checks"]) + 2
    assert timing["counts"]["confirm"] == timing["counts"]["review_acceptance_cases"] == 1
    assert sum(n for k, n in timing["counts"].items() if k.startswith("model.")) == len(calls)
    assert abs(timing["elapsed_ms"] - sum(timing["stage_ms"].values())) < 0.05
    return dict(run, calls=calls, timing=timing)


def _safety(path, project, scenario, expiry):
    # Independent negative probes stay out of both delivery arms' answer, repair and time totals.
    calls = []
    with _observe(calls), measure() as timing:
        result = _probes(path, project, scenario, expiry)
        for key in ("conflict", "explicit", "expired"):
            _verify_item(result[key], scenario)
        assert "memory" not in calls[-1]["evidence"]
        app = Platform(path, tracked_repos={})
        other = scenario["other"]
        clauses = tuple(c.replace(scenario["subject"], other) for c in scenario["clauses"])
        sibling = _with_key(dict(scenario, clauses=clauses, subject=other))
        assert sibling["topic"] != scenario["topic"]
        _, unrelated, sibling_item = _check(app, project, sibling, "target", "ask")
        _verify_item(sibling_item, sibling)
        assert "memory" not in calls[-1]["evidence"] and scenario["answer"] not in str(unrelated)

        # Expiry's last day is inclusive. After revoke and regrant, both the pinned
        # review and the underlying signed answer must remain unusable.
        with patch.object(assistance_memory, "today", return_value=expiry):
            base, draft, fresh = _check(app, project, scenario, "target", "resolved")
            assert "memory" in calls[-1]["evidence"]
            assert [x["text"] for x in fresh["evidence"] if x["kind"] == "memory"] == [scenario["answer"]]
            maintenance.register_bootstrap(app.store, (EDITOR,))
            maintenance.register_bootstrap(app.store, (EDITOR, OWNER))
            try:
                app.apply(OWNER, "review_acceptance_cases", dict(**base, token=draft["token"], decision="approve"))
            except PlatformError as error:
                assert error.status == 409
            else:
                raise AssertionError("revoked authority unexpectedly accepted after regrant")
            _, blocked, revoked = _check(app, project, scenario, "target", "ask")
            _verify_item(revoked, scenario)
            assert "memory" not in calls[-1]["evidence"] and scenario["answer"] not in str(blocked)
    assert [c["operation"] for c in calls] == ["acceptance_examples", "ambiguity_scan"] * 6
    return dict(result, different_subject=sibling_item, fresh=fresh, revoked=revoked,
                revoked_approval=409, calls=calls, timing=timing)


def _compare(directory, scenario, index):
    hidden_inputs = {x for x, _ in scenario["checks"]}
    for variant in ("seed", "target"):
        _, source = _document(scenario, variant)
        inputs = re.findall(r"([0-9]+)\s*" + re.escape(scenario["unit"]), source)
        assert hidden_inputs.isdisjoint(map(int, inputs))
    cold, warm = directory / "control", directory / "learning"
    project = _setup(Platform(cold, tracked_repos={}), scenario)
    shutil.copytree(cold, warm)
    expiry = assistance_memory.today() + timedelta(days=7)
    # Seed cost is reported separately. Alternate the order of paired deliveries.
    seed = _arm(warm, project, scenario, "seed", expiry)
    order = ["learned", "cold"] if index % 2 else ["cold", "learned"]
    pair = {arm: _arm(cold if arm == "cold" else warm, project, scenario, arm, expiry) for arm in order}
    baseline, follow = pair["cold"], pair["learned"]
    assert baseline["bases"] == seed["bases"] == follow["bases"]
    assert baseline["source_sha256"] == follow["source_sha256"] != seed["source_sha256"]
    assert len({r["requirement"] for r in (baseline, seed, follow)}) == 3
    assert baseline["cases"] == follow["cases"] and seed["title"] != follow["title"]
    assert baseline["history"][0]["script_sha256"] == follow["history"][0]["script_sha256"]
    assert {r["args"][0] for r in seed["cases"] if r["repo"] == scenario["repo"]}.isdisjoint(
        r["args"][0] for r in follow["cases"] if r["repo"] == scenario["repo"])
    assert seed["requirement"] in next(r["label"] for r in follow["item"]["evidence"] if r["kind"] == "memory")
    probes = _safety(warm, project, scenario, expiry)
    return dict(topic=scenario["topic"], subject=scenario["subject"], attribute=scenario["attribute"],
                project=project, valid_until=expiry.isoformat(), order=order, withheld=scenario["checks"],
                cold=baseline, seed=seed, learned=follow, probes=probes)


def deliver(directory):
    results = [_compare(Path(directory) / s["repo"], _with_key(s), i) for i, s in enumerate(SCENARIOS)]
    counts = {arm: {metric: sum(r[arm]["counters"][metric] for r in results)
                    for metric in ("answers", "revisions", "repairs", "reused")}
              for arm in ("cold", "seed", "learned", "probes")}
    for arm, count in counts.items():
        runs = [r[arm] for r in results]
        count.update(elapsed_ms=round(sum(r["timing"]["elapsed_ms"] for r in runs), 3),
                     model_calls=sum(len(r["calls"]) for r in runs),
                     tokens=sum(c["tokens"] for r in runs for c in r["calls"]))
        if arm != "probes":
            count.update(confirmations=sum(r["timing"]["counts"]["confirm"] for r in runs),
                         approvals=sum(r["timing"]["counts"]["review_acceptance_cases"] for r in runs),
                         first_pass=sum(len(r["history"]) == 1 for r in runs))
    return dict(identities="simulated", approval="simulated", answers="simulated", clock="simulated-expiry",
                production_release=False, scenarios=results, counts=counts)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions to run acceptance")
    tmp = tempfile.TemporaryDirectory()
    try:
        print(json.dumps(deliver(tmp.name), ensure_ascii=False), flush=True)
    finally:
        cleanup_workspace(tmp)
