"""Offline recovery of one approved managed baseline, without importing runtime authority."""

import io
import json
import re
import shutil
import stat
from datetime import datetime
from hashlib import sha256
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as ZlibError

from . import deployments, managed_baselines, managed_template
from .coordination import commit_group
from .domain import PlatformError
from .git_workspace import GIT_OBJECT_ID, GitWorkspace, segment
from .tracked import GIT_ARCHIVE_RECEIPT_SCHEMA


_ENTRY = {"repo", "base", "commit", "artifact_sha256", "tree_sha256"}
_FIELDS = {"source_workspace", "project", "generation", "run", "deployment", "group", "approval",
           "approved_at", "accepted_at", "repositories", "source_sha256", "acceptance_sha256",
           "acceptance_elapsed_ms", "installed_at"}
_FILES = {"contract.txt", *managed_template.STARTER_FILES}
_SCRIPT = managed_template.STARTER_FILES[managed_template.INTEGRATION_CHECK].encode()
_INVALID = (EOFError, AttributeError, KeyError, TypeError, IndexError, OSError, RuntimeError, OverflowError,
            PlatformError, BadZipFile, ZlibError)


def _require(condition, message="恢复回执缺失或与已批准的托管基线不一致"):
    if not condition:
        raise ValueError(message)


def _expected_output(group):
    return json.dumps({"group": group["id"], "passed": True, "repositories": len(group["commits"])}) + "\n"


def _source_digest(receipt, group):
    """Reconstruct only the fields covered by the original managed baseline approval."""
    workspace, project, run = receipt["source_workspace"], receipt["project"], receipt["run"]
    rows = receipt["repositories"]
    integration = dict(repo=rows[0]["repo"], base=rows[0]["base"], script=managed_template.INTEGRATION_CHECK,
                       suite=managed_template.INTEGRATION_SUITE, sha256=sha256(_SCRIPT).hexdigest())
    check = dict(suite=integration["suite"], returncode=0, output=_expected_output(group),
                 elapsed_ms=receipt["acceptance_elapsed_ms"])
    return managed_baselines._source_digest(dict(
        group=group, integration=integration, smoke_sha256=None,
        candidate_refs={r["repo"]: f"refs/ai-rd/{workspace}/{run}/{r['commit']}" for r in rows},
        managed_repos={r["repo"]: GitWorkspace.managed_key(project, r["repo"]) for r in rows},
        acceptance=dict(group=group["id"], checks=[check], passed=True, at=receipt["accepted_at"]),
        installed=[dict(r, installed_at=receipt["installed_at"][r["repo"]]) for r in rows]))


def _manifest(receipt):
    """Derive paths only from bounded, canonical identifiers. No source paths travel."""
    _require(isinstance(receipt, dict) and receipt.keys() == _FIELDS)
    workspace = segment(receipt["source_workspace"])
    _require(re.fullmatch(r"P-[0-9A-F]{8}", receipt["project"])
             and re.fullmatch(r"req-[0-9a-f]{8}-v[1-9][0-9]*", receipt["run"])
             and re.fullmatch(r"TD-[a-f0-9]{32}", receipt["deployment"])
             and re.fullmatch(r"MB-[a-f0-9]{32}", receipt["approval"])
             and re.fullmatch(r"[a-f0-9]{64}", receipt["source_sha256"])
             and type(receipt["generation"]) is int and receipt["generation"] > 0)
    _require(type(receipt["acceptance_elapsed_ms"]) is int and receipt["acceptance_elapsed_ms"] >= 0
             and isinstance(receipt["installed_at"], dict))
    for value in (receipt["approved_at"], receipt["accepted_at"], *receipt["installed_at"].values()):
        stamp = datetime.fromisoformat(value)
        _require(stamp.tzinfo and stamp.isoformat(timespec="seconds") == value)
    rows = receipt["repositories"]
    _require(isinstance(rows, list) and 2 <= len(rows) <= 8)
    tasks = []
    for row in rows:
        _require(isinstance(row, dict) and row.keys() == _ENTRY
                 and GIT_OBJECT_ID.fullmatch(row["base"]) and GIT_OBJECT_ID.fullmatch(row["commit"])
                 and len(row["commit"]) == len(row["base"]) and row["commit"] != row["base"]
                 and all(re.fullmatch(r"[a-f0-9]{64}", row[k]) for k in ("artifact_sha256", "tree_sha256")))
        tasks.append(dict(repo=segment(row["repo"]), base=row["base"], change={"commit": row["commit"]}))
    names = [t["repo"] for t in tasks]
    group = commit_group(workspace, receipt["run"], tasks)
    _require(names == sorted(set(names)) and group["id"] == receipt["group"]
             and set(names) == receipt["installed_at"].keys()
             and receipt["acceptance_sha256"] == sha256(_expected_output(group).encode()).hexdigest()
             and _source_digest(receipt, group) == receipt["source_sha256"])
    # Keep the archived manifest self-contained and independent of live deployment records.
    manifest = {"environment": "test", "deployment": receipt["deployment"], "group": group["id"],
                "repositories": {r["repo"]: dict(path=r["repo"], base=r["base"], commit=r["commit"])
                                 for r in rows}, "recovery": receipt}
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


