"""Preview and reconcile imported requirement documents within one project."""

import difflib
import json
import unicodedata
from hashlib import sha256

from . import access, document_review
from .domain import PlatformError, revision, text


MAX_DIFF_LINES = 72
MAX_DIFF_CHARS = 5_000


def _title_key(value):
    folded = unicodedata.normalize("NFKC", value).casefold()
    return "".join(character for character in folded if character.isalnum())


def _body_lines(source):
    return {line for raw in source.splitlines() if len(line := raw.strip()) >= 8 and not line.startswith("#")}


def _similar(source_lines, previous):
    previous_lines = _body_lines(previous)
    common = len(source_lines & previous_lines)
    return common >= 2 and 5 * common >= 3 * len(source_lines | previous_lines)


def _diff(previous, source):
    version = previous["number"]
    changes = difflib.unified_diff(previous["source"].splitlines(), source.splitlines(), lineterm="",
                                   fromfile=f"v{version}", tofile="导入稿")
    output, remaining = [], MAX_DIFF_CHARS
    for line in changes:
        if len(output) == MAX_DIFF_LINES or remaining <= 0:
            return output, True
        if len(line) >= remaining:
            return [*output, line[:remaining]], True
        output.append(line)
        remaining -= len(line) + 1
    return output, False


def _sections(source, filename):
    sections = revision(1, source, filename)["sections"]
    indexed = iter(enumerate(source.splitlines(), 1))
    # Match the section bodies back to the actual lines of the extracted document.
    for section in sections:
        positions = [next(number for number, actual in indexed if actual == line)
                     for line in section["body"].split("\n")]
        section.update(start_line=positions[0], end_line=positions[-1])
    return sections


def _intake_inputs(state, actor, project, title, source, filename):
    if actor.workspace != state["workspace"]:
        raise PlatformError("项目不存在或超出当前授权范围", 404)
    access.require(state, actor, project)
    title = text({"title": title}, "title", 150)
    text({"source": source}, "source")
    if not isinstance(filename, str) or len(filename) > 200:
        raise PlatformError("文档名超出长度限制", 400)
    try:
        for value in (title, source, filename):
            value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise PlatformError("文档包含无法保存的字符", 400) from error
    return title


def _matches(requirements, title, source):
    title_key = _title_key(title)
    source_lines = _body_lines(source)
    matches = []
    for requirement in requirements:
        revisions = requirement["revisions"]
        exact = next((row for row in reversed(revisions) if row["source"] == source), None)
        if exact is not None:
            matched, kind, diff, truncated = exact, "exact", [], False
        else:
            matched = revisions[-1]
            if (not title_key or _title_key(requirement["title"]) != title_key) and not _similar(source_lines, matched["source"]):
                continue
            kind = "related"
            diff, truncated = _diff(matched, source)
        matches.append({"requirement": requirement["id"], "title": requirement["title"], "version": matched["number"],
                        "status": matched["status"], "kind": kind, "diff": diff, "diff_truncated": truncated})
    return sorted(matches, key=lambda match: (match["kind"], match["requirement"]))


def _proof(state, actor, project, title, source, filename, requirements):
    inputs = [(item["id"], item["title"], item.get("active"),
               [(row["number"], row["status"], row.get("filename", ""), row["source"]) for row in item["revisions"]])
              for item in requirements]
    generation = access.grant_generation(state, project, "member", actor.identity)
    frozen = ("requirement-intake/v2", state["workspace"], actor.identity, actor.role, generation,
              project, title, source, filename, inputs)
    return sha256(json.dumps(frozen, separators=(",", ":")).encode()).hexdigest()


def preview(state, actor, project, title, source, filename):
    """Expose the reviewable source and only same-project candidates."""
    title = _intake_inputs(state, actor, project, title, source, filename)
    requirements = sorted((item for item in state["requirements"].values()
                           if item["project"] == project and document_review.visible_requirement(state, actor, item)),
                          key=lambda item: item["id"])
    return {"project": project, "title": title, "source": source, "filename": filename,
            "sections": _sections(source, filename),
            "proof": _proof(state, actor, project, title, source, filename, requirements),
            "matches": _matches(requirements, title, source)}


def validate(state, actor, project, title, source, filename, proof, mode, requirement):
    """Confirm the latest preview inside the caller's write transaction."""
    if actor.role not in {"owner", "editor"}:
        raise PlatformError("当前身份不能导入需求", 403)
    if mode not in ("create", "reuse", "revise"):
        raise PlatformError("请选择新建、复用或修订需求", 400)
    if (mode == "create" and requirement not in (None, "")) or (
            mode != "create" and (not isinstance(requirement, str) or not requirement)):
        raise PlatformError("导入操作与目标需求不一致", 400)
    current = preview(state, actor, project, title, source, filename)
    if not isinstance(proof, str) or proof != current["proof"]:
        raise PlatformError("导入内容、需求或版本已变化，请重新预览", 409)
    matches = current["matches"]
    selected = next((row for row in matches if row["requirement"] == requirement), None)
    if mode == "reuse":
        if selected and selected["kind"] == "exact":
            return selected
        raise PlatformError("只能复用本项目正文完全相同的版本", 409)
    if any(row["kind"] == "exact" for row in matches):
        raise PlatformError("本项目已有相同正文，请复用已有版本", 409)
    if mode == "revise":
        if selected and selected["kind"] == "related" and selected["status"] != "draft":
            return selected
        raise PlatformError("只能基于本项目相关需求的最新已确认版本修订", 409)
    return None
