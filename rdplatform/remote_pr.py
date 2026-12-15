"""Fixed remote Git publication and GitHub-compatible CI receipts."""

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
from errno import EHOSTUNREACH, ENETDOWN, ENETUNREACH
from hashlib import sha256
from http.client import IncompleteRead
from socket import EAI_AGAIN, gaierror
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from .coordination import commit_group
from .domain import PlatformError, now
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, segment
from .integrations import NoRedirect


REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
FAILURE_CONCLUSIONS = {"failure", "timed_out", "action_required"}
PENDING_STATES = {"queued", "in_progress", "requested", "waiting", "pending"}
TRANSIENT_CI_HTTP_STATUS = {408, 500, 502, 503, 504}
MAX_API_RESPONSE_BYTES = 1_048_576
MAX_CI_BACKFILL_ATTEMPTS = 3


class CIPending(PlatformError):
    priority = 0


class CIFailed(CIPending):
    priority = 1


class CIUnavailable(CIPending):
    priority = 2


class SubscriptionRateLimited(PlatformError):
    def __init__(self, retry_at):
        super().__init__("GitHub 订阅暂受 API 限流", 429)
        self.retry_at = retry_at


@dataclass(frozen=True)
class RequiredStatus:
    context: str
    creator_id: int


@dataclass(frozen=True)
class Publication:
    api_url: str
    repository: str
    branch_prefix: str
    workflows: tuple[int, ...]
    git_authorization_env: str | None
    api_token_env: str | None
    required_status: RequiredStatus | None = None

    @property
    def identity(self):
        fields = asdict(self)
        if self.required_status is None:
            # Keep historic Actions plans bound to their original publication identity.
            fields.pop("required_status")
        return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _ci_requirement(scope):
    workflows = scope.get("workflows")
    if "required_status" in scope:
        required = scope["required_status"]
        if (workflows != [] or not isinstance(required, dict) or set(required) != {"context", "creator_id"}
                or type(required["creator_id"]) is not int or required["creator_id"] <= 0
                or not isinstance(required["context"], str) or not 1 <= len(required["context"]) <= 255
                or not required["context"].isprintable() or required["context"] != required["context"].strip()):
            raise ValueError("独立 CI 须固定提交状态名称和发布者编号，并显式配置空工作流列表")
        return RequiredStatus(**required)
    if (not isinstance(workflows, list) or not 1 <= len(workflows) <= 8
            or any(type(item) is not int or item <= 0 for item in workflows)
            or len(set(workflows)) != len(workflows)):
        raise ValueError("请配置 1 至 8 个不同的 GitHub Actions 工作流编号")
    return None


def configure(value, git_url, target):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {
            "api_url", "repository", "branch_prefix", "workflows", "required_status", "git_authorization_env", "api_token_env"}:
        raise ValueError("PR 和 CI 配置字段不合法")
    url, repo, prefix = (value.get(key) for key in ("api_url", "repository", "branch_prefix"))
    if not isinstance(url, str) or len(url) > 1000 or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("PR 服务 URL 不合法")
    address, git = urlsplit(url), urlsplit(git_url)
    loopback = address.scheme == "http" and address.hostname in {"127.0.0.1", "::1", "localhost"}
    git_loopback = git.hostname in {"127.0.0.1", "::1", "localhost"}
    if (not address.hostname or address.port == 0 or address.username is not None or address.query or address.fragment
            or (address.scheme != "https" and not loopback) or loopback != (git.scheme == "http" and git_loopback)):
        raise ValueError("PR 服务必须与 Git 使用 HTTPS，或共同使用本机回环")
    if (not isinstance(repo, str) or not REPOSITORY.fullmatch(repo)
            or "/".join(git.path.rstrip("/").removesuffix(".git").split("/")[-2:]).casefold() != repo.casefold()):
        raise ValueError("PR 仓库必须与配置的 Git 仓库路径一致")
    prefix = segment(prefix)
    if target == prefix or target.startswith(prefix + "/"):
        raise ValueError("候选分支前缀必须与目标分支分离")
    required = _ci_requirement(value)
    push, api = (value.get(field) for field in ("git_authorization_env", "api_token_env"))
    if any(item is not None and (not isinstance(item, str) or not ENV_NAME.fullmatch(item)) for item in (push, api)):
        raise ValueError("远程写入凭据须使用环境变量")
    if (loopback and (push or api)) or (not loopback and not (push and api)):
        raise ValueError("HTTPS 发布须配置 Git 写入和 PR 凭据，本机测试不使用外部凭据")
    return Publication(url.rstrip("/"), repo, prefix, tuple(value["workflows"]), push, api, required)


