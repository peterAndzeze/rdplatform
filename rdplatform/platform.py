import base64
import binascii
import difflib
import io
import os
import subprocess
import zipfile
from pathlib import Path
from urllib.error import URLError
from uuid import uuid4
from xml.etree import ElementTree

from .case_journey import catalog
from .cases import evaluate_skill, reconcile
from .delivery import Delivery
from .domain import (
    Actor, CASE_SOURCE, CASE_V2, PlatformError, activity, entity, now, project, revision, seed, text,
)
from .git_workspace import GitWorkspace, segment
from .managed_development import ManagedDevelopment
from . import access, deployments, development, dispatch_maintenance, handoff, maintenance, managed_baselines, managed_template, promotions, release_access, release_skills, templates, workflow
from . import model_approvals, model_handoff_context, precheck_exploration, precheck_skills, remote_git, remote_pr, repair_exploration, repair_skills
from . import acceptance_reviews, assistance, assistance_memory, business_gates, github_subscriptions, issue_workflow, native_recovery, quality_gates, quality_gate_skills, recovery_improvements, requirement_design, requirement_intake
from . import alert_delivery, subscription_monitor, documents, manual_completion, document_review
from . import decision_graph, product_teams, project_repair, project_network, team_rules, rule_code, rule_conflicts, cross_retest, delivery_metrics, iteration, release_evidence, service_catalog, service_map, service_rollout, workbench
from .coordination import repository_order
from . import conversation_events, conversation_semantics, conversation_turns, delivery_friction, delivery_knowledge, delivery_trace, improvement_events, pr_review_automation, template_improvements
from .models import QWEN_ID, QWEN_MODEL, configured_models, is_local, is_remote, probe_model
from .store import Store
from .tracked import RepoBinding, TrackedDelivery, configured_integrations, default_bindings, default_integrations


EDITOR = {
    *project_network.ACTIONS, *project_repair.ACTIONS, *rule_code.ACTIONS, *acceptance_reviews.ACTIONS, product_teams.PREVIEW, product_teams.LIBRARY, product_teams.SAVE, product_teams.DRAFT,
    team_rules.RESOLVE, team_rules.PROPOSE,
    manual_completion.COMPLETE,
    alert_delivery.ACK,
    service_catalog.PREVIEW, service_map.PREVIEW, *cross_retest.ACTIONS,
    "create_requirement", "preview_requirement_intake", "apply_requirement_intake", "revise", "demo_revision", "confirm",
    "start_delivery", "tracked_commit", "request_preproduction", "replay_release_skill", "prepare_handoff", "accept_handoff", "observe_receipt", "run_model", "handoff", "validate",
    "explore", "evaluate_skill", "run_skill", "template_override", "resolve_template",
    "preview_case", "preview_case_context", "deploy", "retry_release", "deploy_test", "tracked_validate",
    "approve_preproduction", "reject_preproduction", "request_test_approval", "approve_test_approval", "reject_test_approval",
    model_approvals.REQUEST,
    delivery_trace.FEEDBACK, delivery_friction.REVIEW, quality_gates.REVIEW,
} | delivery_knowledge.EDITOR_ACTIONS | improvement_events.ACTIONS | recovery_improvements.ACTIONS | template_improvements.EDITOR_ACTIONS | {
    pr_review_automation.RETRY, requirement_design.PREVIEW, requirement_design.REVIEW, requirement_design.SAVE} | set(managed_baselines.OPERATIONS)
OWNER = {
    assistance.ANSWER, product_teams.REGISTER, product_teams.LINK, team_rules.REVIEW,
    service_catalog.REVIEW, service_map.REVIEW,
    "preview_project", "create_project", "sync_git_repository", "promote_skill", "rollback_skill",
    "publish_template", "set_policy", "model_probe", "start_workflow", "retry_workflow", "configure_employees",
    "switch_development_model", quality_gates.RETRY,
    "set_template_reference", "set_test_approval_policy",
    "activate_release_skill", "rollback_release_skill", "set_release_skill_policy", "approve_repair_skill", "rollback_repair_skill",
    "set_repair_exploration_policy", "request_known_skill_regression",
    "approve_precheck_skill", "rollback_precheck_skill",
    precheck_exploration.REQUEST, precheck_exploration.PREVIEW, requirement_design.APPROVE,
} | model_approvals.OWNER_ACTIONS | delivery_knowledge.OWNER_ACTIONS | template_improvements.OWNER_ACTIONS | {
    pr_review_automation.SET_POLICY, conversation_events.SET_POLICY, conversation_events.SET_SEMANTIC_POLICY,
    github_subscriptions.SET} | issue_workflow.ACTIONS | quality_gate_skills.ACTIONS
DELIVERY = {
    "start_delivery", "observe_receipt", "run_model", "handoff", "validate", "deploy", "retry_release",
    "preview_case", "preview_case_context",
}


ENVIRONMENT_OPERATIONS = {
    assistance.ANSWER: ("test", "test"),
    alert_delivery.ACK: ("test", "recover"),
    **managed_baselines.OPERATIONS,
    **dict.fromkeys(quality_gates.ACTIONS, ("test", "read")),
    quality_gate_skills.PROPOSE: ("test", "read"),
    "preview_case": ("test", "test"), "validate": ("test", "test"), "tracked_validate": ("test", "test"),
    delivery_trace.FEEDBACK: ("test", "read"), delivery_friction.REVIEW: ("test", "read"),
    github_subscriptions.SET: ("test", "read"),
    **dict.fromkeys(delivery_knowledge.ACTIONS | improvement_events.ACTIONS | recovery_improvements.ACTIONS | template_improvements.ACTIONS
                    | {pr_review_automation.RETRY}, ("test", "read")),
    "prepare_handoff": ("test", "read"), "accept_handoff": ("test", "read"),
    "explore": ("test", "read"), "run_skill": ("test", "read"),
    "deploy": ("test", "deploy"), "deploy_test": ("test", "deploy"), "retry_release": ("test", "recover"),
    "request_test_approval": ("test", "request"), "approve_test_approval": ("test", "approve"),
    "reject_test_approval": ("test", "approve"), "request_preproduction": ("preproduction", "request"),
    "approve_preproduction": ("preproduction", "approve"), "reject_preproduction": ("preproduction", "approve"),
}
RUN_ACTIONS = (DELIVERY - {"start_delivery"}) | set(ENVIRONMENT_OPERATIONS) | {
    manual_completion.COMPLETE, "tracked_commit", "prepare_handoff", "accept_handoff", "start_workflow", "retry_workflow",
    "switch_development_model",
    "replay_release_skill", "explore", "run_skill",
} | model_approvals.ACTIONS
PROJECT_ACTIONS = {
    "create_requirement", "preview_requirement_intake", "apply_requirement_intake",
    "template_override", "publish_template", "resolve_template", "set_template_reference",
    "set_test_approval_policy", "activate_release_skill", "rollback_release_skill", "set_release_skill_policy",
    pr_review_automation.SET_POLICY, conversation_events.SET_POLICY, conversation_events.SET_SEMANTIC_POLICY,
    "approve_repair_skill", "rollback_repair_skill", "set_repair_exploration_policy", "request_known_skill_regression",
    "approve_precheck_skill", "rollback_precheck_skill",
    precheck_exploration.REQUEST,
}
SAMPLE_EMPLOYEE_ACTIONS = {
    "run_model": ("业务系统开发", None, "read"),
    "handoff": ("业务系统开发", None, "read"),
    "preview_case_context": ("业务系统开发", None, "read"),
    "preview_case": ("测试", "test", "test"),
    "validate": ("测试", "test", "test"),
    "retry_release": ("测试", "test", "test"),
    "explore": ("测试", "test", "test"),
}


def authorize_action(state, actor, action, payload):
    if action in RUN_ACTIONS:
        run = entity(state["runs"], payload.get("run"), "交付")
        project = access.project_for_run(state, run)
        if not document_review.visible_requirement(state, actor, state["requirements"][run["requirement"]]):
            raise PlatformError("未授权查看关联文档的交付", 403)
        repos = access.repositories(run)
        environment, permission = ENVIRONMENT_OPERATIONS.get(action, (None, "read"))
        if action == "replay_release_skill":
            environment = payload.get("environment")
            if environment not in ("test", "preproduction"):
                raise PlatformError("请选择真实测试或预发布环境", 400)
        access.require(state, actor, project, repos=repos, environment=environment, permission=permission)
        if action in model_approvals.ACTIONS:
            access.require(state, actor, project, repos=repos, write_repos=repos)
        if action == "tracked_commit":
            repo = text(payload, "repo", 64)
            if repo not in repos:
                raise PlatformError("仓库不存在或超出当前交付范围", 404)
            access.require(state, actor, project, write_repos=(repo,))
        if action == "run_model" and run.get("kind") != "tracked":
            access.require(state, actor, project, write_repos=("promotion-service",))
        if action == "request_preproduction":
            access.require(state, actor, project, repos=repos, environment="test")
        if run.get("kind") != "tracked" and action in SAMPLE_EMPLOYEE_ACTIONS:
            role, env, required = SAMPLE_EMPLOYEE_ACTIONS[action]
            permitted_repos = ("promotion-service",) if role == "业务系统开发" else repos
            writes = permitted_repos if action == "run_model" else ()
            return access.require_employee_role(state, role, project, repos=permitted_repos,
                                                write_repos=writes, environment=env, permission=required)
    elif action in {"start_delivery", "revise", "confirm", "demo_revision"}:
        req = entity(state["requirements"], "REQ-042" if action == "demo_revision" else payload.get("requirement"), "需求")
        project = entity(state["projects"], req["project"], "项目")
        if not document_review.visible_requirement(state, actor, req):
            raise PlatformError("未授权查看关联文档的需求", 403)
        repos = access.project_repositories(project) if action in {"start_delivery", "confirm"} else ()
        access.require(state, actor, project["id"], repos=repos)
        if action == "start_delivery" and req["sample"]:
            initial = ("store-order", "stock-service")
            access.require(state, actor, project["id"], write_repos=initial)
            access.require_employee_role(state, "业务系统开发", project["id"], repos=initial, write_repos=initial)
    elif action in PROJECT_ACTIONS:
        project = payload.get("project")
        if project is None and action in {"template_override", "publish_template", "resolve_template", "set_template_reference"}:
            project = next(iter(state["projects"]), None)
        access.require(state, actor, project)
    elif action in {"evaluate_skill", "promote_skill", "rollback_skill"} and state.get("evolution"):
        project = state["evolution"]["project"]
        access.require(state, actor, project, repos=access.project_repositories(state["projects"][project]), environment="test")


