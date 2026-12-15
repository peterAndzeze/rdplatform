"""Read-only knowledge built from registered Git snapshots and scoped delivery receipts."""

import re
from difflib import unified_diff
from hashlib import sha256
from subprocess import SubprocessError
from urllib.parse import quote

from . import access
from .coordination import commit_group
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, GitWorkspace


VERIFIED = {"test_verified": ("test", "测试环境"), "preproduction_verified": ("preproduction", "预发布环境")}
READ_ERRORS = (PlatformError, OSError, SubprocessError, UnicodeError, ValueError)
GIT_DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MAX_RUNS = 8
MAX_FILES = 20
MAX_FILE_BYTES = 192_000
MAX_CODE_ROWS = 50
BASELINE_SCOPE = "repository_baseline"
BASELINE_MAX_FILES = 300
BASELINE_MAX_BYTES = 4_000_000
BASELINE_MAX_TREE_BYTES = 4_000_000


def _anchor(*parts):
    return sha256("\0".join(map(str, parts)).encode()).hexdigest()[:24]


def _matches(terms, value):
    return all(term in value.casefold() for term in terms)


def _excerpt(content, terms):
    folded = content.casefold()
    hit = min((index for term in terms if (index := folded.find(term)) >= 0), default=0)
    for offset, char in enumerate(content):
        hit -= len(char.casefold())
        if hit < 0:
            start = max(0, offset - 100)
            return content[start:start + 700]
    return content[:700]


def _fixed(tracked, workspace, run, task):
    change = task["change"]
    repo, base, commit = task["repo"], task["base"], change["commit"]
    binding = tracked.binding_for_task(workspace, task)
    tracked.require_source(binding, task)
    if change.get("repo") != repo or change.get("base") != base or base == commit:
        raise PlatformError("登记的代码变更与交付基线不一致")
    tracked._check_commit(binding, commit, commit)
    tracked._check_commit(binding, base, commit)
    if ref := change.get("candidate_ref"):
        if ref != f"refs/ai-rd/{workspace}/{run['key']}/{commit}" or (
            tracked._git(binding, "rev-parse", "--verify", ref, check=False).stdout.strip() != commit
        ):
            raise PlatformError("固定候选引用已变化")
    return binding


def _hunk_lines(text, path, before, after):
    positions = None
    for line in text.split("\n"):
        if match := HUNK.match(line):
            positions = [int(match[1]), int(match[2])]
        elif positions is not None and line[:1] in ("-", "+"):
            side = int(line.startswith("+"))
            yield {"path": path, "line": positions[side], "content": line[1:],
                   "commit": (before, after)[side], "change": ("removed", "added")[side]}
            positions[side] += 1
        elif positions is not None and line.startswith(" "):
            positions[0] += 1
            positions[1] += 1


def _changed_lines(binding, before, after, terms, context):
    if before == after:
        return [], False
    command = GitWorkspace.git
    values = command(binding.path, *GIT_DIFF, "--name-status", "-z", before, after, "--", binary=True).stdout.split(b"\0")[:-1]
    changed = list(zip(values[::2], values[1::2], strict=True))
    rows = []
    limited = len(changed) > MAX_FILES
    # File names that match a query are checked before the deterministic file cap.
    changed.sort(key=lambda row: not _matches(terms, context + " " + row[1].decode("utf-8", "replace")))
    for state, raw_path in changed[:MAX_FILES]:
        try:
            path = raw_path.decode("utf-8")
        except UnicodeError:
            limited = True
            continue
        sides = [sha for sha, omitted in ((before, b"A"), (after, b"D")) if state != omitted]
        sizes = [command(binding.path, "cat-file", "-s", f"{sha}:{path}", check=False) for sha in sides]
        if any(size.returncode or int(size.stdout) > MAX_FILE_BYTES for size in sizes):
            limited = True
            continue
        diff = command(binding.path, "--literal-pathspecs", *GIT_DIFF, "--unified=0", before, after, "--", path,
                       binary=True).stdout.decode("utf-8", "replace")
        for line in _hunk_lines(diff, path, before, after):
            if _matches(terms, f"{context} {path} {line['commit']} {line['content']}"):
                if len(rows) == MAX_CODE_ROWS:
                    return rows, True
                content = line["content"]
                if len(content) > 700:
                    line["content"] = _excerpt(content, terms)
                    limited = True
                rows.append(line)
    return rows, limited