def plan(tracked, workspace, tasks):
    frozen = {}
    for task in tasks:
        if task.get("managed_repo"):
            raise PlatformError(f"该受管仓库未登记远程 PR 与 CI · {task['repo']}", 409)
        binding = tracked.binding_for_task(workspace, task)
        tracked.require_source(binding, task)
        remote = binding.remote
        if not remote or not remote.publication:
            raise PlatformError(f"该仓库尚未登记远程 PR 与 CI · {task['repo']}", 409)
        frozen[task["repo"]] = {"source": remote.source(), "publication": remote.publication.identity,
                                  "repository": remote.publication.repository, "target": remote.branch,
                                  "branch_prefix": remote.publication.branch_prefix,
                                  "workflows": list(remote.publication.workflows)}
        if remote.publication.required_status:
            frozen[task["repo"]]["required_status"] = asdict(remote.publication.required_status)
    return frozen


def _request(config, path, *, query=None, payload=None, ci_read=False, subscription_read=False):
    ci_read = ci_read and payload is None
    url = f"{config.api_url}/repos/{config.repository}{path}"
    if query:
        url += "?" + urlencode(query)
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if config.api_token_env:
        token = os.environ.get(config.api_token_env, "")
        if not re.fullmatch(r"[!-~]{1,8192}", token):
            raise PlatformError("远程 PR 与 CI 凭据未配置或格式不正确", 409)
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    try:
        request = Request(url, headers=headers, data=data)
        with build_opener(NoRedirect).open(request, timeout=8) as response:
            declared_size = response.length if ci_read else None
            if declared_size is not None and declared_size > MAX_API_RESPONSE_BYTES:
                raise ValueError("response exceeds limit")
            raw = response.read(MAX_API_RESPONSE_BYTES + 1)
            if declared_size is not None and len(raw) < declared_size:
                raise IncompleteRead(raw, declared_size - len(raw))
        if len(raw) > MAX_API_RESPONSE_BYTES:
            raise ValueError("response exceeds limit")
        return json.loads(raw)
    except (OSError, ValueError, IncompleteRead) as error:
        if isinstance(error, HTTPError):
            retry_at = _subscription_retry_at(error) if subscription_read and payload is None else None
            error.close()
            if retry_at is not None:
                raise SubscriptionRateLimited(retry_at) from error
        if ci_read and _temporary_ci_error(error):
            raise CIUnavailable(f"托管 CI 核验暂不可用 · {config.repository}", 502) from error
        if isinstance(error, IncompleteRead):
            raise
        raise PlatformError("远程 PR 或 CI 服务未返回可验证回执", 502) from error


def _subscription_retry_at(error):
    headers = error.headers or {}
    retry = headers.get("Retry-After", "").strip()
    remaining = headers.get("X-RateLimit-Remaining", "").strip()
    if error.code != 429 and (error.code != 403 or not (retry or remaining == "0")):
        return None

    clock = time()
    deadlines = []
    reset = headers.get("X-RateLimit-Reset", "").strip()
    if (remaining == "0" or error.code == 429 and not remaining) and re.fullmatch(r"[0-9]{1,12}", reset):
        deadlines.append(int(reset))
    if re.fullmatch(r"[0-9]{1,12}", retry):
        deadlines.append(clock + int(retry))
    elif retry:
        try:
            date = parsedate_to_datetime(retry)
            if date.tzinfo is not None:
                deadlines.append(date.timestamp())
        except (ValueError, OverflowError):
            pass
    return max((deadline for deadline in deadlines if deadline > clock), default=clock + 60)


