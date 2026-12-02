import json
import os
from urllib.parse import urlsplit

from . import managed_qwen, model_transport
from .scenario_services.runtime import run_fixture

QWEN_ID = "local-qwen"
QWEN_MODEL = managed_qwen.DEFAULT_MODEL
QWEN_SMALL_MODEL = "Qwen2.5-Coder-0.5B-Instruct-Q4_K_M"
QWEN_WEIGHTS = {
    QWEN_MODEL: "724fb256bec1ff062b2f65e4569e871ad2e95ab2a3989723d1769c54294730b7",
    QWEN_SMALL_MODEL: "1d9614638d18024d0fbb36575a15f1302a3adf044df10345688ec4f6e1c4ff32",
}


class ModelQuota(Exception):
    pass


class ScenarioModels:
    """An offline adapter for repeatable interruption and recovery tests."""

    @staticmethod
    def primary():
        raise ModelQuota("演示额度已用尽")

    @staticmethod
    def resume(workspace, namespace, checkpoint, review, context):
        fields = ("repo", "branch", "commit", "review")
        if any(checkpoint[key] != review[key] for key in fields):
            raise ValueError("检查点与原评审记录不一致")
        model = context.get("model")
        summary = context.get("summary", "")
        fields = dict(line.split(" · ", 1) for line in summary.splitlines())
        if (model not in {"A", "B"} or context.get("characters") != len(summary)
                or len(summary) > context["budget"] or fields.get("固定提交") != checkpoint["commit"]
                or fields.get("分支与评审") != f"{checkpoint['branch']} · {checkpoint['review']}"
                or fields.get("下一步") != checkpoint["next_step"]
                or checkpoint["rule"] not in fields.get("需求规则", "")
                or checkpoint["repo"] != "promotion-service"):
            raise ValueError("恢复上下文缺少经过授权的营销任务证据")
        if workspace.branch_commit(namespace, review["repo"], review["branch"]) != fields["固定提交"]:
            raise ValueError("营销评审分支已变化，需要重新核对")
        text = workspace.read(namespace, review["repo"], review["commit"])
        if checkpoint["rule"] not in text:
            raise ValueError("检查点与当前营销规则不一致")
        code = workspace.read(namespace, checkpoint["repo"], fields["固定提交"], "service.py")
        settle = run_fixture(review["repo"], code)
        event = {"closed": True, "accepted_at": 20, "coupon_expires_at": 20}
        seen = set()
        observed = {"first": settle(event, "C-03", seen), "repeat": settle(event, "C-03", seen)}
        expected = {"first": "expired", "repeat": None}
        return {"case": "AC-03", "model": model, "commit": fields["固定提交"], "observed": observed,
                "expected": expected, "passed": observed == expected}


def is_local(model):
    return (isinstance(model, dict) and model.get("provider") == "local" and "token_env" not in model
            and model_transport.is_local_endpoint(model.get("base_url")))


def is_remote(model):
    return (isinstance(model, dict) and model.get("provider", "chat") == "chat"
            and model_transport.is_remote_endpoint(model.get("base_url")))


def configured_models():
    items = json.loads(os.environ.get("AI_RD_MODELS_JSON", "[]"))
    if not isinstance(items, list):
        raise ValueError("模型目录必须是最多 20 项的 JSON 数组")
    qwen_url = os.environ.get("AI_RD_QWEN_URL")
    if qwen_url:
        workspaces = [item.strip() for item in os.environ.get("AI_RD_QWEN_WORKSPACES", "store-demo").split(",")]
        if any(not workspace for workspace in workspaces) or len(set(workspaces)) != len(workspaces):
            raise ValueError("本地 Qwen 工作空间必须为逗号分隔的非空、不重复名称")
        items.append({"id": QWEN_ID, "label": "本地 Qwen2.5 Coder 3B", "provider": "local",
                      "model": QWEN_MODEL, "base_url": qwen_url, "workspaces": workspaces,
                      "runtime": managed_qwen.RUNTIME})
    if len(items) > 20:
        raise ValueError("模型目录必须是最多 20 项的 JSON 数组")
    required = {"id", "label", "model", "workspaces"}
    models = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("模型目录含重复或无效配置")
        provider = item.get("provider", "chat")
        fields = required
        if provider == "chat":
            fields = fields | {"base_url", "token_env"}
        elif provider == "local":
            fields = fields | {"base_url"}
        if (provider not in ("chat", "codex", "local") or fields - item.keys()
                or any(not isinstance(item[key], str) or not item[key].strip()
                       for key in fields - {"workspaces"})
                or not isinstance(item["workspaces"], list)
                or any(not isinstance(x, str) for x in item["workspaces"])
                or item["id"] in models):
            raise ValueError("模型目录含重复或无效配置")
        if provider == "local":
            if (not is_local(item) or item.get("runtime") != managed_qwen.RUNTIME
                    or item["model"] not in QWEN_WEIGHTS or (item["id"] == QWEN_ID and item["model"] != QWEN_MODEL)):
                raise ValueError("本地模型目录仅支持使用回环地址登记的受管 Qwen")
            directory = managed_qwen.runtime_directory(urlsplit(item["base_url"]).port or 80,
                                                       item.get("runtime_dir"))
            if any(registered.get("runtime_dir") == str(directory) and registered["model"] != item["model"]
                   for registered in models.values()):
                raise ValueError("不同的本机模型必须使用不同的受管运行目录")
            item = {**item, "runtime_dir": str(directory)}
        if provider == "chat" and not is_remote(item):
            raise ValueError("外部模型须使用有效的 HTTPS 地址")
        models[item["id"]] = item
    return models


def probe_model(model, workspace):
    if workspace not in model["workspaces"]:
        raise PermissionError("当前命名空间没有使用这个模型的授权")
    if model.get("provider") == "codex":
        raise ValueError("Codex 执行端通过真实开发回执验证")
    if "provider" not in model and model_transport.is_local_endpoint(model.get("base_url")):
        # Compatibility for old callers of the fixed probe. Catalog entries and development require an explicit provider.
        model = {key: value for key, value in model.items() if key != "token_env"}
        model["provider"] = "local"
    result = model_transport.probe(model)
    try:
        content = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("模型响应格式不兼容") from error
    if not isinstance(content, str) or not content.strip():
        raise ValueError("模型未返回文本")
    return content[:150]
