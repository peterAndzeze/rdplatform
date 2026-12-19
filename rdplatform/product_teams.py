"""One product spans projects. Its team shares versioned work, never implicit grants."""

from collections import Counter
from copy import deepcopy
from uuid import uuid4

from . import access, decision_graph, document_review, impact_neighbors, project_network, project_repair, rule_code, rule_conflicts, rule_semantics, team_evidence, team_memory, team_rules, workflow
from .domain import PlatformError, activity, entity, now, text

REGISTER = "register_product"
LINK = "link_product_project"
PREVIEW = "preview_team_outputs"
LIBRARY = "read_product_library"
SAVE = "save_team_output"
DRAFT = "draft_team_output"
ENVIRONMENT_ROLES = team_memory.PROTECTED


def _plain(value, limit):
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise PlatformError(f"请填写不超过 {limit} 字的文本", 400)
    try:
        value.encode()
    except UnicodeError:
        raise PlatformError("请检查文本中的特殊字符", 400) from None
    return value.strip()


def _author(actor):
    return {"id": actor.identity, "name": actor.name}


def _assigned(state, project):
    return next((row for row in state.get("product_teams", {}).values() if project in row["projects"]), None)


def _full(state, actor, project):
    return access.allowed(state, actor, project, repos=access.project_repositories(state["projects"][project]))


def _employee(state, project, role, *, execute=False):
    """Use the same employee grants for the workspace and the actual drafting request."""
    repos = access.project_repositories(state["projects"][project])
    try:
        return access.require_employee_role(
            state, role, project, repos=repos,
            write_repos=repos if execute and role == "业务系统开发" else (),
            environment="test" if role == "测试" else None,
            permission="test" if execute and role == "测试" else "read")
    except PlatformError:
        return None


def _project_position(state, actor, project, template, staff):
    """Report grant readiness only. A version's draft and execution gates are still authoritative."""
    if template["id"] in ENVIRONMENT_ROLES and not access.allowed(state, actor, project, environment="test"):
        return dict(employees=[], draft_ready=False, execution_ready=False, blocked="需测试环境读取权限")
    visible = [p for p in staff if actor.role == "owner" or access.employee_allowed(state, p, project)]
    for role in template["roles"]:
        if not _employee(state, project, role):
            candidates = [p for p in visible if p["role"] == role]
            reason = f"{role}岗需全仓读取权限" if role != "测试" else "测试岗需全仓和测试环境读取权限"
            if candidates and not any(p["available"] for p in candidates):
                reason = f"{role}员工已停用"
            return dict(employees=visible, draft_ready=False, execution_ready=False, blocked=reason)
    for role in template["roles"]:
        if role in {"业务系统开发", "测试"} and not _employee(state, project, role, execute=True):
            reason = "开发岗需全仓写入权限" if role == "业务系统开发" else "测试岗需测试执行权限"
            return dict(employees=visible, draft_ready=True, execution_ready=False, blocked=reason)
    return dict(employees=visible, draft_ready=True, execution_ready=True, blocked="")


def _team(state, actor, product):
    projects = [pid for pid in product["projects"] if _full(state, actor, pid)]
    owner = actor.role == "owner"
    if not projects and not owner:
        return None
    positions = []
    for template in team_evidence.ROLES:
        staff = [dict(id=access.employee_id(row), name=row["name"], role=row["role"],
                      available=bool(row.get("available", True)))
                 for row in state["agents"] if row["role"] in template["roles"]]
        assigned = {pid: _project_position(state, actor, pid, template, staff) for pid in projects}
        if not owner:
            visible = {p["id"] for row in assigned.values() for p in row["employees"]}
            staff = [p for p in staff if p["id"] in visible]
        ready = [pid for pid, row in assigned.items() if row["execution_ready"]]
        positions.append(dict(template, employees=staff, ready=ready, projects=assigned))
    return {**product, "projects": projects, "positions": positions}


def _library(db, state, actor, product):
    def check(member, *args):
        return _review_issue(db, state, member, *args)
    incoming, statuses = team_rules.publications(db, state, actor, product, check)
    library = team_memory.Library(state, actor, product, lambda *args: check(actor, *args), incoming)
    from . import assistance_memory
    for project in product["projects"]:
        library.items.extend(assistance_memory.library(db, state, actor, project))
    library.reviews.extend(decision_graph.notices(db, state, actor, product, library))
    library.publication_status = statuses
    return library