def _temporary_ci_error(error):
    if isinstance(error, HTTPError):
        return error.code in TRANSIENT_CI_HTTP_STATUS
    reason = error.reason if isinstance(error, URLError) else error
    return (isinstance(reason, (ConnectionError, TimeoutError, IncompleteRead))
            or isinstance(reason, gaierror) and reason.errno == EAI_AGAIN
            or isinstance(reason, OSError) and reason.errno in {EHOSTUNREACH, ENETDOWN, ENETUNREACH})


def _read_ref(binding, ref, *, write=False):
    remote = binding.remote
    command = ("ls-remote", "--refs", "--", remote.url, ref)
    try:
        raw = GitWorkspace.git(binding.path, *command, config=remote.config(write=write), timeout=8).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise PlatformError("无法核对远程 Git 引用", 502) from error
    if not raw:
        return None
    sha, separator, name = raw.partition("\t")
    if not separator or name != ref or not GIT_OBJECT_ID.fullmatch(sha):
        raise PlatformError("远程 Git 引用回执不一致", 409)
    return sha


def _matches_repo(row, expected):
    return isinstance(row, dict) and str(row.get("full_name", "")).casefold() == expected.casefold()


def _scoped_ci_run(config, target, row):
    return (row.get("head_sha") == target["commit"] and row.get("head_branch") == target["branch"]
            and row.get("event") == "push" and _matches_repo(row.get("repository"), config.repository)
            and _matches_repo(row.get("head_repository"), config.repository))


def _verified_pull(config, pull, target):
    if not isinstance(pull, dict):
        raise PlatformError("远程 PR 回执格式不合法", 409)
    head, base = pull.get("head") or {}, pull.get("base") or {}
    number = pull.get("number")
    if (type(number) is not int or number <= 0 or pull.get("state") != "open"
            or not isinstance(head, dict) or not isinstance(base, dict)
            or any(not _matches_repo(side.get("repo"), config.repository) for side in (head, base))
            or head.get("ref") != target["branch"] or head.get("sha") != target["commit"]
            or base.get("ref") != target["target"] or base.get("sha") != target["base"]):
        raise PlatformError("PR 的仓库、分支、候选或基线提交已变化", 409)
    return number


def review_comment(config, target, identifier, current):
    if type(identifier) is not int or identifier <= 0:
        raise PlatformError("PR 评论编号无效", 409)
    current()
    pull = _request(config, f"/pulls/{target['pull']}")
    if _verified_pull(config, pull, target) != target["pull"]:
        raise PlatformError("远程 PR 编号不一致", 409)
    current()
    comment = _request(config, f"/pulls/comments/{identifier}")
    expected = f"{config.api_url}/repos/{config.repository}/pulls/{target['pull']}"
    if (not isinstance(comment, dict) or comment.get("id") != identifier
            or not isinstance(comment.get("pull_request_url"), str)
            or comment["pull_request_url"].casefold() != expected.casefold()
            or comment.get("commit_id") != target["commit"] or not isinstance(comment.get("body"), str)):
        raise PlatformError("评论与已固定的 PR 或候选提交不一致", 409)
    current()
    return comment["body"]


