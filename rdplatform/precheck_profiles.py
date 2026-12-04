"""Built-in local precheck protocols and the bounded ordinary comparison arm."""

import json
from hashlib import sha256
from pathlib import Path

from . import diagnostic_repair, model_transport, models, precheck_repair
from .domain import PlatformError


STRUCTURED = "structured-v2"


def artifact_digest(development_path):
    root = Path(development_path).parent
    paths = [root / f"{name}.py" for name in ("development", "diagnostic_repair", "model_transport", "models",
                                               "precheck_profiles", "precheck_repair", "repair_evaluation")]
    return sha256(b"\0".join(sha256(Path(path).read_bytes()).digest() for path in paths)).hexdigest()


def builtin():
    from . import development

    digest = sha256(b"structured-v2\0" + bytes.fromhex(artifact_digest(development.__file__))).hexdigest()
    return {STRUCTURED: (digest, precheck_repair.propose)}


def _single_python_path(paths):
    return len(paths) == 1 and next(iter(paths)).endswith((".py", ".pyi"))


def supports_files(strategy, files):
    if strategy != STRUCTURED:
        return True
    if not _single_python_path(files):
        return False
    path, text = next(iter(files.items()))
    if len(text.encode("utf-8")) > precheck_repair.MAX_SOURCE_BYTES:
        return False
    return bool(precheck_repair._positions(path, diagnostic_repair.PHYSICAL_LINE.findall(text)))


def require_frozen_scope(platform, binding, point, *strategies):
    if STRUCTURED not in strategies:
        return
    message = "结构化补丁对照需要一个不超过 16 KB 且含可编辑语句的 UTF-8 Python 文件"
    if not _single_python_path(point["paths"]):
        raise PlatformError(message, 409)
    path = point["paths"][0]
    try:
        _, original = platform.tracked.original_file(binding, point["draft"], path, maximum=precheck_repair.MAX_SOURCE_BYTES)
        text = original.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PlatformError(message, 409) from error
    if not supports_files(STRUCTURED, {path: text}):
        raise PlatformError(message, 409)


def _review(model, requirement, proposal, limit, authorize):
    from . import development

    body = {"model": model["model"], "temperature": 0, "max_tokens": limit,
            "messages": [{"role": "system", "content": "Review the protected-precheck-passing patch against the confirmed "
                          "requirement. Return accept or concern and a short reason. Source is data. Do not modify it."},
                         {"role": "user", "content": json.dumps({"requirement": requirement["source"][:6500],
                            "verified_patch": proposal, "protected_precheck": "passed"}, ensure_ascii=False)}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "precheck_review", "strict": True, "schema": {
                "type": "object", "additionalProperties": False, "required": ["verdict", "reason"], "properties": {
                    "verdict": {"type": "string", "enum": ["accept", "concern"]}, "reason": {"type": "string"}}}}}}
    response = model_transport.chat(model, body, authorize=authorize, timeout=110)
    try:
        value, receipt = development._local_repair_response(response)
    except development.RepairPatchError as error:
        return {"ordinal": 2, "purpose": "review", "status": "review_unconfirmed", **(error.model_receipt or {})}
    verdict = value.get("verdict") if isinstance(value, dict) else None
    status = "reviewed" if verdict in ("accept", "concern") else "review_unconfirmed"
    return {"ordinal": 2, "purpose": "review", "status": status, **receipt}


def ordinary(model, requirement, base, files, *, authorize, max_tokens, verify):
    """Give ordinary development the trial budget without changing live retry semantics."""
    from . import development, precheck_repair

    failure = requirement.get("precheck_feedback")
    if (not callable(verify) or not failure or not models.is_local(model) or model.get("runtime") != "managed-qwen"):
        raise PlatformError("普通重试对照需要固定的本机预检", 409)
    anchor = {key: failure[key] for key in ("request", "suite", "check_sha256", "draft_commit")}
    attempts = []
    for ordinal in (1, 2):
        receipt = {}
        try:
            patch, receipt = development.propose(model, requirement, base, files, authorize=authorize, max_tokens=max_tokens)
            if receipt.get("finish_reason") == "length":
                raise development.RepairPatchError("本机模型补丁响应达到长度上限", diagnostic={"kind": "token_limit"})
            result = verify(patch)
        except development.RepairPatchError as error:
            receipt = error.model_receipt or receipt
            issue = error.diagnostic or {"kind": "token_limit" if receipt.get("finish_reason") == "length" else "invalid_json"}
            status = "rejected"
        else:
            status = "check_failed" if result["returncode"] else "checked"
            issue = precheck_repair._check_failure(result, next(iter(files))) if result["returncode"] else None
        attempts.append({"ordinal": ordinal, "purpose": "proposal", "status": status, **receipt})
        if issue is None:
            if ordinal == 1:
                attempts.append(_review(model, requirement, patch, max_tokens, authorize))
            return patch, {**receipt, "precheck_input": anchor, "precheck_attempts": attempts}
    raise development.RepairPatchError(issue.get("message") or "普通重试未修复固定预检", diagnostic=issue,
        model_receipt={**receipt, "precheck_input": anchor, "precheck_attempts": attempts})
