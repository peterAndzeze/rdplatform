"""Local Qwen comparison. Use python -m tests.replay_document_routing on an isolated test machine."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import re
import tempfile
import time

from rdplatform import maintenance, requirement_design
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
if __package__:
    from .routing_independent import INDEPENDENT, RULE_SCENARIOS as BLIND_RULES
    from .routing_validation import RULE_SCENARIOS, VALIDATION
    from .workspace_cleanup import cleanup_workspace
    from .routing_samples import HISTORY, HOLDOUT
else:
    from routing_independent import INDEPENDENT, RULE_SCENARIOS as BLIND_RULES
    from routing_validation import RULE_SCENARIOS, VALIDATION
    from workspace_cleanup import cleanup_workspace
    from routing_samples import HISTORY, HOLDOUT

LABELS = RULE_SCENARIOS | BLIND_RULES
TYPES = {
    "deadline": "时限|多长时间|多久|几分钟|多少分钟|截止|最迟|多少时间",
    "count": "次数|重试几次|多少次|几次",
    "threshold": "阈值|门槛|界限|分界|多少积分|达到多少|大于多少",
    "interval": "间隔|频率|周期|多久|每隔",
}


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@contextmanager
def isolated():
    directory = tempfile.TemporaryDirectory()
    try:
        yield directory.name
    finally:
        cleanup_workspace(directory)


def expect_blocked(act, auth, **extra):
    try:
        act("confirm", **auth, **extra)
    except PlatformError as exc:
        assert exc.status == 409 and "核对" in str(exc)
        return exc.status
    raise AssertionError("Unexpected confirmation without the current review")


def journey(platform, act, peer, doc, key, view, sample):
    """Use the predeclared reviewer labels only after scoring the raw suggestions."""
    title, _, rules, scenarios, owners, gaps = sample
    rule_owners = [owners[i] for i in LABELS[title]]
    by_id = {s.split()[0]: repo for s, repo in zip(scenarios, owners, strict=True)}
    proof = {**key, "digest": view["digest"], "comment_revision": doc["comment_revision"]}
    platform.apply(peer, "approve_document", proof)
    target = act("transfer_document", **proof)["review"]["target"]
    base = {k: target[k] for k in ("requirement", "version")}
    link = platform.view(peer)["document_links"]["{requirement}/{version}".format(**base)]
    auth = {**base, "document_digest": link["confirmation"]}
    before = expect_blocked(act, auth)
    decisions, answers = [], []
    for fact in link["facts"]:
        repo = by_id[fact["id"]] if fact["kind"] == "scenario" else rule_owners[rules.index(fact["text"])]
        decisions.append(dict(decision="adopted", repos=[repo], note=""))
    for q in link["questions"]:
        answer = next((text for n, kind, text in gaps if q["excerpt"] == rules[n-1]
                       and re.search(TYPES[kind], q["text"])), None)
        answers.append(dict(decision="answered" if answer else "dismissed",
                            note=answer or "模拟评审范围未包含该事项，保留原文。"))
    check = act("review_document_suggestions", **auth, expected_revision=0, decisions=decisions, answers=answers)
    stale = expect_blocked(act, auth, check_revision=0)
    version = act("confirm", **auth, check_revision=check["revision"])
    assert hashlib.sha256(version["source"].encode()).hexdigest() == link["source_sha256"]
    sheet = act("preview_requirement_design", **base)
    for row in sheet["items"]:
        assert row["decision"] == "pending"
        choices = row["proposed_repos"]
        assert choices, row
        sheet = act("review_requirement_item", **base, expected_revision=sheet["revision"],
                    item=row["id"], decision="adopted", repos=choices)
    order = list(dict.fromkeys(rule_owners))
    dependency = f"{order[1]}:{order[0]}" if len(order) == 2 else ""
    plan = act("save_requirement_design", **base, expected_revision=sheet["revision"],
               dependencies=dependency, compatibility="兼容现有调用方", release="交外部 CI/CD，人工完成")
    digest = plan["plan"]["sha256"]
    act("approve_requirement_design", **base, expected_revision=plan["revision"], plan_sha256=digest)
    run = act("start_delivery", **base, design_sha256=digest)
    tasks = [task["repo"] for task in run["tasks"]]
    assert tasks == order, (tasks, order)
    delivery = requirement_design.delivery_requirement(platform.view(peer), run)["source"]
    parts = dict(part.split("\n", 1) for part in delivery.split("\n## ")[1:])
    for text, repo in zip(rules + scenarios, rule_owners + owners, strict=True):
        assert [r for r, body in parts.items() if text in body] == [repo], (text, parts)
    for n, _, answer in gaps:
        assert [r for r, body in parts.items() if answer in body] == [rule_owners[n-1]], (answer, parts)
    return dict(**base, blocked=[before, stale], reviewed=len(decisions), answers=answers, tasks=tasks,
                plan_sha256=digest, task_input_sha256=fingerprint(parts), dependency=dependency)


def measure(sample, execute):
    title, repos, rules, scenarios, owners, gaps = sample
    blocks = [{"type": "heading1", "text": title}]
    if sample in HISTORY:
        blocks.extend([{"type": "paragraph", "text": text} for text in ("\n".join(rules), "；".join(scenarios))])
    else:
        blocks.extend({"type": "bullet", "text": text} for text in rules + scenarios)
    with isolated() as directory:
        platform = Platform(directory, tracked_repos={})
        author = Actor("模拟产品", "store-demo", "owner", "author")
        peer = Actor("模拟评审", "store-demo", "editor", "peer")
        maintenance.register_bootstrap(platform.store, [author, peer])

        def act(action, **payload):
            return platform.apply(author, action, payload)
        project = act("create_project", name=title, repos=",".join(repos), mode="new")["id"]
        act("set_access_grant", project=project, kind="member", subject=peer.identity, environments={}, repos=list(repos))
        doc = act("save_document", project=project, title=title, expected_version=0, blocks=blocks)
        key = dict(document=doc["id"], version=1)
        start = time.monotonic()
        view = act("analyze_document", **key)["review"]
        duration = round(time.monotonic() - start, 3)
        result = view["analysis"]
        assert result["model"] == "local-qwen" and result["usage"]["total_tokens"] > 0
        selected = [s["repo"] for s in result["scenarios"]]
        assert [s["id"] for s in result["scenarios"]] == [s.split()[0] for s in scenarios]
        questions = result["questions"]
        matched = [source for source, kind, _ in gaps if any(
            q["excerpt"] == rules[source-1] and re.search(TYPES[kind], q["text"]) for q in questions)]
        proof = dict(title=title, input_sha256=fingerprint([title, repos, blocks]),
                     labels_sha256=fingerprint([sample, LABELS[title], TYPES]),
                     seconds=duration, model=result["model_name"], usage=result["usage"],
                     rules=len({r["text"] for r in result["rules"]} & set(rules)), total_rules=len(rules),
                     rule_repos=result.get("rule_repos"), tasks=result["tasks"], recommendations=selected,
                     expected=owners, hits=sum(a == b for a, b in zip(selected, owners, strict=True)),
                     rule_expected=[owners[i] for i in LABELS[title]],
                     questions=questions, found=len(matched), required=len(gaps))
        if execute:
            proof["journey"] = journey(platform, act, peer, doc, key, view, sample)
        return proof


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journey", action="store_true")
    args = parser.parse_args()
    groups = (("history", HISTORY), ("holdout", HOLDOUT), ("validation", VALIDATION), ("independent", INDEPENDENT))
    for group, samples in groups:
        for sample in samples:
            record = dict(group=group, simulated=True, **measure(sample, args.journey))
            print(json.dumps(record, ensure_ascii=False), flush=True)
