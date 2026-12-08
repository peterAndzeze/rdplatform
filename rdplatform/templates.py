"""Versioned project templates and immutable snapshots for real deliveries."""

import json
from copy import deepcopy
from hashlib import sha256

from .domain import PlatformError, activity, entity, now, text


TEMPLATE = "G-03"
INTEGRATION = "integration_review"
RECOVERY_HANDOFF = "recovery_handoff"
DEFAULTS = {
    "requirements_review": "核对已确认的需求版本、验收条件和业务规则来源",
    INTEGRATION: "联调确认接口契约与用例结果",
    "test_deploy_policy": "workflow_default",
    RECOVERY_HANDOFF: "核对原授权、固定提交及中断回执后接管当前岗位",
}
SCHEMA = {
    "requirements_review": {"label": "需求核对", "kind": "text"},
    INTEGRATION: {"label": "联调检查", "kind": "text"},
    RECOVERY_HANDOFF: {"label": "岗位接管指引", "kind": "text", "approval_only": True},
    "test_deploy_policy": {"label": "测试部署", "kind": "choice", "options": [
        {"value": "workflow_default", "label": "沿用交付默认设置"},
        {"value": "manual", "label": "准备好后手动部署"},
        {"value": "automatic", "label": "联调通过后自动部署"},
    ]},
}


def _binding():
    return {"mode": "following", "pinned": None, "revision": 0, "overrides": {}, "history": [], "requires_revision": False}


def _catalog(state):
    legacy = state["template"]
    if "versions" in legacy:
        return legacy

    versions = {str(item["version"]): {"version": item["version"],
                                       "nodes": {**DEFAULTS, INTEGRATION: item["text"]}}
                for item in legacy.get("history", [])}
    current = legacy["version"]
    versions[str(current)] = {"version": current, "nodes": {**DEFAULTS, INTEGRATION: legacy["global"]}}
    projects = {}
    for project, item in legacy.get("overrides", {}).items():
        base = versions.get(str(item["base_version"]))
        projects[project] = {**_binding(), "overrides": {INTEGRATION: {
            "value": item["text"], "base_version": item["base_version"],
            "base_value": base["nodes"][INTEGRATION] if base else None,
        }}}
    catalog = {"current": current, "versions": versions, "projects": projects}
    state["template"] = catalog
    return catalog


def _referenced(catalog, binding):
    return binding["pinned"] if binding["mode"] == "pinned" else catalog["current"]


def view(state, project):
    catalog = _catalog(state)
    current = catalog["current"]
    binding = catalog["projects"].get(project, _binding())
    inherited = _referenced(catalog, binding)
    inherited_nodes = {**DEFAULTS, **catalog["versions"][str(inherited)]["nodes"]}
    latest = {**DEFAULTS, **catalog["versions"][str(current)]["nodes"]}
    nodes = {}
    for identifier, spec in SCHEMA.items():
        value = inherited_nodes[identifier]
        override = binding["overrides"].get(identifier)
        conflict = bool(override and override["base_value"] != value and override["value"] != value)
        nodes[identifier] = {"id": identifier, **deepcopy(spec), "inherited": value, "latest": latest[identifier],
                             "effective": override["value"] if override else value,
                             "override": deepcopy(override), "conflict": conflict}
    legacy = nodes[INTEGRATION]
    versions = sorted(catalog["versions"].values(), key=lambda row: row["version"], reverse=True)
    return {"id": TEMPLATE, "project": project, "version": current, "inherited_version": inherited,
            "mode": binding["mode"], "project_revision": binding["revision"], "nodes": nodes,
            "project_history": deepcopy(binding.get("history", [])),
            "versions": [{key: row[key] for key in ("version", "at", "published_by", "changed_node") if key in row} for row in versions],
            "global": legacy["latest"], "effective": legacy["effective"], "conflict": legacy["conflict"],
            "overrides": {key: {"text": row["overrides"][INTEGRATION]["value"],
                                "base_version": row["overrides"][INTEGRATION]["base_version"]}
                          for key, row in catalog["projects"].items() if INTEGRATION in row["overrides"]},
            "override": {**legacy["override"], "text": legacy["override"]["value"]} if legacy["override"] else None,
            "history": [{"version": row["version"], "text": row["nodes"][INTEGRATION]}
                        for row in reversed(versions) if row["version"] != current]}


def _project(state, payload):
    project = payload.get("project") or next(iter(state["projects"]), None)
    entity(state["projects"], project, "项目")
    return project