def publish_repository(binding, workspace, run, task, result, current, authorized):
    remote, repo = binding.remote, task["repo"]
    config = remote.publication
    commit, base = result["commit"], task["base"]
    if (result.get("base") != base or result.get("check", {}).get("returncode") != 0
            or len(commit) != len(base) or not GIT_OBJECT_ID.fullmatch(commit)
            or GitWorkspace.git(binding.path, "rev-parse", f"{commit}^").stdout.strip() != base):
        raise PlatformError("候选提交与已验收的冻结基线不一致", 409)
    branch = f"{config.branch_prefix}/{segment(workspace)}/{segment(run)}/{commit}"
    target = {"repo": repo, "repository": config.repository, "branch": branch, "target": remote.branch,
              "commit": commit, "base": base}
    current()
    if _read_ref(binding, f"refs/heads/{remote.branch}", write=True) != base:
        raise PlatformError(f"远程目标分支已偏离冻结基线 · {repo}", 409)
    ref = f"refs/heads/{branch}"
    existing = _read_ref(binding, ref, write=True)
    if existing is not None and existing != commit:
        raise PlatformError(f"候选分支已有其他提交 · {repo}", 409)
    if existing is None:
        with authorized("push", target):
            try:
                GitWorkspace.git(binding.path, "push", "--no-verify", f"--force-with-lease={ref}:", "--",
                                 remote.url, f"{commit}:{ref}", config=remote.config(write=True), timeout=8)
            except (OSError, subprocess.SubprocessError) as error:
                raise PlatformError("推送结果未确认，重试将核对远程分支", 502) from error
    current()
    pulls = _request(config, "/pulls", query={"state": "all", "head": config.repository.split("/", 1)[0] + ":" + branch,
                                               "base": remote.branch, "per_page": 100})
    if not isinstance(pulls, list) or len(pulls) > 1:
        raise PlatformError("候选分支的远程 PR 回执不唯一", 409)
    if pulls:
        number = _verified_pull(config, pulls[0], target)
    else:
        with authorized("create_pr", target):
            payload = {"head": branch, "base": remote.branch, "title": f"AI RD {run} / {repo}",
                       "body": f"Frozen candidate {commit}\nFrozen base {base}"}
            if urlsplit(config.api_url).hostname == "api.github.com":
                payload["draft"] = True
            response = _request(config, "/pulls", payload=payload)
            number = _verified_pull(config, response, target)
    return {**target, "pull": number, "at": now()}


def bundled(workspace, run, tasks, publications):
    commits = {row["repo"]: row for row in publications}
    if set(commits) != {task["repo"] for task in tasks} or len(commits) != len(publications):
        raise PlatformError("远程 PR 回执未覆盖整个提交组", 409)
    group = commit_group(workspace, run, [{"repo": task["repo"], "base": task["base"],
                  "change": {"commit": commits[task["repo"]]["commit"]}} for task in tasks])
    return {"group": group, "repositories": publications}


def _by_repository(rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("repo"), str) for row in rows):
        return {}
    result = {row["repo"]: row for row in rows}
    return result if len(result) == len(rows) else {}


def _frozen_requirement(scope):
    try:
        return _ci_requirement(scope if isinstance(scope, dict) else {})
    except ValueError as error:
        raise PlatformError("远程 CI 策略与已冻结的工作流或提交状态不一致", 409) from error


def _targets(group, policy, delivery):
    if not isinstance(delivery, dict) or delivery.get("group") != group:
        raise PlatformError("远程 PR 回执与固定提交组不一致", 409)
    expected = {item["repo"]: item for item in group["commits"]}
    targets = _by_repository(delivery.get("repositories"))
    if targets.keys() != expected.keys() or policy.keys() != expected.keys():
        raise PlatformError("远程 PR 回执未覆盖本轮仓库", 409)
    for repo, target in targets.items():
        item, scope = expected[repo], policy[repo]
        _frozen_requirement(scope)
        if (not isinstance(scope.get("branch_prefix"), str)
                or type(target.get("pull")) is not int or target["pull"] <= 0
                or not isinstance(target.get("branch"), str)
                or any(target.get(field) != item[field] for field in ("base", "commit"))
                or any(not isinstance(scope.get(field), str) or target.get(field) != scope[field]
                       for field in ("repository", "target"))):
            raise PlatformError("远程 PR 回执超出本轮仓库或候选分支", 409)
    return targets