def document_source(payload):
    filename = payload.get("filename", "")
    if not isinstance(filename, str) or len(filename) > 200:
        raise PlatformError("文档名超出长度限制", 400)
    encoded = payload.get("docx")
    if not encoded:
        return text(payload, "source"), filename
    if (not filename.lower().endswith(".docx") or not isinstance(encoded, str)
            or len(encoded) > 1_400_000):
        raise PlatformError("Word 附件需为 1 MB 以内的 DOCX 文件", 400)
    try:
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded, validate=True))) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 800_000:
                raise ValueError("正文超出大小限制")
            xml = archive.read(info)
        xml_text = xml.decode("utf-16" if xml.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        if "<!DOCTYPE" in xml_text.upper() or "<!ENTITY" in xml_text.upper():
            raise ValueError("正文 XML 包含未支持的声明")
        root = ElementTree.fromstring(xml_text)
        tag = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paragraphs = []
        for node in root.iter(f"{tag}p"):
            body = "".join(item.text or "" for item in node.iter(f"{tag}t"))
            style = node.find(f"./{tag}pPr/{tag}pStyle")
            if style is not None and style.get(f"{tag}val", "").lower().startswith("heading"):
                body = "## " + body
            paragraphs.append(body)
        return text({"source": "\n".join(paragraphs)}, "source"), filename
    except (zipfile.BadZipFile, binascii.Error, KeyError, ElementTree.ParseError, ValueError) as error:
        raise PlatformError("无法读取 DOCX 正文", 400) from error


class Platform:
    def __init__(self, data_dir, tracked_repos=None, development_proposal=model_handoff_context.propose,
                 integration_bindings=None, *, precheck_proposal=None, precheck_strategies=None, dispatch_workers=1):
        base = Path(data_dir).resolve()
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = Store(base / "platform.sqlite3")
        documents.initialize(self.store)
        document_review.initialize(self.store)
        maintenance.initialize(self.store)
        self.git = GitWorkspace(base)
        self.delivery = Delivery(self.git)
        repos = default_bindings() if tracked_repos is None else tracked_repos
        remotes = remote_git.configured(base)
        if repos.keys() & remotes.keys():
            raise ValueError("远程 Git 别名与本地 Git 仓库重复")
        if remotes:
            repos = {**repos, **{key: RepoBinding(*config) for key, config in remotes.items()}}
        integrations = default_integrations() if integration_bindings is None and tracked_repos is None else integration_bindings
        integrations = {**(integrations or {}), **configured_integrations(repos)}
        self.tracked = TrackedDelivery(repos, base / "test-locks", integrations, managed_git=self.git)
        self.models = configured_models()
        self.conversation_sources = conversation_events.configured_sources()
        with self.store.transaction() as db:
            for workspace in self.store.workspaces(db):
                state = self.store.load(db, workspace)
                if state and conversation_events.revoke_drifted_sources(state, self.conversation_sources):
                    for project in state.get("template_improvements", {}):
                        template_improvements.reconcile(state, project)
                    self.store.save(db, workspace, state)
        self.development = ManagedDevelopment(
            self.tracked, self.models, development_proposal, precheck_proposal=precheck_proposal,
            precheck_strategies=precheck_skills.with_execution_receipts(precheck_strategies))
        self.alerts = alert_delivery.Worker.configured(self.store)
        self.test_deployments = deployments.TestDeployments(
            self.store, self.tracked, base / "test-environments", deployments.configured_smoke(),
            on_healthy_change=promotions.expire_requests, alert_channels=self.alerts.binding)
        self.managed_baselines = managed_baselines.ManagedBaselines(self.tracked, self.test_deployments)
        self.preproduction = promotions.PreproductionDeployments(
            self.store, self.tracked, base / "preproduction-environments", self.test_deployments,
            deployments.configured_smoke("AI_RD_PREPRODUCTION_SMOKE_SCRIPT"))
        self.dispatch = workflow.Dispatcher(self.store, self.tracked, self.development, self.test_deployments,
                                            workers=dispatch_workers)
        from .project_auto import Coordinator
        self.project_coordinator = Coordinator(self)
        self.dispatch.coordinator = self.project_coordinator
        self.release_evolution = release_skills.EvolutionWorker(self.store)
        self.repair_exploration = repair_exploration.Worker(self)
        self.precheck_exploration = precheck_exploration.Worker(self)
        self.pr_review_automation = pr_review_automation.Worker(self)
        self.github_subscriptions = github_subscriptions.GithubSubscriptions(self.store, self.tracked)
        self.issue_workflow = issue_workflow.IssueWorkflow(self)

    def view(self, actor):
        with self.store.transaction(write=False) as db:
            state = self.store.load(db, actor.workspace) or seed(actor.workspace)
            actor = maintenance.refresh_actor(db, actor)
            membership = maintenance.view(db, actor)
            return self._public_workspace(db, state, actor, membership)

    def _public_workspace(self, db, state, actor, membership):
        projects = {key: view for key, row in state["projects"].items()
                    if (view := access.project_view(state, actor, row)) is not None}
        for project in projects:
            conversation_events.reconcile_project(state, project, self.conversation_sources, stamp=False)
        linked = {row["requirement"] for row in state.get("document_links", {}).values()}
        requirements = {key: row for key, row in state["requirements"].items()
                        if row["project"] in projects and (key not in linked or document_review.accessible(state, actor, row))}
        owner = actor.role == "owner"
        workspace = {"workspace": actor.workspace, "actor": {"id": actor.identity, "name": actor.name, "role": actor.role,
                     "model_approval_eligible": maintenance.independently_configured(db, actor.workspace, actor.identity)},
                     "maintenance": membership, "access": access.public(state, actor), "projects": projects,
                     "requirements": requirements, "runs": {}, "auto_promote": state["auto_promote"] if owner else False}
        workspace.update(product_teams.workspace(db, state, actor))
        workspace.update(documents.workspace_view(db, state, actor))
        workspace["document_links"] = document_review.attachments(db, state, actor)
        if owner and "recovery" in state:
            workspace["recovery"] = state["recovery"]
        paused_clients = dispatch_maintenance.paused_clients(db) if self.dispatch.clients else ()
        workspace["native_dispatch"] = self.dispatch.capacity(paused=paused_clients)
        template_views = {key: access.template_view(projects, template_improvements.scoped_view(
            state, actor, templates.view(state, key))) for key in projects}
        workspace["project_templates"] = template_views
        workspace["template"] = next(iter(template_views.values()), templates.view(seed(actor.workspace), ""))
        workspace["activity"] = state["activity"] if owner else [
            row for row in state["activity"] if row.get("kind") != "maintenance" and row.get("target") in requirements]
        employee_ids = {row for project in projects for row in access.matrix(state)["grants"].get(project, {}).get("employee", {})}
        workspace["agents"] = state["agents"] if owner else [
            row for row in state["agents"] if access.employee_id(row) in employee_ids]
        evolution = state.get("evolution")
        workspace["evolution"] = evolution if evolution and evolution["project"] in projects and access.allowed(
            state, actor, evolution["project"], repos=access.project_repositories(state["projects"][evolution["project"]]),
            environment="test",
        ) else None
        sample = requirements.get("REQ-042", {})
        if (sample and access.allowed(state, actor, sample["project"],
                                     repos=access.project_repositories(state["projects"][sample["project"]]))
                and any(item["source"] == CASE_V2 for item in sample.get("revisions", []))):
            workspace["case_catalog"] = catalog()
        workspace["models"] = [
            {"id": item["id"], "label": item["label"], "name": item["model"],
             "configured": development.model_available(item), "provider": item.get("provider", "chat"),
             "destination": "local" if is_local(item) else "external", "endpoint": item.get("base_url", ""),
             "development_allowed": is_local(item) or is_remote(item), "transport": item.get("runtime")}
            for item in self.models.values() if actor.workspace in item["workspaces"] and (owner or projects)
        ]
        preferred_model = development.default_model(self.models, actor.workspace) if owner or projects else None
        workspace["default_development_model"] = preferred_model["id"] if preferred_model else None
        visible_repos = {repo["name"] for project in projects.values() for repo in project["repos"]}
        workspace["tracked_repositories"] = [repo for repo in self.tracked.names(actor.workspace)
                                             if owner or repo in visible_repos]
        remote_repositories = self.tracked.remote_repositories(actor.workspace)
        remote_by_name = {item["repo"]: item for item in remote_repositories}
        workspace["remote_git_repositories"] = remote_repositories if owner else []
        for project_item in projects.values():
            project_id = project_item["id"]
            project_item["delivery_repositories_accessible"] = access.allowed(
                state, actor, project_id, repos=access.project_repositories(state["projects"][project_id]))
            if project_item["mode"] == "new":
                project_item.setdefault("baseline_generation", 0)
                project_item["repos"] = [dict(repo) for repo in project_item["repos"]]
                for repo in project_item["repos"]:
                    try:
                        task = self.tracked.managed_task(project_id, repo)
                        binding = self.tracked.binding_for_task(actor.workspace, task)
                    except (OSError, subprocess.SubprocessError, PlatformError, ValueError):
                        repo["binding_status"] = "托管 Git 基线待核对"
                    else:
                        repo["binding_status"] = "托管 Git 已绑定"
                        if not binding.test_command:
                            repo["check_status"] = "旧模板基线尚未配置可信检查"
            if project_item["mode"] == "existing":
                if project_item.get("onboarding") and project_item["delivery_repositories_accessible"]:
                    project_item["reviewed_services"] = len(service_catalog.profiles(state, project_item))
                project_item["repos"] = [dict(repo) for repo in project_item["repos"]]
                for repo in project_item["repos"]:
                    remote = remote_by_name.get(repo["name"])
                    assigned = (repo.get("git_source") or {}).get("id")
                    if assigned != (remote or {}).get("id"):
                        repo["binding_status"] = "Git 来源已变化"
                    elif repo["name"] in workspace["tracked_repositories"]:
                        repo["binding_status"] = "远程 Git 已绑定" if repo.get("git_source") else "本地 Git 已绑定"
                        if not project_item.get("onboarding"):
                            repo["baseline"] = "本地 Git 已绑定"
        for key, req in requirements.items():
            product_project = projects[req["project"]]
            if (product_project.get("delivery_repositories_accessible")
                    and req.get("revisions")):
                requirements[key] = {**req, "revisions": [
                    business_gates.revision_view(state, actor, req, revision, db=db) for revision in req["revisions"]]}
        visible_followups = {}
        for stored in state["runs"].values():
            if not (stored.get("workflow") or {}).get("template"):
                continue
            project = access.project_for_run(state, stored)
            if access.allowed(state, actor, project, repos=access.repositories(stored), environment="test"):
                visible_followups.setdefault(project, []).append(stored)
        visible_workflows = []
        for key, stored in state["runs"].items():
            projected = access.visible_run(state, actor, stored)
            if projected is None or stored["requirement"] not in requirements:
                continue
            run = {key: value for key, value in projected.items()
                   if key not in {manual_completion.RECORDS, business_gates.POLICY, business_gates.RECEIPTS,
                                         quality_gates.RECEIPTS, "quality_policy", "release_policy", "release_history", "iteration_plan"}}
            project = access.project_for_run(state, run)
            run["test_approval_required"] = (access.test_approval_required(state, project)
                                             or bool((run.get("release") or {}).get("approval")))
            if run.get("model_approvals"):
                run["model_approvals"] = [model_approvals.public(db, state, stored, row, self.models)
                                          for row in run["model_approvals"]]
            if run.get("test_approvals"):
                run["test_approvals"] = [self._approval_view(db, state, stored, record)
                                         for record in run["test_approvals"]]
            if run.get("kind") == "tracked":
                run["completion"] = manual_completion.view(db, state, stored, actor)
            if run.get("kind") == "tracked" and run.get("handoffs"):
                run["handoffs"] = handoff.history(state, run)
            if run.get("workflow"):
                if pending := assistance.view(db, state, stored, actor):
                    run["assistance"] = pending
                if (access.allowed(state, actor, project, repos=access.repositories(stored), environment="test")
                        and (learning := assistance_memory.metrics(state, stored))):
                    run["learning"] = learning
                visible_workflows.append(stored)
                run["workflow"] = workflow.public(run["workflow"])
            if run.get("kind") == "tracked" and access.allowed(state, actor, project, environment="test"):
                if evidence := release_evidence.public(state, stored, project):
                    if stored.get("iteration_plan"):
                        versions = state.get("test_environments", {}).get(project, {}).get("releases", {})
                        evidence["iteration"] = iteration.public(stored, [versions[r["id"]] for r in evidence["releases"]])
                        reuse = stored["iteration_plan"].get("reuse", {})
                        run["tasks"] = [{**task, "reused": True} if task["repo"] in reuse and
                                        (task.get("change") or {}).get("commit") == reuse[task["repo"]]
                                        else task for task in run["tasks"]]
                    run["release_evidence"] = evidence
                if gate := business_gates.view(state, stored):
                    run["business_gate"] = gate
                if gate := quality_gates.view(db, state, stored, actor):
                    if source := quality_gate_skills.source_option(state, stored):
                        source["can_propose"] = bool(source["can_propose"] and owner
                                                     and maintenance.authorization_revision(db, actor.workspace, actor.identity) is not None)
                        gate["skill_source"] = source
                    run["quality_gate"] = gate
                if baseline := self.managed_baselines.view(db, state, stored, actor):
                    run["managed_baseline"] = baseline
                if subscription := self.github_subscriptions.public(state, key):
                    run["github_subscription"] = subscription
                run["trace"] = delivery_trace.public(state, stored)
                run["friction"] = delivery_friction.public(state, stored)
                run["knowledge_evolution"] = delivery_knowledge.public(state, stored)
                if candidate := template_improvements.public(state, stored, visible_followups=visible_followups.get(project, ())):
                    run["template_improvement"] = candidate
                if improvement := improvement_events.public(state, stored):
                    board = template_improvements.present_recoveries(state, stored, improvement)
                    run["improvement"] = recovery_improvements.present_board(
                        state, stored, board, actor, visible_followups.get(project, ()))
                turns, turn_summary = conversation_turns.public(state, stored, self.conversation_sources)
                github = github_subscriptions.recovery(state, key)
                conversation = subscription_monitor.conversation(
                    state, project, stored, self.conversation_sources, getattr(self, "conversation_sender", None),
                    owner, turn_summary)
                if github or conversation:
                    run["subscription_monitor"] = {"github": github, "conversation": conversation}
                if turns:
                    run["conversation_turns"] = turns
                    run["conversation_turn_summary"] = turn_summary
            if run.get("commit_group") and access.allowed(state, actor, project, environment="test"):
                run["test_deployment_eligible"] = deployments.release_eligible(stored)
                if access.allowed(state, actor, project, environment="preproduction"):
                    source = promotions.current_test_release(state, stored)
                    run["preproduction_source"] = source["id"] if source else None
            workspace["runs"][key] = run
        if "mode" in workspace["native_dispatch"]:
            workspace["native_dispatch"]["queue"] = workflow.queue_metrics(visible_workflows)
            workspace["native_dispatch"].update(self.dispatch.visible_dispatch(state, visible_workflows, paused=paused_clients))
        for environment, field in (("test", "test_environments"), ("preproduction", "preproduction_environments")):
            workspace[field] = {
                key: self.preproduction.workspace_environment(db, state, key, env)
                if environment == "preproduction" else env
                for key, env in state.get(field, {}).items()
                if key in projects and access.allowed(
                    state, actor, key, repos=access.project_repositories(state["projects"][key]), environment=environment,
                )
            }
        workspace["release_skills"] = {key: ledger for key, ledger in state.get("release_skills", {}).items()
                                       if key in projects and all(access.allowed(
                                           state, actor, key, repos=access.project_repositories(state["projects"][key]), environment=env,
                                       ) for env in access.PERMISSIONS)}
        workspace["repair_skills"] = {key: repair_skills.public(state, key) for key in state.get("repair_skills", {})
                                      if key in projects and access.allowed(
                                          state, actor, key, repos=access.project_repositories(state["projects"][key]),
                                          environment="test",
                                      )}
        workspace["precheck_skills"] = {
            key: ledger for key in projects
            if (ledger := precheck_skills.public(state, actor, key, self.development.precheck_manifest)) is not None
        }
        precheck_projects = [key for key, row in projects.items() if access.allowed(
            state, actor, key, repos=access.project_repositories(state["projects"][key]), environment="test")]
        workspace["precheck_evaluations"] = {key: precheck_exploration.public(state, actor, key) for key in precheck_projects
                                             if key in state.get("precheck_evaluations", {})}
        if owner:
            workspace["precheck_evaluation_options"] = {key: strategies for key in precheck_projects
                if (strategies := precheck_exploration.available(self, state, key))}
        workspace["repair_explorations"] = {
            key: repair_exploration.public(ledger)
            for key, ledger in state.get("repair_explorations", {}).items()
            if key in projects and access.allowed(
                state, actor, key, repos=access.project_repositories(state["projects"][key]), environment="test")
        }
        runtime_templates = {key: template_improvements.freeze(state, key) for key in projects}
        workspace["template_suspensions"] = {key: [name for name, node in snapshot["nodes"].items() if node.get("suspended")]
                                             for key, snapshot in runtime_templates.items()}
        workspace["template_runtime_sha256"] = {key: snapshot["sha256"] for key, snapshot in runtime_templates.items()}
        workspace["pr_review_policies"] = {key: pr_review_automation.public_policy(state, key) for key in projects
                if access.allowed(state, actor, key, repos=access.project_repositories(state["projects"][key]), environment="test")}
        workspace["github_issues"] = self.issue_workflow.view(db, state, actor)
        workspace["quality_gate_skills"] = {key: ledger for key in projects
                                           if (ledger := quality_gate_skills.public(db, state, actor, key)) is not None}
        if actor.role == "owner":
            workspace["conversation_sources"] = {key: rules for key in projects if (
                rules := conversation_events.policies(state, key, self.conversation_sources))}
        workspace["skill_policies"] = {key: self._auto_promote(state, key) for key in projects}
        workspace["integrations"] = {"versioned_templates": True, "release_skill_evolution": True, "preproduction_promotion": True, "test_deployment": True, "execution": "local_scenario", "native_workflow": True, "model_development": True, "multi_repository_development": True}
        if state.get("canary_incidents"):
            alert_delivery.project_view(db, state, actor, workspace)
        workspace["workbench"] = workbench.build(state, actor, workspace)
        workspace["delivery_metrics"] = delivery_metrics.build(state, actor, workspace)
        return workspace

    @staticmethod
    def _approval_view(db, state, run, record):
        result = {**record}
        for key in ("requested", "decision"):
            if record.get(key):
                result[key] = {field: value for field, value in record[key].items()
                               if field not in {"generation", "registered", "membership_revision"}}
        if record["status"] == release_access.WAITING and not access.execution_allowed(
            db, state, record["requested"], access.project_for_run(state, run), repos=access.repositories(run),
            environment="test", permission="request",
        ):
            result.update(usable=False, unavailable_reason="测试发布申请人的权限已失效")
        if record["status"] == "approved":
            try:
                release_access.require_test(db, state, run, record["id"])
            except PlatformError as error:
                result.update(usable=False, unavailable_reason=str(error))
            else:
                result["usable"] = True
        return result

    def _reconcile_conversation_improvements(self, state, project):
        conversation_events.reconcile_project(state, project, self.conversation_sources)
        template_improvements.reconcile(state, project)

    def receive_improvement_event(self, scope, event_type, event):
        with self.store.transaction() as db:
            state = self.store.load(db, scope["workspace"])
            if state is None:
                return "ignored"
            result = improvement_events.receive(state, scope, event_type, event)
            if result in {"accepted", "observed", "queued"}:
                self._reconcile_conversation_improvements(state, scope["project"])
                self.store.save(db, scope["workspace"], state)
            return result

    def receive_conversation_event(self, source, event):
        if event.get("action") == conversation_semantics.ANALYZE:
            return conversation_semantics.receive(self, source, event)
        scope = self.conversation_sources[source]
        with self.store.transaction() as db:
            state = self.store.load(db, scope["workspace"])
            if state is None:
                return "ignored"
            receiver = conversation_turns if event.get("action") in conversation_turns.ACTIONS else conversation_events
            result = receiver.receive(state, self.conversation_sources, source, event)
            if result in {"accepted", "observed"}:
                if event.get("action") in {"withdrawn", conversation_turns.WITHDRAW}:
                    self._reconcile_conversation_improvements(state, scope["project"])
                self.store.save(db, scope["workspace"], state)
            return result

    def apply(self, actor, action, payload):
        if not isinstance(action, str) or action not in EDITOR | OWNER | maintenance.ACTIONS | access.ACTIONS | documents.ACTIONS | document_review.ACTIONS:
            raise PlatformError("未知操作", 400)
        if not isinstance(payload, dict):
            raise PlatformError("操作参数须为对象", 400)
        segment(actor.workspace)
        if action in document_review.ACTIONS:
            return document_review.apply(self, actor, action, payload)
        if action in documents.ACTIONS:
            return documents.apply(self.store, actor, action, payload)
        if action == "sync_git_repository":
            return self._sync_git_repository(actor, payload)
        if action in cross_retest.ACTIONS:
            return cross_retest.apply(self, actor, action, payload)
        if action in project_network.ACTIONS:
            result = project_network.apply(self, actor, action, payload)
            self.dispatch.notify_work()
            return result
        if action in project_repair.ACTIONS:
            result = project_repair.apply(self, actor, action, payload)
            if action == project_repair.AUTOMATE:
                self.dispatch.notify_work()
            return result
        if action in rule_code.ACTIONS:
            return rule_code.apply(self, actor, action, payload)
        if action == assistance.ANSWER:
            with self.store.transaction() as db:
                user = maintenance.check_actor(db, actor, owner=True, registered=True)
                state = self.store.load(db, user.workspace) or seed(user.workspace)
                authorize_action(state, user, action, payload)
                result = assistance.answer(db, state, state["runs"][payload["run"]], user, payload)
                if not result["duplicate"]:
                    self.store.save(db, user.workspace, state)
            if not result["duplicate"] and result["decision"] == "confirm":
                self.dispatch.notify_work()
            return result
        if action == acceptance_reviews.GENERATE:
            return acceptance_reviews.generate(self, actor, payload)
        if action == acceptance_reviews.REVIEW:
            return acceptance_reviews.review(self, actor, payload)
        if action == product_teams.DRAFT:
            from . import team_drafting
            return team_drafting.generate(self, actor, payload)
        if action in {product_teams.PREVIEW, product_teams.LIBRARY}:
            with self.store.transaction(write=False) as db:
                actor = maintenance.refresh_actor(db, actor)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                if action == product_teams.LIBRARY:
                    return product_teams.read_library(db, state, actor, payload)
                return product_teams.preview(db, state, actor, payload)
        if action == service_map.PREVIEW:
            with self.store.transaction(write=False) as db:
                actor = maintenance.refresh_actor(db, actor)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                return service_map.preview(db, state, actor, payload)
        if action == service_catalog.PREVIEW:
            with self.store.transaction(write=False) as db:
                actor = maintenance.refresh_actor(db, actor)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                return service_catalog.preview(self, state, actor, payload)
        if action == requirement_design.PREVIEW:
            with self.store.transaction(write=False) as db:
                actor = maintenance.refresh_actor(db, actor)
                return requirement_design.preview(self.store.load(db, actor.workspace) or seed(actor.workspace), actor, payload)
        if action == "preview_requirement_intake" or (action == "apply_requirement_intake" and payload.get("mode") == "reuse"):
            with self.store.transaction(write=False) as db:
                actor = maintenance.check_actor(db, actor)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                authorize_action(state, actor, action, payload)
                if action == "preview_requirement_intake":
                    return self.preview_requirement_intake(state, actor, payload)
                return self.apply_requirement_intake(state, actor, payload)
        if action == precheck_exploration.PREVIEW:
            with self.store.transaction(write=False) as db:
                actor = maintenance.check_actor(db, actor, owner=True, registered=True)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                try:
                    return precheck_exploration.preview(self, db, state, actor, payload)
                except (OSError, subprocess.SubprocessError) as error:
                    raise PlatformError("无法读取固定预检失败的本地 Git 证据", 502) from error
        if action in {"preview_project", "preview_case", "preview_case_context"}:
            with self.store.transaction(write=False) as db:
                actor = maintenance.check_actor(db, actor, owner=action in OWNER)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                authorize_action(state, actor, action, payload)
                try:
                    target = self.delivery if action in DELIVERY else self
                    return getattr(target, action)(state, payload)
                except ValueError as error:
                    raise PlatformError(str(error), 400) from error
                except (OSError, subprocess.SubprocessError) as error:
                    raise PlatformError("无法读取当前项目基线或 Git 提交", 502) from error
        if action == "tracked_validate":
            return self._validate_tracked(actor, payload)
        target = self.delivery if action in DELIVERY else self
        if action == "deploy":
            with self.store.transaction() as db:
                actor = maintenance.check_actor(db, actor)
                state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                authorize_action(state, actor, action, payload)
                run = self.delivery._find(state, payload)
                approved_before = (run.get("release") or {}).get("approval")
                approval = release_access.require_test(db, state, run, payload.get("approval") if payload.get("approval") is not None else approved_before)
                self.delivery.prepare_release(state, payload)
                if approval:
                    run["release"]["approval"] = approval["id"]
                self.store.save(db, actor.workspace, state)
        with self.store.transaction() as db:
            actor = maintenance.check_actor(db, actor, owner=action in OWNER | maintenance.ACTIONS | access.ACTIONS)
            state = self.store.load(db, actor.workspace) or seed(actor.workspace)
            employee = authorize_action(state, actor, action, payload)
            if action in {"start_workflow", "retry_workflow", "tracked_commit", "switch_development_model"}:
                project_repair.guard(db, state, state["runs"][payload["run"]], action, payload)
            if action in {"start_workflow", "retry_workflow", "tracked_commit"}:
                run = state["runs"][payload["run"]]
                rule_code.guard_delivery(db, state, run)
                if action == "tracked_commit":
                    decision_graph.require_manual_commit(db, state, actor, run)
            try:
                if action in access.ACTIONS:
                    result = access.apply(db, state, actor, action, payload)
                elif action == product_teams.REGISTER:
                    result = product_teams.register(state, actor, payload)
                elif action == product_teams.LINK:
                    result = product_teams.link(state, actor, payload)
                elif action in team_rules.ACTIONS:
                    result = product_teams.govern(db, state, actor, action, payload)
                elif action == product_teams.SAVE:
                    result = product_teams.save(db, state, actor, payload)
                elif action == "create_project":
                    result = self.create_project(state, payload)
                    product_teams.provision(state, actor, result, payload)
                elif action == manual_completion.COMPLETE:
                    run = self.tracked.find(state, payload.get("run"))
                    with self.tracked.validation_slot(actor.workspace, run["key"]) as slot:
                        if slot is None:
                            raise PlatformError("此交付正在测试，请在回执归档后再确认", 409)
                        result = manual_completion.complete(db, state, run, actor, payload)
                elif action == alert_delivery.ACK:
                    result = alert_delivery.acknowledge(db, state, actor, payload)
                elif action == service_map.REVIEW:
                    result = service_map.review(db, state, actor, payload)
                elif action == service_catalog.REVIEW:
                    result = service_catalog.review(self, state, actor, payload)
                elif action in model_approvals.ACTIONS:
                    run = self.tracked.find(state, payload.get("run"), current=action == model_approvals.REQUEST)
                    if action == model_approvals.REQUEST:
                        configuration = self.development.configure(actor.workspace, run, payload, preview=True)
                        record = model_approvals.request(db, state, run, actor, configuration, self.tracked)
                    else:
                        record = model_approvals.decide(db, state, run, actor, action, payload, self.models)
                    result = model_approvals.public(db, state, run, record, self.models)
                elif action == "set_test_approval_policy":
                    result = release_access.set_test_policy(state, actor, payload)
                elif action in managed_baselines.OPERATIONS:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    result = self.managed_baselines.apply(db, state, run, actor, action, payload)
                elif action in quality_gates.ACTIONS:
                    run = self.tracked.find(state, payload.get("run"))
                    result = (quality_gates.review(db, state, run, actor, payload) if action == quality_gates.REVIEW
                              else self.dispatch.retry_quality(db, state, run, actor, payload))
                elif action in quality_gate_skills.ACTIONS:
                    result = quality_gate_skills.apply(db, state, actor, action, payload, self)
                elif action in {"request_test_approval", "approve_test_approval", "reject_test_approval"}:
                    run = entity(state["runs"], payload.get("run"), "交付")
                    if action == "request_test_approval":
                        result = release_access.request_test(state, run, actor, db=db)
                    else:
                        result = release_access.decide_test(state, run, payload, actor, db=db,
                                                            approve=action == "approve_test_approval")
                elif action in {"deploy", "retry_release"}:
                    run = self.delivery._find(state, payload)
                    saved = (run.get("release") or {}).get("approval")
                    approval = release_access.require_test(db, state, run, payload.get("approval") if payload.get("approval") is not None else saved)
                    if approval and run.get("release"):
                        run["release"]["approval"] = approval["id"]
                    result = getattr(self.delivery, action)(state, payload)
                elif action in maintenance.ACTIONS:
                    result = maintenance.apply(self.store, db, state, actor, action, payload)
                elif action == delivery_trace.FEEDBACK:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    result = delivery_trace.feedback(state, run, actor, payload)
                elif action == delivery_friction.REVIEW:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    result = delivery_friction.review(state, run, actor, payload)
                    improvement_events.note_friction(state, run, result)
                    template_improvements.reconcile(state, access.project_for_run(state, run))
                elif action == pr_review_automation.SET_POLICY:
                    result = pr_review_automation.set_policy(state, payload)
                elif action == conversation_events.SET_POLICY:
                    result = conversation_events.set_policy(state, actor, payload, self.conversation_sources)
                    self._reconcile_conversation_improvements(state, payload["project"])
                elif action == conversation_events.SET_SEMANTIC_POLICY:
                    result = conversation_events.set_semantic_policy(state, actor, payload, self.conversation_sources)
                    self._reconcile_conversation_improvements(state, payload["project"])
                elif action == github_subscriptions.SET:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    result = self.github_subscriptions.set(db, state, run, actor, payload)
                elif action in issue_workflow.ACTIONS:
                    result = self.issue_workflow.apply(db, state, actor, action, payload)
                elif action == pr_review_automation.RETRY:
                    run = self.tracked.find(state, payload.get("run"))
                    result = pr_review_automation.retry(state, run, payload)
                elif action in recovery_improvements.ACTIONS:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    result = recovery_improvements.apply(state, run, actor, action, payload)
                elif action in improvement_events.ACTIONS:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    conversation_events.reconcile(state, run, self.conversation_sources)
                    result = improvement_events.decide(state, run, actor, action, payload)
                elif action in template_improvements.ACTIONS:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    self._reconcile_conversation_improvements(state, access.project_for_run(state, run))
                    result = template_improvements.apply(state, run, actor, action, payload)
                elif action in delivery_knowledge.ACTIONS:
                    run = self.tracked.find(state, payload.get("run"), current=False)
                    result = delivery_knowledge.apply(state, run, actor, action, payload, self.tracked)
                    if action in {delivery_knowledge.PROPOSE, delivery_knowledge.APPROVE}:
                        improvement_events.note_knowledge(state, run, result)
                elif action == "confirm":
                    document_review.guard_confirmation(db, state, actor, payload)
                    result = self.confirm(state, payload)
                elif action == "start_delivery":
                    req = entity(state["requirements"], payload.get("requirement"), "需求")
                    rules = product_teams.design_rules(db, state, actor, req, req.get("active"))
                    plan = (requirement_design._sheet(state, req["id"], req.get("active")) or {}).get("plan") or {}
                    if plan.get("rulings", []) != rule_conflicts.required(rules):
                        raise PlatformError("裁决依据不一致，请先按最新业务规则核对设计并审批")
                    result = (self.delivery.start_delivery(state, payload) if req["sample"]
                              else self._start_tracked_delivery(state, req, payload))
                    if not assistance_memory.authorized(db, state, result):
                        raise PlatformError("研判依据授权已变化，请重新复核。", 403)
                    link = state.get("document_links", {}).get(f"{req['id']}/{result['version']}")
                    if link:
                        result["document_origin"] = {k: link[k] for k in ("document", "version", "digest")}
                elif action in requirement_design.CHANGE_ACTIONS:
                    rules = []
                    if action != requirement_design.REVIEW:
                        req, version, _ = requirement_design._context(state, actor, payload)
                        rules = product_teams.design_rules(db, state, actor, req, version["number"])
                    result = requirement_design.change(db, state, actor, action, payload, rules=rules)
                elif action in {"prepare_handoff", "accept_handoff"}:
                    run = self.tracked.find(state, payload.get("run"), current=action == "prepare_handoff")
                    result = getattr(handoff, action)(state, run, payload, actor)
                elif action == "switch_development_model":
                    run = self.tracked.find(state, payload.get("run"))
                    result = workflow.switch_model(db, state, run, actor, payload, self.development)
                elif action in {"start_workflow", "retry_workflow"}:
                    run = self.tracked.find(state, payload.get("run"))
                    if action == "start_workflow" and not run.get("workflow"):
                        with self.tracked.validation_slot(actor.workspace, run["key"]) as slot:
                            if slot is None:
                                raise PlatformError("此交付已有测试在运行，请在完成后启用岗位接力")
                    if action == "start_workflow":
                        if run.get("workflow"):
                            result = workflow.public(run["workflow"])
                        else:
                            result = self._start_workflow(db, state, actor, run, payload)
                    else:
                        options = None
                        flow = run.get("workflow", {})
                        workflow.require_initiator(db, state, run)
                        if "staged_services" in payload or "canary_enabled" in payload:
                            raise PlatformError("测试服务发布方式已冻结，不能在重试时修改", 409)
                        if "reuse_previous" in payload or ((run.get("iteration_plan") or {}).get("reuse")
                                and any(k in payload for k in ("development_model", "source_paths", "model_approval"))):
                            raise PlatformError("版本迁移重试须沿用本轮已冻结的模型、文件授权和复用计划", 409)
                        quality_gates.require_retry(db, state, run)
                        if native_recovery.invalidated(flow):
                            raise PlatformError(workflow.RECOVERY_AUTHORIZATION_CHANGED, 403)
                        if native_recovery.attention(flow) and (set(payload) - {"run", "guidance_sha256"}
                                or ("guidance_sha256" in payload and not isinstance(payload["guidance_sha256"], str))):
                            raise PlatformError("接管只能按本轮原授权和固定交付证据重新排队", 409)
                        if "guidance_sha256" in payload and not native_recovery.attention(flow):
                            raise PlatformError("当前岗位没有待确认的接管指引", 409)
                        if "publish_pull_requests" in payload:
                            raise PlatformError("远程 PR 授权须在首次启动交付时冻结", 409)
                        if (flow.get("development") or {}).get("remote_pr"):
                            if not workflow.remote_authorized(db, state, run):
                                raise PlatformError("远程交付的冻结授权已失效，请用新需求版本重新授权", 403)
                            if any(field in payload for field in ("development_model", "source_paths", "model_approval")):
                                raise PlatformError("远程交付重试必须沿用已冻结的配置", 409)
                        if (repairs := flow.get("repairs")) and not workflow._repair_authorized(db, state, run, repairs[-1]):
                            raise PlatformError("联调修复的冻结授权已失效", 403)
                        failed = next((step for step in flow.get("stages", []) if step["status"] == "failed"), None)
                        if failed and not workflow.checkpoint_authorized(db, state, run, failed):
                            raise PlatformError("原开发授权已变化，不能从旧检查点继续", 403)
                        if failed and native_recovery.attention(flow):
                            self.dispatch.require_recovery_scope(db, state, run, failed)
                        if payload.get("development_model") or payload.get("source_paths") or payload.get("model_approval"):
                            if not any(step["id"] == "development" and step["status"] == "failed"
                                       for step in flow.get("stages", [])):
                                raise PlatformError("开发阶段阻塞时可重新授权开发模型")
                            decision_graph.require_reviews(db, state, actor, run)
                            options = self._development_options(db, state, run, payload, actor)
                        if not options:
                            stage = next((step for step in flow.get("stages", []) if step["status"] == "failed"), None)
                            current = flow.get("development")
                            if stage and stage["id"] == "development" and current:
                                model_approvals.require(db, state, run, current, self.models)
                        use_feedback = payload.get("use_precheck_feedback", False)
                        authority = skill = None
                        if use_feedback is True:
                            project, repos = access.project_for_run(state, run), access.repositories(run)
                            access.require(state, actor, project, repos=repos, write_repos=repos, environment="test")
                            authority = access.subject(db, state, actor, project)
                            if project in state.get("precheck_skills", {}) or self.development.precheck_strategies:
                                skill = precheck_skills.snapshot(state, project, self.development.precheck_manifest)
                        result = workflow.retry(run, state, actor, options, use_precheck_feedback=use_feedback,
                                                precheck_request=payload.get("precheck_request"), precheck_authority=authority,
                                                precheck_skill=skill, guidance_sha256=payload.get("guidance_sha256"))
                elif action == "configure_employees":
                    result = workflow.configure_employees(state, actor)
                elif action == "deploy_test":
                    run = self.tracked.find(state, payload.get("run"))
                    result = self.test_deployments.queue(state, run, actor, db=db, approval_id=payload.get("approval"))
                    run.get("workflow", {}).pop("test_deployment_error", None)
                elif action in {"template_override", "publish_template", "resolve_template", "set_template_reference"}:
                    handler = {"template_override": templates.override, "publish_template": templates.publish,
                               "resolve_template": templates.resolve, "set_template_reference": templates.reference}[action]
                    updated = handler(state, actor, payload)
                    projects = state.get("template_improvements", {}) if action == "publish_template" else [updated["project"]]
                    for project in projects:
                        template_improvements.reconcile(state, project)
                    result = access.template_view(access.public(state, actor)["effective"],
                                                  template_improvements.scoped_view(state, actor, updated))
                elif action in {"replay_release_skill", "activate_release_skill", "rollback_release_skill", "set_release_skill_policy"}:
                    handler = {
                        "replay_release_skill": release_skills.replay,
                        "activate_release_skill": release_skills.activate,
                        "rollback_release_skill": release_skills.rollback,
                        "set_release_skill_policy": release_skills.set_policy,
                    }[action]
                    result = handler(state, actor, payload)
                elif action in {"approve_repair_skill", "rollback_repair_skill"}:
                    handler = repair_skills.approve if action == "approve_repair_skill" else repair_skills.rollback
                    result = handler(state, actor, payload)
                elif action == "approve_precheck_skill":
                    from . import precheck_experiment

                    result = precheck_skills.approve(db, state, actor, payload, self.development.precheck_manifest,
                        validate_source=lambda view, owner, source: precheck_experiment.check_source(self, view, owner, source))
                elif action == "rollback_precheck_skill":
                    result = precheck_skills.rollback(db, state, actor, payload, self.development.precheck_manifest)
                elif action == precheck_exploration.REQUEST:
                    result = precheck_exploration.request(self, db, state, actor, payload)
                elif action == "set_repair_exploration_policy":
                    result = repair_exploration.set_policy(db, state, actor, payload)
                elif action == "request_known_skill_regression":
                    result = repair_exploration.request_known_regression(db, state, actor, payload)
                elif action in {"request_preproduction", "approve_preproduction", "reject_preproduction"}:
                    run = self.tracked.find(state, payload.get("run"), current=action != "reject_preproduction")
                    if action == "request_preproduction":
                        record = self.preproduction.request(state, run, actor, db=db)
                    else:
                        record = self.preproduction.decide(
                            state, run, payload, actor, db=db, approve=action == "approve_preproduction")
                    result = promotions.public_release(record)
                elif action == "apply_requirement_intake":
                    result = self.apply_requirement_intake(state, actor, payload)
                else:
                    result = getattr(target, action)(state, payload)
                if employee and action in {"run_model", "handoff", "validate", "retry_release"}:
                    event = {"action": action, "employee": employee, "requested_by": actor.identity, "at": now()}
                    events = result.setdefault("execution_events", [])
                    if not any(item["action"] == action for item in events):
                        events.append(event)
                if action == "validate" and result["status"] == "validated" and not state["evolution"]:
                    self.explore(state, {"run": result["key"], "employee": employee["name"]})
            except PermissionError as error:
                raise PlatformError(str(error), 403) from error
            except (subprocess.SubprocessError, URLError, OSError) as error:
                raise PlatformError("执行器或外部连接暂时无法完成操作", 502) from error
            except ValueError as error:
                raise PlatformError(str(error), 400) from error
            self.store.save(db, actor.workspace, state)
            if isinstance(result, dict) and result.get("key") in state["runs"] and result.get("requirement"):
                result = access.visible_run(state, actor, result)
                result = {key: value for key, value in result.items()
                          if key not in {manual_completion.RECORDS, business_gates.POLICY, business_gates.RECEIPTS,
                                         quality_gates.RECEIPTS, "quality_policy", "release_policy", "release_history", "iteration_plan"}}
                if result.get("workflow"):
                    result = {**result, "workflow": workflow.public(result["workflow"])}
        if action in {"start_workflow", "retry_workflow", "tracked_commit", "configure_employees",
                      "set_access_grant", quality_gates.RETRY}:
            self.dispatch.notify_work()
        return result

    def _start_tracked_delivery(self, state, req, payload):
        number = payload.get("version")
        key = f"{req['id'].lower()}-v{number}"
        if type(number) is int and number == req["active"] and key in state["runs"]:
            run = state["runs"][key]
            if "design_sha256" in payload and payload["design_sha256"] != (run.get("requirement_design") or {}).get("sha256"):
                raise PlatformError("已有交付使用另一份固定设计", 409)
            return run
        design = requirement_design.for_delivery(state, req, payload)
        if req.get("active") is not None:
            selected = ([task["repo"] for task in design["tasks"]] if design is not None
                        else access.project_repositories(state["projects"][req["project"]]))
            business_gates.require_approval(state, req, selected, design)
        if design is None:
            run = self.tracked.start(state, req, payload)
        else:
            baselines = {task["repo"]: task["baseline"] for task in design["tasks"]}
            if "baselines" in payload and payload["baselines"] != baselines:
                raise PlatformError("交付基线必须沿用已批准设计", 409)
            run = self.tracked.start(state, req, {**payload, "baselines": baselines}, repositories=list(baselines))
            run["requirement_design"] = design
            release_evidence.freeze(state, run)
            iteration.freeze(state, run)
        business_gates.freeze(state, run)
        decision_graph.freeze(self.tracked, state, req, run)
        scan = state.get(acceptance_reviews.LEDGER, {}).get(f"{req['id']}/{number}", {}).get("scan")
        if scan:
            bases = {task["repo"]:task["base"] for task in run["tasks"]}
            if any(e["kind"] == "code" and bases.get(e["repo"]) != e["commit"]
                   for item in scan["items"] for e in item["evidence"]):
                raise PlatformError("代码研判引用的 Git 基线已变化，请重新核对。")
        quality_gates.freeze(state, run)
        return run

    def _start_workflow(self, db, state, actor, run, payload):
        """Shared startup gates after owner, project, validation lock and delegation checks."""
        decision_graph.require_reviews(db, state, actor, run)
        options = self._development_options(db, state, run, payload, actor)
        iteration.authorize(state, run, options, payload.get("reuse_previous", False))
        staged = payload.get("staged_services", False)
        canary_enabled = payload.get("canary_enabled", False)
        service_rollout.freeze(self.tracked, actor.workspace, run, options, staged,
                               canary_enabled=canary_enabled)
        project = state["requirements"][run["requirement"]]["project"]
        self._reconcile_conversation_improvements(state, project)
        frozen = template_improvements.freeze(state, project)
        templates.require_preview(frozen, payload)
        if frozen["nodes"]["test_deploy_policy"].get("suspended") and payload.get("deploy_to_test") in (True, "true"):
            raise PlatformError("测试部署改进待复核，可完成联调后手动申请测试部署", 409)
        automatic = templates.deployment_default(
            frozen, False if payload.get("deploy_to_test") is None else payload["deploy_to_test"], eligible=bool(options and options.get("integration")),
            versioned="template_version" in payload and "template_project_revision" in payload,
        )
        if automatic and project_repair.linked(state, run):
            raise PlatformError("协同任务须先完成两项目联调复验，请取消自动部署", 409)
        result = workflow.start(run, state, actor, options, test_deploy=automatic, template=frozen,
                                repair_authority=access.subject(db, state, actor, project))
        if staged:
            run["workflow"]["staged_services"] = result["staged_services"] = True
        if canary_enabled:
            run["workflow"]["canary_enabled"] = result["canary_enabled"] = True
        return result

    def _development_options(self, db, state, run, payload, actor):
        publish = payload.get("publish_pull_requests", False)
        if type(publish) is not bool:
            raise PlatformError("请选择是否发布远程 PR", 400)
        design = run.get("requirement_design")
        if design and len(run["tasks"]) > 1:
            frozen = {task["repo"]: set(task["requires"]) for task in design["tasks"]}
            supplied = payload.get("dependencies", "")
            if supplied != "" and {repo: set(needs) for repo, needs in repository_order(frozen, supplied).items()} != frozen:
                raise PlatformError("仓库依赖必须沿用交付冻结的设计", 409)
            payload = {**payload, "dependencies": requirement_design.dependency_text(design)}
        configuration = self.development.configure(state["workspace"], run, payload)
        policy = run.get(business_gates.POLICY, {})
        linked = project_repair.linked(state, run)
        if linked and not configuration:
            raise PlatformError("协同修复须配置本机 Qwen 和本项目开发文件", 409)
        if configuration and (linked or policy.get("plan", {}).get("review_sha256")):
            model = configuration["model"]
            if (model.get("id") != QWEN_ID or model.get("destination") != "local"
                    or model.get("transport") != "managed-qwen" or model.get("model") != QWEN_MODEL):
                raise PlatformError("已复核的业务用例仅支持受管本机 Qwen 自动开发和返修。", 403)
        if publish:
            if not configuration:
                raise PlatformError("远程 PR 需要已冻结的自动开发配置", 409)
            maintenance.refresh_actor(db, actor, registered=True)
            configuration["remote_pr"] = remote_pr.plan(self.tracked, state["workspace"], run["tasks"])
        if configuration:
            if payload.get("model_approval") is not None:
                configuration["model_approval"] = text(payload, "model_approval", 80)
            approval = model_approvals.require(db, state, run, configuration, self.models)
            if approval is None and configuration.get("model_approval"):
                raise PlatformError("本机模型无需外部审批，请清除该审批编号", 400)
        return configuration

    def tracked_commit(self, state, payload):
        run = self.tracked.find(state, payload.get("run"))
        if run.get("workflow", {}).get("development"):
            raise PlatformError("此交付的 Git 候选提交由开发岗自动登记")
        result = self.tracked.record(state, payload)
        template_improvements.reconcile(state, access.project_for_run(state, run))
        return result

    def _validate_tracked(self, actor, payload):
        with self.store.transaction(write=False) as db:
            actor = maintenance.check_actor(db, actor)
            state = self.store.load(db, actor.workspace) or seed(actor.workspace)
            authorize_action(state, actor, "tracked_validate", payload)
            snapshot = self.tracked.find(state, payload.get("run"))
            self._guard_manual_validation(snapshot)
        with self.tracked.validation_slot(actor.workspace, snapshot["key"]) as slot:
            if slot is None:
                raise PlatformError("此交付已有测试在运行")
            with self.store.transaction() as db:
                actor = maintenance.check_actor(db, actor)
                state = self.store.load(db, actor.workspace)
                authorize_action(state, actor, "tracked_validate", payload)
                snapshot = self.tracked.find(state, payload.get("run"))
                self._guard_manual_validation(snapshot)
            try:
                def still_authorized():
                    with self.store.transaction(write=False) as db:
                        current_actor = maintenance.check_actor(db, actor)
                        state = self.store.load(db, actor.workspace)
                        authorize_action(state, current_actor, "tracked_validate", payload)
                    return True

                results = self.tracked.verify(actor.workspace, snapshot, lock_fds=slot, is_current=still_authorized)
            except (OSError, subprocess.SubprocessError) as error:
                raise PlatformError("真实项目测试无法完成", 502) from error
            with self.store.transaction() as db:
                actor = maintenance.check_actor(db, actor)
                state = self.store.load(db, actor.workspace)
                authorize_action(state, actor, "tracked_validate", payload)
                current = self.tracked.find(state, payload.get("run"))
                self._guard_manual_validation(current)
                if snapshot.get("evidence_revision", 0) != current.get("evidence_revision", 0):
                    raise PlatformError("运行测试时交付提交已变化，请重新验收")
                answer = self.tracked.finish(state, current, results)
                delivery_trace.check(state, current, actor, "test", answer["status"] == "tracked_verified", repositories=results)
                self.store.save(db, actor.workspace, state)
                return {key: value for key, value in answer.items() if key != manual_completion.RECORDS}

    @staticmethod
    def _guard_manual_validation(run):
        if business_gates.POLICY in run:
            raise PlatformError("业务验收须通过研发和测试双岗核对，请启动岗位接力", 409)
        if run.get("release_policy"):
            raise PlatformError("跨仓契约和场景须通过研发与测试双岗核对，请启动岗位接力", 409)
        if run.get("quality_policy"):
            raise PlatformError("当前交付须通过原生测试和安全质量门禁", 409)
        if run.get("workflow"):
            raise PlatformError("此交付已启用岗位接力，由测试岗位负责验收")

    def _sync_git_repository(self, actor, payload):
        if set(payload) != {"repo"}:
            raise PlatformError("同步只接受已登记的 Git 仓库别名", 400)
        try:
            repo = segment(payload["repo"])
        except ValueError as error:
            raise PlatformError(str(error), 400) from error
        with self.store.transaction(write=False) as db:
            actor = maintenance.check_actor(db, actor, owner=True)
            revision = maintenance.authorization_revision(db, actor.workspace, actor.identity)
        try:
            with self.tracked.sync_remote(actor.workspace, repo) as (binding, commit):
                with self.store.transaction() as db:
                    actor = maintenance.check_actor(db, actor, owner=True)
                    if maintenance.authorization_revision(db, actor.workspace, actor.identity) != revision:
                        raise PlatformError("同步期间操作权限已变化，请重新发起", 403)
                    state = self.store.load(db, actor.workspace) or seed(actor.workspace)
                    previous = remote_git.publish(binding.path, commit)
                    result = {"repo": repo, **binding.remote.source(), "commit": commit, "previous": previous}
                    activity(state, "远程 Git 仓库已同步", f"{repo} · {binding.remote.branch} · {commit[:12]}", repo, actor=actor)
                    self.store.save(db, actor.workspace, state)
                    return result
        except (OSError, subprocess.SubprocessError) as error:
            raise PlatformError("无法登记远程 Git 基线，请重试同步", 502) from error

    def preview_project(self, state, payload):
        product_teams.selected(state, payload)
        name = text(payload, "name", 100)
        mode = payload.get("mode")
        if mode not in ("new", "existing"):
            raise PlatformError("请选择从模板创建或接入已有业务", 400)
        raw_names = text(payload, "repos", 600).replace("，", ",").split(",")
        names = [segment(part.strip()) for part in raw_names]
        if len(names) > 8 or len(set(names)) != len(names):
            raise PlatformError("每个项目最少一个仓库，最多八个不同仓库", 400)
        workspace = state["workspace"]
        entries = []
        for repo in names:
            entry = {"name": repo, "branch": "main", "baseline": None, "gaps": []}
            if mode == "new":
                entry["gaps"] = ["保存后初始化 Git 基线", "部署环境待配置"]
            elif repo in self.tracked.names(workspace):
                binding = self.tracked._repository(workspace, repo)
                entry["baseline"] = self.tracked._head(binding)
                if binding.remote:
                    entry.update(branch=binding.remote.branch, git_source=binding.remote.source())
                else:
                    entry["branch"] = self.tracked._git(binding, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
                entry["gaps"] = ["历史需求及部署回执待归档"]
            elif (workspace, repo) in self.tracked.repos:
                remote = self.tracked.repos[(workspace, repo)].remote
                entry.update(branch=remote.branch, git_source=remote.source(), gaps=["远程 Git 仓库待同步"])
            elif workspace == "store-demo" and repo in {r["name"] for r in state["projects"]["P-01"]["repos"]}:
                entry["gaps"] = ["本地案例 Git · 历史需求及部署回执待归档"]
                try:
                    entry["baseline"] = self.git.branch_commit(workspace, repo, "main")
                except (OSError, subprocess.SubprocessError):
                    entry["gaps"].append("从案例首次交付初始化仓库")
            else:
                entry["gaps"] = ["代码基线待接入", "历史需求及部署回执待归档"]
            entries.append(entry)
        template = templates.view(state, "")
        return {"name": name, "mode": mode, "repos": entries,
                "template": {"id": template["id"], "version": template["version"],
                             "nodes": list(template["nodes"].values())}}

    def create_project(self, state, payload):
        preview = self.preview_project(state, payload)
        name, mode = preview["name"], preview["mode"]
        expected = payload.get("template_version")
        if expected is not None and expected != preview["template"]["version"]:
            raise PlatformError("全局模板已更新，请重新预览")
        baseline = payload.get("baseline_commits")
        if baseline is not None and baseline != {entry["name"]: entry["baseline"] for entry in preview["repos"]}:
            raise PlatformError("仓库基线已更新，请重新预览")
        sources = payload.get("git_sources")
        if sources is not None and sources != {entry["name"]: entry.get("git_source") for entry in preview["repos"]}:
            raise PlatformError("Git 来源已更新，请重新预览", 409)
        identifier = f"P-{uuid4().hex[:8].upper()}"
        result = project(name, mode, [entry["name"] for entry in preview["repos"]], identifier)
        result["onboarding"] = preview
        for repo, entry in zip(result["repos"], preview["repos"], strict=True):
            repo["branch"] = entry["branch"]
            if mode == "new":
                managed = self.git.managed_key(identifier, repo["name"])
                repo["baseline"] = self.git.ensure(state["workspace"], managed, starter=managed_template.STARTER_FILES)
                entry["baseline"] = repo["baseline"]
                entry["gaps"].remove("保存后初始化 Git 基线")
            else:
                repo["baseline"] = entry["baseline"] or "已登记，代码基线待接入"
                if "git_source" in entry:
                    repo["git_source"] = entry["git_source"]
        state["projects"][identifier] = result
        activity(state, "项目已登记", name, identifier)
        return result

    def create_requirement(self, state, payload):
        parent = entity(state["projects"], payload.get("project"), "项目")
        title = text(payload, "title", 150)
        source, filename = document_source(payload)
        identifier = f"REQ-{uuid4().hex[:8].upper()}"
        req = {"id": identifier, "title": title, "project": parent["id"], "active": None, "sample": False,
               "revisions": [revision(1, source, filename)]}
        state["requirements"][identifier] = req
        activity(state, "需求草稿已录入", title, identifier)
        return req

    def preview_requirement_intake(self, state, actor, payload):
        if payload.keys() - {"project", "title", "source", "filename", "docx"}:
            raise PlatformError("请选择项目并提供一份需求文档", 400)
        project = entity(state["projects"], payload.get("project"), "项目")["id"]
        source, filename = document_source(payload)
        return requirement_intake.preview(state, actor, project, text(payload, "title", 150), source, filename)

    def apply_requirement_intake(self, state, actor, payload):
        if payload.keys() - {"project", "title", "source", "filename", "preview", "mode", "requirement"}:
            raise PlatformError("请使用已经核对的需求正文确认录入", 400)
        project = entity(state["projects"], payload.get("project"), "项目")["id"]
        title = text(payload, "title", 150)
        source, filename = document_source(payload)
        mode = payload.get("mode")
        match = requirement_intake.validate(state, actor, project, title, source, filename, payload.get("preview"),
                                            mode, payload.get("requirement"))
        if mode == "create":
            req = self.create_requirement(state, {"project": project, "title": title, "source": source, "filename": filename})
            return {"requirement": req["id"], "version": 1, "mode": mode}
        if mode == "reuse":
            return {"requirement": match["requirement"], "version": match["version"], "mode": mode}
        req = state["requirements"][match["requirement"]]
        current = self._revision(state, req, source, filename)
        return {"requirement": req["id"], "version": current["number"], "mode": mode}

    def _revision(self, state, req, source, filename):
        previous = req["revisions"][-1]
        if previous["status"] == "draft":
            raise PlatformError("请先确认当前草稿，再创建修订")
        if previous["source"] == source:
            raise PlatformError("修订内容与当前版本一致")
        current = revision(previous["number"] + 1, source, filename)
        current["diff"] = list(difflib.unified_diff(
            previous["source"].splitlines(), source.splitlines(), lineterm="",
            fromfile=f"v{previous['number']}", tofile=f"v{current['number']}",
        ))
        req["revisions"].append(current)
        activity(state, "需求修订待确认", f"{req['title']} · v{current['number']}", req["id"])
        return current

    def revise(self, state, payload):
        req = entity(state["requirements"], payload.get("requirement"), "需求")
        return self._revision(state, req, *document_source(payload))

    def demo_revision(self, state, payload):
        req = entity(state["requirements"], "REQ-042", "案例")
        if len(req["revisions"]) >= 2:
            if req["revisions"][1]["source"] != CASE_V2:
                raise PlatformError("已有自定义 v2，案例执行要求使用预设业务规则")
            return req["revisions"][1]
        return self._revision(state, req, CASE_V2, "门店订单部分取消.md")

    def confirm(self, state, payload):
        req = entity(state["requirements"], payload.get("requirement"), "需求")
        version = payload.get("version")
        current = req["revisions"][-1]
        if type(version) is not int or current["number"] != version:
            raise PlatformError("请选择最新的需求草稿")
        if req["active"] == version:
            return current
        if "work_type" in payload and (req.get("sample") or payload["work_type"] not in delivery_metrics.WORK_TYPES):
            raise PlatformError("请选择产品需求、技术改造或缺陷修复", 400)
        affected = [run for run in state["runs"].values()
                    if run["requirement"] == req["id"] and run["version"] < version]
        if self.test_deployments.has_pending(state, affected) or self.preproduction.has_pending(state, affected):
            raise PlatformError("当前需求版本的部署正在处理，请等待验收或回滚")
        if any(run["status"] in {"partial", "deploying"} for run in affected):
            raise PlatformError("请先恢复部分生效的发布，再切换需求版本")
        for run in affected:
            release_access.expire_test(state, run)
            if run["status"] not in {"released", "superseded"}:
                run["previous_status"] = run["status"]
                run["status"] = "superseded"
                for step in run.get("workflow", {}).get("stages", []):
                    if step.get("publication"):
                        self.tracked.discard_unpublished(state["workspace"], run, step["publication"])
                        step.pop("publication")
                workflow.archive(run)
        promotions.expire_requests(state, req["project"])
        current.update(status="confirmed", confirmed_at=now())
        if "work_type" in payload:
            current["work_type"] = payload["work_type"]
        req["active"] = version
        template_improvements.reconcile(state, req["project"])
        activity(state, "需求版本已确认", f"{req['title']} · v{version}", req["id"])
        return current

    def start_scenario(self, actor):
        existing = self.view(actor)["requirements"]["REQ-042"]["active"]
        self.apply(actor, "start_delivery", {"requirement": "REQ-042", "version": existing})
        self.apply(actor, "demo_revision", {})
        self.apply(actor, "confirm", {"requirement": "REQ-042", "version": 2})
        run = self.apply(actor, "start_delivery", {"requirement": "REQ-042", "version": 2})
        params = {"run": run["key"]}
        for action in ("run_model", "handoff", "validate", "deploy", "retry_release", "evaluate_skill"):
            self.apply(actor, action, params)
        return self.view(actor)

    def explore(self, state, payload):
        run = self.delivery._find(state, payload)
        if not all(case["passed"] for case in run["tests"]) or not run["tests"]:
            raise PlatformError("需要可复查的联调证据")
        delayed = next((case for case in run["tests"] if case["id"] == "AC-06"), None)
        if not delayed or delayed["observed"].get("timed_out") != "reconcile":
            raise PlatformError("当前证据中没有找到待核对的跨服务场景")
        employee = payload.get("employee", "测试工程师")
        if not any(name["name"] == employee for name in state["agents"]):
            raise PlatformError("当前工作空间没有这个 AI 员工", 404)
        if state["evolution"] is None:
            state["evolution"] = {
                "id": "SK-017", "title": "跨服务状态对账", "exploration": "E-017",
                "status": "candidate", "source": f"{run['id']} / v{run['version']} / AC-06",
                "finding": "下游超出等待窗口后需要人工核对三方最终状态",
                "hypothesis": "按操作标识对照预期与实际效果，可找出缺失和重复动作",
                "employee": employee,
                "project": state["requirements"][run["requirement"]]["project"],
                "evaluation": None, "active_version": "baseline", "history": [],
            }
            activity(state, "创建能力候选", "E-017 · 根据 AC-06 的对账信号创建 SK-017", run["key"])
        return state["evolution"]

    @staticmethod
    def _skill(state):
        if state["evolution"] is None:
            raise PlatformError("没有可操作的能力候选")
        return state["evolution"]

    def evaluate_skill(self, state, payload):
        skill = self._skill(state)
        if skill["evaluation"] is not None:
            return skill
        result = evaluate_skill()
        skill.update(evaluation=result, status="review" if result["eligible"] else "rejected")
        skill["history"].append({"at": now(), "event": "独立评测已执行"})
        activity(state, "能力对照评测完成", f"候选通过 {result['candidate_passed']} 项", skill["id"])
        if result["eligible"] and self._auto_promote(state, skill["project"]):
            return self.promote_skill(state, {})
        return skill

    def promote_skill(self, state, payload):
        skill = self._skill(state)
        if skill["status"] == "active":
            return skill
        if not skill["evaluation"] or not skill["evaluation"]["eligible"]:
            raise PlatformError("能力候选需要通过独立评测后才能启用")
        skill.update(status="active", active_version="v1")
        skill["history"].append({"at": now(), "event": "启用 v1"})
        activity(state, "能力 v1 已启用", skill["title"], skill["id"])
        return skill

    def rollback_skill(self, state, payload):
        skill = self._skill(state)
        if skill["status"] == "rolled_back":
            return skill
        if skill["status"] != "active":
            raise PlatformError("只有启用中的能力可以回退")
        skill.update(status="rolled_back", active_version="baseline")
        skill["history"].append({"at": now(), "event": "回退至基线"})
        activity(state, "能力已回退", skill["title"], skill["id"])
        return skill

    def run_skill(self, state, payload):
        skill = self._skill(state)
        run = self.delivery._find(state, payload)
        if state["requirements"][run["requirement"]]["project"] != skill["project"]:
            raise PlatformError("当前能力尚未授权到这个项目", 403)
        version = skill["active_version"]
        expected = {"cancel-1024": ["stock", "coupon"]}
        messages = [("cancel-1024", "stock")]
        findings = reconcile(expected, messages) if version == "v1" else []
        result = {"version": version, "findings": findings, "run": run["key"],
                  "mode": "自动对账" if version == "v1" else "人工基线", "at": now()}
        skill["last_run"] = result
        activity(state, "运行对账样例", f"{result['mode']} · {len(findings)} 个差异", skill["id"])
        return result

    @staticmethod
    def _auto_promote(state, project):
        return state.get("skill_policies", {}).get(project, state["auto_promote"])

    def set_policy(self, state, payload):
        enabled = payload.get("auto_promote")
        if type(enabled) is not bool:
            raise PlatformError("启用策略须为布尔值", 400)
        project_id = payload.get("project")
        if project_id is None:
            state["auto_promote"] = enabled
        else:
            entity(state["projects"], project_id, "项目")
            state.setdefault("skill_policies", {})[project_id] = enabled
        activity(state, "评测启用策略已更新", "自动启用" if enabled else "人工审批", project_id or "")
        return {"auto_promote": enabled, "project": project_id}

    def model_probe(self, state, payload):
        model = entity(self.models, payload.get("model"), "模型")
        return {"model": model["id"], "response": probe_model(model, state["workspace"])}