def _expected(catalog, payload):
    if type(payload.get("version")) is not int or payload["version"] != catalog["current"]:
        raise PlatformError("全局模板已更新，请刷新后再操作")


def _write_binding(catalog, project, payload, *, require_revision):
    binding = catalog["projects"].setdefault(project, _binding())
    revision = payload.get("project_revision")
    guarded = require_revision or revision is not None
    if ((guarded or binding.get("requires_revision"))
            and (type(revision) is not int or revision != binding["revision"])):
        raise PlatformError("项目模板设置已变化，请刷新后再操作")
    if guarded:
        binding["requires_revision"] = True
    return binding


def _node(payload):
    identifier = payload.get("node", INTEGRATION)
    if not isinstance(identifier, str) or identifier not in SCHEMA:
        raise PlatformError("该模板节点不存在", 400)
    return identifier


def _value(payload, identifier):
    value = text(payload, "text", 500)
    options = SCHEMA[identifier].get("options")
    if options and not any(option["value"] == value for option in options):
        raise PlatformError("请选择该模板节点支持的值", 400)
    return value


def publish(state, actor, payload):
    project = _project(state, payload)
    catalog = _catalog(state)
    _expected(catalog, payload)
    identifier = _node(payload)
    if identifier == RECOVERY_HANDOFF:
        raise PlatformError("岗位接管指引须从已验证的项目恢复事件提交候选", 409)
    value = _value(payload, identifier)
    original = catalog["versions"][str(catalog["current"])]["nodes"]
    if value != original[identifier]:
        version = catalog["current"] + 1
        catalog["versions"][str(version)] = {"version": version, "nodes": {**original, identifier: value},
                                               "at": now(), "published_by": actor.identity, "changed_node": identifier}
        catalog["current"] = version
        activity(state, "全局模板更新", f"{SCHEMA[identifier]['label']} · v{version}", project, actor=actor)
    return view(state, project)


def _history(binding, event, version, actor, node=None):
    record = {"event": event, "version": version, "actor": actor.identity, "at": now()}
    if node:
        record["node"] = node
    binding["history"] = [*binding.get("history", [])[-49:], record]


def _allow_override(actor, identifier, binding):
    if identifier == "test_deploy_policy" and actor.role != "owner":
        raise PlatformError("测试部署策略由工作空间负责人配置", 403)
    if binding["overrides"].get(identifier, {}).get("improvement") and actor.role != "owner":
        raise PlatformError("已批准的模板改进由工作空间负责人维护", 403)


def override(state, actor, payload, *, improvement=None):
    project = _project(state, payload)
    catalog = _catalog(state)
    _expected(catalog, payload)
    identifier = _node(payload)
    if identifier == RECOVERY_HANDOFF and not improvement:
        raise PlatformError("岗位接管指引须从已验证的项目恢复事件提交候选", 409)
    binding = _write_binding(catalog, project, payload, require_revision="node" in payload)
    _allow_override(actor, identifier, binding)
    value = _value(payload, identifier)
    version = _referenced(catalog, binding)
    inherited = catalog["versions"][str(version)]["nodes"].get(identifier, DEFAULTS[identifier])
    binding["overrides"][identifier] = {"value": value, "base_version": version, "base_value": inherited}
    if improvement:
        binding["overrides"][identifier]["improvement"] = improvement
    binding["revision"] += 1
    _history(binding, "更新覆盖", version, actor, identifier)
    activity(state, "更新项目模板节点", SCHEMA[identifier]["label"], project, actor=actor)
    return view(state, project)


def resolve(state, actor, payload):
    project = _project(state, payload)
    catalog = _catalog(state)
    _expected(catalog, payload)
    identifier = _node(payload)
    if identifier == RECOVERY_HANDOFF:
        raise PlatformError("岗位接管指引须通过模板候选更换或回退", 409)
    binding = _write_binding(catalog, project, payload, require_revision="node" in payload)
    _allow_override(actor, identifier, binding)
    choice = payload.get("choice")
    current = binding["overrides"].get(identifier)
    if choice not in ("global", "project"):
        raise PlatformError("请选择适用的覆盖处理选项", 400)
    if not current:
        return view(state, project)
    if choice == "project" and current.get("improvement"):
        raise PlatformError("模板改进的继承设置变化后须重新核对和审批", 409)
    if choice == "global":
        del binding["overrides"][identifier]
    else:
        version = _referenced(catalog, binding)
        value = catalog["versions"][str(version)]["nodes"][identifier]
        current.update(base_value=value, base_version=version)
    binding["revision"] += 1
    _history(binding, "采用模板值" if choice == "global" else "保留项目值",
             _referenced(catalog, binding), actor, identifier)
    activity(state, "处理模板节点覆盖", SCHEMA[identifier]["label"], project, actor=actor)
    return view(state, project)