def _baseline_files(repository, commit, terms):
    tree = GitWorkspace.git(repository, "ls-tree", "-r", "-l", "-z", "--full-tree", commit, binary=True,
                            local_only=True, stdout_limit=BASELINE_MAX_TREE_BYTES).stdout
    entries, limited = [], len(tree) > BASELINE_MAX_TREE_BYTES
    for raw in tree.split(b"\0")[:-1]:
        header, _, raw_path = raw.partition(b"\t")
        mode, kind, oid, raw_size = header.split()
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            continue
        try:
            path = raw_path.decode("utf-8")
        except UnicodeError:
            limited = True
            continue
        size = int(raw_size)
        if size > MAX_FILE_BYTES:
            limited = True
            continue
        entries.append((path, oid, size))
    entries.sort(key=lambda row: (not any(term in row[0].casefold() for term in terms), row[0]))
    selected, total = [], 0
    for entry in entries[:BASELINE_MAX_FILES]:
        if total + entry[2] > BASELINE_MAX_BYTES:
            limited = True
            continue
        selected.append(entry)
        total += entry[2]
    return selected, limited or len(entries) > BASELINE_MAX_FILES


def baseline_blobs(repository, files):
    """Read bounded regular blobs from a preselected snapshot, never from the worktree."""
    if not files:
        return
    request = b"".join(oid + b"\n" for _, oid, _ in files)
    blobs = GitWorkspace.git(repository, "cat-file", "--batch", data=request, binary=True, local_only=True).stdout
    cursor = 0
    for path, oid, size in files:
        header = blobs.index(b"\n", cursor)
        start = header + 1
        end = start + size
        if blobs[cursor:header].split() != [oid, b"blob", str(size).encode()] or blobs[end:end + 1] != b"\n":
            raise ValueError("Git blob does not match the baseline tree")
        blob = blobs[start:end]
        cursor = end + 1
        yield path, blob


def _baseline_lines(repository, commit, repo, terms):
    files, limited = _baseline_files(repository, commit, terms)
    rows = []
    for path, blob in baseline_blobs(repository, files):
        if b"\0" in blob:
            continue
        try:
            source = blob.decode("utf-8")
        except UnicodeError:
            limited = True
            continue
        for number, content in enumerate(source.split("\n"), 1):
            content = content.removesuffix("\r")
            if not content.strip() or not _matches(terms, f"{repo} {path} {content}"):
                continue
            if len(rows) == MAX_CODE_ROWS:
                return rows, True
            if len(content) > 700:
                content = _excerpt(content, terms)
                limited = True
            rows.append({"path": path, "line": number, "content": content})
    return rows, limited


def _onboarding_repository(platform, state, snapshot):
    tracked = platform.tracked
    workspace, repo = state["workspace"], snapshot["name"]
    if (workspace, repo) in tracked.repos:
        binding = tracked._repository(workspace, repo)
        tracked.require_source(binding, snapshot)
        return binding.path
    demo = state["projects"].get("P-01")
    if workspace == "store-demo" and demo and repo in access.project_repositories(demo) and not snapshot.get("git_source"):
        return platform.git.directory(workspace, repo)
    raise PlatformError("没有与接入来源匹配的本地仓库", 409)


