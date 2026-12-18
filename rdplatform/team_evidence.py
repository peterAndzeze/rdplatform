"""Role-specific draft material. The caller must authorize the project and its delivery evidence."""

import difflib
import json
import re
from hashlib import sha256

from . import business_gates, manual_completion, quality_gates, release_evidence, requirement_impact, requirement_review
from .git_workspace import GIT_OBJECT_ID


ROLES = [
    dict(id="intake", name="需求分析师", output="需求说明", roles=["产品"],
         duty="厘清谁遇到了什么问题，标出本次范围与待确认事项。",
         fields=[
             dict(id="scope", label="业务范围", hint="写清目标用户、触发场景、本次目标与不做的事项"),
             dict(id="changes", label="版本变化", hint="说明新增、变更和取消的内容，首版写明现状与目标"),
             dict(id="questions", label="澄清清单", hint="列明问题、需确认的人与时限，若无请说明核对范围"),
         ]),
    dict(id="product", name="产品经理", output="产品规格", roles=["产品"],
         duty="把业务目标变为可实施的规则、边界与验收标准。",
         fields=[
             dict(id="rules", label="业务规则", hint="写明前置条件、操作流程、状态变化和异常边界"),
             dict(id="decisions", label="产品决策", hint="逐项回答上游疑问，说明取舍、依据与适用条件"),
             dict(id="acceptance", label="验收标准", hint="按 AC 编号列出给定条件、用户动作和可检查的结果"),
         ]),
    dict(id="engineering", name="研发工程师", output="研发方案", roles=["业务系统开发", "研发"],
         duty="明确各仓的实现边界、依赖顺序和联调依据。",
         fields=[
             dict(id="tasks", label="分仓任务", hint="按仓库列出规则、改动范围、前置依赖和负责人"),
             dict(id="compatibility", label="接口与兼容", hint="说明请求、响应、消息或数据结构变化及旧版兼容策略"),
             dict(id="commits", label="提交与联调", hint="列出提交组与联调回执，尚未执行时写明计划和阻塞项"),
         ]),
    dict(id="qa", name="测试工程师", output="测试方案", roles=["测试"],
         duty="逐项复核验收标准，记录同组提交的验证结果和剩余风险。",
         fields=[
             dict(id="scenarios", label="测试场景", hint="对应每个 AC 写出数据准备、步骤、预期及异常分支"),
             dict(id="checks", label="验证回执", hint="记录实测提交、脚本与结果，未执行时注明待验证范围"),
             dict(id="risks", label="风险与回归", hint="列出失败项、影响范围和复测安排，说明尚未覆盖的条件"),
         ]),
]

# Do not propagate credential snippets pasted into source text, notes or URLs.
_SENSITIVE = re.compile(
    r"""(?:password|passwd|secret|token|api[_ -]?key|authorization|密码|密钥|口令|令牌)["']?\s*[:=：]"""
    r"|bearer\s+\S+|https?://[^/\s@]+@|gh[pousr]_[a-z0-9]+|github_pat_|sk-[a-z0-9_-]{12,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----", re.I)


def _draft(fields, sources, *pins):
    # A change beyond the displayed excerpt still invalidates the review.
    raw = json.dumps([pins, fields, sources], sort_keys=True, separators=(",", ":"))
    suggestions = {}
    for key, values in fields.items():
        value = "\n".join(v for v in values if v).strip()
        if _SENSITIVE.search(value):
            value = ""
        elif len(value) > 2000:
            value = value[:1980] + "\n… 请核对完整原文"
        suggestions[key] = value
    return {"suggestions": suggestions, "sources": sources, "fingerprint": sha256(raw.encode()).hexdigest()}


def _plan(req, version, sheet, digest):
    plan = sheet.get("plan")
    if (plan and plan["status"] in ("draft", "approved") and plan["source_sha256"] == digest
            and plan["requirement"] == req["id"] and plan["version"] == version["number"]
            and plan["based_on"] == sheet["revision"] - int(plan["status"] == "approved")
            and requirement_impact._intact(plan)):
        return plan
    return None


def _delivery(state, req, number, repos):
    key = f"{req['id'].lower()}-v{number}"
    run = state.get("runs", {}).get(key)
    if (run and run.get("key") == key and run["requirement"] == req["id"] and run["version"] == number
            and all(task["repo"] in repos for task in run["tasks"])):
        return run
    return {}


