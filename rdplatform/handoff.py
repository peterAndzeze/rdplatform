from hashlib import sha256
from uuid import uuid4

from .domain import PlatformError, activity, now, text


ROLES = ("产品", "业务系统开发", "研发", "测试", "发布")


def snapshot(state, run):
    requirement = state["requirements"][run["requirement"]]
    revision = next(item for item in requirement["revisions"] if item["number"] == run["version"])
    package = {
        "requirement": {"id": requirement["id"], "title": requirement["title"],
                        "number": revision["number"], "source": revision["source"]},
        "delivery": {"id": run["id"], "key": run["key"], "status": run["status"],
                     "evidence_revision": run.get("evidence_revision", 0)},
        "repositories": [
            {"repo": task["repo"], "base": task["base"],
             "commit": task["change"]["commit"] if task["change"] else None}
            for task in run["tasks"]
        ],
        "verification": [
            {**{key: result.get(key) for key in ("repo", "commit", "returncode", "passed", "suite", "input", "at")},
             "output_sha256": sha256((result.get("output") or "").encode()).hexdigest()}
            for result in run.get("validation") or []
        ],
    }
    if run.get("knowledge_snapshot"):
        package["knowledge"] = run["knowledge_snapshot"]
    template = run.get("workflow", {}).get("template")
    if template:
        package["template"] = template
    if repairs := run.get("workflow", {}).get("repairs"):
        repair = repairs[-1]
        package["repair"] = {"number": repair["number"], "prior_group": {"id": repair["prior_group"]["id"]},
                             "skill": {"version": repair["skill"]["version"]},
                             "failure": {key: repair["failure"][key] for key in ("suite", "returncode", "script_sha256")}}
    receipt = next((step.get("receipt") for step in run.get("workflow", {}).get("stages", [])
                    if step["id"] == "development"), None)
    if run.get("commit_group"):
        package["commit_group"] = run["commit_group"]
        package["development_repositories"] = [
            {key: record[key] for key in (("repo", "iteration_source", "commit", "dependencies")
                                          if record.get("iteration_source") else
                                          ("repo", "model", "request", "commit", "dependencies"))}
            for record in (receipt or {}).get("repositories", []) if record.get("commit")
        ]
        if run.get("integration_review"):
            check = run["integration_review"]
            package["integration_review"] = {key: check[key] for key in ("group", "suite", "returncode", "script_sha256")}
    elif receipt and receipt.get("commit"):
        package["development"] = {
            "model": receipt["model"], "request": receipt["request"], "commit": receipt["commit"],
            "precheck": receipt["check"]["returncode"],
            "candidate_ref": run["tasks"][0]["change"]["candidate_ref"],
        }
    return package


def display(package, current):
    state = "accepted" if package.get("accepted_by") else "stale" if package["snapshot"] != current else "pending"
    return {**package, "state": state}


def history(state, run):
    packages = run.get("handoffs", [])
    if not packages:
        return []
    current = snapshot(state, run)
    return [display(package, current) for package in packages]


def prepare_handoff(state, run, payload, actor):
    role = payload.get("target_role")
    if role not in ROLES:
        raise PlatformError("请选择平台已有的研发岗位", 400)
    next_step = text(payload, "next_step", 500)
    current = snapshot(state, run)
    packages = run.setdefault("handoffs", [])
    for package in packages:
        if (not package.get("accepted_by") and package["created_actor"] == actor.identity
                and package["target_role"] == role and package["next_step"] == next_step
                and package["snapshot"] == current):
            return display(package, current)
    package = {"id": "H-" + uuid4().hex, "target_role": role, "next_step": next_step,
               "snapshot": current, "created_by": actor.name, "created_actor": actor.identity,
               "created_at": now(), "accepted_by": None, "accepted_actor": None, "accepted_at": None}
    packages.append(package)
    activity(state, "原生交接包已冻结", f"{run['id']} · {role} · {actor.name}", run["key"], actor=actor)
    return display(package, current)


def accept_handoff(state, run, payload, actor):
    identifier = text(payload, "handoff", 40)
    package = next((item for item in run.get("handoffs", []) if item["id"] == identifier), None)
    if package is None:
        raise PlatformError("交接包不存在或超出当前交付范围", 404)
    current = snapshot(state, run)
    if package["accepted_by"] is not None:
        if package["accepted_actor"] != actor.identity:
            raise PlatformError(f"交接包已由 {package['accepted_by']} 接手")
        return display(package, current)
    if run["status"] == "superseded" or package["snapshot"] != current:
        raise PlatformError("需求、提交或验收证据已变化，请按当前交付重新生成交接包")
    package.update(accepted_by=actor.name, accepted_actor=actor.identity, accepted_at=now())
    activity(state, "交接包已接手", f"{run['id']} · {package['target_role']} · {actor.name}", run["key"], actor=actor)
    return display(package, current)
