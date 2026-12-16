"""Read local business knowledge and its recorded, fixed-version evidence."""

import hashlib
import json
import re
from html import escape
from subprocess import SubprocessError
from urllib.parse import quote

from . import access, document_review, maintenance, tracked_knowledge
from .domain import CASE_V2, REPOS, PlatformError, entity, seed
from .git_workspace import SLUG


ENVIRONMENTS = {"workspace": "工作空间记录", "local_verified": "本地已验证环境",
                tracked_knowledge.BASELINE_SCOPE: "接入基线",
                **{key: "当前已验收" + label for key, (_, label) in tracked_knowledge.VERIFIED.items()}}
STAGES = {"promotion": "营销侧验证", "integration": "三仓联调", "release": "本地发布复验",
          "engineering": "研发联调", "testing": "测试联调", "repository": "仓库测试"}
CHANGE_LABELS = {"added": "新增", "removed": "删除"}
CASE_REQUIREMENT = "REQ-042"
CASE_TOPIC = re.compile(
    r"过期券|券.{0,4}过期|首次受理|\bac-03\b|券.{0,4}(?:未|没(?:有)?|不)返|(?:未|没(?:有)?|不)返(?:还)?(?:优惠)?券"
)
GIT_ERRORS = (OSError, SubprocessError, ValueError, UnicodeError)


def _scope(params):
    version = params.get("version", "")
    compare = params.get("compare_version", "")
    if any(value != "" and not re.fullmatch(r"[1-9][0-9]{0,8}", str(value)) for value in (version, compare)):
        raise PlatformError("需求版本须为正整数", 400)
    environment = params.get("environment") or "workspace"
    if not isinstance(environment, str) or environment not in ENVIRONMENTS:
        raise PlatformError("没有这个证据环境", 400)
    repo = params.get("repo", "")
    baseline = environment == tracked_knowledge.BASELINE_SCOPE
    if not isinstance(repo, str) or (repo and (not baseline or not SLUG.fullmatch(repo))):
        raise PlatformError("请选择接入基线内的仓库", 400)
    if baseline and (version or compare or params.get("requirement")):
        raise PlatformError("接入基线按项目和仓库查询", 400)
    if compare and (not version or not params.get("requirement") or int(compare) == int(version)
                    or environment != "workspace"):
        raise PlatformError("请在工作空间记录中选择同一需求的两个不同版本", 400)
    q = params.get("q", "")
    if not isinstance(q, str) or len(q) > 200:
        raise PlatformError("搜索内容须为 200 字以内的文本", 400)
    return {"project": params.get("project"), "requirement": params.get("requirement") or "",
            "version": int(version) if version else None, "compare_version": int(compare) if compare else None,
            "environment": environment, "q": q.strip(), **({"repo": repo} if baseline else {})}


def _rules(requirement, rev):
    source = rev["source"].splitlines()
    start = 0
    for section in rev["sections"]:
        lines = section["body"].splitlines()
        start = next((i for i in range(start, len(source)) if source[i] == lines[0]), start)
        end = start
        for line in lines[1:]:
            end = next((i for i in range(end + 1, len(source)) if source[i] == line), end)
        req = requirement["id"]
        version = rev["number"]
        href = f"#requirements/{quote(req, safe='')}/{version}"
        source_href = f"{href}/source/{start + 1}" if requirement.get("sample") and (
            version == 1 or rev["source"] == CASE_V2) else href
        yield {**section, "requirement": req, "requirement_title": requirement["title"], "version": version,
               "filename": rev["filename"] or "在线录入", "from_line": start + 1, "to_line": end + 1,
               "anchor": f"rule-{req}-v{version}-L{start + 1}",
               "requirement_href": href, "source_href": source_href}
        start = end + 1


def _matches(terms, value):
    value = value.casefold()
    return all(term in value for term in terms)