def workspace(db, state, actor):
    teams = []
    for product in state.get("product_teams", {}).values():
        if team := _team(state, actor, product):
            memory = _library(db, state, actor, team)
            team["reviews"] = memory.reviews
            counts = Counter(item["project"] for item in memory.items)
            team["memory_counts"] = {pid: counts[pid] for pid in team["projects"]}
            visible = [r for r in state.get("team_promotions", {}).values()
                       if r["source"] in team["projects"] and r["target"] in team["projects"]]
            team["memory_revision"] = team_memory.digest([[(r["digest"], r["current"]) for r in memory.items],
                                                          [(r["id"], memory.publication_status.get(r["id"])) for r in visible]])
            if revision := project_repair.revision(db, state, actor, team):
                team["repair_revision"] = revision
            teams.append(team)
    return {"product_teams": teams, "team_roles": deepcopy(team_evidence.ROLES)}


def read_library(db, state, actor, payload):
    """Read a single authorized project, including only the target projection of a promoted rule."""
    if payload.keys() != {"product", "project"} or not all(isinstance(v, str) and v for v in payload.values()):
        raise PlatformError("请指定业务线产品和项目", 400)
    pid = payload["project"]
    product = state.get("product_teams", {}).get(payload["product"])
    if not product or pid not in product["projects"] or not _full(state, actor, pid):
        raise PlatformError("产品或项目不存在，或超出当前授权范围", 404)
    memory = _library(db, state, actor, {"id": product["id"], "projects": [pid]})
    return dict(product=product["id"], project=pid, items=[item for item in memory.items if item["project"] == pid])


def _register(state, actor, name, purpose, projects):
    if not isinstance(projects, list) or any(not isinstance(pid, str) for pid in projects) or len(set(projects)) != len(projects):
        raise PlatformError("请选择不同的业务项目", 400)
    for pid in projects:
        entity(state["projects"], pid, "项目")
        if _assigned(state, pid):
            raise PlatformError("项目已有归属，请在原产品团队中查看")
    workflow.configure_employees(state, actor)
    pid = "PROD-" + uuid4().hex[:12].upper()
    product = dict(id=pid, name=name, purpose=purpose, projects=list(projects),
                   revision=1, owner=_author(actor), created=now())
    state.setdefault("product_teams", {})[pid] = product
    activity(state, "产品研发团队已登记", name, pid, actor=actor)
    return product


def register(state, actor, payload):
    if payload.keys() - {"name", "purpose", "projects"}:
        raise PlatformError("请核对产品登记内容", 400)
    name = _plain(text(payload, "name", 100), 100)
    purpose = _plain(text(payload, "purpose", 1000), 1000)
    if any(p["name"].casefold() == name.casefold() for p in state.get("product_teams", {}).values()):
        raise PlatformError("本空间已登记同名业务线产品")
    return _team(state, actor, _register(state, actor, name, purpose, payload.get("projects", [])))


def _link(state, actor, product, project):
    if _assigned(state, project):
        raise PlatformError("该项目已有所属的产品团队")
    product["projects"].append(project)
    product["revision"] += 1
    activity(state, "产品团队接入项目", f"{product['name']} · {project}", product["id"], actor=actor)


def link(state, actor, payload):
    if payload.keys() != {"product", "project", "expected_revision"}:
        raise PlatformError("请核对业务线、项目和登记版本", 400)
    product = entity(state.get("product_teams", {}), payload["product"], "产品")
    project = entity(state["projects"], payload["project"], "项目")
    if type(payload["expected_revision"]) is not int or payload["expected_revision"] != product["revision"]:
        raise PlatformError("产品归属已更新，请刷新后重试")
    _link(state, actor, product, project["id"])
    return _team(state, actor, product)


def selected(state, payload):
    if payload.get("product", "") == "":
        return None
    return entity(state.get("product_teams", {}), payload["product"], "产品")


def provision(state, actor, project, payload):
    """Old projects remain unassigned until explicitly linked; never infer links by name."""
    product = selected(state, payload)
    if product:
        _link(state, actor, product, project["id"])
    else:
        name = project["name"]
        if any(row["name"].casefold() == name.casefold() for row in state.get("product_teams", {}).values()):
            name = name[:87] + " · " + project["id"]
        _register(state, actor, name, "", [project["id"]])


def _context(state, actor, payload):
    req = entity(state["requirements"], payload.get("requirement"), "需求")
    project = req["project"]
    access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]))
    product = _assigned(state, project)
    if product is None:
        raise PlatformError("请先由负责人将该项目关联到业务线产品")
    number = payload.get("version")
    if type(number) is not int or not 1 <= number <= len(req["revisions"]):
        raise PlatformError("请选择有效需求版本", 400)
    return req, req["revisions"][number-1], product