def find_baseline(platform, state, actor, project, scope):
    """Search the immutable onboarding commit of each repository the actor can read."""
    project_id = project["id"]
    allowed = set(access.permissions(actor, state, project_id)["repos"])
    requested = scope["repo"]
    if requested:
        access.require(state, actor, project_id, repos=(requested,))
        allowed = {requested}
    commits, rows, gaps = [], [], []
    terms = scope["q"].casefold().split()
    snapshots = (project.get("onboarding") or {}).get("repos", ()) if project["mode"] == "existing" else ()
    for snapshot in snapshots:
        repo = snapshot["name"]
        if repo not in allowed:
            continue
        commit = snapshot.get("baseline")
        if not commit:
            gaps.append(f"{repo} 接入时尚无可检索的 Git 基线。")
            continue
        try:
            repository = _onboarding_repository(platform, state, snapshot)
            if not GIT_OBJECT_ID.fullmatch(commit) or GitWorkspace.git(
                repository, "cat-file", "-t", commit, local_only=True,
            ).stdout.strip() != "commit":
                raise PlatformError("接入基线不是有效的 Git 提交", 409)
            excerpt, limited = _baseline_lines(repository, commit, repo, terms) if terms else ([], False)
        except READ_ERRORS:
            gaps.append(f"{repo} 的接入基线已不可读取，或登记的 Git 来源已变化。")
            continue
        common = {"repo": repo, "commit": commit, "branch": snapshot["branch"]}
        commits.append({**common, "review": "接入基线", "project_href": "#projects",
                        "anchor": "baseline-" + _anchor(project_id, repo, commit)})
        rows.extend({**common, **line, "anchor": "baseline-line-" + _anchor(project_id, repo, commit, line["path"], line["line"])}
                    for line in excerpt)
        if limited:
            gaps.append(f"{repo} 受文件大小、可读编码或扫描上限限制。可用文件名缩小范围。")
    if not (commits or gaps):
        gaps.append("当前授权范围没有已登记的接入基线。")
    if len(rows) > MAX_CODE_ROWS:
        gaps.append(f"返回前 {MAX_CODE_ROWS} 条结果。可选择单仓或使用更具体的关键词。")
    diagram = {"title": "代码基线来源", "note": "代码行来自项目接入时登记的 Git 提交。", "steps": [
        {"title": "核对接入提交", "detail": "按仓库、分支和提交定位来源",
         "refs": [{"anchor": row["anchor"], "label": row["repo"]} for row in commits]},
    ]} if commits else None
    return {"code": rows[:MAX_CODE_ROWS], "commits": commits, "diagram": diagram, "gaps": gaps}


def _release(platform, state, project, run, scope, group):
    environment, label = VERIFIED[scope]
    env = state.get(environment + "_environments", {}).get(project) or {}
    active = env.get("active")
    record = (env.get("releases") or {}).get(active)
    if not (active and active == env.get("healthy") and record and record["status"] == "passed"
            and record["group"] == group and record["run"] == run["key"]):
        return None
    proof = record.get("acceptance") or {}
    if proof.get("group") != group["id"] or proof.get("passed") is not True:
        return None
    worker = platform.test_deployments if environment == "test" else platform.preproduction
    try:
        worker._check_installed(state["workspace"], project, record)
    except READ_ERRORS:
        return None
    return {"status": "verified", "label": label, "environment": label, "version": run["version"],
            "anchor": f"release-{record['id']}", "delivery_href": f"#delivery/{quote(run['key'], safe='')}",
            "id": record["id"], "verified_at": proof["at"], "group": group["id"],
            "artifacts": [{"repo": row["repo"], "path": row["repo"] + ".zip", "commit": row["commit"],
                           "sha256": row["artifact_sha256"]} for row in record["installed"]]}