def _joint(run, group, stage):
    review = stage == "review"
    receipt = run.get("integration_review" if review else "integration_validation")
    workflow = run.get("workflow") or {}
    development = workflow.get("development") or {}
    script = (development.get("integration") or run.get("integration") or {}).get("sha256")
    if (not receipt or not script or receipt.get("script_sha256") != script
            or receipt.get("group") != group["id"] or receipt.get("commits") != group["commits"]):
        return ""
    if run.get("release_policy") and not release_evidence._matches(run, stage, receipt):
        return ""
    name = "研发联调" if review else "测试联调"
    if receipt.get("passed") is False:
        return name + "失败"
    if receipt.get("passed") is True and receipt.get("returncode") == 0:
        if not review and not release_evidence.eligible(run):
            return ""
        return name + "通过"
    return ""


def _results(state, run):
    """Return selected, version-bound facts only. Never copy logs, PR URLs or model inputs."""
    commits, checks, risks = [], [], []
    if not run:
        return commits, checks, risks
    if run.get("kind") != "tracked":
        current = {t["repo"]: (t.get("change") or {}).get("commit") for t in run["tasks"]}
        if (current and all(GIT_OBJECT_ID.fullmatch(v or "") for v in current.values())
                and run.get("test_commits") == current):
            commits.extend(f"演练 · {r} · {v}" for r, v in current.items())
            for item in run.get("tests", []):
                checks.append(f"演练 · {item['id']} " + ("通过" if item["passed"] is True else "失败"))
                if item["passed"] is False:
                    risks.append(f"{item['id']} 演练失败，需复测")
        return commits, checks, risks
    group = manual_completion._registered_group(state, run)
    if not group:
        risks.append("当前版本缺少可核对的完整 Git 提交组")
        return commits, checks, risks
    commits.append(group["id"])
    commits.extend(f"{c['repo']} · {c['commit']}" for c in group["commits"])
    if review := _joint(run, group, "review"):
        commits.append(review)
        if "失败" in review:
            risks.append(review + "，需修复后复测")
    if test := _joint(run, group, "test"):
        checks.append(test)
        if "失败" in test:
            risks.append(test + "，需修复后复测")
        elif gate := release_evidence.gate(run):
            checks.extend(f"{s['id']} 同组场景通过" for s in gate["scenarios"])
    elif business_gates.failure(run):
        checks.append("模板联调通过，业务验收失败")
        for row in run[business_gates.RECEIPTS][-1]["results"]:
            if not row["passed"]:
                risks.append(f"{row['id']} · {row['repo']} 业务验收失败，需修复后复测")
    elif len(group["commits"]) > 1:
        risks.append("缺少与当前提交组及固定脚本匹配的测试联调回执")
    if business_gates.POLICY in run and business_gates.passed(run):
        checks.extend(f"{r['id']} · {r['repo']} 业务验收通过" for r in run[business_gates.RECEIPTS][-1]["results"])
    expected = {c["repo"]: c["commit"] for c in group["commits"]}
    validation = run.get("validation") or []
    if (len(validation) == len(expected)
            and {r["repo"]: r["commit"] for r in validation} == expected):
        for row in validation:
            if row.get("passed") is True and row.get("returncode") == 0:
                checks.append(f"{row['repo']} 仓库检查通过")
            elif row.get("passed") is False:
                checks.append(f"{row['repo']} 仓库检查失败")
                risks.append(f"{row['repo']} 检查失败，需复测")
    if run.get("quality_policy") and not quality_gates.deployment_passed(run):
        risks.append("安全与质量门禁尚未通过，需核对同组回执")
    if checks:
        checks.insert(0, group["id"])
    return commits, checks, risks