def _require_ci_receipt(receipt, group, policy, targets, *, known=None):
    if not isinstance(receipt, dict) or receipt.get("group") != group:
        raise PlatformError("远程 CI 回执与固定提交组不一致", 409)
    repos = _by_repository(receipt.get("repositories"))
    if repos.keys() != targets.keys():
        raise PlatformError("远程 CI 回执未覆盖本轮仓库", 409)
    for repo, target in targets.items():
        recorded = repos[repo]
        runs = recorded.get("runs")
        required = _frozen_requirement(policy[repo])
        workflows = policy[repo]["workflows"]
        if any(recorded.get(key) != value for key, value in target.items()) or type(recorded.get("pull")) is not int:
            raise PlatformError(f"远程 CI 回执与本轮 PR 不一致 · {repo}", 409)
        if required:
            status = recorded.get("status")
            previous = (known or {}).get(repo, {}).get("status")
            if (runs != [] or not isinstance(status, dict) or type(status.get("id")) is not int or status["id"] <= 0
                    or type(status.get("creator_id")) is not int
                    or status != {**asdict(required), "sha": target["commit"], "id": status["id"], "state": "success"}
                    or previous and status["id"] < previous["id"]):
                raise PlatformError(f"远程 CI 缺少固定提交和指定发布者的成功状态 · {repo}", 409)
            continue
        if ("status" in recorded or not isinstance(runs, list) or len(runs) != len(workflows)
                or any(not isinstance(run, dict) or run.get("head_sha") != target["commit"]
                       or run.get("head_branch") != target["branch"]
                       or type(run.get("workflow_id")) is not int
                       or type(run.get("id")) is not int or run["id"] <= 0
                       or type(run.get("run_attempt")) is not int or run["run_attempt"] <= 0
                       or run.get("status") != "completed" or run.get("conclusion") != "success" for run in runs)
                or {run["workflow_id"] for run in runs} != set(workflows)):
            raise PlatformError(f"远程 CI 缺少固定提交和必需工作流的通过回执 · {repo}", 409)


def deployment_evidence(run):
    """Return the recorded PR and both independently verified CI receipts for this deployment."""
    return _delivery_evidence(run, "completed")


def archived_verification(run, release):
    """Verify a prior release against archived stages without reopening it for deployment."""
    if run["status"] != "superseded" or run.get("previous_status") != "tracked_verified":
        raise PlatformError("复用来源没有已验收的归档交付", 409)
    return deployment_verification(release, _delivery_evidence(run, "superseded"))