def _drafters(state, project, template):
    assigned = []
    for role in template["roles"]:
        person = _employee(state, project, role)
        if not person:
            return []
        assigned.append([person["id"], access.grant_generation(state, project, "employee", person["id"])])
    return assigned


def _review_issue(db, state, actor, req, version, link):
    if link and version["status"] == "draft":
        try:
            document_review.guard_confirmation(db, state, actor, {
                "requirement": req["id"], "version": version["number"], "document_digest": link["confirmation"],
                "check_revision": link.get("check", {}).get("revision")})
        except PlatformError:
            return "请先核对当前文档、评审授权与仓库建议"
    return ""


def _preview(db, state, actor, payload, *, scopes=None):
    req, version, product = _context(state, actor, payload)
    project, number = req["project"], version["number"]
    latest = number == req["revisions"][-1]["number"]
    editable = latest and actor.role in {"owner", "editor"}
    environment = access.allowed(state, actor, project, environment="test")
    library = _library(db, state, actor, product)
    references = library.references(req, version)
    governance = team_rules.view(db, state, actor, product, req, version, library)
    conflicts = governance["conflicts"]
    pending = bool(governance["issues"]) or any(not c["decision"] for c in conflicts)
    proof = library.proof.get((req["id"], number)) or team_evidence.evidence(state, req, version)
    key = f"{req['id']}/{number}"
    ledger = state.get("team_outputs", {}).get(key, {})
    issue = _review_issue(db, state, actor, req, version, state.get("document_links", {}).get(key))
    subject = access.subject(db, state, actor, project)
    stages, upstream, missing = [], [], ""
    for template in team_evidence.ROLES:
        role = template["id"]
        if role in ENVIRONMENT_ROLES and not environment:
            stages.append(dict(role=role, revision=0, status="restricted", can_edit=False, can_share=False,
                               can_draft=False, draft_blocked="需本项目测试环境读取权限",
                               blocked="需本项目测试环境读取权限", token="", suggestions={}, sources=[], history=[],
                               references=[], review_reason=""))
            continue
        record = proof[role]
        suggestions = {k: rule_conflicts.effective(v, conflicts) for k, v in record["suggestions"].items()}
        history = ledger.get(role, [])
        revision = len(history)
        scope = team_memory.scope(state, product, req, version, template, record)
        if scopes is not None:
            scopes[role] = scope
        status, review = library.status.get((req["id"], number, role), ("empty", ""))
        refs = references[role] if latest else []
        reason = (("历史版本只读" if not latest else "当前身份只读") if not editable else
                  issue or (f"请先共享最新的{missing}" if missing else ""))
        if pending and role != "intake" and editable:
            reason = "请先修订未能解析的业务术语" if governance["issues"] else "请先在业务规则对照中完成裁决"
        # Bind the form to the reviewer and to every preceding revision, even unpublished edits.
        staff = _drafters(state, project, template)
        draft_blocked = reason or ("" if staff else "请先为当前项目配置本岗 AI 员工的读取权限")
        # A member may read test material while one of the drafting agents may not.
        protected_history = bool(staff) and all(
            access.employee_allowed(state, {"id": employee}, project, environment="test") for employee, _ in staff)
        token = team_memory.digest([scope, revision, upstream, missing, subject, latest, staff, issue,
                                    review, [team_memory.pin(item) for item in refs],
                                    conflicts if role != "intake" else []])
        stages.append(dict(role=role, revision=revision, status=status, can_edit=editable,
                           can_share=not reason, blocked=reason, token=token,
                           can_draft=not draft_blocked, draft_blocked=draft_blocked,
                           suggestions=suggestions, sources=record["sources"],
                           references=refs, review_reason=review, protected_history=protected_history,
                           history=[{k: v for k, v in item.items() if k != "scope"} for item in history]))
        if status != "shared" and not missing:
            missing = template["output"]
        upstream.append(dict(role=role, revision=revision))
    implementation = rule_code.view(db, state, actor, req, version, library.conflicts.get((req["id"], number), []))
    impact = decision_graph.preview(db, state, actor, req, version, stages, conflicts,
                                    implementation=implementation, all_conflicts=library.conflicts)
    incoming = impact_neighbors.incoming(db, state, actor, req, version, library)
    repairs = project_repair.preview(db, state, actor, req, version, product, library)
    networks = project_network.preview(db, state, actor, req, version, product)
    return dict(product=product["id"], project=project, requirement=req["id"], version=number,
                **({"repairs": repairs} if repairs else {}),
                **({"networks": networks} if networks else {}),
                **({"incoming": incoming} if incoming else {}),
                **({"impact": impact} if impact else {}),
                latest=latest, editable=editable, stages=stages, governance=governance,
                implementation=implementation,
                memory=dict(items=library.items, reviews=library.reviews))