def _git_evidence(git, workspace, run, repos):
    commits, lines, gaps = {}, [], []
    delivery_href = f"#delivery/{quote(run['key'], safe='')}"
    for task in run["tasks"]:
        repo, change = task["repo"], task.get("change")
        if repo not in REPOS or repo not in repos or not change or change.get("repo") != repo:
            continue
        commit = change.get("commit", "")
        try:
            sources = {path: git.read(workspace, repo, commit, path) for path in ("service.py", "contract.txt")}
        except GIT_ERRORS:
            gaps.append(f"{repo} 的固定提交或源文件无法读取。")
            continue
        common = {"repo": repo, "commit": commit, "review": change["review"],
                  "version": run["version"], "delivery_href": delivery_href}
        commits[repo] = {**common, "anchor": f"git-{repo}-{commit}"}
        for path, source in sources.items():
            lines.extend({**common, "path": path, "line": number, "content": content,
                          "anchor": f"git-{repo}-{path.replace('.', '-')}-{number}"}
                         for number, content in enumerate(source.splitlines(), 1) if content.strip())
    return commits, lines, gaps


def _acceptance_row(row, stage, commits, delivery_href):
    if not row or not isinstance(row.get("observed"), dict) or not isinstance(row.get("expected"), dict):
        return None
    return {"id": "AC-03", "stage": stage, "title": row.get("title") or "营销侧过期券验证",
            "observed": row["observed"], "expected": row["expected"], "commits": commits,
            "passed": row["passed"] is True and row["observed"] == row["expected"],
            "anchor": f"acceptance-{stage}", "delivery_href": delivery_href}


def _release_evidence(git, workspace, run, group, checked):
    release = run.get("release") or {}
    if release.get("status") != "verified" or release.get("flag_open") is not True:
        return None, None, "当前版本暂无开关已开启的本地发布验证。"
    if (set(group) != set(REPOS) or run.get("test_commits") != group
            or release.get("commits", group) != group or not checked):
        return None, None, "已登记的发布缺少同一提交组的 AC-03 联调证据。"
    href = f"#delivery/{quote(run['key'], safe='')}"
    rows = release.get("recovery_tests", [])
    recovery = _acceptance_row(next((row for row in rows if row["id"] == "AC-03"), None), "release", group, href)
    if not recovery or not recovery["passed"] or not all(row["passed"] is True for row in rows):
        return None, None, "当前版本的本地发布复验缺少通过的 AC-03。"
    receipts = release.get("services") or {}
    if set(receipts) != set(group):
        return None, None, "当前版本缺少完整的三仓发布回执。"
    artifacts = []
    for task in run["tasks"]:
        repo = task["repo"]
        if repo not in group:
            continue
        try:
            installed = git.read_install(workspace, run["key"], task["change"])
        except GIT_ERRORS:
            return None, None, f"{repo} 的已安装制品无法与 Git 提交核对。"
        expected = {"state": "installed", "commit": group[repo],
                    "sha256": hashlib.sha256(installed.encode()).hexdigest(), "path": f"{run['key']}/{repo}.json"}
        if any(receipts[repo].get(key) != value for key, value in expected.items()):
            return None, None, f"{repo} 的发布回执与已安装制品不一致。"
        artifacts.append({"repo": repo, **expected})
    latest = next((event for event in reversed(release.get("history", [])) if event["status"] == "verified"), {})
    return {"status": "verified", "flag_open": True, "label": ENVIRONMENTS["local_verified"],
            "version": run["version"], "anchor": "release-local", "delivery_href": href,
            "id": release.get("id"), "environment": release.get("environment"), "verified_at": latest.get("at"),
            "artifacts": artifacts}, recovery, None


def _case_evidence(platform, workspace, run, repos, *, test_read):
    commits, lines, gaps = _git_evidence(platform.git, workspace, run, repos)
    group = {repo: change["commit"] for repo, change in commits.items()}
    href = f"#delivery/{quote(run['key'], safe='')}"
    promo = group.get("promotion-service")
    verification = next((task.get("verification") or {} for task in run["tasks"]
                         if task["repo"] == "promotion-service"), {})
    marketing = None
    if promo and verification.get("case") == "AC-03" and verification.get("commit") == promo:
        marketing = _acceptance_row(verification, "promotion", {"promotion-service": promo}, href)
    integrated = None
    if test_read and set(group) == set(REPOS) and run.get("test_commits") == group:
        row = next((test for test in run.get("tests", []) if test["id"] == "AC-03"), None)
        integrated = _acceptance_row(row, "integration", group, href)
    release, recovery, release_gap = None, None, None
    if test_read and set(group) == set(REPOS):
        release, recovery, release_gap = _release_evidence(platform.git, workspace, run, group,
                                                           bool(integrated and integrated["passed"]))
        if not integrated:
            gaps.append("当前版本暂无同一提交组的 AC-03 联调结果。")
    if "promotion-service" in repos and not marketing:
        gaps.append("当前版本暂无绑定营销提交的 AC-03 回执。")
    if release_gap:
        gaps.append(release_gap)
    return {"commits": list(commits.values()), "lines": lines,
            "acceptance": [row for row in (marketing, integrated, recovery) if row], "release": release, "gaps": gaps}