def _approved(state, project_id):
    project = state["projects"][project_id]
    generation = project["baseline_generation"]
    ledger = state["managed_baselines"][project_id]
    origin = ledger["origins"][str(generation)]
    key = origin["source_run"]
    run = state["runs"][key]
    record, = (item for item in ledger["requests"][key] if item["id"] == origin["source_request"])
    _require(project["id"] == project_id and run["key"] == key
             and key == f"{run['requirement'].lower()}-v{run['version']}"
             and run["workflow"]["status"] == "completed"
             and record["status"] == "approved" and record["generation"] == generation - 1
             and record["requested"]["registered"] is True and record["decided"]["registered"] is True
             and record["requested"]["id"] != record["decided"]["id"])
    for environment in ("test_environments", "preproduction_environments"):
        env = state.get(environment, {}).get(project_id, {})
        _require(not any(r["status"] in deployments.IN_FLIGHT for r in env.get("releases", {}).values()),
                 "项目有在途发布，待发布或回滚结束后再导出")
    # Reuse the adoption checks on the exact *previous* bases frozen in the run. Confirm
    # separately that the selected approval's output is still the whole current baseline.
    old = dict(project, baseline_generation=generation - 1, repos=[
        dict(name=t["repo"], baseline=t["base"]) for t in run["tasks"]])
    release = managed_baselines._source(state, run, old)
    _require(managed_baselines._current_record(record, old, release)
             and state["test_environments"][project_id]["healthy"] == release["id"]
             and release["group"] == {"id": record["group"], "commits": record["repositories"]}
             and sorted((r["name"], r["baseline"]) for r in project["repos"])
             == [(r["repo"], r["commit"]) for r in record["repositories"]])
    _require(release["smoke_sha256"] is None, "恢复包不支持自定义验收脚本，请先核对部署配置")
    proof, = release["acceptance"]["checks"]
    expected = _expected_output(release["group"])
    for result in (proof, run["integration_review"], run["integration_validation"]):
        _require(result["suite"] == managed_template.INTEGRATION_SUITE and result["output"] == expected
                 and type(result["returncode"]) is int and result["returncode"] == 0)
    for row in run["validation"]:
        _require(row["input"] == "git_archive" and row["receipt_schema"] == GIT_ARCHIVE_RECEIPT_SCHEMA
                 and row["suite"] == managed_template.CHECK_SUITE and type(row["returncode"]) is int
                 and sha256(row["output"].encode()).hexdigest() == row["output_sha256"])
    rows = [{k: item[k] for k in _ENTRY} for item in release["installed"]]
    _require([{k: row[k] for k in ("repo", "base", "commit")} for row in rows] == record["repositories"])
    receipt = dict(source_workspace=state["workspace"], project=project_id, generation=generation, run=key,
                   deployment=release["id"], group=record["group"], approval=record["id"],
                   approved_at=record["decided"]["at"], accepted_at=release["acceptance"]["at"], repositories=rows,
                   source_sha256=record["source_sha256"], acceptance_sha256=sha256(expected.encode()).hexdigest(),
                   installed_at={item["repo"]: item["installed_at"] for item in release["installed"]},
                   acceptance_elapsed_ms=proof["elapsed_ms"])
    return receipt, release


