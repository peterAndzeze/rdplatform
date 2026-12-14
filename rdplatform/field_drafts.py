"""Optional initial development adapter for approved additive record designs."""

import json

from . import development, model_transport, models, record_fields
from .domain import PlatformError


def propose(model, requirement, base, files, *, plan):
    """Use a trusted platform design and Git snapshot, never a repair or a remote model."""
    repo = requirement.get("repository")
    if (not models.is_local(model) or model.get("runtime") != "managed-qwen"
            or "repair" in requirement or "quality_gate_feedback" in requirement
            or not plan or plan.get("status") != "approved"
            or plan.get("requirement") != requirement.get("id")
            or plan.get("version") != requirement.get("version")
            or not plan.get("sha256")
            or f"设计摘要 {plan['sha256']}" not in requirement.get("source", "").splitlines()):
        raise PlatformError("仅允许本机 Qwen 按已审批设计首次开发", 409)
    try:
        task, = [item for item in plan["tasks"] if item["repo"] == repo]
        path, name, fields = record_fields.targets(plan)[repo]
        if task["baseline"] != base or set(files) != {path}:
            raise ValueError
        anchor, keys, params = record_fields._dictionary(files[path], name)
        params = {k: v for k, v in params.items() if v == "int"}
        if not params or set(fields).intersection(keys):
            raise ValueError
    except (KeyError, TypeError, ValueError, SyntaxError, RecursionError) as exc:
        raise PlatformError("新增字段或 Git 基线与批准范围不符", 409) from exc

    scoped = development._local_requirement(requirement)
    payload = {"git_baseline": base, "files": {path: name},
               "requirement": {"repository": repo, "source": scoped["source"],
                               "new_fields": fields, "signature": f"{name}({', '.join(params)})"}}
    schema = {"type": "object", "required": fields, "additionalProperties": False,
              "properties": {field: {"type": "string", "minLength": 1, "maxLength": 512} for field in fields}}
    body = {"model": model["model"], "temperature": 0, "max_tokens": 2400,
            "messages": [{"role": "system", "content": (
                "按本仓需求实现已批准的新增字段。输出 JSON，每个键为新增字段名，每个值是独立的单行 Python 表达式。"
                f"可直接使用的变量名为 {', '.join(params)}。禁止下标、属性、其他字段。"
                "只能调用 abs、min、max。用整数运算与条件表达式，"
                "核对正数、负数和零。旧字段由平台保留。")},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "new_fields", "strict": True, "schema": schema}}}
    result, receipt = development._local_repair_response(model_transport.chat(model, body, timeout=125))
    try:
        if not isinstance(result, dict) or result.keys() != set(fields):
            raise ValueError
        extra = "".join(f", {json.dumps(field)}: {record_fields._expression(result[field], params)}"
                        for field in fields)
    except (ValueError, SyntaxError, RecursionError) as exc:
        raise development.RepairPatchError("新增字段表达式超出范围", model_receipt=receipt) from exc
    return {"edits": [{"path": path, "old": anchor, "new": anchor[:-1] + extra + "}"}]}, receipt