def _diagram(rev, rules, evidence):
    if rev["source"] != CASE_V2:
        return None
    integration = next((row for row in evidence["acceptance"] if row["stage"] == "integration" and row["passed"]), None)
    if not integration:
        return None
    observed = integration["observed"]
    if (observed.get("remaining"), observed.get("coupon"), observed.get("coupon_returns")) != (0, "expired", 0):
        return None

    def refs(repo, token):
        return [{"anchor": row["anchor"], "label": f"{row['path']} 第 {row['line']} 行"}
                for row in evidence["code"] if row["repo"] == repo and row["path"] == "service.py"
                and token in row["content"]][:1] or [
                    {"anchor": row["anchor"], "label": row["repo"] + " 提交"}
                    for row in evidence["commits"] if row["repo"] == repo]

    citations = [{"anchor": row["anchor"], "label": "需求规则"} for row in rules if row["title"] == "业务规则"]
    citations += [{"anchor": row["anchor"], "label": "AC-03 发布复验" if row["stage"] == "release" else "AC-03 联调"}
                  for row in evidence["acceptance"] if row["stage"] in {"integration", "release"} and row["passed"]]
    return {"title": "AC-03 过期券处理顺序", "note": "订单生成取消事件后，库存和营销分别消费该事件。",
            "steps": [
                {"title": "订单确认剩余商品全部取消", "detail": "订单记录首次受理时间，剩余数量为 0。",
                 "refs": refs("store-order", '"accepted_at":')},
                {"title": "库存按取消数量释放", "detail": f"AC-03 实际共释放 {observed['inventory_released']} 件库存。",
                 "refs": refs("stock-service", 'event["items"]')},
                {"title": "营销关闭过期券绑定", "detail": "首次受理时间已到券的过期时点，AC-03 实际返券 0 次。",
                 "refs": refs("promotion-service", 'coupon_expires_at') + citations},
            ]}


def query(platform, actor, params):
    """Read confirmed versions and local evidence for an authenticated workspace."""
    with platform.store.transaction(write=False) as db:
        actor = maintenance.refresh_actor(db, actor)
        state = platform.store.load(db, actor.workspace) or seed(actor.workspace)
        if params.get("environment") != tracked_knowledge.BASELINE_SCOPE:
            return _query_snapshot(platform, actor, state, params)

    result = _query_snapshot(platform, actor, state, params)
    scope = result["scope"]
    project = scope["project"]
    selected = (scope["repo"],) if scope["repo"] else ()
    with platform.store.transaction(write=False) as db:
        current_actor = maintenance.refresh_actor(db, actor)
        current = platform.store.load(db, actor.workspace) or seed(actor.workspace)
        access.require(current, current_actor, project, repos=selected)
        repos = access.permissions(actor, state, project)["repos"]
        if set(access.permissions(current_actor, current, project)["repos"]) != set(repos) or (
            current["projects"][project].get("onboarding") != state["projects"][project].get("onboarding")
        ):
            raise PlatformError("接入基线或仓库授权已变化，请重新查询", 409)
    return result


