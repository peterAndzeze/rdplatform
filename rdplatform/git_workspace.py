import hashlib
import json
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic


SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
GIT_OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")


def segment(value):
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError("标识仅接受小写字母、数字和短横线")
    return value


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as file:
        name = file.name
        try:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


class GitWorkspace:
    def __init__(self, root):
        self.root = root.resolve()

    def directory(self, workspace, repo):
        path = self.root / "repos" / segment(workspace) / segment(repo)
        if path.resolve() != path:
            raise ValueError("托管仓库路径包含符号链接")
        return path

    @staticmethod
    def managed_key(project, repo):
        if not isinstance(project, str) or not re.fullmatch(r"p-[0-9a-f]{8}", project.lower()):
            raise ValueError("托管模板项目标识无效")
        slug = segment(repo)
        suffix = hashlib.sha256(slug.encode()).hexdigest()[:10]
        return segment(f"{project.lower()}-{slug[:36]}-{suffix}")

    @staticmethod
    def git(path, *args, check=True, index=None, data=None, binary=False, config=None, timeout=15,
            local_only=False, stdout_limit=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        if local_only:
            env["GIT_ALLOW_PROTOCOL"] = ""
            env["GIT_NO_LAZY_FETCH"] = "1"
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        if config:
            env["GIT_CONFIG_COUNT"] = str(len(config))
            for number, (key, value) in enumerate(config.items()):
                env[f"GIT_CONFIG_KEY_{number}"] = key
                env[f"GIT_CONFIG_VALUE_{number}"] = value
        command = ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-c", "user.name=AI R&D Platform",
                   "-c", "user.email=automation@local.invalid", *args]
        if stdout_limit is not None:
            return GitWorkspace._git_prefix(command, path, env, stdout_limit, timeout)
        return subprocess.run(
            command,
            cwd=path, env=env, input=data, capture_output=True, text=data is None and not binary, timeout=timeout, check=check,
        )

    @staticmethod
    def _git_prefix(command, path, env, limit, timeout):
        """Return binary output up to limit + 1 so callers can report truncation."""
        deadline = monotonic() + timeout
        with subprocess.Popen(command, cwd=path, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as git:
            with ThreadPoolExecutor(max_workers=1) as reader:
                output = reader.submit(git.stdout.read, limit + 1)
                try:
                    data = output.result(timeout=max(0, deadline - monotonic()))
                    if len(data) <= limit:
                        code = git.wait(timeout=max(0, deadline - monotonic()))
                        if code:
                            raise subprocess.CalledProcessError(code, command)
                except TimeoutError as error:
                    raise subprocess.TimeoutExpired(command, timeout) from error
                finally:
                    if git.poll() is None:
                        git.kill()
        return subprocess.CompletedProcess(command, 0, data, b"")

    def ensure(self, workspace, repo, *, starter=None):
        path = self.directory(workspace, repo)
        path.mkdir(parents=True, exist_ok=True)
        if not (path / ".git").exists():
            self.git(path, "init", "--initial-branch=main")
        if self.git(path, "rev-parse", "--verify", "refs/heads/main", check=False).returncode:
            atomic_text(path / "contract.txt", f"{repo}\n项目基线\n")
            for filename, content in (starter or {}).items():
                atomic_text(path / filename, content)
            self.git(path, "add", "--", "contract.txt", *(starter or ()))
            self.git(path, "commit", "-m", "Initialize local service contract")
        return self.git(path, "rev-parse", "refs/heads/main").stdout.strip()

    def change(self, workspace, repo, branch, text, review, source):
        base = self.ensure(workspace, repo)
        path = self.directory(workspace, repo)
        ref = f"refs/heads/{segment(branch)}"
        previous = self.git(path, "rev-parse", "--verify", ref, check=False)
        if not previous.returncode and previous.stdout.strip() != base:
            commit = previous.stdout.strip()
        else:
            self.git(path, "switch", "--force-create", branch, base)
            atomic_text(path / "contract.txt", text)
            atomic_text(path / "service.py", source)
            self.git(path, "add", "contract.txt", "service.py")
            self.git(path, "commit", "-m", f"Record {review} service contract")
            commit = self.git(path, "rev-parse", "HEAD").stdout.strip()
        actual = self.read(workspace, repo, commit)
        if actual != text or self.read(workspace, repo, commit, "service.py") != source:
            raise ValueError("已有评审分支内容与需求快照不一致")
        return {"repo": repo, "branch": branch, "base": base, "commit": commit,
                "review": review, "diff": self.git(path, "diff", base, commit, "--", "contract.txt", "service.py").stdout}

    def branch_commit(self, workspace, repo, branch):
        path = self.directory(workspace, repo)
        return self.git(path, "rev-parse", "--verify", f"refs/heads/{segment(branch)}").stdout.strip()

    def read(self, workspace, repo, commit, artifact="contract.txt"):
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("无效的提交标识")
        path = self.directory(workspace, repo)
        if artifact not in {"contract.txt", "service.py"}:
            raise ValueError("不可读取该工件")
        return self.git(path, "show", f"{commit}:{artifact}").stdout

    def install(self, workspace, run, change):
        target = self.release_folder(workspace, run) / f"{segment(change['repo'])}.json"
        receipt, expected = self._deployment_artifact(workspace, run, change)
        manifest = json.dumps(expected, ensure_ascii=False)
        if target.exists():
            if target.read_text() != manifest:
                raise ValueError("部署目录已有不同的构建制品")
        else:
            atomic_text(target, manifest)
        return receipt

    def _deployment_artifact(self, workspace, run, change):
        contract = self.read(workspace, change["repo"], change["commit"])
        code = self.read(workspace, change["repo"], change["commit"], "service.py")
        digest = hashlib.sha256(code.encode()).hexdigest()
        receipt = {"state": "installed", "commit": change["commit"], "sha256": digest,
                   "path": f"{run}/{change['repo']}.json"}
        return receipt, {**receipt, "contract": contract, "code": code}

    def release_folder(self, workspace, run):
        folder = self.root / "deployments" / segment(workspace) / segment(run)
        if folder.resolve() != folder:
            raise ValueError("本地部署路径包含符号链接")
        return folder

    def read_install(self, workspace, run, change):
        target = self.release_folder(workspace, run) / f"{segment(change['repo'])}.json"
        actual = json.loads(target.read_text())
        _, expected = self._deployment_artifact(workspace, run, change)
        if actual != expected:
            raise ValueError("已安装制品与验收提交不一致")
        return actual["code"]
