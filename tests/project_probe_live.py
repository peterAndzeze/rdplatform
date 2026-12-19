"""Trusted local rehearsal. No user-provided code, classpath or compiler flags."""
from pathlib import Path
import re
import secrets
import select
import subprocess
import tempfile

from rdplatform import project_probe, rule_java, rule_runtime
from rdplatform.git_workspace import GIT_OBJECT_ID, GitWorkspace

CASES = [
    dict(id=name, source_ac="AC-04", target_ac="AC-21", inputs=[day], expected=[value, value])
    for name, day, value in (("before", 6, 1), ("deadline", 7, 1), ("after", 8, 0),
                            ("invalid", -1, 0), ("today", 0, 1), ("old_limit", 14, 0), ("later", 15, 0))
]


NEXT_CASES = [
    dict(id=name, source_ac="AC-04", target_ac="AC-21", inputs=[day], expected=[value, value])
    for name, day, value in (("before", 4, 1), ("deadline", 5, 1), ("after", 6, 0),
                            ("invalid", -1, 0), ("today", 0, 1), ("old_limit", 7, 0), ("later", 8, 0))
]


def _blob(repo, commit, filename):
    git = GitWorkspace.git
    if (not GIT_OBJECT_ID.fullmatch(commit)
            or git(repo, "cat-file", "-t", commit, local_only=True).stdout.strip() != "commit"):
        raise ValueError("expected a fixed commit")
    tree = git(repo, "--literal-pathspecs", "ls-tree", "-z", commit, "--", filename,
               local_only=True, stdout_limit=512).stdout
    if not re.fullmatch(rb"100(?:644|755) blob [0-9a-f]{40}(?:[0-9a-f]{24})?\t" + re.escape(filename.encode()) + rb"\0", tree):
        raise ValueError("expected a regular Java source")
    return git(repo, "cat-file", "blob", commit + ":" + filename, local_only=True,
               stdout_limit=4096).stdout.decode("utf-8")


def _files(source, target, repos, reminders, next_version=False):
    from tests import java_graph_live as store, project_repair_live as reminder

    if set(source) != set(store.FILES) or set(target) != {reminder.REPO}:
        raise ValueError("unexpected group")
    current = {repo: _blob(repos[repo], sha, store.FILES[repo]) for repo, sha in source.items()}
    body = _blob(reminders, target[reminder.REPO], reminder.FILE)
    allowed = (store.NEXT_SOURCE, store.NEXT_FIXED) if next_version else (store.SOURCE, store.FIXED)
    targets = ((reminder.NEXT_SOURCE, reminder.NEXT_CANDIDATE, reminder.NEXT_FIXED) if next_version
               else (reminder.SOURCE, reminder.FIXED))
    if current not in allowed or body not in targets:
        raise ValueError("unrecognized Git snapshot")
    return {store.FILES[k]: v for k, v in current.items()} | {reminder.FILE: body}


def _rpc(source, target, repos, reminders, clock_skew, next_version=False):
    cases = NEXT_CASES if next_version else CASES
    files = _files(source, target, repos, reminders, next_version)
    if type(clock_skew) is not int or clock_skew not in (0, 1):
        raise ValueError("expected normal time or one-day test fault")
    java = Path(rule_java.java_command())
    driver = Path(__file__).with_name("ProjectReminderRpc.java")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for filename, text in files.items():
            (root / filename).write_text(text, encoding="utf-8")
        config = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                      text=True, env={"HOME": folder, "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin",
                                      "RPC_SESSION": secrets.token_hex(32)})
        subprocess.run([java.with_name("javac"), "-proc:none", "-d", ".", *files, driver],
                       check=True, timeout=30, **config)
        jvm = [java, "-Xmx64m", "-XX:ActiveProcessorCount=2", "-cp", ".", "ProjectReminderRpc"]
        with subprocess.Popen([*jvm, "target", str(len(cases)), str(clock_skew)], **config) as server:
            try:
                if not select.select([server.stdout], [], [], 15)[0]:
                    raise TimeoutError("target startup")
                port = server.stdout.readline().strip()
                if not re.fullmatch(r"[1-9][0-9]{0,4}", port):
                    raise ValueError("loopback listener startup failed: " + server.stderr.read(500))
                output = subprocess.run([*jvm, "source", port, *(str(c["inputs"][0]) for c in cases)],
                                        check=True, timeout=20, **config).stdout
                if server.wait(timeout=10):
                    raise ValueError("target failed")
            finally:
                if server.poll() is None:
                    server.kill()
    return output.splitlines()


def measure(source, target, repos, reminders, *, nonce, clock_skew=0, next_version=False):
    """Use exact Git objects, including for the independent, pre-repair control."""
    lines = _rpc(source, target, repos, reminders, clock_skew, next_version)
    results = []
    for case, line in zip(NEXT_CASES if next_version else CASES, lines, strict=True):
        trace, day, observed, eligible, reminder = line.split()
        if int(day) != case["inputs"][0] or int(observed) != int(day) + clock_skew:
            raise ValueError("unexpected RPC input")
        results.append(dict(id=case["id"], source_ac=case["source_ac"], target_ac=case["target_ac"],
                            inputs=[int(day)], actual=[int(eligible), int(reminder)], trace=trace, nonce=nonce))
    return results


def publish(data_dir, ticket, repos, reminders, *, clock_skew=0):
    with rule_runtime._local(data_dir) as db:
        binding = project_probe._binding(db, ticket)
        if binding["cases"] != CASES:
            raise ValueError("unknown test plan")
    results = measure(ticket["source"]["commits"], ticket["target"]["commits"], repos, reminders,
                      nonce=ticket["nonce"], clock_skew=clock_skew)
    return project_probe.publish(data_dir, ticket, results)