def _query_snapshot(platform, actor, state, params):
    project = entity(state["projects"], params.get("project"), "项目")
    scope = _scope(params)
    project_id = project["id"]
    access.require(state, actor, project_id)
    output = {"scope": scope, "project_name": project["name"], "environment_label": ENVIRONMENTS[scope["environment"]],
              "rules": [], "code": [], "commits": [], "acceptance": [], "release": None, "diagram": None, "gaps": [],
              "comparison": None}
    if scope["environment"] == tracked_knowledge.BASELINE_SCOPE:
        return {**output, **tracked_knowledge.find_baseline(platform, state, actor, project, scope)}
    grants = access.permissions(actor, state, project_id)
    if scope["environment"] == "local_verified":
        access.require(state, actor, project_id, repos=access.project_repositories(project), environment="test")
    if verified := tracked_knowledge.VERIFIED.get(scope["environment"]):
        access.require(state, actor, project_id, repos=access.project_repositories(project), environment=verified[0])
    requirements = {req["id"]: req for req in state["requirements"].values()
                    if req["project"] == project_id and document_review.visible_requirement(state, actor, req)}
    if scope["requirement"]:
        req = entity(requirements, scope["requirement"], "需求")
        requirements = {req["id"]: req}
    versions = [(req, rev) for req in requirements.values() for rev in req["revisions"]
                if rev["status"] == "confirmed" and scope["version"] in {None, rev["number"]}]
    if scope["requirement"] and scope["version"] and not versions:
        raise PlatformError("此需求版本不存在或尚未确认", 404)
    terms = scope["q"].casefold().split()
    case_topic = bool(CASE_TOPIC.search(scope["q"].casefold()))
    rules = [row for req, rev in versions for row in _rules(req, rev)
             if _matches(terms, " ".join((req["title"], req["id"], row["title"], row["body"])))
             or (case_topic and req["id"] == CASE_REQUIREMENT and rev["source"] == CASE_V2)]
    if scope["environment"] == "workspace":
        output["rules"] = rules
    if compare := scope["compare_version"]:
        req, selected = versions[0]
        other = next((rev for rev in req["revisions"] if rev["status"] == "confirmed" and rev["number"] == compare), None)
        if other is None:
            raise PlatformError("对比版本不存在或尚未确认", 404)
        output["comparison"] = tracked_knowledge.compare(platform, state, project_id, actor, req, other, selected)
    if scope["environment"] != "local_verified":
        tracked = tracked_knowledge.find(platform, state, actor, project_id, versions, rules, scope)
        if verified:
            output.update(tracked)
            output["rules"] = output.pop("matched_rules", [])
            return output
    else:
        tracked = {}
    _query_case(platform, actor, state, project_id, grants, scope, versions, rules, terms, case_topic, output)
    if tracked:
        for key in ("code", "commits", "acceptance", "gaps"):
            output[key].extend(tracked[key])
        output["diagram"] = output["diagram"] or tracked["diagram"]
    return output


def _query_case(platform, actor, state, project_id, grants, scope, versions, rules, terms, case_topic, output):
    cases = [rev for req, rev in versions if req["id"] == CASE_REQUIREMENT and req.get("sample")]
    evidence_cases = [rev for rev in cases if f"req-042-v{rev['number']}" in state["runs"]]
    matched_cases = [rev for rev in evidence_cases if any(
        row["version"] == rev["number"] and row["requirement"] == CASE_REQUIREMENT for row in rules)]
    current = max(matched_cases or evidence_cases or cases, key=lambda rev: rev["number"], default=None)
    if current and scope["version"] is None:
        missing = [rev["number"] for rev in cases if rev["number"] > current["number"]]
        if missing:
            output["gaps"].append(f"交付证据来自 v{current['number']}。更高版本暂无本地案例证据。")
    if current is None:
        if scope["environment"] == "local_verified":
            output["gaps"].append("当前项目和版本范围暂无本地发布验证。")
        return
    run = state["runs"].get(f"req-042-v{current['number']}")
    case_rules = [row for row in rules if row["requirement"] == CASE_REQUIREMENT and row["version"] == current["number"]]
    if not run or run.get("requirement") != CASE_REQUIREMENT or run.get("version") != current["number"]:
        if case_rules or scope["requirement"] == CASE_REQUIREMENT or scope["environment"] == "local_verified":
            output["gaps"].append(f"需求 v{current['number']} 暂无交付证据。")
        return
    repos = set(grants["repos"])
    test_read = access.allowed(state, actor, project_id, environment="test")
    evidence = _case_evidence(platform, actor.workspace, run, repos, test_read=test_read)
    if scope["environment"] == "local_verified" and evidence["release"] is None:
        output["gaps"] = evidence["gaps"]
        return
    anchors = {'"accepted_at":', 'event["items"]', "coupon_expires_at"}
    code = [line for line in evidence["lines"]
            if (terms and _matches(terms, f"{line['repo']} {line['path']} {line['content']}"))
            or ((not terms or case_topic) and (line["path"] == "contract.txt" or any(
                anchor in line["content"] for anchor in anchors)))]
    if case_rules or code or not terms:
        output.update(code=code[:40], commits=evidence["commits"], acceptance=evidence["acceptance"],
                      release=evidence["release"], gaps=output["gaps"] + evidence["gaps"])
        if scope["environment"] == "local_verified":
            output["rules"] = case_rules
        if set(access.repositories(run)).issubset(repos):
            output["diagram"] = _diagram(current, case_rules, output)