def _receipts(run, commits, group, href):
    for field, stage, title in (("integration_review", "engineering", "研发联调"),
                                ("integration_validation", "testing", "测试联调")):
        proof = run.get(field) or {}
        if group and proof.get("group") == group["id"] and proof.get("commits") == group["commits"]:
            code = proof.get("returncode")
            yield {"id": title, "stage": stage, "title": proof["suite"], "passed": code == 0 and proof.get("passed") is True,
                   "commits": commits, "expected": {"returncode": 0},
                   "observed": {"returncode": code, "group": group["id"], "output": proof.get("output", "")[:2_000]},
                   "anchor": "check-" + _anchor(run["key"], stage), "delivery_href": href}
    for row in run.get("validation") or []:
        repo = row["repo"]
        if commits.get(repo) != row.get("commit"):
            continue
        code = row.get("returncode")
        yield {"id": repo, "stage": "repository", "title": row["suite"], "passed": code == 0 and row.get("passed") is True,
               "commits": {repo: row["commit"]}, "expected": {"returncode": 0},
               "observed": {"returncode": code, "output": row.get("output", "")[:2_000]},
               "anchor": "check-" + _anchor(run["key"], repo), "delivery_href": href}


def _diagram(rules, commits, receipts, release):
    def step(title, detail, rows, label):
        return {"title": title, "detail": detail, "refs": [{"anchor": row["anchor"], "label": row[label]} for row in rows]}

    steps = []
    if rules:
        steps.append(step("确认需求规则", "交付关联的已确认需求版本", rules[:3], "title"))
    steps.append(step("固定仓库提交", "本轮 Git 证据及校验过的基线", commits, "repo"))
    if receipts:
        steps.append(step("核对验收回执", "按各回执记录的提交核对验证结果", receipts, "id"))
    if release:
        steps.append(step("确认环境制品", "当前生效且已通过验收的部署", [release], "id"))
    return {"title": "交付证据路径", "note": "来源链接对应本次检索返回的记录。", "steps": steps}


def find(platform, state, actor, project, versions, rules, scope):
    versions = {(req["id"], rev["number"]) for req, rev in versions if not req.get("sample")}
    result = {"code": [], "commits": [], "acceptance": [], "release": None, "diagram": None, "gaps": []}
    allowed = set(access.permissions(actor, state, project)["repos"])
    terms = scope["q"].casefold().split()
    environment = scope["environment"]
    fixed_environment = environment in VERIFIED
    verified_release_found = False
    runs = [run for run in state["runs"].values()
            if run.get("kind") == "tracked" and (run["requirement"], run["version"]) in versions]
    if fixed_environment:
        env = state.get(VERIFIED[environment][0] + "_environments", {}).get(project) or {}
        live = (env.get("releases") or {}).get(env.get("active")) or {}
        runs = [run for run in runs if run["key"] == live.get("run")]
    elif len(runs) > MAX_RUNS:
        result["gaps"].append(f"本次检索最近 {MAX_RUNS} 条已登记交付。可按需求和版本缩小范围。")
    for run in list(reversed(runs))[:MAX_RUNS]:
        workspace = state["workspace"]
        href = f"#delivery/{quote(run['key'], safe='')}"
        commits, lines = [], []
        gaps = []
        matched_rules = [rule for rule in rules if (rule["requirement"], rule["version"]) == (run["requirement"], run["version"])]
        for task in run["tasks"]:
            repo = task["repo"]
            change = task.get("change")
            if repo not in allowed or not change:
                continue
            try:
                binding = _fixed(platform.tracked, workspace, run, task)
                commit, base = change["commit"], task["base"]
                excerpt, limited = _changed_lines(binding, base, commit, [] if matched_rules else terms, repo)
            except READ_ERRORS:
                gaps.append(f"{repo}（需求 v{run['version']}）的固定 Git 证据无法读取。")
                continue
            common = {"repo": repo, "commit": commit, "base": base, "review": change.get("review") or "Git 提交",
                      "version": run["version"], "requirement": run["requirement"], "delivery_href": href}
            commits.append({**common, "anchor": "git-" + _anchor(run["key"], repo, commit)})
            lines.extend({**common, **line, "anchor": "line-" + _anchor(run["key"], repo, line["path"],
                         line["change"], line["line"])} for line in excerpt)
            if limited:
                gaps.append(f"{repo} 的代码片段受到文件大小、文件数或结果上限限制。")
        cited = {row["repo"]: row["commit"] for row in commits}
        full = bool(cited) and set(cited) == set(access.repositories(run))
        group = run.get("commit_group") if full else None
        if group and group != commit_group(workspace, run["key"], run["tasks"]):
            group = None
        release = _release(platform, state, project, run, environment, group) if fixed_environment and group else None
        if fixed_environment and not release:
            continue
        verified_release_found = verified_release_found or bool(release)
        result["gaps"].extend(gaps)
        if terms and not (matched_rules or lines or any(_matches(terms, row["repo"] + " " + row["commit"]) for row in commits)):
            continue
        can_read_test = full and access.allowed(state, actor, project, repos=cited, environment="test")
        receipts = list(_receipts(run, cited, group, href)) if can_read_test else []
        result["code"].extend(lines)
        result["commits"].extend(commits)
        result["acceptance"].extend(receipts)
        if release:
            result["release"] = release
            result["matched_rules"] = matched_rules
        if commits and not result["diagram"]:
            result["diagram"] = _diagram(matched_rules, commits, receipts, release)
    if fixed_environment and not verified_release_found:
        result["gaps"].append("当前范围暂无制品、提交组和验收回执一致的生效部署。")
    if len(result["code"]) > MAX_CODE_ROWS:
        result["gaps"].append(f"当前返回前 {MAX_CODE_ROWS} 条代码片段。可使用更具体的关键词。")
    result["code"] = result["code"][:MAX_CODE_ROWS]
    return result