def _entries(folder, expected):
    _require(folder.is_dir() and not folder.is_symlink() and {p.name for p in folder.iterdir()} == expected,
             "恢复制品包含额外文件、链接或缺少模板文件")


def _verify_repository(project, row, archive_path, folder):
    _entries(folder, _FILES)
    _require(archive_path.stat().st_size <= 34 * 1024 * 1024)
    blob = deployments._artifact_bytes(archive_path)
    _require(sha256(blob).hexdigest() == row["artifact_sha256"]
             and deployments._tree_digest(folder) == row["tree_sha256"], "仓库归档或源码树与安装摘要不一致")
    marker = GitWorkspace.managed_key(project, row["repo"])
    with ZipFile(io.BytesIO(blob)) as archive:
        files = archive.infolist()
        _require(archive.comment == row["commit"].encode() and len(files) == len(_FILES)
                 and {f.orig_filename for f in files} == _FILES
                 and sum(f.file_size for f in files) <= 32 * 1024 * 1024)
        for item in files:
            name = item.filename
            _require(item.compress_type in (ZIP_STORED, ZIP_DEFLATED)
                     and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG))
            content = deployments._artifact_bytes(folder / name)
            _require(archive.read(item) == content, "恢复源码和归档内容不一致")
            if name == "contract.txt":
                _require(content == f"{marker}\n项目基线\n".encode())
            elif name in managed_template.PROTECTED_PATHS:
                _require(content == managed_template.STARTER_FILES[name].encode())


def verify_evidence(evidence, dest):
    """Check the detached approved receipt, exact file set and archive/tree pair without execution."""
    try:
        manifest = _manifest(evidence)
        rows = evidence["repositories"]
        source, archives = dest / "source", dest / "archives"
        _entries(dest, {"source", "archives"})
        _entries(source, {"_acceptance.py", "manifest.json", *(row["repo"] for row in rows)})
        _entries(archives, {row["repo"] + ".zip" for row in rows})
        _require(deployments._artifact_bytes(source / "manifest.json") == manifest
                 and deployments._artifact_bytes(source / "_acceptance.py") == _SCRIPT)
        for row in rows:
            name = row["repo"]
            _verify_repository(evidence["project"], row, archives / f"{name}.zip", source / name)
    except _INVALID as error:
        raise ValueError("无法核对恢复制品及回执") from error


def export_evidence(root, state, project_id, dest):
    """Caller supplies a frozen workspace snapshot. Only fixed template inputs leave the installed version."""
    created = False
    try:
        receipt, release = _approved(state, project_id)
        manifest = _manifest(receipt)
        manager = deployments.TestDeployments(None, None, root.resolve() / "test-environments")
        source = manager._check_installed(state["workspace"], project_id, release)
        dest.mkdir(mode=0o700)
        created = True
        (dest / "source").mkdir()
        (dest / "archives").mkdir()
        (dest / "source" / "manifest.json").write_bytes(manifest)
        (dest / "source" / "_acceptance.py").write_bytes(_SCRIPT)
        for row in receipt["repositories"]:
            name = row["repo"]
            _entries(source / name, _FILES)
            target = dest / "source" / name
            target.mkdir()
            for filename in _FILES:
                (target / filename).write_bytes(deployments._artifact_bytes(source / name / filename))
            archive = source.parent / "archives" / f"{name}.zip"
            (dest / "archives" / archive.name).write_bytes(deployments._artifact_bytes(archive))
        verify_evidence(receipt, dest)
        created = False
        return receipt
    except _INVALID as error:
        raise ValueError("当前项目缺少完整、已审批且健康的托管部署与制品") from error
    finally:
        if created:
            shutil.rmtree(dest)
