"""Keep explicitly cited read-only evidence when a Qwen checkpoint needs compaction."""

import json
import re

from . import development, managed_qwen, models
from .domain import PlatformError


QUOTED = re.compile(r"`([^`\r\n]+)`|「([^」\r\n]+)」|“([^”\r\n]+)”")
IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*\Z")
OMITTED = "\n[Unrelated source omitted]\n"


def _prompt_parts(requirement, files):
    # Match the size of the existing local proposer before its all-or-nothing fallback.
    anchors = sorted({text for text in re.findall(r"`([^`\n]+)`", requirement["source"]) if 10 <= len(text) <= 240})
    rendered_files = {path: development._local_source_excerpt(code, anchors) for path, code in files.items()}
    rendered_dependencies = {repo: {**row, "files": {path: development._local_source_excerpt(code, anchors)
                            for path, code in row["files"].items()}}
                            for repo, row in requirement.get("checked_dependencies", {}).items()}
    scoped = development._local_requirement({**requirement,
             **({"checked_dependencies": rendered_dependencies} if rendered_dependencies else {})})
    return {"exact_source_anchors": {path: [anchor for anchor in anchors if code.count(anchor) == 1]
                                    for path, code in files.items()},
            "files": rendered_files, "requirement": scoped}


def _fits(base, parts):
    return len(json.dumps({"git_baseline": base, **parts}, ensure_ascii=False).encode("utf-8")) <= development.HANDOFF_INPUT_BYTES


def _references(source, dependencies, current, repository):
    by_path = {}
    for repo, row in dependencies.items():
        for path in row["files"]:
            by_path.setdefault(path, []).append(repo)
    references = {}
    for line in source.splitlines():
        files = set()
        anchors = set()
        other_files = False
        for groups in QUOTED.findall(line):
            value = next(part for part in groups if part)
            repo, separator, path = value.partition(":")
            if separator and repo in dependencies:
                if path not in dependencies[repo]["files"]:
                    raise PlatformError("接棒引用的前序文件不在已冻结的授权变更中", 409)
                files.add((repo, path))
            elif value in by_path:
                matches = by_path[value]
                if len(matches) != 1 or value in current:
                    raise PlatformError("接棒前序路径有歧义，请用仓库名限定文件", 409)
                files.add((matches[0], value))
            elif value in current or (separator and repo == repository):
                other_files = True
            else:
                anchors.add(value)
        if files and anchors and (len(files) != 1 or other_files):
            raise PlatformError("每条前序引用请给出一个文件及其逐字锚点", 409)
        for target in files:
            if not anchors:
                references[target] = None
            elif (selected := references.setdefault(target, set())) is not None:
                selected.update(anchors)
    return references


def _excerpt(source, anchors):
    if not anchors:
        return source
    spans = set()
    for anchor in sorted(anchors):
        pattern = re.escape(anchor)
        if IDENTIFIER.fullmatch(anchor):
            pattern = rf"(?<![a-zA-Z_0-9]){pattern}(?![a-zA-Z_0-9])"
        # Lookahead counts overlapping occurrences as ambiguous too.
        matches = re.finditer(rf"(?=({pattern}))", source)
        match = next(matches, None)
        if match is None or next(matches, None) is not None:
            raise PlatformError("接棒前序锚点缺失或不唯一，请核对固定提交中的内容", 409)
        start = source.rfind("\n", 0, match.start()) + 1
        newline = source.find("\n", match.end(1))
        spans.add((start, len(source) if newline < 0 else newline + 1))
    merged = []
    for start, end in sorted(spans):
        if merged and merged[-1][1] == start:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return OMITTED.join(source[start:end] for start, end in merged)


def _compact(requirement, base, files):
    dependencies = requirement.get("checked_dependencies", {})
    if not dependencies:
        return requirement
    original = _prompt_parts(requirement, files)
    if _fits(base, original):
        return requirement
    references = _references(original["requirement"]["source"], dependencies, files, requirement.get("repository"))
    if not references:
        return requirement
    compacted = {repo: {"commit": row["commit"], "paths": list(row["files"]), "files": {}}
                 for repo, row in dependencies.items()}
    for (repo, path), anchors in sorted(references.items()):
        compacted[repo]["files"][path] = _excerpt(dependencies[repo]["files"][path], anchors)
    packed = {**requirement, "checked_dependencies": compacted}
    projected = _prompt_parts(packed, files)
    if (not _fits(base, projected) or projected["requirement"]["checked_dependencies"] != compacted):
        raise PlatformError("接棒必要上下文超过本机模型输入预算，请缩小引用范围后重试", 409)
    return packed


def propose(model, requirement, base, files, **options):
    if (requirement.get("model_handoff") and models.is_local(model) and model.get("runtime") == managed_qwen.RUNTIME
            and not requirement.get("repair") and not requirement.get("precheck_feedback")):
        requirement = _compact(requirement, base, files)
    return development.propose(model, requirement, base, files, **options)