_EXPORT_STYLE = """
:root{font:16px/1.6 system-ui,sans-serif;color:#182c44;background:#f4f7fb}
body{max-width:65rem;margin:auto;padding:clamp(1rem,4vw,3rem);overflow-wrap:anywhere}
h1,h2,h3{line-height:1.28;margin:0 0 .65rem} p{margin:.5rem 0}
section{background:white;border:1px solid #d7e1ef;border-radius:12px;margin:1.2rem 0;padding:1.2rem}
article{border-top:1px solid #e2e9f2;margin-top:1rem;padding-top:1rem}
article:target{outline:2px solid #315eac;outline-offset:4px} a{color:#194b9e}
.sequence{padding:0;list-style:none;counter-reset:step}
.sequence li{position:relative;padding:.2rem 0 1.2rem 2.8rem;margin-left:1rem;border-left:2px solid #a7bce2;counter-increment:step}
.sequence li:last-child{border-left-color:transparent;padding-bottom:0}
.sequence li::before{content:counter(step);display:grid;place-items:center;position:absolute;left:-1rem;top:0;width:1.85rem;height:1.85rem;border-radius:50%;background:#254e92;color:white;font-weight:700}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3fb;padding:.65rem;border-radius:6px}
"""


def export_html(platform, actor, params, *, origin=""):
    """Generate a standalone export after checking the same scope and evidence again."""
    result = query(platform, actor, params)
    scope = result["scope"]
    safe_origin = origin if re.fullmatch(r"http://(?:localhost|127\.0\.0\.1)(?::[1-9][0-9]{0,4})?", origin) else ""

    def clean(value):
        return escape(str(value))

    def backlink(row, field, label):
        return f'<a href="{clean(safe_origin + row[field])}">{clean(label)}</a>' if safe_origin else ""

    def section(title, content):
        return f"<section><h2>{clean(title)}</h2>{content}</section>" if content else ""

    def article(anchor, title, content):
        return f'<article id="{clean(anchor)}"><h3>{clean(title)}</h3>{content}</article>'

    def pre(value):
        return f"<pre>{clean(value)}</pre>"

    header = [result["project_name"], scope["project"], result["environment_label"]]
    if scope["environment"] == tracked_knowledge.BASELINE_SCOPE:
        if scope["repo"]:
            header.append(scope["repo"])
    else:
        header.append(f"需求 v{scope['version']}" if scope["version"] else "已确认版本")
    if scope["requirement"]:
        header.append(scope["requirement"])
    if scope["q"]:
        header.append(scope["q"])
    blocks = [f"<h1>业务知识图文</h1><p>{clean(' · '.join(header))}</p>"]
    diagram = result["diagram"]
    if diagram:
        steps = []
        for step in diagram["steps"]:
            links = " · ".join(f'<a href="#{clean(ref["anchor"])}">{clean(ref["label"])}</a>' for ref in step["refs"])
            steps.append(f'<li><h3>{clean(step["title"])}</h3><p>{clean(step["detail"])}</p><p>{links}</p></li>')
        blocks.append(section(diagram["title"], f'<p>{clean(diagram["note"])}</p><ol class="sequence">{"".join(steps)}</ol>'))
    blocks.append(section("已确认业务规则", "".join(article(
        row["anchor"], f"{row['requirement_title']} · {row['title']}",
        f'<p>{clean(row["requirement"])} · v{row["version"]} · {clean(row["filename"])} · '
        f'第 {row["from_line"]}–{row["to_line"]} 行 {backlink(row, "source_href", "打开需求原文")}</p>'
        + pre(row["body"])) for row in result["rules"])))
    def commit_source(row):
        if "branch" in row:
            return clean(row["branch"]), backlink(row, "project_href", "打开业务基线")
        return f"v{row['version']}", backlink(row, "delivery_href", "打开交付版本")

    blocks.append(section("Git 证据", "".join(article(
        row["anchor"], f"{row['repo']} · {row['review']}",
        f'<p>{label} · <code>{clean(row["commit"])}</code> {source_link}</p>')
        for row in result["commits"] for label, source_link in (commit_source(row),)) + "".join(article(
            row["anchor"], f"{row['repo']} · {row['path']}:{row['line']}",
            f'<p>{clean(CHANGE_LABELS.get(row.get("change"), ""))} <code>{clean(row["commit"])}</code></p>'
            + pre(row["content"])) for row in result["code"])))
    acceptance_title = "AC-03 验收证据" if result["acceptance"] and all(
        row["id"] == "AC-03" for row in result["acceptance"]) else "验收证据"
    blocks.append(section(acceptance_title, "".join(article(row["anchor"], STAGES[row["stage"]],
        f'<p>{"通过" if row["passed"] else "失败"} · {clean(row["title"])}</p>'
        + pre("\n".join(f"{key} {json.dumps(row[key], ensure_ascii=False)}"
                        for key in ("expected", "observed", "commits")))) for row in result["acceptance"])))
    if result["release"]:
        release = result["release"]
        artifacts = "".join(f'<li>{clean(row["repo"])} · {clean(row["path"])} '
                            f'<code>{clean(row["commit"])}</code><p>SHA-256 <code>{clean(row["sha256"])}</code></p></li>'
                            for row in release["artifacts"])
        labels = " · ".join(value for value in (release["id"], release["environment"], release["verified_at"]) if value)
        release_title = "发布已验证 · 功能开关已开启" if release.get("flag_open") else "部署验收通过"
        blocks.append(section("本地发布证据", article(release["anchor"], release_title,
            f'<p>需求 v{release["version"]} · {clean(labels or release["label"])} '
            f'{backlink(release, "delivery_href", "打开发布记录")}</p><ul>{artifacts}</ul>')))
    if comparison := result["comparison"]:
        rendered = pre("\n".join(comparison["rules_diff"])) if comparison["rules_diff"] else "<p>需求原文相同。</p>"
        for row in comparison["repositories"]:
            changes = "\n".join(f'{CHANGE_LABELS[line["change"]]} {line["path"]}:{line["line"]} {line["content"]}'
                                for line in row["lines"])
            rendered += (f'<h3>{clean(row["repo"])}</h3><p><code>{clean(row["from_commit"])}</code> '
                         f'{backlink(row, "from_href", "打开基准交付")} → <code>{clean(row["to_commit"])}</code> '
                         f'{backlink(row, "to_href", "打开对照交付")}</p>'
                         + (pre(changes) if changes else "<p>无可显示的文本变更。</p>"))
        rendered += "".join(f'<p>{clean(gap)}</p>' for gap in comparison["gaps"])
        blocks.append(section(f'需求版本对照 v{comparison["from_version"]} → v{comparison["to_version"]}', rendered))
    if result["gaps"]:
        blocks.append(section("待补证据", "<ul>" + "".join(f"<li>{clean(gap)}</li>" for gap in result["gaps"]) + "</ul>"))
    if not any((result["rules"], result["code"], result["commits"], result["gaps"])):
        blocks.append("<p>当前范围内没有匹配的证据。</p>")
    return ("<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>业务知识图文</title><style>{_EXPORT_STYLE}</style></head><body><main>"
            + "".join(blocks) + "</main></body></html>")