def preview(db, state, actor, payload):
    if payload.keys() != {"requirement", "version"}:
        raise PlatformError("请指定需求和版本", 400)
    return _preview(db, state, actor, payload)


def save(db, state, actor, payload):
    keys = {"requirement", "version", "role", "fields", "token", "expected_revision", "status"}
    if (payload.keys() - {"reviewed"} != keys or payload["status"] not in ("draft", "shared")
            or type(payload.get("reviewed", False)) is not bool):
        raise PlatformError("请核对产出内容和提交方式", 400)
    role, fields = payload["role"], payload["fields"]
    template = next((row for row in team_evidence.ROLES if row["id"] == role), None)
    if not template or not isinstance(fields, dict) or set(fields) != {f["id"] for f in template["fields"]}:
        raise PlatformError("请按本岗位的全部标准栏目填写", 400)
    scopes = {}
    view = _preview(db, state, actor, payload, scopes=scopes)
    index = team_evidence.ROLES.index(template)
    stage = view["stages"][index]
    if not stage["can_edit"]:
        raise PlatformError(stage["blocked"], 403 if view["latest"] else 409)
    if (type(payload["expected_revision"]) is not int or payload["expected_revision"] != stage["revision"]
            or payload["token"] != stage["token"]):
        raise PlatformError("版本、上游依据或授权已变化，请刷新后核对")
    if payload["status"] == "shared" and not stage["can_share"]:
        raise PlatformError(stage["blocked"])
    review = stage["review_reason"]
    if review and payload["status"] == "shared" and not payload.get("reviewed"):
        raise PlatformError("引用依据已变更，请先复核团队知识再共享")
    values = {k: _plain(value, 2000) for k, value in fields.items()}
    if not any(values.values()) or (payload["status"] == "shared" and not all(values.values())):
        raise PlatformError("草稿至少填写一项，共享前请补全全部栏目", 400)
    conflicts = view["governance"]["conflicts"] if role != "intake" else []
    if role == "product" and payload["status"] == "shared":
        rule_conflicts.product_fields(values, conflicts)
        decision_graph.check_product(view, values)
    key = f"{view['requirement']}/{view['version']}"
    history = state.setdefault("team_outputs", {}).setdefault(key, {}).setdefault(role, [])
    upstream = [dict(role=s["role"], revision=s["revision"]) for s in view["stages"][:index]]
    scope = scopes[role]
    if history and view["stages"][index]["status"] == payload["status"] and history[-1]["fields"] == values:
        raise PlatformError("内容已保存，无需重复提交")
    history.append(dict(revision=len(history)+1, status=payload["status"], fields=values, author=_author(actor),
                        at=now(), scope=scope, upstream=upstream, sources=stage["sources"],
                        references=[team_memory.pin(r) for r in stage["references"]],
                        rulings=[c["decision"]["revision"] for c in conflicts if c["decision"]],
                        reviewed=bool(review and payload["status"] == "shared"),
                        review_reason=review if payload["status"] == "draft" else ""))
    decision_graph.sign(db, state, actor, view, role, history[-1])
    label = "已共享" if payload["status"] == "shared" else "草稿已保存"
    activity(state, template["output"] + label, f"{view['requirement']} v{view['version']} · 第 {len(history)} 版",
             view["requirement"], actor=actor)
    return _preview(db, state, actor, payload)


def govern(db, state, actor, action, payload):
    req, version, product = _context(state, actor, payload)
    library = _library(db, state, actor, product)
    team_rules.act(db, state, actor, action, payload, req, version, product, library)
    return _preview(db, state, actor, payload)


def design_rules(db, state, actor, req, number):
    """Called at design save, approval and delivery start, inside the same transaction."""
    product = _assigned(state, req["project"])
    if not product or type(number) is not int or number < 1 or number > len(req.get("revisions", [])):
        return []
    if rule_semantics.issues(req["revisions"][number-1]["source"]):
        raise PlatformError("请先在需求原文中澄清业务术语的引用与定义", 409)
    rules = _library(db, state, actor, product).conflicts.get((req["id"], number), [])
    rule_conflicts.required(rules)
    return rules
