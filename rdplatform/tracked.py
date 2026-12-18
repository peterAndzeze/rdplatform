"""Read-only Git evidence and operator-authorized verification for real projects."""

import errno
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from time import monotonic
from types import MappingProxyType

from .checks import isolated_command
from .coordination import commit_group
from . import managed_template, release_evidence, remote_git

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from . import delivery_knowledge
from .domain import PlatformError, activity, entity, now, text
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, segment


GIT_ARCHIVE_RECEIPT_SCHEMA = "rdplatform.git-archive/v1"


@dataclass(frozen=True)
class RepoBinding:
    path: Path
    test_command: tuple[str, ...]
    suite: str = "本地验收"
    protected_paths: tuple[str, ...] = ()
    remote: remote_git.Remote | None = None
    precheck_compatibility: tuple[str, ...] = ()
    managed_repo: str | None = None


@dataclass(frozen=True)
class IntegrationBinding:
    repository: str
    script: str
    suite: str


def default_integrations():
    return {("store-demo", frozenset(("ai-rd-platform", "ai-rd-acceptance"))): IntegrationBinding(
        "ai-rd-acceptance", "check_integration.py", "验收回执与独立审计契约",
    )}


def configured_integrations(repos):
    entries = json.loads(os.environ.get("AI_RD_GIT_INTEGRATIONS_JSON", "[]"))
    if not isinstance(entries, list) or len(entries) > 100:
        raise ValueError("远程联调须配置最多 100 个仓库组")
    results = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"workspace", "repositories", "script_repo", "script", "suite"}:
            raise ValueError("远程联调配置字段不合法")
        workspace = segment(entry["workspace"])
        names = entry["repositories"]
        if not isinstance(names, list) or not 2 <= len(names) <= 8:
            raise ValueError("远程联调配置须绑定 2 至 8 个仓库")
        aliases = frozenset(segment(name) for name in names)
        source, script, suite = (entry[field] for field in ("script_repo", "script", "suite"))
        key = workspace, aliases
        if (key in results or len(aliases) != len(names) or segment(source) not in aliases
                or any((workspace, name) not in repos for name in aliases)
                or not isinstance(script, str) or not re.fullmatch(r"[a-zA-Z0-9_./-]{1,180}\.py", script)
                or any(part in {"", ".", ".."} for part in script.split("/"))
                or not isinstance(suite, str) or not suite.strip()):
            raise ValueError("远程联调仓库、固定脚本或验收名称不合法")
        results[key] = IntegrationBinding(source, script, suite)
    return results


def default_bindings():
    source = Path(__file__).resolve().parent.parent
    if not (source / ".git").exists():
        return {}
    bindings = {("store-demo", "ai-rd-platform"): RepoBinding(
        source,
        (sys.executable, "-B", "-m", "unittest",
         "tests.test_cases", "tests.test_platform", "tests.test_tracked", "-v"),
        "业务场景、平台领域和 Git 交付", ("tests/",),
    )}
    acceptance = os.environ.get("AI_RD_ACCEPTANCE_REPO")
    if acceptance:
        path = Path(acceptance).resolve()
        if not (path / ".git").exists():
            raise ValueError("独立验收仓必须是已初始化的本地 Git 仓库")
        bindings[("store-demo", "ai-rd-acceptance")] = RepoBinding(
            path, (sys.executable, "-B", "-m", "unittest", "discover", "-v"),
            "独立验收工具回归", ("tests/", "check_integration.py"),
        )
    return bindings