def reference(state, actor, payload):
    project = _project(state, payload)
    catalog = _catalog(state)
    _expected(catalog, payload)
    binding = _write_binding(catalog, project, payload, require_revision=True)
    mode = payload.get("mode")
    if mode not in ("following", "pinned"):
        raise PlatformError("请选择跟随全局或固定版本", 400)
    pinned = None
    if mode == "pinned":
        requested = payload.get("reference_version")
        if isinstance(requested, str) and requested.isascii() and requested.isdecimal() and len(requested) <= 12:
            requested = int(requested)
        if type(requested) is not int or str(requested) not in catalog["versions"]:
            raise PlatformError("请选择已发布的全局模板版本", 400)
        pinned = requested
    if (mode, pinned) != (binding["mode"], binding["pinned"]):
        binding.update(mode=mode, pinned=pinned, revision=binding["revision"] + 1)
        _history(binding, "更新引用", _referenced(catalog, binding), actor)
        activity(state, "更新项目模板引用", f"全局 v{_referenced(catalog, binding)}", project, actor=actor)
    return view(state, project)


def restore_override(state, actor, project, identifier, prior):
    catalog = _catalog(state)
    binding = catalog["projects"][project]
    if prior is None:
        del binding["overrides"][identifier]
    else:
        binding["overrides"][identifier] = deepcopy(prior)
    binding["revision"] += 1
    _history(binding, "回退改进覆盖", _referenced(catalog, binding), actor, identifier)
    activity(state, "回退项目模板改进", SCHEMA[identifier]["label"], project, actor=actor)
    return view(state, project)


def snapshot_sha256(snapshot):
    content = {key: value for key, value in snapshot.items() if key != "sha256"}
    return sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def handoff_guidance(snapshot, stage, fallback):
    identifier = {"product": "requirements_review", "review": INTEGRATION}.get(stage)
    node = (snapshot or {}).get("nodes", {}).get(identifier, {})
    return node["value"] if node.get("improvement") and not node.get("suspended") else fallback


def recovery_guidance(snapshot, stage):
    node = (snapshot or {}).get("nodes", {}).get(RECOVERY_HANDOFF, {})
    if (node.get("improvement") and not node.get("suspended") and node.get("stage") == stage
            and snapshot.get("sha256") == snapshot_sha256(snapshot)):
        return {"text": node["value"], "change": node["improvement"], "template_sha256": snapshot["sha256"], "stage": stage}


def freeze(state, project):
    template = view(state, project)
    snapshot = {"id": TEMPLATE, "project": project, "version": template["inherited_version"],
                "project_revision": template["project_revision"], "mode": template["mode"],
                "nodes": {identifier: {"value": node["effective"],
                                       "source": "project" if node["override"] else "global",
                                       "conflict": node["conflict"],
                                       **({"improvement": node["override"]["improvement"]}
                                          if (node["override"] or {}).get("improvement") else {})}
                          for identifier, node in template["nodes"].items()
                          if identifier != RECOVERY_HANDOFF or node["override"]}}
    snapshot["sha256"] = snapshot_sha256(snapshot)
    return snapshot


def require_preview(snapshot, payload):
    for field, key in (("template_version", "version"), ("template_project_revision", "project_revision"),
                       ("template_sha256", "sha256")):
        expected = snapshot[key]
        if field in payload and (type(payload[field]) is not type(expected) or payload[field] != expected):
            raise PlatformError("交付所用模板已变化，请刷新后重新启动", 409)


def deployment_default(snapshot, requested, *, eligible, versioned):
    if requested is None:
        return eligible and versioned and snapshot["nodes"]["test_deploy_policy"]["value"] == "automatic"
    if requested is False or requested == "false":
        return False
    if requested is not True and requested != "true":
        raise PlatformError("自动部署选项须为布尔值", 400)
    if not eligible:
        raise PlatformError("自动部署要求启用配置了联调预设的多仓模型开发", 400)
    return True