def _source_items(req, version, project, sheet, link):
    rows = requirement_review.public(req, version, project, sheet)["items"]
    scope, rules, scenarios, questions, decisions = [], [], [], [], []
    for row in rows:
        text = row["text"]
        if row["kind"] == "clarification":
            questions.append(text)
        if row["kind"] == "requirement":
            scope.append(text)
        if row["decision"] == "dismissed":
            continue
        if row["kind"] == "scenario":
            scenarios.append(text)
        elif row["kind"] != "clarification":
            rules.append(text)
        if row["decision"] == "adopted" and row["note"]:
            decisions.append(f"原文第 {row['start_line']} 行 · {row['note']}")
    check = link.get("check") or {}
    for i, question in enumerate(link.get("questions", [])):
        if question.get("attachment"):
            continue
        questions.append(question["text"])
        if i < len(check.get("answers", ())):
            answer = check["answers"][i]
            if answer["decision"] == "answered":
                decisions.append(f"{question['text']} {answer['note']}")
    return scope, rules, scenarios, questions, decisions


def evidence(state, req, version):
    """Build data for one exact revision, with independent provenance for each role."""
    project = state["projects"][req["project"]]
    number = version["number"]
    digest = sha256(version["source"].encode()).hexdigest()
    link = state.get("document_links", {}).get(f"{req['id']}/{number}", {})
    if (link.get("requirement"), link.get("number"), link.get("source_sha256")) != (req["id"], number, digest):
        link = {}
    sheet = state.get("requirement_reviews", {}).get(req["id"], {}).get(str(number), {})
    sources = [f"{req['id']} · v{number}"]
    if link:
        sources.append(f"{link['document']} · v{link['version']}")
    pins = (state["workspace"], req["project"], req["id"], number, digest, link.get("digest"))
    scope, rules, scenarios, questions, decisions = _source_items(req, version, project, sheet, link)
    diff = version.get("diff", [])
    if number > 1 and not diff:
        previous = req["revisions"][number - 2]
        diff = list(difflib.unified_diff(previous["source"].splitlines(), version["source"].splitlines()))
    changes = [line for line in diff[2:] if line.startswith(("+", "-"))]
    intake = _draft(dict(scope=[req["title"], *scope], changes=changes, questions=questions), sources, *pins)
    product_sources = list(sources)
    if check := link.get("check"):
        product_sources.append(f"文档核对 · 第 {check['revision']} 次")
    product = _draft(dict(rules=rules, decisions=decisions, acceptance=scenarios), product_sources, *pins)

    run = _delivery(state, req, number, {r["name"] for r in project["repos"]})
    plan = _plan(req, version, sheet, digest)
    work_sources = list(product_sources)
    tasks, compatibility = [], []
    if plan:
        status = "已批准" if plan["status"] == "approved" else "待审批"
        work_sources.append(f"设计{status} · {plan['sha256'][:12]}")
        compatibility.append(plan["compatibility"])
        for task in plan["tasks"]:
            needs = "、".join(task["requires"])
            tasks.append(f"{task['repo']} · " + (f"依赖 {needs}" if needs else "无前置仓库"))
        for row in plan["clauses"]:
            if row["repos"]:
                tasks.append("、".join(row["repos"]) + " · " + row["text"])
            tasks.extend(row.get("document_notes", []))
        scenarios = [r["text"] for r in plan["clauses"] if r["kind"] == "scenario"]
    elif run:
        tasks = [f"{row['id']} · {row['repo']}" for row in run["tasks"] if row.get("id")]
    elif check:
        for fact, choice in zip(link.get("facts", []), check.get("decisions", [])):
            if choice["decision"] == "adopted":
                tasks.append("待审批 · " + "、".join(choice["repos"]) + " · " + fact["text"])
                if choice["note"]:
                    tasks.append(choice["note"])
    if run:
        work_sources.append(f"交付 · {run['key']}")
        development = (run.get("workflow") or {}).get("development") or {}
        script = (development.get("integration") or run.get("integration") or {}).get("sha256")
        if script and re.fullmatch("[a-f0-9]{64}", script):
            work_sources.append("联调脚本 · " + script[:12])
    commits, checks, risks = _results(state, run)
    work_pins = (*pins, (plan or {}).get("sha256"))
    engineering = _draft(dict(tasks=tasks, compatibility=compatibility, commits=commits),
                         work_sources, *work_pins)
    qa = _draft(dict(scenarios=scenarios, checks=checks, risks=risks),
                work_sources, *work_pins, run.get("evidence_revision"), run.get("commit_group"))
    return dict(intake=intake, product=product, engineering=engineering, qa=qa)