def _delivery_evidence(run, expected_status):
    workflow = run.get("workflow") or {}
    policy = (workflow.get("development") or {}).get("remote_pr")
    delivery = run.get("remote_delivery")
    if policy is None and delivery is None:
        return None
    group = run.get("commit_group")
    if not group or not isinstance(policy, dict) or workflow.get("status") != expected_status:
        raise PlatformError("测试部署缺少已完成的远程交付证据", 409)
    targets = _targets(group, policy, delivery)
    checks = {}
    for stage in ("review", "test"):
        step = next((step for step in workflow["stages"] if step["id"] == stage and step["status"] == "completed"), {})
        receipt = step.get("remote_ci")
        _require_ci_receipt(receipt, group, policy, targets, known=ci_floor(checks))
        checks[stage] = receipt
    frozen = {"policy": policy, "delivery": delivery, "checks": checks}
    return {**frozen, "sha256": sha256(json.dumps(frozen, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def deployment_verification(release, evidence):
    """Bind the source deployment's two successful remote rechecks."""
    if release.get("remote_evidence") != evidence:
        raise PlatformError("测试部署的远程证据已变化", 409)
    if not evidence:
        return None
    group = release["group"]
    policy = evidence["policy"]
    targets = _targets(group, policy, evidence["delivery"])
    checks = {phase: release.get(phase) for phase in ("remote_preflight", "remote_acceptance")}
    prior = dict(evidence["checks"])
    for phase, receipt in checks.items():
        _require_ci_receipt(receipt, group, policy, targets, known=ci_floor(prior))
        prior[phase] = receipt
        if not isinstance(receipt.get("at"), str) or not receipt["at"]:
            raise PlatformError("测试部署的远程复核缺少时间", 409)
    return sha256(json.dumps(checks, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_bundle(tracked, workspace, run, tasks, policy, delivery, current, *, observations=None, known=None):
    """Recheck the frozen remote targets and obtain fresh receipts for the exact group."""
    current()
    expected = commit_group(workspace, run, tasks)
    if policy != plan(tracked, workspace, tasks):
        raise PlatformError("远程交付与本轮冻结的 CI 配置不一致", 409)
    targets = _targets(expected, policy, delivery)
    receipts = []
    pending = None
    for task in tasks:
        repo = task["repo"]
        target, scope = targets[repo], policy[repo]
        if target["branch"] != f"{scope['branch_prefix']}/{workspace}/{run}/{target['commit']}":
            raise PlatformError("远程 PR 回执超出本轮候选分支", 409)
        config = tracked.binding_for_task(workspace, task).remote.publication
        try:
            checks = verify_ci(config, target, current, observations=observations, known=(known or {}).get(repo))
        except CIPending as error:
            if observations is None:
                raise
            if pending is None or error.priority > pending.priority:
                pending = error
        else:
            if config.required_status:
                receipts.append({**target, "runs": [], "status": checks})
            else:
                receipts.append({**target, "runs": checks})
    current()
    if pending:
        raise pending
    return {"group": expected, "repositories": receipts, "at": now()}


def _latest_ci(config, target, workflow, known, *, ci_read, subscription_read=False):
    page = _request(config, f"/actions/workflows/{workflow}/runs", query={
        "branch": target["branch"], "head_sha": target["commit"], "event": "push", "per_page": 100},
        ci_read=ci_read, subscription_read=subscription_read)
    runs = page.get("workflow_runs") if isinstance(page, dict) else None
    if (not isinstance(runs, list) or any(not isinstance(row, dict) for row in runs)
            or type(page.get("total_count", len(runs))) is not int):
        raise PlatformError("远程 CI 回执格式不合法", 409)
    if page.get("total_count", len(runs)) > len(runs):
        raise PlatformError("远程 CI 匹配记录过多，无法确定最近一次尝试", 409)
    scoped = [row for row in runs if _scoped_ci_run(config, target, row)]
    if any(type(row.get("workflow_id")) is not int or row["workflow_id"] <= 0 for row in scoped):
        raise PlatformError("远程 CI 回执格式不合法", 409)
    matching = [row for row in scoped if row["workflow_id"] == workflow]
    if any(type(row.get(field)) is not int or row[field] <= 0 for row in matching for field in ("id", "run_attempt")):
        raise PlatformError("远程 CI 回执格式不合法", 409)
    if not matching:
        raise CIPending(f"等待固定候选提交的 CI · {config.repository} · {workflow}", 409)
    recent = max(matching, key=ci_order)
    if sum(ci_order(row) == ci_order(recent) for row in matching) != 1:
        raise PlatformError("同一 CI 运行轮次返回了多份回执", 409)
    status = recent.get("status")
    if not isinstance(status, str):
        raise PlatformError("远程 CI 回执状态不合法", 409)
    conclusion = recent.get("conclusion") if status == "completed" else None
    if known and (ci_order(recent) < ci_order(known) or ci_order(recent) == ci_order(known)
                  and known["status"] == "completed" and (status, conclusion) != ("completed", known["conclusion"])):
        raise CIPending(f"远程 CI 返回较早或冲突的回执，等待已确认轮次 · {config.repository} · {workflow}", 409)
    if status not in PENDING_STATES | {"completed"}:
        raise PlatformError("远程 CI 回执状态不合法", 409)
    if status == "completed" and (not isinstance(conclusion, str) or conclusion not in FAILURE_CONCLUSIONS | {"success"}):
        raise PlatformError(f"固定候选提交的远程 CI 未通过 · {config.repository} · {workflow}", 409)
    return {**{key: recent[key] for key in ("id", "workflow_id", "run_attempt", "head_sha", "head_branch")},
            "status": status, "conclusion": conclusion}


def _backfill_ci(config, target, latest, known, current, *, subscription_read=False):
    archived = known.get("archived_attempts", ()) if known and known["id"] == latest["id"] else ()
    latest_attempt = latest["run_attempt"]
    start = max(1, latest_attempt - MAX_CI_BACKFILL_ATTEMPTS)
    run_id, workflow = latest["id"], latest["workflow_id"]
    for attempt in range(start, latest_attempt):
        if attempt in archived:
            continue
        current()
        try:
            row = _request(config, f"/actions/runs/{run_id}/attempts/{attempt}", ci_read=True,
                           subscription_read=subscription_read)
        except SubscriptionRateLimited:
            raise
        except PlatformError:
            # Historical read errors must not override the current CI decision.
            continue
        if not isinstance(row, dict) or not _scoped_ci_run(config, target, row):
            continue
        identity = {"id": run_id, "workflow_id": workflow, "run_attempt": attempt}
        if any(type(row.get(key)) is not int or row[key] != value for key, value in identity.items()):
            continue
        conclusion = row.get("conclusion")
        if row.get("status") == "completed" and isinstance(conclusion, str) and conclusion in FAILURE_CONCLUSIONS | {"success"}:
            yield {**identity, "head_sha": row["head_sha"], "head_branch": row["head_branch"],
                   "status": "completed", "conclusion": conclusion}


def ci_order(receipt):
    return receipt["id"], receipt["run_attempt"]


def ci_floor(checks):
    known = {}
    for bundle in checks.values():
        for target in bundle["repositories"]:
            streams = known.setdefault(target["repo"], {})
            status = target.get("status")
            if status and ("status" not in streams or status["id"] > streams["status"]["id"]):
                streams["status"] = status
            for receipt in target["runs"]:
                workflow = receipt["workflow_id"]
                if workflow not in streams or ci_order(receipt) > ci_order(streams[workflow]):
                    streams[workflow] = receipt
    return known


def _verify_status(config, target, current, previous, *, ci_read):
    required = config.required_status
    commit = target["commit"]
    current()
    page = _request(config, f"/commits/{commit}/status", query={"per_page": 100}, ci_read=ci_read)
    rows = page.get("statuses") if isinstance(page, dict) else None
    if (not isinstance(rows, list) or page.get("sha") != commit
            or "repository" in page and not _matches_repo(page["repository"], config.repository)
            or any(not isinstance(row, dict) or not isinstance(row.get("context"), str) for row in rows)
            or type(page.get("total_count", len(rows))) is not int or page.get("total_count", len(rows)) != len(rows)
            or page.get("state") not in ("pending", "success", "failure", "error")):
        raise PlatformError("远程 CI 提交状态与仓库或候选提交不一致", 409)
    matching = [row for row in rows if row["context"].casefold() == required.context.casefold()]
    label = f"{config.repository} · {required.context}"
    if not matching:
        raise CIPending(f"等待固定候选提交的 CI 状态 · {label}", 409)
    status = matching[0]
    identifier, state = status.get("id"), status.get("state")
    if (len(matching) != 1 or status["context"] != required.context or type(identifier) is not int or identifier <= 0
            or state not in ("pending", "success", "failure", "error") or status.get("sha", commit) != commit):
        raise PlatformError(f"远程 CI 的提交状态编号、名称或结果不合法 · {label}", 409)
    if "creator" not in status:
        # The combined endpoint can omit creator. Bind the newest entry of this
        # context to the very same status ID before trusting its creator.
        current()
        details = _request(config, f"/commits/{commit}/statuses", query={"per_page": 100}, ci_read=ci_read)
        if not isinstance(details, list) or any(not isinstance(row, dict) for row in details):
            raise PlatformError("远程 CI 提交状态明细格式不合法", 409)
        status = next((row for row in details if row.get("context") == required.context), {})
        if (type(status.get("id")) is not int or status["id"] != identifier or status.get("state") != state
                or status.get("sha", commit) != commit):
            raise PlatformError(f"远程 CI 提交状态明细与最新回执不一致 · {label}", 409)
    creator = status.get("creator")
    if (not isinstance(creator, dict) or type(creator.get("id")) is not int
            or creator["id"] != required.creator_id):
        raise PlatformError(f"远程 CI 提交状态发布者不符合冻结策略 · {label}", 409)
    if previous and identifier < previous["id"]:
        raise CIPending(f"远程 CI 返回较早的提交状态，等待已确认轮次 · {label}", 409)
    if state in ("failure", "error") or page["state"] in ("failure", "error"):
        raise CIFailed(f"固定候选提交的远程 CI 未通过，等待同组重跑 · {label}", 409)
    if state == "pending" or page["state"] == "pending":
        raise CIPending(f"远程 CI 正在运行 · {label}", 409)
    return {"id": identifier, "sha": commit, "state": state, **asdict(required)}


def verify_ci(config, target, current, *, observations=None, known=None):
    current()
    # Only the running review/test dispatcher has a persisted retry budget.
    ci_read = observations is not None
    pull = _request(config, f"/pulls/{target['pull']}", ci_read=ci_read)
    if _verified_pull(config, pull, target) != target["pull"]:
        raise PlatformError("远程 PR 编号不一致", 409)
    result = []
    pending = None
    known = known or {}
    if config.required_status:
        if config.workflows:
            raise PlatformError("独立 CI 与 Actions 工作流不能混用", 409)
        return _verify_status(config, target, current, known.get("status"), ci_read=ci_read)
    if not config.workflows:
        raise PlatformError("未登记远程 CI 工作流或提交状态", 409)
    for workflow in config.workflows:
        current()
        # The subprocess protocol transfers workflow IDs as JSON object keys.
        previous = known.get(workflow, known.get(str(workflow)))
        try:
            receipt = _latest_ci(config, target, workflow, previous, ci_read=ci_read)
        except CIPending as error:
            if observations is None:
                raise
            if pending is None or error.priority > pending.priority:
                pending = error
            continue
        if observations is not None:
            observations.extend({**target, "receipt": historical, "backfill": True}
                                for historical in _backfill_ci(config, target, receipt, previous, current))
            observations.append({**target, "receipt": receipt})
        if receipt["status"] != "completed":
            pending = pending or CIPending(f"远程 CI 正在运行 · {config.repository} · {workflow}", 409)
            if observations is None:
                raise pending
        elif receipt["conclusion"] in FAILURE_CONCLUSIONS:
            failure = CIFailed(f"固定候选提交的远程 CI 未通过，等待同组重跑 · {config.repository} · {workflow}", 409)
            if observations is None:
                raise failure
            if pending is None or failure.priority >= pending.priority:
                pending = failure
        else:
            result.append(receipt)
    if pending:
        raise pending
    return result


def subscription_pull(config, target):
    """Read lifecycle metadata without using it as a release decision."""
    pull = _request(config, f"/pulls/{target['pull']}", ci_read=True, subscription_read=True)
    if not isinstance(pull, dict):
        raise PlatformError("订阅的远程 PR 回执格式不合法", 409)
    head, base = pull.get("head"), pull.get("base")
    stamp, status, merged = (pull.get(key) for key in ("updated_at", "state", "merged"))
    if (type(pull.get("number")) is not int or pull["number"] != target["pull"]
            or not isinstance(status, str) or status not in ("open", "closed") or type(merged) is not bool
            or merged and status != "closed"
            or not isinstance(stamp, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp) is None
            or any(not isinstance(side, dict) or not _matches_repo(side.get("repo"), config.repository)
                   or not isinstance(side.get("ref"), str) or not isinstance(side.get("sha"), str)
                   or GIT_OBJECT_ID.fullmatch(side["sha"]) is None for side in (head, base))):
        raise PlatformError("订阅的 PR 编号、仓库或回执格式不符", 409)
    retargeted = base["ref"] != target["target"]
    moved = (retargeted or (head["ref"], head["sha"]) != (target["branch"], target["commit"])
             or not merged and base["sha"] != target["base"])
    state = "changed" if moved else "merged" if merged else status
    public = {"repo": target["repo"], "pull": target["pull"], "state": state, "updated_at": stamp, "merged": merged}
    lifecycle = {"pull": target["pull"], "head": head["sha"], "branch": head["ref"], "base": base["sha"],
                 "updated_at": stamp, "action": "closed" if status == "closed" else "synchronize",
                 "merged": merged, "retargeted": retargeted}
    return public, lifecycle


def subscription_ci(config, target, current, observations, known):
    """Collect the authorized CI stream even when its native delivery has finished."""
    unavailable = False
    for workflow in config.workflows:
        current()
        previous = known.get(workflow)
        try:
            latest = _latest_ci(config, target, workflow, previous, ci_read=True, subscription_read=True)
        except CIUnavailable:
            unavailable = True
            continue
        except CIPending:
            continue
        try:
            observations.extend({**target, "receipt": historical, "backfill": True} for historical in
                                _backfill_ci(config, target, latest, previous, current, subscription_read=True))
        finally:
            observations.append({**target, "receipt": latest})
    if unavailable:
        raise CIUnavailable("至少一个托管工作流暂不可读", 502)