def compare(platform, state, project, actor, requirement, before, after):
    workspace = state["workspace"]
    versions = (before["number"], after["number"])
    rule_diff = list(unified_diff(before["source"].splitlines(), after["source"].splitlines(),
                                 fromfile=f"v{versions[0]}", tofile=f"v{versions[1]}", lineterm=""))
    result = {"from_version": versions[0], "to_version": versions[1], "gaps": [], "repositories": [],
              "rules_diff": [line[:700] for line in rule_diff[:120]]}
    if len(rule_diff) > 120 or any(len(line) > 700 for line in rule_diff):
        result["gaps"].append("需求原文差异已截取，可在需求详情查看完整版本。")
    runs = [state["runs"].get(f"{requirement['id'].lower()}-v{version}") for version in versions]
    if any(not run or run.get("kind") != "tracked" or run["requirement"] != requirement["id"] for run in runs):
        result["gaps"].append("两版尚无可比较的真实 Git 交付。")
        return result
    plans = [{task["repo"]: task for task in run["tasks"] if task.get("change")} for run in runs]
    for repo in access.permissions(actor, state, project)["repos"]:
        if repo not in plans[0] or repo not in plans[1]:
            result["gaps"].append(f"{repo} 缺少一版固定的 Git 提交。")
            continue
        tasks = [plan[repo] for plan in plans]
        commits = [task["change"]["commit"] for task in tasks]
        try:
            bindings = [_fixed(platform.tracked, workspace, run, task) for run, task in zip(runs, tasks, strict=True)]
            lines, limited = _changed_lines(bindings[1], *commits, [], repo)
        except READ_ERRORS:
            result["gaps"].append(f"{repo} 的历史提交或变更无法读取。")
            continue
        if limited:
            result["gaps"].append(f"{repo} 的对照片段受到文件大小、文件数或结果上限限制。")
        result["repositories"].append({"repo": repo, "from_commit": commits[0], "to_commit": commits[1],
                                       "from_href": f"#delivery/{quote(runs[0]['key'], safe='')}",
                                       "to_href": f"#delivery/{quote(runs[1]['key'], safe='')}", "lines": lines})
    return result