class TrackedDelivery:
    def __init__(self, repos, locks, integrations=None, *, managed_git=None):
        self.repos = repos
        self.integrations = integrations if integrations is not None else {}
        self.managed_git = managed_git
        self._development_scope = None
        self.locks = locks
        self.locks.mkdir(mode=0o700, exist_ok=True)

    def scoped_for_development(self, workspace, tasks):
        tasks = tuple(tasks)
        if not any(task.get("managed_repo") is not None for task in tasks):
            return self
        rows = self._tasks_by_repo(tasks)
        if any(not task.get("managed_repo") for task in rows.values()):
            raise PlatformError("固定开发范围不可混用托管和其他仓库", 409)
        fixed = {}
        for repo, task in rows.items():
            task = self._development_task(workspace, task)
            fixed[repo] = MappingProxyType({field: task.get(field) for field in (
                "repo", "base", "managed_repo", "git_source")})
        scoped = copy(self)
        scoped.repos = MappingProxyType({})
        scoped._development_scope = workspace, MappingProxyType(fixed)
        return scoped

    def _development_task(self, workspace, task):
        if self._development_scope is None:
            return task
        scoped_workspace, rows = self._development_scope
        fixed = rows.get(task["repo"]) if workspace == scoped_workspace else None
        if fixed is None or any(field in task and task[field] != fixed[field]
                                for field in ("base", "managed_repo", "git_source")):
            raise PlatformError("仓库超出固定开发范围", 409)
        return fixed

    def _development_tasks(self, workspace, tasks):
        if self._development_scope is None:
            return tasks
        scoped_workspace, rows = self._development_scope
        if workspace != scoped_workspace:
            raise PlatformError("工作空间超出固定开发范围", 409)
        return rows.values() if tasks is None else [self._development_task(workspace, task) for task in tasks]

    @contextmanager
    def validation_slot(self, workspace, key):
        identifier = sha256(f"{workspace}/{key}".encode()).hexdigest()
        with (self.locks / identifier).open("a+b") as handle:
            try:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                yield None
            else:
                # The child keeps the POSIX lock even if the server exits during a test.
                yield (handle.fileno(),) if os.name != "nt" else ()

    def names(self, workspace):
        return sorted(name for (scope, name), binding in self.repos.items()
                      if scope == workspace and (not binding.remote or remote_git.current(binding.path)))

    def remote_repositories(self, workspace):
        return [{"repo": name, **binding.remote.source(), "commit": remote_git.current(binding.path),
                 "publication_ready": binding.remote.publication is not None}
                for (scope, name), binding in sorted(self.repos.items()) if scope == workspace and binding.remote]

    @contextmanager
    def sync_remote(self, workspace, repo):
        binding = self.repos.get((workspace, repo))
        if not binding or not binding.remote:
            raise PlatformError("没有这个已登记的远程 Git 仓库", 404)
        with self.validation_slot(workspace, f"git-sync/{repo}") as slot:
            if slot is None:
                raise PlatformError("这个仓库正在同步，请稍后重试", 409)
            with remote_git.fetch(binding.path, binding.remote) as commit:
                yield binding, commit

    def _repository(self, workspace, repo):
        if self._development_scope is not None:
            return self.binding_for_task(workspace, {"repo": repo})
        binding = self.repos.get((workspace, repo))
        if binding is None:
            raise PlatformError("此仓库需要先由管理员登记到本地执行范围")
        if binding.remote:
            if not remote_git.current(binding.path):
                raise PlatformError("请先同步这个远程 Git 仓库", 409)
            if self._git(binding, "rev-parse", "--is-bare-repository").stdout.strip() != "true":
                raise PlatformError("远程 Git 镜像必须使用独立裸仓", 409)
            return binding
        actual = GitWorkspace.git(binding.path, "rev-parse", "--show-toplevel").stdout.strip()
        if Path(actual).resolve() != binding.path.resolve():
            raise PlatformError("配置位置与 Git 仓库根目录不一致")
        return binding

    @staticmethod
    def managed_task(project, repo):
        return {"repo": repo["name"], "base": repo["baseline"],
                "managed_repo": GitWorkspace.managed_key(project, repo["name"])}

    def binding_for_task(self, workspace, task):
        task = self._development_task(workspace, task)
        key = task.get("managed_repo")
        if key is None:
            return self._repository(workspace, task["repo"])
        try:
            if (not self.managed_git or not isinstance(key, str)
                    or GitWorkspace.managed_key(key[:10], task["repo"]) != key or task.get("git_source") is not None):
                raise ValueError("invalid managed binding")
            path = self.managed_git.directory(workspace, key)
            metadata = path / ".git"
            if metadata.is_symlink() or not metadata.is_dir():
                raise ValueError("missing managed repository")
            actual = GitWorkspace.git(path, "rev-parse", "--show-toplevel", local_only=True).stdout.strip()
            if Path(actual) != path:
                raise ValueError("unexpected managed repository root")
            binding = RepoBinding(path, (), managed_repo=key)
            base = self._managed_base(binding, task.get("base"))
            checked = self._managed_contract(binding, base, key)
        except (OSError, subprocess.SubprocessError, ValueError, PlatformError) as error:
            raise PlatformError("托管模板仓库或交付基线与登记不一致", 409) from error
        if not checked:
            return binding
        return RepoBinding(path, (sys.executable, "-I", "-B", managed_template.SERVICE_CHECK),
                           managed_template.CHECK_SUITE, managed_template.PROTECTED_PATHS, managed_repo=key)

    def _managed_contract(self, binding, base, key):
        """Re-read the marker and both trusted scripts in two Git processes, without caching across claims."""
        expected = {"contract.txt": f"{key}\n项目基线\n".encode()}
        for name in (managed_template.SERVICE_CHECK, managed_template.INTEGRATION_CHECK):
            expected[name] = managed_template.STARTER_FILES[name].encode()
        tree = self._git(binding, "--literal-pathspecs", "ls-tree", "-l", "-z", base, "--", *expected).stdout
        objects = {}
        for entry in tree.removesuffix("\0").split("\0"):
            meta, name = entry.split("\t", 1)
            mode, kind, oid, size = meta.split()
            if (name not in expected or name in objects or mode not in {"100644", "100755"}
                    or kind != "blob" or not GIT_OBJECT_ID.fullmatch(oid) or len(oid) != len(base)
                    or int(size) != len(expected[name])):
                raise ValueError("invalid managed contract entry")
            objects[name] = oid
        if objects.keys() not in ({"contract.txt"}, expected.keys()):
            raise ValueError("incomplete managed contract")
        payload = "".join(oid + "\n" for oid in objects.values()).encode()
        contents = GitWorkspace.git(binding.path, "cat-file", "--batch", data=payload, binary=True,
                                    local_only=True).stdout
        # Check every header, byte and delimiter, including missing/truncated responses.
        frames = (f"{oid} blob {len(expected[name])}\n".encode() + expected[name] + b"\n"
                  for name, oid in objects.items())
        if contents != b"".join(frames):
            raise ValueError("changed managed contract")
        return len(objects) == len(expected)

    @staticmethod
    def _managed_baseline_ref(commit):
        return f"refs/ai-rd-baselines/{commit}"

    def _managed_base(self, binding, base):
        initial = self._head(binding)
        if not isinstance(base, str) or len(base) != len(initial) or not GIT_OBJECT_ID.fullmatch(base):
            raise PlatformError("请提供完整的 Git 提交标识", 400)
        if base == initial:
            return base
        ref = self._managed_baseline_ref(base)
        pinned = self._git(binding, "rev-parse", "--verify", ref, check=False)
        if (pinned.returncode == 0 and pinned.stdout.strip() == base
                and self._git(binding, "symbolic-ref", "--quiet", ref, check=False).returncode == 1):
            return self._check_commit(binding, base, base)
        return self._check_commit(binding, base, initial)

    def managed_baseline_candidate(self, workspace, run, task):
        binding = self.binding_for_task(workspace, task)
        if not binding.managed_repo:
            raise PlatformError("交付仓库不是托管模板仓库", 409)
        change = task["change"]
        commit, base = change["commit"], task["base"]
        if change.get("candidate_ref") != f"refs/ai-rd/{workspace}/{run}/{commit}":
            raise PlatformError("托管基线需要平台登记的原始候选引用", 409)
        self._require_test_input(binding, task)
        if self._git(binding, "rev-list", "--parents", "-n", "1", commit).stdout.split() != [commit, base]:
            raise PlatformError("托管基线候选必须直接继承交付的固定基线", 409)
        return binding, commit

    def pin_managed_baseline(self, binding, commit):
        ref = self._managed_baseline_ref(commit)
        symbolic = self._git(binding, "symbolic-ref", "--quiet", ref, check=False)
        pinned = self._git(binding, "rev-parse", "--verify", ref, check=False)
        if symbolic.returncode != 1 or (pinned.returncode == 0 and pinned.stdout.strip() != commit):
            raise PlatformError("固定的托管基线 Git 引用已变化", 409)
        if pinned.returncode:
            self._git(binding, "update-ref", "--no-deref", ref, commit, "0" * len(commit))

    @staticmethod
    def _git(binding, *args, check=True, local_only=False):
        return GitWorkspace.git(binding.path, *args, check=check, local_only=local_only or bool(binding.managed_repo))

    def _check_commit(self, binding, value, ceiling):
        if not isinstance(value, str) or len(value) != len(ceiling) or not GIT_OBJECT_ID.fullmatch(value):
            raise PlatformError("请提供完整的 Git 提交标识", 400)
        exists = self._git(binding, "cat-file", "-t", value, check=False)
        if exists.returncode or exists.stdout.strip() != "commit":
            raise PlatformError("提交不存在于该仓库")
        if self._git(binding, "merge-base", "--is-ancestor", value, ceiling, check=False).returncode:
            raise PlatformError("提交超出了当前分支的历史")
        return value

    def _head(self, binding):
        if binding.remote:
            return remote_git.current(binding.path)
        ref = "refs/heads/main" if binding.managed_repo else "HEAD"
        return self._git(binding, "rev-parse", "--verify", ref).stdout.strip()

    @staticmethod
    def require_source(binding, task):
        source = binding.remote.source() if binding.remote else None
        if task.get("git_source") != source or task.get("managed_repo") != binding.managed_repo:
            raise PlatformError("交付固定的 Git 来源已变化", 409)

    def start(self, state, req, payload, *, repositories=None):
        if {"managed_repo", "managed_repos"} & payload.keys():
            raise PlatformError("托管仓库范围由当前项目确定", 400)
        version = req["active"]
        if version is None or type(payload.get("version")) is not int or payload["version"] != version:
            raise PlatformError("请使用当前已确认的需求版本启动交付")
        key = f"{req['id'].lower()}-v{version}"
        if key in state["runs"]:
            return state["runs"][key]
        project = entity(state["projects"], req["project"], "项目")
        if project["mode"] not in ("new", "existing"):
            raise PlatformError("当前项目没有可启动的 Git 交付范围")
        registered = {item["name"]: item for item in project["repos"]}
        names = list(registered) if repositories is None else repositories
        if not names or len(names) != len(set(names)) or set(names) - registered.keys():
            raise PlatformError("交付仓库必须与当前项目登记范围一致", 409)
        baselines = payload.get("baselines", {})
        if not isinstance(baselines, dict) or set(baselines) - set(names):
            raise PlatformError("基线必须与当前项目的登记仓库匹配", 400)
        tasks = []
        for index, repo in enumerate(names, 1):
            project_repo = registered[repo]
            if project["mode"] == "new":
                frozen = self.managed_task(project["id"], project_repo)
                if baselines.get(repo, frozen["base"]) != frozen["base"]:
                    raise PlatformError("新交付须使用项目当前生效的托管 Git 基线", 409)
                self.binding_for_task(state["workspace"], frozen)
            else:
                binding = self._repository(state["workspace"], repo)
                self.require_source(binding, project_repo)
                head = self._head(binding)
                base = self._check_commit(binding, baselines.get(repo, head), head)
                frozen = {"repo": repo, "base": base, **({"git_source": binding.remote.source()} if binding.remote else {})}
            tasks.append({"id": f"T-{index:02}", **frozen, "status": "pending", "change": None})
        run = {"id": f"D-{req['id'].removeprefix('REQ-')}", "key": key, "kind": "tracked",
               "requirement": req["id"], "version": version, "status": "tracked_started",
               "tasks": tasks, "validation": None, "validation_history": [],
               "evidence_revision": 0, "code_revision": 0, "created": now()}
        if project["mode"] == "new":
            run["managed_baseline_generation"] = project.get("baseline_generation", 0)
        run["knowledge_snapshot"] = delivery_knowledge.freeze(state, run)
        state["runs"][key] = run
        activity(state, "真实 Git 交付已启动", f"{req['title']} · v{version} · 基线已固定", key)
        return run

    @staticmethod
    def find(state, key, *, current=True):
        run = entity(state["runs"], key, "交付")
        if run.get("kind") != "tracked":
            raise PlatformError("此操作适用于已登记仓库的交付")
        if current and run["status"] == "superseded":
            raise PlatformError("该轮交付已归档")
        return run

    def record(self, state, payload):
        run = self.find(state, payload.get("run"))
        repo = text(payload, "repo", 64)
        task = next((item for item in run["tasks"] if item["repo"] == repo), None)
        if task is None:
            raise PlatformError("当前交付未绑定这个仓库", 404)
        binding = self.binding_for_task(state["workspace"], task)
        self.require_source(binding, task)
        tip = self._head(binding)
        commit = self._check_commit(binding, payload.get("commit"), tip)
        base = task["base"]
        if commit == base or self._git(binding, "merge-base", "--is-ancestor", base, commit, check=False).returncode:
            raise PlatformError("变更必须是在交付基线之后的提交")
        if task["change"] and task["change"]["commit"] == commit:
            return run
        result = self._record_change(state, run, task, binding, commit)
        if binding.remote:
            task["change"]["upstream_tip"] = tip
        return result

    def record_candidates(self, state, run, receipts):
        by_repo = {receipt["repo"]: receipt for receipt in receipts}
        if len(by_repo) != len(receipts) or by_repo.keys() != {task["repo"] for task in run["tasks"]}:
            raise PlatformError("候选回执未覆盖整个仓库组")

        def inspect(task):
            repo = task["repo"]
            receipt = by_repo[repo]
            binding = self.binding_for_task(state["workspace"], task)
            self.require_source(binding, task)
            commit, base = receipt["commit"], task["base"]
            if (receipt["base"] != base or receipt["check"]["returncode"] != 0
                    or len(commit) != len(base) or not GIT_OBJECT_ID.fullmatch(commit)
                    or self._git(binding, "rev-parse", f"{commit}^").stdout.strip() != base):
                raise PlatformError("候选提交与冻结基线或检查回执不一致")
            self._require_managed_protection(binding, task, commit)
            ref = f"refs/ai-rd/{state['workspace']}/{run['key']}/{commit}"
            existing = self._git(binding, "rev-parse", "--verify", ref, check=False)
            if not existing.returncode and existing.stdout.strip() != commit:
                raise PlatformError("候选 Git 引用已有不同的提交")
            return task, binding, commit, ref, bool(existing.returncode)

        # Only independent Git reads overlap. Do not publish a ref until the entire
        # frozen group passes. Keep writes, rollback and event order on the owner.
        if len(run["tasks"]) > 1:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="candidate-check") as pool:
                planned = list(pool.map(inspect, run["tasks"]))
        else:
            planned = list(map(inspect, run["tasks"]))

        created = []
        try:
            for task, binding, commit, ref, new in planned:
                if new:
                    self._git(binding, "update-ref", ref, commit, "0" * len(commit))
                    created.append((binding, ref, commit))
                self._record_change(state, run, task, binding, commit)
                task["change"].update(candidate_ref=ref, review="自动开发候选提交")
        except Exception:
            for binding, ref, commit in reversed(created):
                self._git(binding, "update-ref", "-d", ref, commit, check=False)
            raise
        if len(planned) > 1:
            run["commit_group"] = commit_group(state["workspace"], run["key"], run["tasks"])

    def discard_unpublished(self, workspace, run, publication):
        tasks = {task["repo"]: task for task in run["tasks"]}
        for receipt in publication["repositories"]:
            repo, commit = receipt["repo"], receipt["commit"]
            ref = f"refs/ai-rd/{workspace}/{run['key']}/{commit}"
            task = tasks.get(repo, {})
            if (task.get("change") or {}).get("candidate_ref") == ref:
                continue
            try:
                binding = self.binding_for_task(workspace, task) if task.get("managed_repo") else self.repos.get((workspace, repo))
            except PlatformError:
                continue
            if not binding:
                continue
            marker = "HEAD" if binding.remote else ".git"
            if not (binding.path / marker).exists():
                continue
            existing = self._git(binding, "rev-parse", "--verify", ref, check=False)
            if not existing.returncode and existing.stdout.strip() == commit:
                self._git(binding, "update-ref", "--no-deref", "-d", ref, commit)

    def _record_change(self, state, run, task, binding, commit):
        base, repo = task["base"], task["repo"]
        files = self._git(binding, "diff", "--no-ext-diff", "--name-only", base, commit).stdout.splitlines()
        diff = self._git(binding, "diff", "--no-ext-diff", "--no-textconv", "--no-color", base, commit).stdout
        task["change"] = {"repo": repo, "base": base, "commit": commit, "review": "Git 提交",
                          "files": files[:100], "file_count": len(files), "diff": diff[:24_000],
                          "diff_truncated": len(diff) > 24_000}
        task["status"] = "ready_for_tests"
        run["status"] = "tracked_ready" if all(task["change"] for task in run["tasks"]) else "tracked_started"
        run["validation"] = None
        run.pop("validation_error", None)
        run["evidence_revision"] = run.get("evidence_revision", 0) + 1
        run["code_revision"] = run.get("code_revision", 0) + 1
        activity(state, "已关联真实提交", f"{repo} · {commit[:12]} · {len(files)} 个文件", run["key"])
        return run

    @staticmethod
    def _require_current(is_current):
        if is_current is not None and not is_current():
            raise PlatformError("需求版本或员工授权已变化，已停止执行仓库检查")

    def _check_entry_sha256(self, binding, commit):
        paths = {PurePosixPath(arg) for arg in binding.test_command if not arg.startswith("-")}
        inputs = {path for path in paths if path.suffix == ".py"}
        inputs.update(PurePosixPath(path) for path in binding.protected_paths)
        entries = sorted(str(path) for path in inputs if path.parts and not path.is_absolute() and ".." not in path.parts)
        tree = self._git(binding, "--literal-pathspecs", "ls-tree", "-z", commit, "--", *entries).stdout if entries else ""
        return sha256(tree.encode()).hexdigest()

    def _require_managed_protection(self, binding, task, commit):
        if not binding.managed_repo:
            return
        if not binding.test_command:
            raise PlatformError("旧模板基线尚未配置可信的仓库检查", 409)
        base = task["base"]
        if (not isinstance(commit, str) or not GIT_OBJECT_ID.fullmatch(commit) or len(commit) != len(base)
                or self._git(binding, "merge-base", "--is-ancestor", base, commit, check=False).returncode):
            raise PlatformError("托管候选提交不属于当前交付固定基线", 409)
        if self._check_entry_sha256(binding, base) != self._check_entry_sha256(binding, commit):
            raise PlatformError("候选提交修改了受保护的托管模板检查或标识", 409)

    def verify(self, workspace, run, *, lock_fds=(), is_current=None):
        bindings = []
        for task in run["tasks"]:
            self._require_current(is_current)
            if not task["change"]:
                raise PlatformError("请先关联所有仓库的提交")
            binding = self.binding_for_task(workspace, task)
            self._require_test_input(binding, task)
            if not binding.test_command:
                raise PlatformError("该仓库尚未配置本地测试方案")
            bindings.append((task, binding))
        results = []
        plan = {item["repo"]: item for item in run.get("repositories", [])}
        commits = {item["repo"]: item["change"]["commit"] for item, _ in bindings}
        for task, binding in bindings:
            self._require_current(is_current)
            commit = task["change"]["commit"]
            self._require_test_input(binding, task)
            dependency_names = plan.get(task["repo"], {}).get("requires", [])
            dependencies = {name: commits[name] for name in dependency_names}
            managed = {"tasks": run["tasks"]} if binding.managed_repo else {}
            code, log, elapsed_ms = self.check_candidate(
                workspace, task["repo"], commit, dependencies, lock_fds,
                isolated=bool(binding.managed_repo or binding.remote or task["change"].get("candidate_ref")), **managed)
            self._require_current(is_current)
            self._require_test_input(binding, task)
            output = log.encode("utf-8")
            results.append({
                "repo": task["repo"], "commit": commit, "returncode": code, "passed": code == 0,
                "output": log, "input": "git_archive", "receipt_schema": GIT_ARCHIVE_RECEIPT_SCHEMA,
                "suite": binding.suite, "at": now(), "elapsed_ms": elapsed_ms, "elapsed_source": "monotonic",
                "check_command_sha256": sha256(json.dumps(binding.test_command, ensure_ascii=False).encode()).hexdigest(),
                "check_entry_sha256": self._check_entry_sha256(binding, commit),
                "output_sha256": sha256(output).hexdigest(), "output_bytes": len(output),
                "output_lines": log.count("\n") + int(bool(log) and not log.endswith("\n")),
            })
        return results

    @staticmethod
    def _tasks_by_repo(tasks):
        rows = {}
        for task in tasks:
            repo = segment(task["repo"])
            if repo in rows:
                raise PlatformError("固定提交组包含重复的仓库标识", 409)
            rows[repo] = task
        managed = [task["managed_repo"] for task in rows.values() if task.get("managed_repo")]
        if managed and (len(managed) != len(rows) or any(not isinstance(key, str) for key in managed)
                        or len({key[:10] for key in managed}) != 1):
            raise PlatformError("固定提交组不可混用不同项目或托管范围的仓库", 409)
        return rows

    def check_candidate(self, workspace, repo, commit, dependencies, lock_fds, *, isolated=True, tasks=None):
        tasks = self._development_tasks(workspace, tasks)
        scoped = self._tasks_by_repo(tasks) if tasks is not None else None
        if scoped is not None and (repo not in scoped or dependencies.keys() - scoped.keys() or repo in dependencies):
            raise PlatformError("候选提交及依赖必须属于当前交付的仓库范围", 409)
        task = scoped[repo] if scoped is not None else {"repo": repo}
        binding = self.binding_for_task(workspace, task)
        self._require_managed_protection(binding, task, commit)
        isolated = isolated or bool(binding.managed_repo)
        if not dependencies:
            with self.snapshot(binding, commit) as target:
                return self.check_snapshot(binding, target, lock_fds, isolated=isolated)
        with self.group_snapshot(workspace, {**dependencies, repo: commit}, tasks=scoped.values() if scoped is not None else None) as root:
            return self.check_snapshot(binding, root / repo, lock_fds, isolated=isolated, boundary=root,
                                       manifest=root / "manifest.json")

    def integration_config(self, workspace, tasks):
        return self._integration_input(workspace, tasks)[0]

    def _integration_input(self, workspace, tasks):
        """Resolve one frozen script per invocation. No binding survives the check."""
        rows = self._tasks_by_repo(tasks)
        managed = any(task.get("managed_repo") for task in rows.values())
        if managed:
            if not 2 <= len(rows) <= 8:
                raise PlatformError("托管跨仓交付需每个仓库具有可信的模板检查", 409)
            bindings = {repo: self.binding_for_task(workspace, task) for repo, task in rows.items()}
            if not all(b.test_command for b in bindings.values()):
                raise PlatformError("托管跨仓交付需每个仓库具有可信的模板检查", 409)
            preset = IntegrationBinding(min(rows), managed_template.INTEGRATION_CHECK, managed_template.INTEGRATION_SUITE)
        else:
            preset = self.integrations.get((workspace, frozenset(rows)))
        if not preset:
            raise PlatformError("服务器尚未配置此仓库组的跨仓联调脚本", 400)
        task = rows[preset.repository]
        binding = bindings[preset.repository] if managed else self.binding_for_task(workspace, task)
        self.require_source(binding, task)
        _, source = self.original_file(binding, task["base"], preset.script)
        config = {"repo": preset.repository, "base": task["base"], "script": preset.script,
                  "suite": preset.suite, "sha256": sha256(source).hexdigest()}
        return config, binding, source

    def integrate(self, workspace, run, lock_fds, *, is_current=None):
        self._require_current(is_current)
        tasks = run["tasks"]
        expected = commit_group(workspace, run["key"], tasks)
        if run.get("commit_group") != expected:
            raise PlatformError("提交组与当前交付证据不一致")
        config, binding, script = self._integration_input(workspace, tasks)
        if run.get("integration") != config:
            raise PlatformError("固定联调脚本或预设已变化")
        for task in tasks:
            self._require_current(is_current)
            self._require_test_input(self.binding_for_task(workspace, task), task)
        repo_commits = {item["repo"]: item["commit"] for item in expected["commits"]}
        self._require_current(is_current)
        managed = {"tasks": tasks} if binding.managed_repo else {}
        with self.group_snapshot(workspace, repo_commits, group=expected["id"], **managed) as root:
            driver = root / "_integration_driver.py"
            driver.write_bytes(script)
            command = (sys.executable, "-B", str(driver), str(root / "manifest.json"))
            check = RepoBinding(root, command, config["suite"])
            self._require_current(is_current)
            code, output, elapsed = self.check_snapshot(check, root, lock_fds, isolated=True)
        for task in tasks:
            self._require_current(is_current)
            self._require_test_input(self.binding_for_task(workspace, task), task)
        receipt = {"group": expected["id"], "commits": expected["commits"], "suite": config["suite"],
                "script_sha256": config["sha256"], "passed": code == 0, "returncode": code,
                "output": output, "elapsed_ms": elapsed, "at": now()}
        if code != 0:
            receipt["failure_kind"] = self._integration_failure(code, output, expected["id"])
        release_evidence.evaluate(self, workspace, run, receipt, is_current)
        return receipt

    @staticmethod
    def _integration_failure(code, output, group):
        if code != 1 or not (lines := output.strip().splitlines()):
            return "execution"
        line = lines[-1]
        if line in {"AssertionError"} or line.startswith("AssertionError:"):
            return "contract" if any(item.startswith("Traceback (most recent call last):") for item in lines) else "execution"
        try:
            result = json.loads(line)
        except ValueError:
            return "execution"
        if (isinstance(result, dict) and result.get("group") == group and result.get("passed") is False
                and result.get("failure_kind") == "contract" and isinstance(result.get("error"), str)
                and result["error"].strip()):
            return "contract"
        return "execution"

    def _require_test_input(self, binding, task):
        self.require_source(binding, task)
        change = task["change"]
        self._require_managed_protection(binding, task, change["commit"])
        ref = change.get("candidate_ref")
        if ref:
            result = self._git(binding, "rev-parse", "--verify", ref, check=False)
            if result.returncode or result.stdout.strip() != change["commit"]:
                raise PlatformError("候选提交的固定 Git 引用已变化")
        elif binding.remote:
            tip = change.get("upstream_tip")
            saved = self._git(binding, "rev-parse", "--verify", remote_git.pin(tip), check=False)
            if saved.returncode or saved.stdout.strip() != tip:
                raise PlatformError("远程提交的固定 Git 引用已变化", 409)
            self._check_commit(binding, change["commit"], tip)
        else:
            self._require_clean_commit(binding, change["commit"])

    @contextmanager
    def snapshot(self, binding, commit):
        with tempfile.TemporaryDirectory(prefix="rd-git-test-", ignore_cleanup_errors=True) as scratch:
            root = Path(scratch).resolve()
            target = root / "source"
            self._extract(binding, commit, root / "source.zip", target)
            yield target

    @contextmanager
    def group_snapshot(self, workspace, commits, *, group=None, tasks=None):
        tasks = self._development_tasks(workspace, tasks)
        scoped = self._tasks_by_repo(tasks) if tasks is not None else None
        if not commits or (scoped is not None and commits.keys() - scoped.keys()):
            raise PlatformError("快照仓库必须属于当前交付的仓库范围", 409)
        with tempfile.TemporaryDirectory(prefix="rd-git-group-", ignore_cleanup_errors=True) as scratch:
            root = Path(scratch).resolve()
            target = root / "source"
            manifest = {"group": group, "repositories": {}}
            for repo, commit in commits.items():
                segment(repo)
                task = scoped[repo] if scoped is not None else {"repo": repo}
                binding = self.binding_for_task(workspace, task)
                self._require_managed_protection(binding, task, commit)
                self._extract(binding, commit, root / f"{repo}.zip", target / repo)
                manifest["repositories"][repo] = {"path": repo, "commit": commit}
            (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            yield target

    def _extract(self, binding, commit, archive_path, target):
        self._git(binding, "archive", "--format=zip", f"--output={archive_path}", commit)
        self.unpack(archive_path, target)

    @staticmethod
    def unpack(archive_path, target):
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            if len(entries) > 1500 or sum(info.file_size for info in entries) > 32 * 1024 * 1024:
                raise PlatformError("提交快照超出本地测试范围")
            for info in entries:
                path = Path(info.filename)
                if (path.is_absolute() or "\\" in info.filename or ".." in path.parts
                        or any(part.casefold() == ".git" for part in path.parts)
                        or stat.S_ISLNK(info.external_attr >> 16)):
                    raise PlatformError("提交快照包含受限路径")
            target.mkdir(parents=True, exist_ok=True)
            archive.extractall(target)
            for info in entries:
                if not info.is_dir() and (info.external_attr >> 16) & 0o111:
                    extracted = target / info.filename
                    extracted.chmod(extracted.stat().st_mode | 0o111)

    def check_snapshot(self, binding, target, lock_fds, *, isolated=False, boundary=None, manifest=None, scratch=None):
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR") if key in os.environ}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        command = binding.test_command
        if manifest:
            env["AI_RD_REPO_MANIFEST"] = str(manifest)
        if isolated:
            boundary = boundary or target
            scratch = scratch or boundary.parent / "checks"
            scratch.mkdir(exist_ok=True)
            git_dir = "/Library/Developer/CommandLineTools/usr/bin"
            env.update(TMPDIR=str(scratch), HOME=str(scratch), PATH=f"{git_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            command = isolated_command(command, boundary, scratch)
        started = monotonic()
        with tempfile.TemporaryFile() as output:
            try:
                with subprocess.Popen(command, cwd=target, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                      stderr=subprocess.STDOUT, pass_fds=lock_fds,
                                      start_new_session=isolated) as process:
                    try:
                        code = process.wait(timeout=45)
                    except subprocess.TimeoutExpired:
                        code = 124
                        if not isolated:
                            process.kill()
                    finally:
                        if isolated:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
            except OSError:
                raise PlatformError("仓库预设检查进程无法启动")
            output.seek(0, os.SEEK_END)
            output.seek(max(0, output.tell() - 12_000))
            log = output.read().decode("utf-8", errors="replace")
        return code, log, round((monotonic() - started) * 1000)

    def original_file(self, binding, base, path, *, maximum=None, local_only=False):
        entry = self._git(binding, "ls-tree", base, "--", path, local_only=local_only).stdout
        fields = entry.split(maxsplit=1)
        if not fields or fields[0] not in {"100644", "100755"}:
            raise PlatformError("模型只能改动基线中的普通文件")
        blob = f"{base}:{path}"
        if maximum is not None and int(self._git(binding, "cat-file", "-s", blob, local_only=local_only).stdout) > maximum:
            raise PlatformError("单仓文件超过模型输入上限", 400)
        return fields[0], GitWorkspace.git(binding.path, "cat-file", "blob", blob, binary=True,
                                           local_only=local_only or bool(binding.managed_repo)).stdout

    def commit_candidate(self, binding, base, root, changed, key):
        index = root.parent / "candidate.index"
        GitWorkspace.git(binding.path, "read-tree", base, index=index)
        for path in changed:
            mode, _ = self.original_file(binding, base, path)
            blob = GitWorkspace.git(binding.path, "hash-object", "-w", "--stdin",
                                    data=(root / path).read_bytes()).stdout.decode().strip()
            GitWorkspace.git(binding.path, "update-index", "--cacheinfo", mode, blob, path, index=index)
        tree = GitWorkspace.git(binding.path, "write-tree", index=index).stdout.strip()
        return self._git(binding, "commit-tree", tree, "-p", base, "-m", f"AI development: {key}").stdout.strip()

    def precheck_draft(self, binding, workspace, key, task, commit, paths, *, pin=False):
        base = task["base"]
        if (not isinstance(commit, str) or not GIT_OBJECT_ID.fullmatch(commit) or len(commit) != len(base)
                or self._git(binding, "rev-list", "--parents", "-n", "1", commit,
                             local_only=True).stdout.split() != [commit, base]):
            raise PlatformError("预检草稿与固定 Git 基线不一致", 409)
        changed = set(self._git(binding, "diff-tree", "--no-commit-id", "--name-only", "-r", base, commit,
                                local_only=True).stdout.splitlines())
        if not changed or not changed <= set(paths):
            raise PlatformError("预检草稿超出已授权文件范围", 403)
        ref = f"refs/ai-rd-precheck/{workspace}/{key}/{commit}"
        existing = self._git(binding, "rev-parse", "--verify", ref, check=False, local_only=True)
        if existing.returncode and pin:
            self._git(binding, "update-ref", ref, commit, "0" * len(commit), local_only=True)
        elif existing.returncode or existing.stdout.strip() != commit:
            raise PlatformError("固定预检草稿不存在或已变化", 409)

    def checked_checkpoint_candidate(self, workspace, key, task, receipt, paths, *, pin=False):
        binding = self.binding_for_task(workspace, task)
        self.require_source(binding, task)
        commit, base = receipt["commit"], task["base"]
        if (len(commit) != len(base) or not GIT_OBJECT_ID.fullmatch(commit) or receipt["base"] != base or receipt["check"]["returncode"] != 0
                or self._git(binding, "rev-list", "--parents", "-n", "1", commit).stdout.split() != [commit, base]):
            raise PlatformError("模型接棒的候选提交与原基线或检查回执不一致", 409)
        changed = self._git(binding, "diff", "--no-ext-diff", "--no-renames", "--name-only", base, commit).stdout.splitlines()
        if not changed or set(changed) != set(receipt["files"]) or set(changed) - set(paths):
            raise PlatformError("模型接棒的候选提交超出原文件范围", 409)
        ref = f"refs/ai-rd-checkpoints/{workspace}/{key}/{commit}"
        if pin:
            self._git(binding, "update-ref", "--no-deref", ref, commit)
        if self._git(binding, "rev-parse", "--verify", ref, check=False).stdout.strip() != commit:
            raise PlatformError("模型接棒的固定候选已变化", 409)
        return binding

    def _require_clean_commit(self, binding, commit):
        if self._head(binding) != commit:
            raise PlatformError("工作区 HEAD 与待验收提交不一致")
        if self._git(binding, "status", "--porcelain", "--untracked-files=normal").stdout.strip():
            raise PlatformError("工作区存在未提交变更，请先提交再验收")

    def finish(self, state, run, results, *, actor=None, integration=None):
        run["validation"] = results
        run.pop("validation_error", None)
        run["evidence_revision"] = run.get("evidence_revision", 0) + 1
        run["validation_history"] = [*run["validation_history"][-9:], results]
        if integration is not None:
            run["integration_validation"] = integration
            run["integration_history"] = [*run.get("integration_history", [])[-9:], integration]
        joint_passed = not run.get("commit_group") or (integration is not None and integration["passed"])
        passed = all(result["passed"] for result in results) and joint_passed
        run["status"] = "tracked_verified" if passed else "tracked_failed"
        for task, result in zip(run["tasks"], results, strict=True):
            task["status"] = "verified" if result["passed"] else "failed"
        success = "仓库与模板联调通过" if "business_policy" in run else "真实工程验收通过"
        activity(state, success if passed else "真实工程验收失败",
                 f"{sum(result['passed'] for result in results)}/{len(results)} 个仓库测试通过", run["key"], actor=actor)
        return run
