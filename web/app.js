import {templateImprovementCard, templateImprovementDialog, updateTemplateImprovementValue} from "./template-improvements.js";
import {caseDelivery, caseRelease, caseReleaseControls, caseTask} from "./case-delivery.js";
import {conversationOutcomeDialog, conversationSourcesCard, conversationTurnsCard, improvementCard, improvementDialog, nativeRecoveryDialog,
  prReviewPolicyCard, prReviewPolicyDialog, qualityGateCard, qualityGateReviewDialog, qualityGateSkillActions,
  qualityGateSkillCard, qualityGateSkillDialog, qualityGateSkillSource, subscriptionMonitorCard, templateFollowupReviewDialog} from "./improvement-events.js";
import {caseRequirement, requirementImpact, requirementSource} from "./case-requirement.js";
import {knowledgeEvolutionCard, knowledgeEvolutionDialog, knowledgeEvolutionIndex, knowledgeReferences} from "./knowledge-evolution.js";
import {caseKnowledge, knowledgeScope, knowledgeQueryString} from "./case-knowledge.js";
import {loginCard, maintenanceCard, handleMaintenanceDialog, showMaintenanceToken} from "./maintenance.js";
import {canExportRecovery, fetchRecoveryPackage, projectRecoveryCard, recoveryProof, recoveryPrompt, recoverySettings} from "./recovery.js";
import {frozenRequirementDesign, githubIssueActions, githubIssueDialog, githubIssueEvidence, githubIssuesBoard,
  projectDeliverySetup, requirementDesignDependencies, requirementDesignMessages,
  filterDesign, requirementDesignPanel} from "./requirement-design.js";
import {accessDialog, approvedTestRelease, grantPayload, managedBaselineActions, managedBaselineCard, managedBaselineDialog,
  managedBaselineFollowers, projectAccessCard,
  repositoryWritePermission, runPermission, testApprovalCard, testApprovalRequest, updateRepositoryAccess} from "./access.js";
import {projectFailure} from "./project-repair.js";
import {mountTeam, productField, reviewNotices, teamContext, teamDialog, teamPage, teamRoute} from "./teams.js";
import {renderWorkbench, workbenchRoute} from "./workbench.js";
import {renderMetrics, readSelection, metricsRoute, workTypes, conversationStats} from "./delivery-metrics.js";
import {workspaceShell, icon, contextProject, openNavigator, bindSections} from "./workspace.js";
import {spacePage, spaceContext, spaceLink, mountSpace, productTrail} from "./product-space.js";
import {openReview,requiresCases,reviewPanel,transactionPaths,transactionPlan,transactionSpec,springPlan} from "./acceptance-review.js";
import {assistanceCard,assistanceLink,assistanceSummary,needsAssistance,openAnswer} from "./assistance.js";
import {businessFailure,filterScenarios,gateBadge,gatePanel,gateSummary,holdsCompletion} from "./business-gate.js";
import {renderJourney, bindJourney} from "./journey.js";
import {searchable, filterList, deliverySections} from "./navigation.js";
import {catalogPanel, mergeDependencies} from "./service-catalog.js";
import {bindServiceMap, serviceMapPanel} from "./service-map.js";
import {crossRetestPanel, retestActions} from "./cross-retest.js";
import {completionCard, completionDialog, completionLabel, rehearsalOptions, rehearsalPanel} from "./manual-completion.js";
import {activeRelease, bindCanaryOption, bindContractFilters, bindReuseOption, deploymentState, liveGroup, releaseEvidenceCard, releaseVerdict,
  reuseOption, serviceRollout, stagedPolicy, stagedServicesOption} from "./release-evidence.js";

import {bindDocumentCheck, documentCheckPanel, documentCheckPayload, documentOrigin} from "./document-origin.js";
import {mountOfflineDocument, bindDrafts, purgeDrafts} from "./doc-offline.js";
import {mountDocuments, streamingDocument, resetDocuments, canLeaveDocuments, refreshDocumentLibrary} from "./documents.js";

const views = {
  home: ["交付工作台", "⌂", "按需求版本查看研发任务、模型接力和发布状态。"],
  teams: ["产品团队", "◎", "按业务线产品管理岗位、项目与标准交付物。"],
  projects: ["项目管理", "▱", "创建业务项目，管理仓库基线和工单。"],
  requirements: ["需求中心", "▤", "录入需求文档，确认规则版本并追踪变更。"],
  documents: ["文档中心", "▥", "编写项目文档，按需求版本追溯。"],
  delivery: ["交付中心", "◇", "关联 Git 提交、核对联调结果，并确认外部流水线上线。"],
  metrics: ["交付效能", "▥", "按需求版本查看验收、返工与耗时。"],
  knowledge: ["业务知识", "⌕", "按项目和版本查找业务规则、代码证据与验收结果。"],
  employees: ["AI 员工", "♙", "查看岗位、工作原则、任务责任和能力履历。"],
  capability: ["能力中心", "✧", "验证新的 Skill，管理启用策略和项目模板。"],
  settings: ["平台设置", "⚙", "维护工作空间、人员、权限和模型接入。"],
};

const labels = {
  ready: ["准备联调", "info"], paused: ["等待接棒", "warning"],
  ready_for_tests: ["待验证", "info"], validated: ["联调通过", "success"],
  validation_failed: ["验证失败", "danger"], partial: ["部分部署", "warning"],
  released: ["发布已验证", "success"], superseded: ["历史版本", ""],
  draft: ["待确认", "warning"], confirmed: ["已确认", "success"],
  installed: ["已写入制品", "success"], failed: ["失败", "danger"],
  verified: ["已验证", "success"], candidate: ["候选待评测", "info"],
  review: ["评测通过 · 待启用", "warning"], active: ["已启用", "success"],
  rolled_back: ["已回退", ""], rejected: ["评测未通过", "danger"],
  tracked_started: ["等待 Git 提交", "info"], tracked_ready: ["待运行本地测试", "info"],
  tracked_verified: ["真实工程验收通过", "success"], tracked_failed: ["真实工程验收失败", "danger"],
  scope_limited: ["仅仓库证据可见", ""],
  handoff_pending: ["待接手", "info"], handoff_accepted: ["已接手", "success"], handoff_stale: ["证据已更新", "warning"],
  flow_active: ["进行中", "info"], flow_completed: ["已完成", "success"],
  flow_waiting_assistance:["等待负责人答复","warning"], flow_revision_required:["需修订需求","warning"],
  flow_assistance_stale:["求助已失效","danger"],
  flow_blocked: ["已阻塞", "danger"], flow_queued: ["待前序完成", ""],
  flow_waiting_employee: ["等待同岗位员工", "warning"], flow_waiting_evidence: ["已接单 · 等待 Git 提交", "warning"],
  flow_waiting_ci: ["等待远程 CI", "warning"], flow_waiting_executor: ["等待运行锁释放", "warning"],
  flow_testing: ["正在测试", "info"], flow_integrating: ["正在联调", "info"], flow_publishing: ["正在登记候选", "info"], flow_developing: ["模型开发中", "info"], flow_failed: ["执行失败", "danger"],
  flow_waiting_retry: ["等待重试", "warning"], flow_superseded: ["历史轮次", ""],
  dispatch_client_online: ["在线", "success"], dispatch_client_working: ["执行中", "info"], dispatch_client_offline: ["离线", "danger"],
  dispatch_client_paused: ["暂停接单", "warning"], dispatch_client_draining: ["处理完当前任务后暂停", "warning"],
  github_subscription_active: ["订阅中", "success"], github_subscription_retrying: ["等待重试", "warning"],
  github_subscription_stopped: ["已停止", ""],
  template_conflict: ["冲突待处理", "warning"],
  test_deploy_queued: ["等待部署", "info"], test_deploy_installing: ["安装制品中", "info"],
  test_deploy_accepting: ["测试环境验收中", "info"], test_deploy_rolling_back: ["自动回滚中", "warning"],
  test_deploy_passed: ["测试环境验收通过", "success"], test_deploy_rolled_back: ["部署失败 · 已回滚", "warning"],
  test_deploy_failed: ["部署失败", "danger"], test_deploy_rollback_failed: ["回滚失败", "danger"],
  preproduction_awaiting_approval: ["待审批", "warning"], preproduction_rejected: ["已驳回", "danger"],
  preproduction_obsolete: ["申请已失效", "warning"], preproduction_accepting: ["预发布验收中", "info"],
  preproduction_passed: ["预发布验收通过", "success"],
  model_approval_awaiting_approval: ["待审批", "warning"], model_approval_approved: ["已批准", "success"],
  model_approval_rejected: ["已驳回", "danger"], model_approval_revoked: ["已撤销", ""],
  model_approval_unavailable: ["授权已失效", "warning"],
  repair_queued: ["已交回开发岗", "warning"], repair_developing: ["本机模型修复中", "info"],
  repair_rechecking: ["重新联调中", "info"], repair_passed: ["修复已验收", "success"],
  repair_failed: ["修复未通过", "danger"], repair_paused: ["修复已暂停", "warning"],
  repair_superseded: ["修复已归档", ""],repair_local_verified: ["本项目复验通过", "info"],
  baseline: ["基线", ""], pending: ["待处理", ""], deploying: ["部署计划已保存", "info"],
  inactive: ["历史版本", ""], obsolete: ["已失效", ""],
};
const releaseDecisions = {
  manual_review: "人工核对", retain_restored: "保持恢复版本并排查", restore_healthy: "优先恢复可用版本", verified: "验收通过",
};
const releaseEnvironments = {test: "测试环境", preproduction: "预发布环境"};
const repairStages = {review: "研发联调", test: "测试联调"};
const repairStrategies = {
  receipt_feedback: "按联调回执定位", assertion_first: "优先定位首个失败断言",
  diagnostic_patch: "按报错修复指定片段", expected_field: "按期望值修复字段校验",
  scoped_expression: "按回执修复指定表达式",
};
const repairComparisonReasons = {
  passed_only_with_v1: "仅 v1 通过", passed_only_with_diagnostic: "仅诊断修复方案通过",
  passed_only_with_expected: "仅期望值修复方案通过",
  passed_only_with_scoped: "仅表达式修复方案通过",
  passed_only_with_active: "仅当前启用版本通过",
  passed_only_with_candidate: "仅候选版本通过",
  fewer_attempts: "对照方案用更少轮次通过",
  same_result_and_attempts: "通过情况和修复轮数相同", failed_with_v1: "基线通过，v1 未通过",
  failed_with_diagnostic: "v1 通过，诊断修复方案未通过",
  failed_with_expected: "诊断修复方案通过，期望值修复方案未通过",
  failed_with_scoped: "v1 通过，表达式修复方案未通过",
  failed_with_active: "上一批准版本通过，当前启用版本未通过",
  failed_with_candidate: "当前批准版本通过，候选版本未通过",
  more_attempts: "对照方案需要更多轮次", neither_passed: "两组均未通过",
  execution_unconfirmed: "执行结果无法比较",
};
const repairComparisonVerdicts = {
  improved: "有提升", equivalent: "通过情况和修复轮数相同",
  regressed: "有退步", no_improvement: "未验证出提升", inconclusive: "执行结果无法比较",
};
const repairComparisonOutcomes = {passed: "通过", failed: "未通过", inconclusive: "结果未确认"};
const repairArmLabels = {v1: "当前 v1", diagnostic: "诊断修复", expected: "期望值修复", scoped: "表达式修复",
  previous: "上一批准版本", active: "当前版本"};
const repairSkillStates = {review: "待审批", active: "已启用", rolled_back: "已回退", inactive: "已停用", obsolete: "已失效"};
const templateNodeLabels = {
  integration_review: "联调检查", requirements_review: "需求核对", test_deploy_policy: "测试部署",
  recovery_handoff: "岗位接管指引",
};
const templateModeLabels = {following: "跟随最新", pinned: "固定版本"};
const testDeployPolicyLabels = {
  workflow_default: "沿用交付默认设置", manual: "准备好后手动部署", automatic: "联调通过后自动部署",
};
const app = document.getElementById("app");
const notification = document.getElementById("notification");
let data;
let collapsedSidebar=false;
let focusedDelivery=null;
let selectedRequirement = "REQ-042";
let selectedVersion = null;
let selectedRun = null;
let templateProject = null;
let policyProject = null;
let accessSelection = {};
let templateNode = "integration_review";
let knowledgeFilters = {};
let knowledgeResult = null;
let knowledgeError = "";
let knowledgeRequest = 0;
let knowledgePending = false;
let casePreview = null;
let busy = false;
let refreshingWorkflow = false;
let toastTimer;

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);
const parentViews = {task: "delivery", release: "delivery", skill: "capability"};
const entry = (view) => views[parentViews[view] ?? view] ?? views.home;
const pathParts = () => location.hash.slice(1).split("/");
const currentPage = () => {
  const [page] = pathParts();
  return Object.hasOwn(views, page) || Object.hasOwn(parentViews, page) ? page : "home";
};
const time = (value) => new Date(value).toLocaleString("zh-CN", {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"});
const badge = (value) => {
  const [label, color] = labels[value] ?? [value || "待执行", ""];
  return `<span class="badge ${color}">${esc(label)}</span>`;
};
const canEdit = () => ["editor", "owner"].includes(data.actor.role);
const isOwner = () => data.actor.role === "owner";
const btn = (label, action, payload = {}, theme = "", visible = true) => visible
  ? `<button class="btn ${theme}" type="button" data-action="${esc(action)}" data-payload="${esc(JSON.stringify(payload))}">${esc(label)}</button>` : "";
const link = (label, view, theme = "") => `<a href="#${view}" class="btn ${theme}">${esc(label)}</a>`;
const card = (title, body, trailing = "", subtitle = "") =>
  `<section class="card"><div class="card-head"><div><h2>${esc(title)}</h2>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}</div>${trailing}</div>${body}</section>`;
const empty = (message) => `<p class="empty">${esc(message)}</p>`;
const pre = (value) => `<pre class="code">${esc(value)}</pre>`;
const table = (headers, rows, responsive = false) => `<div class="table-wrap"><table class="table${responsive ? " stacked-table" : ""}">
  <thead><tr>${headers.map((value) => `<th scope="col">${esc(value)}</th>`).join("")}</tr></thead>
  <tbody>${rows.map((cells) => `<tr>${cells.map((cell, index) => responsive
    ? `<td data-label="${esc(headers[index])}"><div>${cell}</div></td>` : `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;

function requirement() {
  return data.requirements[pathParts()[1] || selectedRequirement] ?? Object.values(data.requirements)[0];
}

function caseRun(useSelection = true) {
  const runs = Object.values(data.runs).filter((run) => run.kind !== "tracked").sort((a, b) => b.version - a.version);
  return (useSelection ? runs.find((run) => run.key === selectedRun) : null) ?? runs[0];
}

function notify(message, failed = false) {
  clearTimeout(toastTimer);
  notification.textContent = message;
  notification.className = failed ? "error" : "";
  notification.hidden = false;
  toastTimer = setTimeout(() => { notification.hidden = true; }, 5000);
}

async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    signal:["sync_document","save_document","upload_document_image"].includes(body.action) ? AbortSignal.timeout(25000) : undefined,
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  // Proxies and expired sessions can return HTML or no body. Keep the
  // HTTP status so a denial cannot fall through to the offline editor.
  if (!response.ok) {
    const value=await response.json().catch(()=>null);
    const message=typeof value?.error==="string" ? value.error : "请求失败";
    throw Object.assign(new Error(message),{status:response.status,unverified:!value?.error});
  }
  return response.json();
}

function heading(title, detail, actions = "") {
  return `<header class="heading"><div><h1>${esc(title)}</h1><p>${esc(detail)}</p></div><div class="actions">${actions}</div></header>`;
}

function timeline(items, limit = 6) {
  return items.length ? `<ol class="timeline">${[...items].reverse().slice(0, limit).map((i) =>
    `<li><small>${esc(time(i.at))}</small><h3>${esc(i.title)}</h3><p>${esc(i.detail)}</p></li>`).join("")}</ol>`
    : empty("开始交付后，这里会记录每次版本与状态变化。");
}

function next(run, req) {
  if (!req) return {detail: Object.keys(data.projects).length
    ? "已有项目可以登记需求，案例交付在门店研发空间运行。"
    : "先登记一个业务项目，再录入需求。"};
  const latest = req.revisions.at(-1);
  const source=data.document_links?.[req.id+"/"+latest.number];
  if (latest.status==="draft" && Array.isArray(source?.facts)) return {
    detail:"先核对评审文档中的规则、澄清问题与仓库分工，再确认需求。",
    button:link("查看需求", "requirements/"+encodeURIComponent(req.id)+"/"+latest.number, "primary")};
  if (latest.status === "draft") return {detail: `v${latest.number} 待产品确认，确认后可以开始对应版本的交付。`,
    button: btn(`确认 v${latest.number}`, "confirm", {requirement: req.id, version: latest.number}, "primary", canEdit())};
  if (!run || run.version !== req.active) return {detail: "固定需求版本，创建三个仓库任务及本地 Git 变更。",
    button: btn(`启动 v${req.active} 交付`, "start_delivery", {requirement: req.id, version: req.active}, "primary",
      repositoryWritePermission(data, req.project, ["store-order", "stock-service"]))};
  if (run.version === 1) return {detail: "订单与库存已有 Git 变更。补充过期券口径，查看 v2 的影响。",
    button: btn("添加过期券规则", "demo_revision", {}, "primary", canEdit())};
  if (["validated", "deploying", "partial"].includes(run.status)) {
    const details = {
      validated: run.test_approval_required ? "固定联调提交后申请测试发布，并由另一位成员审批。" :
        "安装订单与库存制品，复现营销部署失败。",
      deploying: "发布计划已保存，继续核对并写入制品。",
      partial: "复用完整的回执，补齐待处理的制品并重新验证。",
    };
    return {detail: details[run.status], button: caseReleaseControls(data, run, {btn, link, isOwner})};
  }
  const route = {
    ready: ["运行模型 A", "run_model", "先保存营销变更，再触发可复现的额度中断。",
      repositoryWritePermission(data, req.project, ["promotion-service"])],
    paused: ["切换模型 B", "handoff", "已保存 PR-103 和当前提交。B 从此检查点继续。", canEdit()],
    ready_for_tests: ["运行 6 项验收", "validate", "对照订单、库存、优惠券的预期与实际结果。",
      runPermission(data, run, "test", "test")],
    released: ["查看能力候选", null, "三项制品已验证。能力中心已记录由 AC-06 触发的对账候选。", true],
  }[run.status];
  if (!route) return {detail: "请查看当前交付的检查结果和历史证据。"};
  const [label, action, detail, visible] = route;
  return {detail, button: action ? btn(label, action, {run: run.key}, "primary", visible) : link(label, "capability", "primary")};
}

function flow(run) {
  const stages = ["需求确认", "多仓变更", "模型接力", "联调验收", "发布验证", "能力进化"];
  const phase = !run ? 1 : {ready: 2, paused: 2, ready_for_tests: 3, validated: 4, partial: 4, released: 5}[run?.status] ?? 1;
  return `<div class="steps">${stages.map((name, i) => `<div class="step ${i < phase ? "done" : i === phase ? "current" : ""}">
    <i aria-hidden="true">${i < phase ? "✓" : i + 1}</i>${name}</div>`).join("")}</div>`;
}

function repoTable(run) {
  if (!run) return empty("启动案例后生成任务和真实 Git 提交。");
  return table(["任务", "代码仓库", "变更与证据", "状态"], run.tasks.map((task) => [
    `<strong>${task.id}</strong>`, `<span class="mono">${esc(task.repo)}</span>`,
    task.change ? `<strong>${esc(task.change.review)} · ${esc(task.change.commit.slice(0, 8))}</strong>
      <small>${task.reused ? "沿用上一版 Git 提交" : "本地 Git 评审记录"}</small>` : "等待分派",
    badge(task.status),
  ]));
}

function modelStatus(run) {
  if (!run?.checkpoint) {
    return `<div class="rail-item"><h3>模型 A</h3><p>执行营销变更并保留 Git 提交。</p></div>
      <div class="rail-item"><h3>模型 B</h3><p>从检查点核对变更并继续验证。</p></div>`;
  }
  return `<p class="mono">${esc(run.checkpoint.review)} · ${esc(run.checkpoint.commit.slice(0, 12))}</p>
    <p class="micro">${esc(run.checkpoint.next_step)}</p>${run.model_history.map((m) =>
    `<div class="rail-item"><h3>模型 ${esc(m.model)}</h3><p>${esc(m.detail)}</p></div>`).join("")}`;
}

function dashboard() {
  const notices=reviewNotices(data.product_teams??[],data.team_roles,esc);
  return notices+(showsCaseDashboard(data)?caseDashboard():
    renderWorkbench(data, workbenchSelection(), {esc, heading, card, empty, time}));
}

function showsCaseDashboard(workspace) {
  const [, view] = pathParts();
  return workspace.workbench?.sample_available === true &&
    (view === "case" || (view !== "project" && !workspace.workbench.projects.length));
}

function workbenchSelection() {
  const [, view, project = "all", kind = "all"] = pathParts();
  if (view === "project") {
    try { return {project: decodeURIComponent(project), kind}; } catch { return {project: "all", kind}; }
  }
  return {project: "all", kind: "all"};
}

function caseDashboard() {
  const req = data.requirements["REQ-042"];
  const caseRuns = Object.values(data.runs).filter((item) => item.requirement === req?.id && item.kind !== "tracked");
  const run = caseRuns.sort((a, b) => b.version - a.version)[0];
  const status = next(run, req);
  const targets = new Set([req?.id, data.evolution?.id, ...caseRuns.map((item) => item.key)]);
  const reqPath=req ? "requirements/"+encodeURIComponent(req.id)+"/"+req.revisions.at(-1).number : "requirements";
  const runPath=run?"delivery/"+encodeURIComponent(run.key):"delivery";
  const stats=[
    ["确认版本",req?.active?"v"+req.active:"待确认","requirements",reqPath],
    ["交付仓库",run?.tasks.length??0,"delivery",runPath],
    ["业务验收",`${run?.tests.filter(x=>x.passed).length??0}/6`,"metrics",runPath],
    ["能力候选",data.evolution?1:0,"capability","capability"]
  ];
  return heading("交付工作台","门店订单演练 · 使用隔离数据和模拟模型",link("产品工作空间","teams","primary")+link("真实工作台","home/project/all/all")+link("打开交付中心",runPath))+
    `<div class="ws-sample stack">
      ${req?`<section class="ws-sample-feature">
        <div class="ws-sample-lead"><div><div class="actions">${badge("REQ-042")}${badge("需求 v"+req.revisions.at(-1).number)}</div>
          <h2>${esc(req.title)}</h2><p>${esc(status.detail)}</p></div>
          <div class="actions">${status.button??""}${link("查看需求",reqPath)}</div></div>
        ${flow(run)}
      </section>`:card("项目接入",empty(status.detail),btn("接入项目","ui:project",{},"primary",canEdit()))}
      <div class="ws-figures">${stats.map(([label,value,glyph,path])=>`<a href="#${path}">${icon(glyph)}<span>${label}</span><strong>${esc(value)}</strong></a>`).join("")}</div>
      <div class="grid-two">
        <div class="stack">${card("仓库任务",repoTable(run),link("查看证据",runPath,"small"))}
          ${card("最近动态", timeline(data.activity.filter((event)=>targets.has(event.target))))}</div>
        ${card("模型接力",modelStatus(run),badge("离线演练"))}
      </div>
    </div>`;
}

function journey(req,version,run,initialSection) {
  const page=currentPage();
  const parts=pathParts();
  return productTrail(data,req,version,esc)+renderJourney(data,{page,requirement:req.id,version,run:run?.key,
    section:parts[2]==="section"?parts[3]:initialSection,
    hash:initialSection && !parts[2]?location.hash+"/section/"+initialSection:location.hash,
    scenario:page==="requirements"?parts[4]:page==="task"?parts[3]:parts[2]}, {esc});
}

function casePageUI(run) {
  const ui=caseUI();
  return {...ui,heading:(...args)=>heading(...args)+journey(data.requirements[run.requirement],run.version,run)};
}

function caseUI() {
  return {esc, card, table, pre, badge, empty, btn, link, heading, time, canEdit, isOwner,
    next, modelStatus, testTable, releaseInfo, timeline, repoTable, flow,
    documentOrigin: (run, repo, scenario) => documentOrigin(data, run.requirement, run.version, run, {esc, time}, repo, scenario)};
}

function businessPanel(req,rev,run,role){
  if (!req || !rev || data.projects[req.project]?.delivery_repositories_accessible!==true) return "";
  if(!run && rev.acceptance_review)return reviewPanel(req,rev,role,caseUI());
  const read=!!run && runPermission(data,run,"test","read");
  const match=read && run.requirement===req.id && run.version===rev.number;
  return (match ? assistanceLink(run,role,caseUI()) : "") +
    gatePanel({req,rev,run,role,read,page:currentPage()},{esc,time});
}

function requirementVersion(req, number) {
  return req?.revisions.find((item) => item.number === Number(number ?? selectedVersion)) ?? req?.revisions.at(-1);
}

function requirements() {
  const [, requested, version, ...route] = pathParts();
  const req = requirement();
  const actions = (req ? '<button class="btn" type="button" data-find data-requests>切换需求</button>' : "") + link("业务项目", "projects") +
    (data.github_issues?.can_manage && data.github_issues.sources.length ? link("GitHub Issues", "projects/github-issues") : "") +
    btn("新建需求", "ui:create", {}, "primary", !req && canEdit() && !!Object.keys(data.projects).length);
  if (requested && !Object.hasOwn(data.requirements, requested)) {
    return heading("需求中心", "需求不存在或超出当前范围", actions) + empty("可从需求中心选择当前空间的其他需求。");
  }
  if (!req) return heading("需求中心", entry("requirements")[2], actions) + `<div class="stack">${card("需求列表",
    empty("接入业务项目后，可以上传 Markdown、TXT、Word 或粘贴原文。"))}${githubIssuesBoard(data, caseUI())}</div>`;
  if (version && !req.revisions.some((item) => item.number === Number(version))) {
    return heading(req.title, "需求版本不可用", link("返回需求概览", "requirements/" + encodeURIComponent(req.id))) +
      empty("此版本未录入当前工作空间。");
  }
  const latest = req.revisions.at(-1);
  const rev = requirementVersion(req, version ?? (requested ? req.revisions.at(-1).number : undefined));
  const routeKey = encodeURIComponent(req.id);
  const anchor = `requirements/${routeKey}/${rev.number}`;
  const isCase = req.sample && (rev.number === 1 || rev.number === 2 && data.case_catalog);
  const project = data.projects[req.project];
  const run = Object.values(data.runs).find((item) => item.requirement === req.id && item.version === rev.number);
  const setup = projectDeliverySetup(project, data.tracked_repositories);
  const fromDoc = data.document_links?.[req.id + "/" + rev.number];
  const canTrack = !req.sample && setup.ready;
  const canStartCase = isCase && repositoryWritePermission(data, req.project, ["store-order", "stock-service"]);
  const canStart = canEdit() && req.active === rev.number && !requiresCases(req,rev) && (canStartCase || canTrack);
  const start = run ? link(run.kind === "tracked" ? "打开真实交付" : "查看交付详情",
    `delivery/${encodeURIComponent(run.key)}${isCase && rev.number === 2 ? "/AC-03" : ""}`, "primary") :
    !req.sample && fromDoc ? "" : btn(isCase ? `启动 v${rev.number} 交付` : "启动真实交付", "start_delivery",
      {requirement: req.id, version: rev.number}, "primary", canStart);
  const revision = latest.status !== "draft" && canEdit() ?
    btn("创建修订", "ui:revise", {requirement: req.id}) +
    (req.sample && rev.number === 1 && req.revisions.length === 1
      ? btn("添加过期券规则", "demo_revision") : "") : "";
  const classify = !req.sample && canEdit() && latest.status === "draft" && rev.number === latest.number &&
    project?.delivery_repositories_accessible !== false ?
    `<label class="dm-classify">需求类型<select id="confirm-type"><option value="">未分类</option>
      ${Object.entries(workTypes).map(([key, text]) => `<option value="${key}">${text}</option>`).join("")}</select></label>` : "";
  const needsCheck = Array.isArray(fromDoc?.facts) && (!fromDoc.check || fromDoc.check_stale);
  const confirm = latest.status === "draft" && rev.number === latest.number && !needsCheck ?
    btn(`确认 v${rev.number}`, "confirm", {requirement: req.id, version: rev.number}, "primary",
      canEdit() && !fromDoc?.requires_review && project?.delivery_repositories_accessible !== false) : "";
  const design = btn("需求核对与设计", "preview_requirement_design", {requirement: req.id, version: rev.number, impact: true}, "",
    !req.sample && project?.delivery_repositories_accessible !== false);
  const team=data.product_teams?.find(t=>t.projects.includes(req.project));
  const outputs=team ? link("岗位交付物",teamRoute(team.id,req.id,rev.number)) :
    btn("登记产品团队","ui:team_register",{project:req.project},"",isOwner());
  const writeDoc = data.document_projects?.includes(req.project)
    ? link("编写文档", `documents/${routeKey}/${rev.number}`) : "";
  const related = (data.documents ?? []).filter(doc =>
    doc.source?.requirement === req.id && doc.source.version === rev.number);
  const setupMessage = !req.sample && !run && canEdit() && !setup.ready &&
    (req.active === rev.number || project?.delivery_repositories_accessible === false)
    ? `<p class="micro">${esc(setup.message)}</p>` : "";
  const versions = req.revisions.map((item) => link(`v${item.number} · ${labels[item.status][0]}`,
    `requirements/${routeKey}/${item.number}`, rev.number === item.number ? "chosen small" : "small")).join("");
  const generic = !isCase && route[0] === "source" ? requirementSource(req,rev,caseUI(),Number(route[1])) :
    card("原始需求", rev.sections.map((section) =>
    `<div class="rail-item"><h3>${esc(section.title)}</h3><p class="body-text">${esc(section.body)}</p></div>`).join("") +
    `<details class="details"><summary>原始文档 · ${esc(rev.filename || "在线录入")}</summary>${pre(rev.source)}</details>` +
    (rev.diff ? `<details class="details" open><summary>与前一版本对比</summary>${pre(rev.diff.join("\n"))}</details>` : ""));
  const caseControls = {...caseUI(), canEdit: () => !!run && runPermission(data, run, "test", "test")};
  const list = card("需求列表", searchable("requirements-query", "搜索需求或编号", Object.values(data.requirements).map((item) =>
    `<div data-list-row class="rail-item${item.id === req.id ? ' selected-requirement' : ''}">
      <a href="#requirements/${encodeURIComponent(item.id)}"${item.id === req.id ? ' aria-current="true"' : ''}>${esc(item.title)}</a>
      <p class="micro">${esc(item.id)} · ${item.active ? "有效 v" + item.active : "待确认"}</p></div>`).join("")));
  return heading(req.title, `${req.id} · ${project?.name ?? ""} · 需求 v${rev.number}`, actions) +
    journey(req,rev.number,run) +
    `<div class="stack requirement-detail">
      ${card("需求版本", `<div class="actions">${versions}</div><div class="actions lead">
        ${isCase && rev.number === 2 ? link("对比 v1 和 v2", anchor + "/versions") +
          link("查看 AC-03", anchor + "/scenarios/AC-03") : ""}${revision}${classify}${confirm}${design}${serviceMapEntry(project)}${writeDoc}${outputs}${start}</div>${setupMessage}
        ${related.length ? '<div class="actions lead">关联文档' + related.map(doc =>
          link(doc.title + " · v" + doc.version, "documents/" + encodeURIComponent(doc.id), "small")).join("") + "</div>" : ""}`,
        badge(rev.status), (req.active ? `当前已确认版本 v${req.active}` : "等待产品确认") +
          (rev.work_type ? ` · ${workTypes[rev.work_type]}` : ""))}
      ${businessPanel(req,rev,run)}
      ${documentOrigin(data, req.id, rev.number, run, {esc,time,showAnalysis:true})}
      ${run?.completion?.confirmation || run?.completion?.current || run?.completion?.history?.length ? completionCard(run, caseUI()) : ""}
      ${githubIssueEvidence(data, req.id, caseUI(), rev.number)}
      <div class="requirement-summary"><div>${isCase ? caseRequirement(data, req, rev, run, route, casePreview, caseControls) : generic}</div>${list}</div>
    </div>`;
}

function serviceMapEntry(project, focus = "") {
  if (!project?.reviewed_services || !project.delivery_repositories_accessible) return "";
  const payload = {project:project.id, ...(focus ? {focus} : {})};
  return btn(focus ? "查看当前跨项目依赖" : "跨项目依赖", "preview_service_map", payload, "small");
}

function projects() {
  const recovery = projectRecoveryCard(data, caseUI());
  const rows = Object.values(data.projects).flatMap((project) => project.repos.map((repo, index) => {
    const snapshot = project.onboarding?.repos.find((item) => item.name === repo.name);
    const baseline = project.mode === "new" ? repo.baseline : snapshot?.baseline ?? repo.baseline;
    const intake = btn("新建需求", "ui:create", {project: project.id}, "small", index === 0 && canEdit());
    const catalog = project.reviewed_services != null && index === 0 ?
      btn(`服务核对 · ${project.reviewed_services}/${project.repos.length}`, "preview_service_catalog",
        {project:project.id,repo:repo.name},"small sc-open") : "";
    const download = btn("下载恢复包", "ui:export_recovery", {project:project.id}, "small",
      index === 0 && canExportRecovery(data, project.id));
    const team=index===0 && data.product_teams?.find(t=>t.projects.includes(project.id));
    const controls = (team ? link("产品团队",teamRoute(team.id),"small") : "") + catalog + (index === 0 ? serviceMapEntry(project) : "") + intake + download;
    const restored = recovery && data.recovery.project === project.id;
    return [`<span${index===0?` id="project-${esc(project.id)}"`:""}>${esc(project.name)}</span>${controls ? `<div class="actions">${controls}</div>` : ""}`,
      project.mode === "new" ? "从模板创建" : "接入已有业务",
      `${esc(repo.name)}${repo.binding_status ? `<small>${esc(repo.binding_status)}</small>` : ""}`,
      esc(snapshot?.branch || repo.branch), /^[a-f0-9]{40}(?:[a-f0-9]{24})?$/.test(baseline) ? shortVersion(baseline) : esc(baseline),
      esc(snapshot?.gaps.join("、") || (restored ? "旧任务未迁入" :
        project.id === "P-01" ? "历史需求和部署回执待归档" : "历史证据待登记"))];
  }));
  const remotes = data.remote_git_repositories ?? [];
  const remoteRows = remotes.map(({repo, branch, commit}) => [
    esc(repo), esc(branch), commit ? shortVersion(commit) : "待同步",
    btn(commit ? "同步远程分支" : "首次同步", "sync_git_repository", {repo}, "small"),
  ]);
  const issues = githubIssuesBoard(data, caseUI());
  return heading("业务项目", "登记仓库基线，核实存量服务的接口、事件和数据范围。", link("返回需求中心", "requirements") +
    btn("从模板创建", "ui:project", {mode: "new"}, "primary", isOwner()) +
    btn("接入已有业务", "ui:project", {mode: "existing"}, "", isOwner())) + recovery +
    (remoteRows.length ? card("远程 Git 仓库", table(["仓库", "分支", "当前同步提交", "操作"], remoteRows)) : "") +
    (issues ? `<div id="projects/github-issues" tabindex="-1">${issues}</div>` : "") +
    card("业务基线", rows.length ? table(["项目", "接入方式", "仓库", "分支", "基线", "证据缺口"], rows, true)
      : empty("当前工作空间还没有业务项目。"));
}

function testTable(tests) {
  return table(["场景", "预期与实际", "结果"], tests.map((item) => [
    `<strong>${esc(item.id)}</strong><small>${esc(item.title)}</small>`,
    `<details><summary>查看对照</summary>${pre(JSON.stringify({预期: item.expected, 实际: item.observed}, null, 2))}</details>`,
    badge(item.passed ? "verified" : "failed"),
  ]));
}

function releaseInfo(run) {
  const release = run.release;
  if (!release) return empty("联调通过后可执行本地制品部署演练。");
  return `<p class="lead">门店入口 ${badge(release.flag_open ? "已开启" : "关闭")}</p>
    ${table(["服务", "实际回执", "状态"], Object.entries(release.services).map(([repo, item]) => [
      esc(repo), `<span class="mono">${esc(item.commit?.slice(0, 12) || item.reason)}</span>
      ${item.path ? `<small>${esc(item.path)}</small>` : ""}`, badge(item.state),
    ]))}`;
}

function trackedLinks() {
  const runs = Object.values(data.runs).filter((run) => run.kind === "tracked").reverse();
  if (!runs.length) return "";
  return card("真实工程交付", searchable("runs-query", "搜索交付名称或需求编号", runs.map((run) =>
    `<div data-list-row class="rail-item"><h3>${esc(data.requirements[run.requirement].title)}</h3>
      <p>${esc(run.requirement)} · v${run.version} · ${needsAssistance(run)?esc(assistanceSummary(run)):gateBadge(run) || completionLabel(run) || releaseVerdict(run, badge)}</p>
      ${btn(needsAssistance(run)?"查看员工求助":"查看真实交付", "ui:open_tracked", {key: run.key}, "small")}</div>`).join("")));
}

function templateSnapshot(template) {
  if (!template) return "";
  const nodes = Object.entries(template.nodes).map(([id, {value, source, conflict, improvement, suspended}]) => [
    esc(templateNodeLabels[id] ?? id),
    `<span class="body-text">${esc(id === "test_deploy_policy" ? testDeployPolicyLabels[value] ?? value : value)}</span>`,
    (source === "project" ? "项目覆盖" : "模板继承") + (conflict ? " · " + badge("template_conflict") : "")
      + (suspended ? " · 改进暂停" : improvement ? ` · ${esc(improvement)}` : ""),
  ]);
  return `<details class="details"><summary>冻结模板 · v${esc(template.version)}
    · 项目修订 ${esc(template.project_revision)} · ${esc(templateModeLabels[template.mode])}</summary>
    ${table(["模板节点", "生效值", "来源"], nodes)}
    <p class="micro body-text">SHA-256 · <span class="mono">${esc(template.sha256)}</span></p></details>`;
}

function handoffCard(run) {
  if (!runPermission(data, run, "test", "read")) return "";
  const packages = (run.handoffs ?? []).slice().reverse();
  const enabled = canEdit() && run.status !== "superseded";
  const list = packages.map((item) => {
    const snapshot = item.snapshot;
    const repair = snapshot.repair;
    const evidence = snapshot.verification.map((record) =>
      `<li>${esc(record.repo)} · ${esc(record.commit.slice(0, 12))} · 退出码 ${record.returncode}</li>`).join("");
    return `<div class="rail-item">
      <div class="actions"><h3>交给${esc(item.target_role)}</h3>${badge("handoff_" + item.state)}</div>
      <p class="body-text">${esc(item.next_step)}</p>
      <p class="micro">${esc(snapshot.requirement.id)} · v${snapshot.requirement.number} · ${esc(item.created_by)} · ${esc(time(item.created_at))}</p>
      ${item.accepted_by ? `<p>${esc(item.accepted_by)} 于 ${esc(time(item.accepted_at))} 接手</p>` : ""}
      <details class="details"><summary>查看冻结的任务与证据</summary>
        <p class="body-text">${esc(snapshot.requirement.source)}</p>
        <ul>${snapshot.repositories.map((repo) => `<li>${esc(repo.repo)} · 基线 ${esc(repo.base.slice(0, 12))}
          · 提交 ${esc(repo.commit?.slice(0, 12) || "未登记")}</li>`).join("")}</ul>
        ${snapshot.commit_group ? `<p class="micro group-id">提交组 ${esc(snapshot.commit_group.id)}</p>` : ""}
        ${repair ? `<p class="micro body-text">第 ${esc(repair.number)} 次修复 · Skill ${esc(repair.skill?.version)}
          ${repair.failure ? ` · ${esc(repair.failure.suite)} · 退出码 ${esc(repair.failure.returncode)}` : ""}</p>
          ${repair.prior_group?.id ? `<p class="micro group-id">失败提交组 ${esc(repair.prior_group.id)}</p>` : ""}` : ""}
        ${snapshot.integration_review ? `<p class="micro">研发联调 · 退出码 ${esc(snapshot.integration_review.returncode)}</p>` : ""}
        ${evidence ? `<ul>${evidence}</ul>` : '<p class="micro">冻结时尚无仓库测试回执。</p>'}
        ${snapshot.knowledge?.length ? `<h3>固定的项目知识</h3>${knowledgeReferences(snapshot.knowledge, {esc})}` : ""}
        ${templateSnapshot(snapshot.template)}</details>
      <div class="actions">${btn("确认接手", "accept_handoff", {run: run.key, handoff: item.id}, "small",
        enabled && item.state === "pending")}</div></div>`;
  }).join("");
  return card("原生交接包", list || empty("把当前需求、Git 提交与验收证据一并交给下一岗位。"),
    btn("新建交接包", "ui:prepare_handoff", {run: run.key}, "small", enabled));
}

const externalModelScope = "每次外部请求发送冻结的需求、当前仓库及其 Git 基线，以及本仓列出的基线文件。仓库依赖与跨仓生成的源码留在本机。";
const canAuthorizeExternalModel = () => data.actor.model_approval_eligible === true;

function eligibleModels(destination) {
  return data.models.filter((model) => model.destination === destination && model.configured && model.development_allowed !== false);
}

function modelRequestAddress(baseUrl) {
  return baseUrl ? `${baseUrl.replace(/\/+$/, "")}/chat/completions` : "";
}

function modelLocation(model) {
  if (model.transport === "managed-qwen" || /^(unix:|\/)/.test(model.endpoint ?? "")) {
    return '<p class="micro">连接方式 · 本机套接字</p>';
  }
  return model.endpoint ? `<p class="micro">请求地址 · <code class="mono">${esc(modelRequestAddress(model.endpoint))}</code></p>` : "";
}

function modelDevelopmentAction(run) {
  if (run.status === "superseded" || run.tasks.some((task) => task.change) || !run.tasks.length) return null;
  if (!run.workflow) return "start_workflow";
  if (run.release_evidence?.iteration?.repositories.some(row => row.action === "reuse")) return null;
  const retryable = run.workflow.status === "blocked" && run.workflow.stages.some((step) =>
    step.id === "development" && step.status === "failed" && !step.publication_pending && !recoveryBlocksOrdinaryRetry(step));
  return retryable ? "retry_workflow" : null;
}

function awaitingWorkflowHandover(step) {
  return step?.status === "failed" && step.recovery?.state === "attention" && step.recovery.invalidated !== true;
}

function recoveryBlocksOrdinaryRetry(step) {
  return awaitingWorkflowHandover(step) || step?.recovery?.invalidated === true;
}

function workflowRecoveryNote(recovery) {
  if (!recovery) return "";
  const states = {recovering: "自动恢复中", attention: "待负责人接管", manual: "负责人已重新排队",
    completed: "恢复后已完成", stopped: "恢复已停止"};
  if (!Object.hasOwn(states, recovery.state)) return "";
  const reasons = {lease_expired: "租约到期", executor_interrupted: "执行器中断",
    executor_stalled: "执行客户端长时间无进展"};
  const reason = Object.hasOwn(reasons, recovery.reason) ? reasons[recovery.reason] : "";
  const attempts = Number.isSafeInteger(recovery.automatic_restarts) && Number.isSafeInteger(recovery.limit)
    ? `自动恢复 ${recovery.automatic_restarts}/${recovery.limit} 次` : "";
  const updated = recovery.at ? time(recovery.at) : "";
  const invalidated = recovery.invalidated === true;
  const status = invalidated ? "原候选授权已失效" : states[recovery.state];
  const guidance = recovery.guidance;
  return `<p class="micro">${esc([status, reason, attempts, updated].filter(Boolean).join(" · "))}</p>
    ${invalidated ? '<p class="micro">请在确认新需求版本后重新授权交付。</p>' : ""}
    ${guidance ? `<div class="rail-item"><p class="micro">冻结接管指引 · <span class="mono">${esc(guidance.change)}</span></p>
      <p class="body-text">${esc(guidance.text)}</p>
      ${guidance.acknowledged_by ? `<p class="micro">已确认 · ${esc(guidance.acknowledged_by.name)}
        ${guidance.acknowledged_at ? ` · ${esc(time(guidance.acknowledged_at))}` : ""}</p>` : ""}</div>` : ""}`;
}

function workflowExecutorNote(executor) {
  if (executor?.transport !== "process" || typeof executor.id !== "string" || !executor.id.trim()) return "";
  return `<p class="micro">执行客户端 · ${esc(executor.id)}</p>`;
}

function workflowHandoverButton(run, step) {
  const digest = step?.recovery?.guidance?.template_sha256;
  const payload = digest ? {run: run.key, guidance_sha256: digest} : {run: run.key};
  return btn(digest ? "确认指引并接管" : "按原范围接管", "retry_workflow", payload, "small",
    awaitingWorkflowHandover(step) && isOwner() && run.workflow.status === "blocked" &&
    run.status !== "superseded" && !run.workflow.remote_authorization_expired);
}

function developmentCheckpoint(run) {
  const flow = run.workflow;
  if (!flow || flow.status !== "blocked" || flow.remote_authorization_expired || run.status === "superseded") return null;
  const stage = flow.stages.find((step) => step.id === "development" && step.status === "failed" && !step.publication_pending);
  return stage?.recovery?.invalidated === true ? null : stage?.model_checkpoint ?? null;
}

function modelManifest(run, manifest) {
  const repositories = manifest.repositories.map(({repo, base, requires, files}) => `
    <div class="rail-item"><h3>${esc(repo)}</h3>
    <p class="micro">基线提交 · <code class="mono">${esc(base)}</code></p>
    ${requires?.length ? `<p class="micro body-text">上游依赖 · ${esc(requires.join("、"))}</p>` : ""}
    ${table(["授权文件", "基线文件 SHA-256"], files.map(({path, sha256}) =>
      [`<code class="mono">${esc(path)}</code>`, `<code class="mono">${esc(sha256)}</code>`]))}</div>`);
  return `<div class="model-manifest"><p class="body-text">${esc(run.requirement)} · v${esc(manifest.version)}
    · ${esc(data.projects[manifest.project]?.name || manifest.project)} · ${esc(manifest.run)}</p>
    <p class="body-text">外部模型 · ${esc(manifest.model.label)} · ${esc(manifest.model.provider)} · ${esc(manifest.model.model)}</p>
    ${modelLocation(manifest.model)}
    <p class="micro">配置地址 · <code class="mono">${esc(manifest.model.endpoint)}</code></p>
    <p class="micro">需求 SHA-256 · <code class="mono">${esc(manifest.requirement.sha256)}</code></p>
    <p>${externalModelScope}</p>${repositories.join("")}</div>`;
}

function localDevelopmentModels(run){
  const models=eligibleModels("local");
  return transactionPlan(run.business_gate?.plan)
    ? models.filter(model=>model.id==="local-qwen" && model.transport==="managed-qwen") : models;
}

function modelApprovalsCard(run) {
  if(transactionPlan(run.business_gate?.plan))return "";
  const records = run.model_approvals ?? [];
  const mode = modelDevelopmentAction(run);
  const canDraft = mode && eligibleModels("external").length && repositoryWritePermission(data,
    data.requirements[run.requirement]?.project, run.tasks.map((task) => task.repo));
  const canAuthorize = canAuthorizeExternalModel();
  if (!canDraft && !records.length) return "";
  const person = (item) => [item.name || item.id, item.at && time(item.at)].filter(Boolean).map(esc).join(" · ");
  const history = [...records].reverse().map((record, index) => {
    const {requested, decision, revoked, manifest} = record;
    const pending = record.status === "awaiting_approval";
    const approved = record.status === "approved";
    const usable = record.usable !== false;
    const self = requested?.id === data.actor.id;
    const review = isOwner() && canAuthorize && pending && !self && run.status !== "superseded";
    const payload = {run: run.key, approval: record.id};
    return `<details class="details"${index === 0 || pending ? " open" : ""}>
      <summary><span class="mono">${esc(record.id)}</span> · ${badge("model_approval_" + record.status)}
        ${(pending || approved) && !usable ? badge("model_approval_unavailable") : ""}</summary>
      ${requested ? `<p class="body-text">申请人 · ${person(requested)}</p>` : ""}
      ${decision ? `<p class="body-text">处理人 · ${person(decision)}</p>` : ""}
      ${decision?.note ? `<p class="body-text">审批说明 · ${esc(decision.note)}</p>` : ""}
      ${revoked ? `<p class="body-text">撤销人 · ${person(revoked)}</p>` : ""}
      ${revoked?.note ? `<p class="body-text">撤销说明 · ${esc(revoked.note)}</p>` : ""}
      ${record.unavailable_reason ? `<p class="body-text">${esc(record.unavailable_reason)}</p>` : ""}
      ${modelManifest(run, manifest)}
      ${pending && self ? '<p class="micro">请由另一位工作空间负责人处理。</p>' : ""}
      <div class="actions model-approval-actions">
        ${btn("批准外部模型", "ui:approve_model_approval", payload, "primary small", review && usable)}
        ${btn("驳回外部模型申请", "ui:reject_model_approval", payload, "small", review)}
        ${btn(pending ? "撤回外部模型申请" : "撤销外部模型授权", "ui:revoke_model_approval", payload, "small",
          isOwner() && (pending || approved))}
        ${btn(mode === "retry_workflow" ? "使用此审批重试开发" : "使用此审批启动开发", "ui:run_model_approval", payload,
          "primary small", isOwner() && mode && approved && usable)}
      </div></details>`;
  }).join("");
  const credential = !canAuthorize && (canDraft || isOwner())
    ? '<p class="micro">申请和审批需要服务端预先登记的工作空间账号。</p>' : "";
  return card("外部模型审批", credential + (history || empty("授权范围和外部目的地将在提交后冻结，供另一位负责人核对。")),
    btn("申请外部模型", "ui:request_model_approval", {run: run.key}, "small", canDraft && canAuthorize));
}

function workflowCard(run) {
  const workflow = run.workflow;
  if (!workflow) {
    const owner = isOwner() && run.status !== "superseded";
    const eligible = owner && modelDevelopmentAction(run);
    const project = data.projects[data.requirements[run.requirement]?.project];
    const missingGrants = owner && (project?.mode === "new" || springPlan(run.business_gate?.plan)) && !Object.keys(data.access?.grants?.[project.id]?.employee ?? {}).length;
    const employeeSetup = missingGrants ? `<p>此项目还没有 AI 员工的仓库授权。</p>
      ${data.agents.length ? btn("配置项目权限", "ui:manage_project_access", {project: project.id}, "small") :
        link("配置 AI 员工", "employees", "small")}` : "";
    const tx=transactionPlan(run.business_gate?.plan);
    const defaultModel = localDevelopmentModels(run).find((item) => item.id === data.default_development_model);
    const readiness = eligible ? `<p class="lead">${defaultModel
      ? `默认开发模型 · ${esc(defaultModel.label)}（本机）。本地模型不可用时暂停开发。`
      : tx?`请先配置受管本机 Qwen，再启动 ${transactionSpec(run.business_gate.plan).title}。`:"本地默认模型尚未配置。"}</p>` : "";
    return card("岗位接力", `<ol class="ws-roles">${["产品","业务系统开发","研发","测试"].map((role,i)=>`<li><b>${i+1}</b>${role}</li>`).join("")}</ol>` + employeeSetup + readiness,
      `<div class="actions">${btn("启动岗位接力", "start_workflow", {run: run.key, ...templateLaunchPreview(run)}, eligible && defaultModel ? "" : "primary", owner && !tx)}
      ${btn("启动模型开发", "ui:model_development", {run: run.key}, "primary", eligible && !!defaultModel)}</div>`);
  }
  const stages = (steps) => table(["岗位", "接单员工", "状态", "处理记录"], steps.map((step) => [
    esc(step.role), step.assignee ? `${esc(step.assignee.name)}<small>${esc(time(step.accepted_at))}</small>` : "待接单",
    badge("flow_" + step.status), esc(step.detail ?? step.title) + workflowExecutorNote(step.executor) + workflowRecoveryNote(step.recovery),
  ]),true);
  const history = [...workflow.history].reverse().map((round) => {
    const development = round.stages.find((step) => step.id === "development");
    const receipts = (development?.attempts ?? []).map((attempt) => attempt.receipt);
    return `<details class="details"><summary>第 ${round.round} 轮 · ${badge("flow_" + round.status)}</summary>
      ${stages(round.stages)}${developmentRecoveries([...receipts, development?.receipt])}</details>`;
  }).join("");
  const blockedStep = workflow.stages.find((step) => step.status === "failed");
  const failed = blockedStep?.id;
  const development = workflow.development;
  const repair = workflow.repairs?.at(-1);
  const repairing = !!repair && repair.status !== "passed";
  const repairCanRetry = repair?.failure?.failure_kind!=="project_rpc" && (!repairing || repair.retryable === true);
  const mayRetry = isOwner() && workflow.status === "blocked" && run.status !== "superseded"
    && repairCanRetry && !workflow.remote_authorization_expired && !recoveryBlocksOrdinaryRetry(blockedStep);
  const retryDevelopment = failed === "development" && !blockedStep.publication_pending;
  const retryFrozen = retryDevelopment && development?.model.destination === "local";
  const checkpoint = developmentCheckpoint(run);
  const handoffModels = localDevelopmentModels(run).filter((item) => item.transport === "managed-qwen");
  const retryLabel = blockedStep?.publication_pending ? (development?.remote_pr ? "恢复远程交付" : "恢复候选登记") :
    {development: repairing ? "按原范围重试修复" : "重试模型开发", review: "重试研发联调", test: "重试仓库测试"}[failed];
  const retry = workflowHandoverButton(run, blockedStep) +
    btn(retryLabel, "retry_workflow", {run: run.key}, "small", mayRetry && (!retryDevelopment || retryFrozen)) +
    btn("按预检回执修复", "retry_workflow", {run: run.key, use_precheck_feedback: true, precheck_request: blockedStep?.precheck_retry_request}, "small",
      mayRetry && blockedStep?.precheck_retry_available === true) +
    btn("从检查点换模型继续", "ui:switch_development_model", {run: run.key}, "primary small",
      mayRetry && !!checkpoint && handoffModels.length > 0) +
    btn(retryFrozen ? "调整本地模型或文件" : "配置本地模型重试", "ui:model_retry", {run: run.key}, "small",
      mayRetry && retryDevelopment && !repairing && !development?.remote_pr && modelDevelopmentAction(run) && localDevelopmentModels(run).length > 0);
  const model = development ? `<p class="lead body-text">开发模型 ${esc(development.model.label)} · ${esc(development.model.model)}</p>
    ${modelLocation(development.model)}
    ${development.model_approval ? `<p class="micro">外部模型审批 · <code class="mono">${esc(development.model_approval)}</code></p>` : ""}` : "";
  const plan = development?.repositories ? table(["仓库", "依赖", "授权文件"], development.repositories.map((repo) => [
    esc(repo.repo), esc(repo.requires.join("、") || "无"), esc(repo.paths.join("、")),
  ])) : development ? `<p class="micro">授权文件 · ${esc(development.paths.join("、"))}</p>` : "";
  const handoffs = workflow.stages.find((step) => step.id === "development")?.model_handoffs ?? [];
  const checkpointView = checkpoint ? `<div class="rail-item"><h3>开发模型检查点</h3>
    <p>下一仓 · ${esc(checkpoint.next_repository)}</p>
    ${checkpoint.retained.length ? table(["已检查仓库", "固定候选提交"], checkpoint.retained.map((row) =>
      [esc(row.repo), shortVersion(row.commit)])) : ""}</div>` : "";
  const handoffView = handoffs.length ? table(["接棒时间", "原模型", "接任模型", "继续仓库"], handoffs.map((entry) =>
    [esc(time(entry.at)), esc(entry.from_model.label), esc(entry.to_model.label), esc(entry.next_repository)])) : "";
  return card("岗位接力", model + stagedPolicy(run) + plan + checkpointView + handoffView + templateSnapshot(workflow.template) + stages(workflow.stages) + history,
    `<div class="actions">${badge("flow_" + workflow.status)}${retry}</div>`,
    `需求 v${run.version} · 第 ${workflow.round} 轮`);
}

function developmentRecovery(row) {
  if (row?.patch_mode === "syntax_value_retry") {
    return `<p class="micro">按语法诊断修复字典值 · 模型请求 <span class="mono">${esc(row.request || "未返回请求标识")}</span></p>`;
  }
  if (!row?.truncated_request) return "";
  const tokens = row.truncation?.output_tokens;
  return `<p class="micro">截断后补发 · 原请求 <span class="mono">${esc(row.truncated_request)}</span>
    ${Number.isInteger(tokens) ? `（输出 ${esc(tokens)} token）` : ""}
    · 补发请求 <span class="mono">${esc(row.request || "未返回请求标识")}</span></p>`;
}

function developmentRecoveries(receipts) {
  return receipts.filter(Boolean).flatMap((receipt) => [...(receipt.repositories ?? []),
    receipt.patch_retry?.model_receipt ?? receipt.model_receipt]).map(developmentRecovery).join("");
}

function developmentCard(run) {
  const step = run.workflow?.stages.find((item) => item.id === "development");
  const receipt = step?.receipt;
  const history = developmentRecoveries((step?.attempts ?? []).map((attempt) => attempt.receipt));
  if (!receipt) return history ? card("模型开发回执", history) : "";
  const repositories = receipt.repositories ?? [receipt];
  const rows = repositories.map((row) => {
    const check = row.check;
    const dependencies = Object.entries(row.dependencies ?? {});
    return `<div class="rail-item">
      ${row.repo ? `<h3>${esc(row.repo)}</h3>` : ""}
      ${row.iteration_source
        ? `<p class="lead">沿用上版提交 · 本轮复检</p><p class="micro">来源 ${esc(row.iteration_source)} · 未调用模型</p>`
        : `<p class="lead">${esc(row.provider)} · ${esc(row.model)}</p>
          ${developmentRecovery(row) || `<p class="micro">模型请求 ${esc(row.request || "未返回请求标识")}</p>`}`}
      <p>${esc(row.files.join("、"))}</p>
      ${dependencies.length ? `<p class="micro">已检查的上游提交 · ${esc(dependencies.map(([repo, sha]) =>
        repo + " " + sha.slice(0, 12)).join("、"))}</p>` : ""}
      ${row.previous_commit ? `<p class="micro">${row.reused ? "重新检查并沿用提交" : "修复前提交"}
        · <span class="mono">${esc(row.previous_commit)}</span></p>` : ""}
      ${row.commit && row.commit !== row.previous_commit ? `<p class="mono">${esc(row.commit)}</p>` : ""}
      <p>${badge(check.returncode === 0 ? "verified" : "failed")} · ${esc(check.suite)} · 退出码 ${esc(check.returncode)} · ${esc(check.elapsed_ms)} ms</p>
      <details class="details"><summary>开发检查输出</summary>${pre(check.output)}</details></div>`;
  }).join("");
  const rejected = developmentRecovery(receipt.patch_retry?.model_receipt ?? receipt.model_receipt);
  return card("模型开发回执", rows + rejected + history + (receipt.error ? `<p>${esc(receipt.error)}</p>` : ""));
}

function integrationCard(run) {
  if (!run.commit_group) return "";
  const group = run.commit_group;
  const slots = [["研发联调", run.integration_review], ["测试联调", run.integration_validation]];
  return card("跨仓联调", `<p class="mono group-id">${esc(group.id)}</p>${slots.map(([label, receipt]) =>
    `<div class="rail-item"><h3>${esc(label)}</h3>${receipt ?
      `<p>${badge(receipt.passed ? "verified" : "failed")} · ${esc(receipt.suite)} · 退出码 ${esc(receipt.returncode)}</p>
      <details class="details"><summary>联调输出</summary>${pre(receipt.output)}</details>` : "<p>待执行</p>"}</div>`).join("")}`);
}

function canManageGitHubSubscription(run) {
  return isOwner() && !!run?.remote_delivery && run.status !== "superseded" &&
    data.requirements[run.requirement]?.active === run.version;
}

function githubSubscriptionTime(value) {
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  return value != null && Number.isFinite(date.getTime()) ? esc(time(date)) : "";
}

function githubSubscriptionDetail(run) {
  const subscription = run.github_subscription;
  const manage = canManageGitHubSubscription(run);
  if (!subscription && !manage) return "";
  const subscribed = subscription && subscription.status !== "stopped";
  const summaries = [["上次检查", subscription?.last_checked], ["上次成功", subscription?.last_success],
    ["下次检查", subscribed ? subscription.next_poll : null]]
    .map(([label, value]) => [label, githubSubscriptionTime(value)])
    .filter(([, formatted]) => formatted)
    .map(([label, formatted]) => `${label} ${formatted}`);
  if (subscription?.status === "retrying" && subscription.failures > 0) {
    summaries.push(`连续失败 ${esc(subscription.failures)} 次`);
  }
  const control = subscribed
    ? btn("停止订阅", "set_github_subscription", {run: run.key, enabled: false}, "small", manage)
    : btn("启用 GitHub 订阅", "ui:enable_github_subscription", {run: run.key}, "small", manage);
  return `<div class="rail-item"><h3>GitHub 订阅</h3>
    ${subscription ? `<p>${badge("github_subscription_" + subscription.status)} · ${subscription.public ? "公开仓库匿名读取" : "使用仓库凭据"}</p>` : ""}
    ${summaries.length ? `<p class="micro">${summaries.join(" · ")}</p>` : ""}
    ${control || run.subscription_monitor?.github ? `<div class="actions">${control}
      ${run.subscription_monitor?.github ? link("查看订阅与补收", "delivery/" + encodeURIComponent(run.key) + "/section/subscriptions", "small subtle") : ""}</div>` : ""}</div>`;
}

function ciRows(repo) {
  if (repo.status) return [{name: `独立 CI · ${repo.status.context} #${repo.status.id}`,
    commit:repo.status.sha, result:repo.status.state}];
  return repo.runs.map(ci => ({name:`${ci.workflow_id} / ${ci.id} · 第 ${ci.run_attempt} 次`,
    commit:ci.head_sha, result:ci.conclusion}));
}

function remoteDeliveryCard(run) {
  const workflow = run.workflow;
  if (!workflow?.development?.remote_pr) return "";
  const delivery = run.remote_delivery;
  const events = workflow.stages.find((step) => step.id === "development")?.remote_events ?? [];
  const checks = workflow.stages.filter((step) => step.remote_ci);
  const pullStates = new Map((run.github_subscription?.repositories ?? []).map((row) => [row.repo, row]));
  const columns = ["仓库", "PR", "候选分支", "提交"];
  if (pullStates.size) columns.push("当前 PR 状态");
  return card("远程 PR 与 CI", `
    ${delivery ? `
      <p class="mono group-id">${esc(delivery.group.id)}</p>
      ${table(columns, delivery.repositories.map((repo) => {
        const cells = [esc(repo.repository), esc("#" + repo.pull), `<code>${esc(repo.branch)}</code>`, shortVersion(repo.commit)];
        if (pullStates.size) {
          const observed = pullStates.get(repo.repo);
          const state = observed?.pull === repo.pull ? observed : null;
          const prLabels = {open: "已打开", closed: "已关闭", merged: "已合并", changed: "基线或候选已变化"};
          const label = state?.merged && state.state === "closed" ? prLabels.merged : (prLabels[state?.state] ?? "待核对");
          const stamp = githubSubscriptionTime(state?.updated_at);
          cells.push(`${label}${stamp ? `<small>${stamp}</small>` : ""}`);
        }
        return cells;
      }))}
    ` : ""}
    ${githubSubscriptionDetail(run)}
    ${events.length ? `
      <details class="details"><summary>远端写入记录</summary>
      ${table(["动作", "仓库", "提交", "结果"], events.map((item) => [
        item.action === "push" ? "推送候选分支" : "创建 PR", esc(item.repo), shortVersion(item.commit),
        item.status === "confirmed" ? "已确认" : "结果未确认",
      ]))}</details>
    ` : ""}
    ${checks.map((step) => `<div class="rail-item"><h3>${esc(step.role)}岗核对</h3>
      ${table(["仓库", "CI 回执", "CI 提交", "结果"], step.remote_ci.repositories.flatMap((repo) =>
        ciRows(repo).map(ci => [esc(repo.repository), esc(ci.name),
          shortVersion(ci.commit), ci.result === "success" ? "通过" : esc(ci.result)])))}</div>`).join("")}
  `);
}

function repairGroup(group, label) {
  return group ? `<div class="rail-item"><h3>${esc(label)}</h3>
    <p class="mono group-id">${esc(group.id)}</p>
    ${table(["仓库", "固定基线", "候选提交"], group.commits.map(({repo, base, commit}) =>
      [esc(repo), shortVersion(base), shortVersion(commit)]),true)}</div>` : "";
}

function repairCard(run) {
  const skill = run.workflow?.repair_skill;
  const attempts = run.workflow?.repairs ?? [];
  if (!skill && !attempts.length) return "";
  const latest = attempts.at(-1);
  const blocked = run.workflow.status === "blocked";
  const exhausted = blocked && latest?.status === "failed" && skill && attempts.length >= skill.max_attempts;
  const project = data.requirements[run.requirement].project;
  const ledger = data.repair_skills?.[project];
  const evidence = [...attempts].reverse().map((attempt, index) => {
    const {failure, skill: frozenSkill, prior_group: prior, fixed_group: fixed} = attempt;
    const outcome = attempt.error ?? attempt.detail;
    const business=failure?.failure_kind==="business";
    const rpc=["project_rpc","network_rpc"].includes(failure?.failure_kind);
    const stage=rpc?"跨服务预验":business?"业务验收":repairStages[attempt.stage] ?? "跨仓联调";
    return `<details class="details"${index === 0 ? " open" : ""}>
      <summary>第 ${esc(attempt.number)} 次修复 · ${badge("repair_" + attempt.status)}</summary>
      <div class="rail-item"><h3>${esc(stage)}失败回执</h3>
        ${rpc ? projectFailure(run,attempt,{esc}) : business ? businessFailure(run,failure,{esc}) : failure ? `<p>${esc(failure.suite)} · 退出码 ${esc(failure.returncode)}
          ${failure.at ? ` · ${esc(time(failure.at))}` : ""}</p>
          ${failure.script_sha256 ? `<p class="micro">固定联调脚本 SHA-256 · <span class="mono">${esc(failure.script_sha256)}</span></p>` : ""}
          ${pre(failure.output || "联调检查未产生文本输出。")}` : ""}
        ${frozenSkill?.version && failure?.failure_kind!=="network_rpc" ? `<p class="micro">${rpc?"返修策略":"使用修复 Skill"} · <span class="mono">${esc(frozenSkill.version)}</span></p>` : ""}
        ${outcome ? `<p class="body-text">${esc(outcome)}</p>` : ""}</div>
      ${repairGroup(prior, "失败提交组")}
      ${repairGroup(fixed, "修复提交组")}</details>`;
  }).join("");
  const business=latest?.failure?.failure_kind==="business";
  const rpc=["project_rpc","network_rpc"].includes(latest?.failure?.failure_kind);
  const team=rpc && data.product_teams?.find(t=>t.projects.includes(project));
  return card(rpc?"跨服务自动返修":business?"业务验收自动修复":"联调自动修复",
    (skill ? `<p>需求 v${esc(run.version)} · 修复 Skill <span class="mono">${esc(business?latest.skill?.version:skill.version)}</span> ·
      已使用 ${esc(attempts.length)}/${esc(skill.max_attempts)} 次自动修复</p>` : "") +
    (exhausted ? '<p class="lead">已达到自动修复次数上限，请核对最后一次失败回执。</p>' : "") +
    (evidence || empty("联调失败后，平台会在原需求和已授权文件范围内交回本机开发岗。")),
    team ? link("查看协同进度",teamRoute(team.id,run.requirement,run.version,"qa"),"small") :
      ledger ? link("查看修复 Skill", "capability/" + encodeURIComponent(project), "small") : "");
}

function testEnvironment(workspace, run) {
  return workspace.test_environments?.[workspace.requirements[run.requirement]?.project];
}

function preproductionEnvironment(workspace, run) {
  return workspace.preproduction_environments?.[workspace.requirements[run.requirement]?.project];
}

function shortVersion(sha) {
  return `<span class="mono" title="${esc(sha)}">${esc(sha.slice(0, 12))}</span>`;
}

function deploymentChecks(title, receipt) {
  if (!receipt) return `<div class="rail-item"><h3>${esc(title)}</h3><p>尚无验收回执</p></div>`;
  const checks = (receipt.checks ?? []).map((check) => `<details class="details">
    <summary>${esc(check.suite)} · ${check.returncode == null ? "未启动" : `退出码 ${esc(check.returncode)}`}
    ${check.elapsed_ms == null ? "" : ` · ${esc(check.elapsed_ms)} ms`}</summary>
    ${check.error ? `<p class="body-text">${esc(check.error)}</p>` : ""}${pre(check.output || "没有文本输出。")}</details>`).join("");
  return `<div class="rail-item"><div class="actions"><h3>${esc(title)}</h3>${badge(receipt.passed ? "verified" : "failed")}</div>
    ${receipt.at ? `<p class="micro">${esc(time(receipt.at))}</p>` : ""}
    ${receipt.error ? `<p class="body-text">${esc(receipt.error)}</p>` : ""}${checks}</div>`;
}

function deploymentRollback(rollback, releases) {
  const target = rollback.group ?? releases[rollback.target]?.group.id;
  const targetLabel = `${target || "初始状态"}${rollback.target ? ` · ${rollback.target}` : ""}`;
  return `<div class="rail-item"><div class="actions"><h3>自动回滚</h3>
    ${badge(rollback.passed === true ? "verified" : rollback.passed === false ? "failed" : "test_deploy_rolling_back")}</div>
    <p class="body-text">${rollback.passed ? "已恢复到" : "恢复目标"} · ${esc(targetLabel)}</p>
    ${rollback.error ? `<p class="body-text">${esc(rollback.error)}</p>` : ""}
    ${deploymentChecks("恢复后验收", rollback.receipt)}</div>`;
}

function deploymentRemoteEvidence(release) {
  if (!release.remote_evidence) return "";
  const phases = [["安装前复核", release.remote_preflight], ["环境验收确认前复核", release.remote_acceptance]];
  return `<div class="rail-item"><h3>远程 PR 与 CI 证据</h3>
    <p class="micro">双岗证据 SHA-256 · <span class="mono">${esc(release.remote_evidence.sha256)}</span></p>
    ${release.test_remote_verification_sha256 ? `<p class="micro">来源测试部署复核 SHA-256 ·
      <span class="mono">${esc(release.test_remote_verification_sha256)}</span></p>` : ""}
    ${phases.map(([label, receipt]) => `<details class="details"><summary>${label} · ${receipt ? "已核验" : "无通过回执"}</summary>
      ${receipt ? table(["仓库", "PR", "CI 运行", "固定提交"], receipt.repositories.flatMap((repo) =>
        ciRows(repo).map(ci => [esc(repo.repository), esc("#" + repo.pull), esc(ci.name),
          shortVersion(ci.commit)]))) : "<p>该阶段暂无已通过的远程回执。</p>"}</details>`).join("")}
    </div>`;
}

function deploymentAttempt(release, releases, open, {
  environment = "test", status = badge("test_deploy_" + release.status), extra = "",
} = {}) {
  const installed = new Map((release.installed ?? []).map((item) => [item.repo, item]));
  if (release.rollout?.canary || (release.rollout && release.status === "passed" && deploymentState(release)[1] !== "success")) {
    const [label, tone] = deploymentState(release);
    status = `<span class="badge ${tone ?? ""}">${label}</span>`;
  }
  const rollback = release.rollback ?? (release.status === "rolling_back" ? {target: release.previous} : null);
  const canReplay = canEdit() && ["passed", "rolled_back", "failed", "rollback_failed"].includes(release.status);
  const replay = btn("复盘此部署", "replay_release_skill", {run: release.run, environment, release: release.id}, "small", canReplay);
  const triage = release.triage;
  const rows = release.group.commits.map(({repo, base, commit}) => {
    const item = installed.get(repo);
    return [esc(repo), shortVersion(base), shortVersion(commit), item ? `${shortVersion(item.commit)}
      <details class="details"><summary>查看安装回执</summary>
        <small>安装时间 · ${esc(time(item.installed_at))}</small>
        <small>安装基线 · ${shortVersion(item.base)}</small>
        <small>制品 SHA-256 · <span class="mono">${esc(item.artifact_sha256)}</span></small>
        <small>树 SHA-256 · <span class="mono">${esc(item.tree_sha256)}</span></small></details>` : "未记录"];
  });
  return `<details class="details" data-release-evidence="attempt-${esc(release.id)}"${open ? " open" : ""}>
    <summary>${esc(time(release.created_at))} · ${status}</summary>
    <p class="micro body-text">部署 ${esc(release.id)} · 提交组 ${esc(release.group.id)}</p>
    ${release.approval ? `<p class="micro body-text">审批记录 · <code class="mono">${esc(release.approval)}</code></p>` : ""}
    ${release.test_rollout_sha256 ? `<p class="micro body-text">来源测试环境分服务回执 SHA-256 · <code class="mono">${esc(release.test_rollout_sha256)}</code></p>` : ""}
    ${extra}
    ${serviceRollout(release,{esc,time,claimButton:environment === "test" ? btn : null})}
    ${release.error && release.error !== release.rollout?.error ? `<p class="body-text">${esc(release.error)}</p>` : ""}
    ${table(["仓库", "基线", "计划提交", "安装提交与回执"], rows)}
    ${deploymentRemoteEvidence(release)}
    ${deploymentChecks("自动验收", release.acceptance)}
    ${rollback ? deploymentRollback(rollback, releases) : ""}
    ${triage || replay ? `<div class="rail-item actions">
      ${triage ? `<p class="body-text">首次研判 · ${esc(releaseDecisions[triage.decision] ?? triage.decision)}
        · Skill <span class="mono">${esc(triage.version)}</span></p>` : ""}${replay}</div>` : ""}</details>`;
}

function testDeploymentCard(run) {
  const group = run.commit_group;
  if (!group || !runPermission(data, run, "test", "read")) return "";
  const env = testEnvironment(data, run);
  const releases = env?.releases ?? {};
  const active = releases[env?.active];
  const healthy = releases[env?.healthy];
  const projectReleases = Object.values(releases);
  const deploying = projectReleases.find((release) => ["queued", "installing", "accepting", "rolling_back"].includes(release.status));
  const attempts = projectReleases.filter((release) => release.run === run.key)
    .reverse().sort((a, b) => b.created_at.localeCompare(a.created_at));
  const currentGroup = [active, healthy].some((release) => release?.group.id === group.id);
  const lastAttempt = attempts.find((release) => release.group.id === group.id);
  const staged = run.workflow?.staged_services === true || lastAttempt?.rollout;
  const running = staged ? activeRelease(env) : active;
  const eligible = run.test_deployment_eligible ?? (run.status === "tracked_verified" && run.integration_validation?.passed);
  const ready = eligible && !holdsCompletion(run) && group.commits.length > 1 && !deploying && !currentGroup;
  const approval = run.test_approval_required ? approvedTestRelease(run) : null;
  const canDeploy = ready && runPermission(data, run, "test", "deploy") &&
    (!run.test_approval_required || !!approval);
  const payload = approval ? {run: run.key, approval: approval.id} : {run: run.key};
  const deployLabel = lastAttempt?.status === "passed" ? "重新部署到测试环境" : lastAttempt ? "重试部署" : "部署到测试环境";
  const deploy = btn(deployLabel, "deploy_test", payload, "primary small", canDeploy) ||
    testApprovalRequest(data, run, caseUI(), ready);
  return card("测试环境部署", `<div class="stack">
    <div class="rail-item">
      ${staged ? stagedPolicy(run) + liveGroup(env,{esc}) : `<div class="actions"><h3>当前完整组</h3>${active ? badge("test_deploy_" + active.status) : ""}</div>`}
      ${running ? `
      ${staged ? "" : `<p class="mono">${esc(running.group.id)}</p>`}
      ${table(["仓库", "基线", "当前提交"], running.group.commits.map(({repo, base, commit}) =>
        [esc(repo), shortVersion(base), shortVersion(commit)]))}` : staged && env ? "" : "<p>当前无完整部署。</p>"}
      ${healthy && healthy.id !== active?.id ? `<p class="micro body-text">最近验收通过组 · ${esc(healthy.group.id)}</p>` : ""}
      ${deploying && deploying.run !== run.key ? `<p>此项目正在处理另一项测试环境部署。${badge("test_deploy_" + deploying.status)}</p>` : ""}</div>
    ${run.workflow?.test_deployment_error ? `<p class="body-text">自动部署未排队 · ${esc(run.workflow.test_deployment_error)}</p>` : ""}
    <div><h3>本交付部署记录</h3>${attempts.length ? attempts.map((release, index) => deploymentAttempt(release, releases, index === 0)).join("") :
      '<p class="lead">本交付暂无部署记录。</p>'}</div></div>`, deploy) + testApprovalCard(data, run, caseUI());
}

function preproductionBadge(status) {
  const label = "preproduction_" + status;
  return badge(Object.hasOwn(labels, label) ? label : "test_deploy_" + status);
}

function preproductionReview(run, release) {
  const {requested, decision} = release;
  const pending = release.status === "awaiting_approval";
  const sourceObsolete = Object.hasOwn(run, "preproduction_source") && release.test_release !== run.preproduction_source;
  const payload = {run: run.key, release: release.id};
  const mayReview = runPermission(data, run, "preproduction", "approve");
  const self = requested?.id === data.actor.id && requested?.kind !== "employee";
  return `<p class="micro body-text">测试来源 · <span class="mono">${esc(release.test_release)}</span></p>
    ${requested ? `<p class="body-text">申请人 · ${esc(requested.name || requested.id)} · ${esc(time(requested.at))}</p>` : ""}
    ${decision ? `<p class="body-text">审批人 · ${esc(decision.name || decision.id)} · ${esc(time(decision.at))}
      · ${decision.decision === "approved" ? "批准" : "驳回"}</p>
      ${decision.note ? `<p class="body-text">审批说明 · ${esc(decision.note)}</p>` : ""}` : ""}
    ${pending && sourceObsolete ? '<p class="body-text">测试来源已失效。</p>' : ""}
    ${pending && mayReview && self ? '<p class="micro body-text">请由另一位有审批权限的成员处理。</p>' : ""}
    ${pending && mayReview && !self ? `<div class="actions">
      ${btn("批准并部署", "ui:approve_preproduction", payload, "primary small", !sourceObsolete)}
      ${btn("驳回", "ui:reject_preproduction", payload, "small")}</div>` : ""}`;
}

function preproductionCard(run) {
  if (!runPermission(data, run, "preproduction", "read")) return "";
  const env = preproductionEnvironment(data, run);
  const releases = env?.releases ?? {};
  const active = releases[env?.active];
  const healthy = releases[env?.healthy];
  const source = run.preproduction_source;
  const projectReleases = Object.values(releases);
  const attempts = projectReleases.filter((release) => release.run === run.key)
    .reverse().sort((a, b) => b.created_at.localeCompare(a.created_at));
  const sourceInUse = projectReleases.some((release) => release.test_release === source && (
    ["awaiting_approval", "queued", "installing", "accepting", "rolling_back"].includes(release.status) ||
    (release.status === "passed" && [env?.active, env?.healthy].includes(release.id))));
  const request = btn("申请预发布", "request_preproduction", {run: run.key}, "primary small",
    runPermission(data, run, "preproduction", "request") && runPermission(data, run, "test", "read") && !!source && !sourceInUse);
  return card("预发布晋级", `<div class="stack">
    <div class="rail-item"><div class="actions"><h3>当前预发布组</h3>${active ? preproductionBadge(active.status) : ""}</div>
      ${active ? `<p class="mono body-text">${esc(active.group.id)} · ${esc(active.id)}</p>
        ${table(["仓库", "基线", "当前提交"], active.group.commits.map(({repo, base, commit}) =>
          [esc(repo), shortVersion(base), shortVersion(commit)]))}` : "<p>当前无完整预发布组。</p>"}
      ${healthy && healthy.id !== active?.id ? `<p class="micro body-text">最近验收通过组 · ${esc(healthy.group.id)}</p>` : ""}</div>
    <div><h3>本交付晋级记录</h3>
      ${source ? `<p class="micro body-text">当前可晋级的测试来源 · <span class="mono">${esc(source)}</span></p>` :
        '<p class="micro body-text">当前暂无可晋级的测试验收记录。</p>'}
      ${attempts.length ? attempts.map((release, index) =>
        deploymentAttempt(release, releases, index === 0 || release.status === "awaiting_approval", {
          environment: "preproduction",
          status: preproductionBadge(release.status),
          extra: preproductionReview(run, release),
        })).join("") : '<p class="lead">本交付暂无晋级记录。</p>'}</div></div>`, request,
    "审批后将已通过测试环境验收的提交组部署到本地隔离的预发布环境");
}

const traceCategories = {correction: "纠正", context: "补充上下文", progress: "请求推进"};
const traceOperations = {start_workflow: "启动岗位接力", retry_workflow: "请求重试",
  retry_precheck_feedback: "按预检回执修复", switch_model: "模型接棒",
  native_recovery_queued: "自动恢复已排队", native_recovery_attention: "等待负责人接管", native_recovery_manual: "负责人接管",
  native_recovery_guidance_acknowledged: "已确认冻结接管指引", native_client_cancelled: "客户端已释放失效任务"};
const traceStages = {development: "开发", review: "研发联调", test: "测试验收"};
const traceOutcomes = {recorded: "已有回执", rejected: "补丁未采用", truncated: "响应截断", check_failed: "仓库预检未通过"};
const frictionStatuses = {pending: "待复核", confirmed: "已确认", excluded: "已排除"};

function traceEventLabel(event) {
  if (event.kind === "operation") return traceOperations[event.action];
  if (event.kind === "feedback") return traceCategories[event.category];
  if (event.kind === "check") return traceStages[event.stage];
  return "模型请求";
}

function traceReferenceLabel(event) {
  const label = traceEventLabel(event);
  if (event.kind === "check") {
    const status = event.passed == null ? "暂无回执" : event.passed ? "通过" : "未通过";
    const commit = Object.values(event.commits)[0];
    const source = commit ? commit.slice(0, 10) : event.group?.slice(-10);
    return [label, status, source, time(event.at), event.id.slice(-6)].filter(Boolean).join(" · ");
  }
  if (event.kind === "model") return [label, traceOutcomes[event.outcome], event.request, event.repo].filter(Boolean).join(" · ");
  return [label, time(event.at)].filter(Boolean).join(" · ");
}

function traceEventDetails(event, references) {
  if (event.kind === "feedback") {
    const reference = references.get(event.reference);
    const label = reference ? traceReferenceLabel(reference) : event.reference;
    return `<p class="body-text">${esc(event.note)}</p>${label ? `<p class="micro body-text">关联 · ${esc(label)}</p>` : ""}`;
  }
  if (event.kind === "operation") return [traceStages[event.stage], event.checkpoint, event.executor?.id].filter(Boolean).map(value =>
    `<p class="micro">${esc(value)}</p>`).join("");
  if (event.kind === "check") {
    const status = event.passed == null ? "暂无回执" : event.passed ? "verified" : "failed";
    return `<p>${badge(status)}</p>${event.group ? `<p class="mono">${esc(event.group)}</p>` : ""}
      ${Object.entries(event.commits).map(([repo, commit]) => `<p class="mono">${esc(repo)} · ${esc(commit)}</p>`).join("")}`;
  }
  return `<p class="micro body-text">${esc([event.repo, event.model, traceOutcomes[event.outcome]].filter(Boolean).join(" · "))}</p>
    <p class="mono">${esc(event.request)}</p>${event.retry_of ? `<p class="micro mono">原请求 · ${esc(event.retry_of)}</p>` : ""}
    ${event.precheck_input ? `<p class="micro mono">引用失败预检 · ${esc(event.precheck_input.request)} · ${esc(event.precheck_input.suite)}</p>` : ""}
    ${event.commit ? `<p class="mono">${esc(event.commit)}</p>` : ""}
    ${(event.knowledge_versions ?? []).map(item => `<p class="micro mono">知识 ${esc(item.id)} · v${esc(item.version)}</p>`).join("")}`;
}

function deliveryTraceCard(run) {
  const trace = run.trace;
  if (!trace) return "";
  const references = new Map(trace.events.map(event => [event.id, event]));
  const rows = trace.events.map(event => `<article class="rail-item">
    <h3>${esc(traceEventLabel(event))}</h3>
    <p class="micro body-text">${esc([event.actor.name, event.round ? `第 ${event.round} 轮` : "", time(event.at)].filter(Boolean).join(" · "))}</p>
    ${traceEventDetails(event, references)}</article>`).join("");
  const summary = `流程操作 ${trace.counts.operation} · 人工反馈 ${trace.counts.feedback} · 模型请求 ${trace.counts.model} · 检查 ${trace.counts.check}`;
  const body = rows ? `<details class="details"><summary>查看交付轨迹${trace.truncated ? "（最近 100 条）" : ""}</summary>${rows}</details>`
    : empty("暂无新记录。岗位操作、模型回执和人工反馈会显示在这里。");
  return card("交付轨迹", body, btn("记录人工反馈", "ui:record_delivery_feedback", {run: run.key}, "small", canEdit()),
    `需求 v${trace.version} · ${summary}`);
}

function deliveryFrictionCard(run) {
  const board = run.friction;
  if (!board) return "";
  const rows = board.candidates.map((row, index) => {
    const label = row.category === "progress" ? "重复请求推进" : traceCategories[row.category];
    const history = row.history.map(review => `<div class="rail-item">
      <p class="micro body-text">复核 ${esc(review.revision)} · ${esc(frictionStatuses[review.status])} · ${esc(review.actor.name)} · ${esc(time(review.at))}</p>
      ${review.classification ? `<p class="micro">${esc(board.classifications[review.classification])}</p>` : ""}
      <p class="body-text">${esc(review.reason)}</p>
      ${review.knowledge ? '<p class="micro">已关联本轮固定知识的复发</p>' : ""}</div>`).join("");
    const payload = {run: run.key, candidate: row.id};
    const latest = row.history.at(-1);
    const canPropose = latest?.status === "confirmed" && ["knowledge_missing", "knowledge_outdated"].includes(latest.classification);
    return `<details class="details"${index === 0 && row.status === "pending" ? " open" : ""}>
      <summary>${esc(label)} · ${esc(frictionStatuses[row.status])}${row.revision ? ` · 复核 ${esc(row.revision)}` : ""}</summary>
      ${row.feedback.map(note => `<div class="rail-item"><p class="body-text">${esc(note.note)}</p>
        <p class="micro body-text">${esc(note.actor.name)} · ${esc(time(note.at))}</p></div>`).join("")}
      <div class="rail-item"><h3>关联回执</h3><p class="micro">${esc(traceEventLabel(row.reference))} · ${esc(time(row.reference.at))}</p>
      ${traceEventDetails(row.reference)}</div>
      ${history ? `<details class="details"><summary>${row.revision > row.history.length ? "查看最近 10 条复核记录" : "查看复核记录"}</summary>${history}</details>` : ""}
      ${canEdit() ? `<div class="actions">
        ${btn("确认摩擦", "ui:review_delivery_friction", {...payload, status: "confirmed"}, "small")}
        ${btn("排除候选", "ui:review_delivery_friction", {...payload, status: "excluded"}, "small")}
        ${canPropose ? btn("提交知识候选", "ui:propose_delivery_knowledge", {...payload, revision: row.revision}, "small") : ""}
      </div>` : ""}
    </details>`;
  }).join("");
  const summary = `需求 v${board.version} · 待复核 ${board.counts.pending} · 已确认 ${board.counts.confirmed} · 已排除 ${board.counts.excluded}`;
  const body = rows || empty("暂无证据满足识别条件的反馈。");
  return card("交付摩擦", body + (board.truncated ? '<p class="micro">优先显示待复核候选，本页显示前 60 条。</p>' : ""), "", summary);
}

function trackedDetails(run) {
  const req = data.requirements[run.requirement];
  const isCurrent = run.status !== "superseded";
  const readTest = runPermission(data, run, "test", "read");
  const validate = run.release_evidence ? "" :
    btn("运行仓库测试", "tracked_validate", {run: run.key}, "",
    isCurrent && runPermission(data, run, "test", "test") && !run.workflow &&
    run.tasks.every((task) => task.change));
  const rows = run.tasks.map((task) => [
    esc(task.repo), shortVersion(task.base),
    task.change ? `${shortVersion(task.change.commit)}
       <small>${task.change.file_count} 个变更文件</small>` : "等待登记",
    badge(task.status),
    btn("登记提交", "ui:tracked_commit", {run: run.key, repo: task.repo}, "small",
      isCurrent && !run.workflow?.development && repositoryWritePermission(data, req.project, [task.repo])) +
      " " + btn("复制提交", "ui:copy_commit", {commit: task.change?.commit}, "small", !!task.change?.commit),
  ]);
  const evidence = run.validation?.map((record) =>
    `<div class="rail-item"><h3>${esc(record.repo)} · ${esc(record.commit.slice(0, 12))}</h3>
      <p>${badge(record.passed ? "verified" : "failed")} · ${esc(record.suite || "本地验收")} · 退出码 ${record.returncode} · ${esc(time(record.at))}</p>
      <details class="details"><summary>测试输出</summary>${pre(record.output || "测试没有产生文本输出。")}</details></div>`).join("");
  const change = run.tasks.filter((task) => task.change).map((task) =>
    `<details class="details"><summary>${esc(task.repo)} · Git 差异</summary>
      ${pre(task.change.diff)}
      ${task.change.diff_truncated ? '<p class="micro">仅展示前 24,000 个字符。</p>' : ""}</details>`).join("");
  const source = data.projects[req.project]?.mode === "new" ? "托管 Git 仓库" : "已登记 Git 仓库";
  const business=readTest ? businessPanel(req,requirementVersion(req,run.version),run) : "";
  const needsReply=readTest && needsAssistance(run);
  const gateBlocked=business && holdsCompletion(run) && run.business_gate?.status!=="pending";
  const startWithTeam=readTest && run.status!=="superseded" && !run.tasks.some(t=>t.change) &&
    (isOwner() || run.workflow?.status==="active");
  const primary=needsReply?"workflow":gateBlocked?"tests":startWithTeam?"workflow":"overview";
  return heading("交付中心", req.title+" · "+req.id+" · v"+run.version, validate + link("查看本轮需求", `requirements/${encodeURIComponent(req.id)}/${run.version}`) +
    btn("回到交付列表", "ui:close_tracked")) +
    journey(req,run.version,run,primary) +
    deliverySections(run.key, [
      ["overview", "提交与需求", `${completionCard(run, caseUI())}
      ${documentOrigin(data, req.id, run.version, run, {esc,time})}
      ${card(`${run.id} · 需求 v${run.version}`, `<div class="re-commits">${table(["仓库", "开发基线", "关联提交", "状态", "操作"], rows)}</div>`, gateBadge(run)||badge(run.status),
        `${source} · 测试在固定提交的独立快照上执行`)}
      ${githubIssueEvidence(data, req.id, caseUI(), run.version)}
      ${readTest ? frozenRequirementDesign(run, {esc, card, table, time}) : ""}`],
      ["acceptance", "跨仓验收", readTest ? releaseEvidenceCard(run, {...caseUI(), environment:testEnvironment(data,run),
        project:data.projects[req.project], mapLink:value=>serviceMapEntry(data.projects[req.project],value)}) : ""],
      ["workflow", needsReply?"员工求助与执行":"执行与联调", readTest ? assistanceCard(run,caseUI()) + gateSummary(run,{esc}) +
        (business && run.workflow?.repairs?.length ? repairCard(run) + workflowCard(run) : workflowCard(run) + repairCard(run)) + developmentCard(run) +
        integrationCard(run) + remoteDeliveryCard(run) + handoffCard(run) : ""],
      ["subscriptions", "订阅与补收", readTest ? subscriptionMonitorCard(run, {esc,card}) : ""],
      ["approval", "门禁与审批", (readTest ? qualityGateCard(run, caseUI()) +
        qualityGateSkillSource(run, caseUI(), req.project, data.quality_gate_skills?.[req.project]) : "") +
        modelApprovalsCard(run)],
      ["release", "演练与基线", rehearsalPanel(testDeploymentCard(run) + preproductionCard(run), run.key, esc,
        pathParts()[2] === "section" && pathParts()[3] === "release") + (readTest ? managedBaselineCard(run, data, caseUI()) : "")],
      ["tests", business ? "业务验收与测试" : "代码与测试", business + `<div class="grid-two">${card("实际代码差异", change || empty("登记 Git 提交后可查看实际代码差异。"))}
      ${readTest ? `<div id="delivery/${esc(encodeURIComponent(run.key))}/quality-gates/tests" tabindex="-1">
        ${card("本地测试回执", evidence || empty(run.validation_error || "登记提交后可运行仓库预设测试。"))}</div>` : ""}</div>`],
      ["improve", "轨迹与改进", `${deliveryTraceCard(run)}
      ${deliveryFrictionCard(run)}
      ${conversationTurnsCard(run, {esc, card, table})}
      ${improvementCard(run, {esc, btn, card, time, table, link, project: data.requirements[run.requirement]?.project,
        precheck: {...precheckEventLinks(data, run),
          available: isOwner() && isCurrent && !!data.precheck_evaluation_options?.[req.project]?.length},
        canEdit: canEdit(), repairLabels: {arms: repairArmLabels, outcomes: repairComparisonOutcomes,
          reasons: repairComparisonReasons, verdicts: repairComparisonVerdicts, skills: repairSkillStates}})}
      ${templateImprovementCard(run, {esc, btn, card, empty, canEdit: canEdit(), isOwner: isOwner(), actor: data.actor.id})}
      ${knowledgeEvolutionCard(run, {esc, btn, card, empty, time, canEdit: canEdit(), isOwner: isOwner(), actor: data.actor.id})}`.trim()],
      ["history", "交付列表", trackedLinks()],
    ], pathParts()[2] === "section" ? pathParts()[3] : null, primary);
}

function delivery() {
  const [, key, focusedCase] = pathParts();
  const selected = data.runs[key];
  if (selected?.kind === "tracked") return trackedDetails(selected);
  if (key && !selected) return unavailableDelivery();
  const run = selected ?? caseRun();
  const req = data.requirements["REQ-042"];
  const status = next(run, req);
  const tracked = trackedLinks();
  if (!run) return heading("交付中心", entry("delivery")[2], status.button ?? "") +
    `<div class="stack">${tracked}${card(req?.title ?? "尚无演练交付", empty(status.detail))}</div>`;
  return caseDelivery(data, run, casePageUI(run), focusedCase) + (key ? "" : `<div class="lead">${tracked}</div>`);
}

function unavailableDelivery() {
  return heading("交付中心", "交付证据不存在或超出当前范围", link("返回交付中心", "delivery"));
}

function task() {
  const [, key, id, scenario] = pathParts();
  const run = data.runs[key];
  return run && run.kind !== "tracked" ? caseTask(data, run, id, scenario, casePageUI(run)) : unavailableDelivery();
}

function release() {
  const [, key, scenario] = pathParts();
  const run = data.runs[key];
  return run && run.kind !== "tracked" && runPermission(data, run, "test", "read")
    ? caseRelease(data, run, scenario, casePageUI(run)) : unavailableDelivery();
}

function knowledge() {
  return caseKnowledge(data, knowledgeResult, {...caseUI(), scope: knowledgeScope(data, knowledgeFilters),
    pending: knowledgePending, error: knowledgeError});
}

async function loadKnowledge(filters = knowledgeFilters) {
  const request = ++knowledgeRequest;
  knowledgeFilters = knowledgeScope(data, filters);
  knowledgeResult = null;
  knowledgeError = "";
  knowledgePending = !!knowledgeFilters.project;
  render();
  if (!knowledgePending) return;
  try {
    const result = await api("/api/knowledge?" + knowledgeQueryString(knowledgeFilters));
    if (request === knowledgeRequest) knowledgeResult = result;
  } catch (error) {
    if (request === knowledgeRequest && error.status === 401) return showLogin({expired:true});
    if (request === knowledgeRequest) knowledgeError = error.message;
  } finally {
    if (request === knowledgeRequest) {
      knowledgePending = false;
      if (currentPage() === "knowledge") render();
    }
  }
}

function dispatchRunLink(run) {
  const title = data.requirements[run.requirement]?.title ?? run.requirement;
  return `<a href="#delivery/${encodeURIComponent(run.key)}">${esc(title)}</a> · v${esc(run.version)}`;
}

function dispatchClientTable(slots, deliveries) {
  if (!Array.isArray(slots)) return "";
  const rows = slots.flatMap((slot) => {
    if (typeof slot?.id !== "string" || !slot.id.trim() ||
        !["online", "working", "offline", "paused", "draining"].includes(slot.status)) return [];
    const run = (slot.status === "working" || slot.status === "draining") &&
      deliveries.find((item) => item.key === slot.run && item.workflow.status === "active");
    const step = run ? run.workflow.stages.find((item) => item.id === slot.stage &&
      item.executor?.transport === "process" && item.executor.id === slot.id) : null;
    const status = step ? slot.status : ({working: "online", draining: "paused"}[slot.status] ?? slot.status);
    return [[`<span class="mono">${esc(slot.id)}</span>`, badge("dispatch_client_" + status),
      step ? `${dispatchRunLink(run)}<small>${esc(step.role)}</small>` : "—"]];
  });
  return rows.length ? table(["执行客户端", "状态", "当前可见交付"], rows) : "";
}

function employeeDispatch(deliveries) {
  const {workers, local_model_slots: modelSlots, mode, clients, client_slots: slots, queue, watchdog, draining,
    maintenance: clientMaintenance} = data.native_dispatch ?? {};
  if (![workers, modelSlots].every((number) => Number.isSafeInteger(number) && number > 0)) return "";
  const clientStatus = mode === "process" && Number.isSafeInteger(clients?.online) && Number.isSafeInteger(clients?.configured)
    && clients.configured > 0 && clients.online >= 0 && clients.online <= clients.configured
    ? `<p>本机执行客户端 <strong>${clients.online}</strong> / ${clients.configured} 在线${clients.online < clients.configured ? " · 有客户端离线" : ""}</p>` : "";
  const maintenanceStatus = mode === "process" && Number.isSafeInteger(clientMaintenance?.accepting)
    && clientMaintenance.accepting >= 0 && Number.isSafeInteger(clientMaintenance.paused) && clientMaintenance.paused > 0
    ? `<p class="micro">已启用接单 <strong>${clientMaintenance.accepting}</strong> 个 · 暂停新接单 ${clientMaintenance.paused} 个</p>` : "";
  const {idle_seconds: idle, job_seconds: job, stalls, last_stall_at: lastStall} = watchdog ?? {};
  const lastStallLabel = typeof lastStall === "string" && Number.isFinite(Date.parse(lastStall))
    ? ` · 最近一次 · ${esc(time(lastStall))}` : "";
  const watchdogStatus = mode === "process" && [idle, job].every((number) => Number.isSafeInteger(number) && number > 0)
    && Number.isSafeInteger(stalls) && stalls >= 0
    ? `<p class="micro">本机服务监测 · 无进展上限 ${idle} 秒 · 单次任务上限 ${job} 秒
      · 本次服务启动后超时处置 <strong>${stalls}</strong> 次${lastStallLabel}</p>` : "";
  const queueStatus = Number.isSafeInteger(queue?.waiting) && Number.isSafeInteger(queue?.delayed)
    && Number.isSafeInteger(queue?.delay_seconds) && queue.delayed >= 0 && queue.waiting >= queue.delayed && queue.delay_seconds > 0
    ? `<p>等待派发 <strong>${queue.waiting}</strong> 项${queue.delayed
      ? ` · 滞留 <strong>${queue.delayed}</strong> 项（至少 ${queue.delay_seconds} 秒）` : ""}</p>` : "";
  const rows = deliveries.flatMap((run) => {
    const step = run.workflow.stages.find((stage) => stage.status !== "completed");
    if(step && needsAssistance(run) && runPermission(data,run,"test","read"))
      return [[dispatchRunLink(run),esc(run.assistance.role||step.role),assistanceLink(run,null,caseUI())]];
    const recoveryBlocked = run.workflow.status === "blocked" && recoveryBlocksOrdinaryRetry(step);
    if (!step || (run.workflow.status !== "active" && !recoveryBlocked)) return [];
    const status = step.status === "queued" ? "等待派发" : badge("flow_" + step.status);
    const reservation = mode === "process" && run.workflow.status === "active" && draining?.run === run.key && draining.stage === step.id
      ? '<p class="micro">等待正在执行的任务结束，再独占执行</p>' : "";
    return [[dispatchRunLink(run), esc(step.role), status + reservation + workflowExecutorNote(step.executor) +
      workflowRecoveryNote(step.recovery) + workflowHandoverButton(run, step)]];
  });
  return card("岗位派发", `<div class="stack"><p>岗位并发上限 <strong>${workers}</strong> · 本机 Qwen 每实例开发任务上限 <strong>${modelSlots}</strong></p>
    ${clientStatus}${maintenanceStatus}${watchdogStatus}${mode === "process" ? dispatchClientTable(slots, deliveries) : ""}${queueStatus}
    ${rows.length ? table(["需求版本", "当前岗位", "状态"], rows, true) : empty("当前可见范围内暂无进行中或需要处理的岗位交付。")}</div>`);
}

function employees() {
  const deliveries = Object.values(data.runs).filter((run) => run.workflow);
  const roles = ["产品", "业务系统开发", "研发", "测试"];
  const configured = roles.every((role) => data.agents.some((person) => person.role === role));
  const configure = btn("配置默认岗位", "configure_employees", {}, "primary", isOwner() && !configured);
  return heading("AI 员工", entry("employees")[2], configure + link("查看能力中心", "capability")) +
    `<div class="stack">${employeeDispatch(deliveries)}
    ${data.agents.length ? searchable("people-query","查找 AI 员工、岗位或负责的需求",
      `<div class="employee-grid">${data.agents.map((person) => {
        const tasks=deliveries.flatMap(run=>run.workflow.stages.filter(step=>
          step.assignee?.name===person.name && step.assignee.role===person.role).map(step=>({run,step})));
        const active=tasks.filter(({step})=>!["completed","superseded"].includes(step.status));
        const links=tasks.map(({run,step})=>`<li><a href="#delivery/${encodeURIComponent(run.key)}/section/workflow">
          ${esc(data.requirements[run.requirement]?.title || run.requirement)} · v${run.version}</a>
          ${badge("flow_"+step.status)}${runPermission(data,run,"test","read")?gateSummary(run,{esc}):""}</li>`);
        const style=roles.indexOf(person.role);
        return `<section class="card employee-profile" data-list-row="${esc(person.name)}" data-position="${style}">
          <header><span class="employee-icon">${icon(["requirements","delivery","capability","metrics"][style] || "employees")}</span>
          <div><h2>${esc(person.name)}</h2><small>${esc(person.role)}</small></div>
          <span class="employee-load">${active.length?`${active.length} 项跟进中`:"暂无待办"}</span></header>
          <p>${esc(person.skill)}</p>
          ${links.length?`<div class="employee-work"><h3>岗位任务 · ${links.length}</h3><ul>${links.join("")}</ul></div>`:""}
          <details><summary>工作原则与自主探索</summary>
            <h3>Soul</h3><p>${esc(person.soul)}</p>
            <h3>自主探索</h3><p>按命名空间策略使用交付证据和探索预算。</p></details>
        </section>`;
      }).join("")}</div>`) : card("员工目录", empty("当前命名空间暂无 AI 员工。"))}</div>`;
}

function releaseSkillEvaluation(evaluation) {
  const {cases} = evaluation;
  return `<div class="rail-item"><div class="actions"><h3>独立评测</h3>${badge(evaluation.eligible ? "verified" : "rejected")}</div>
    <p>基线 ${esc(evaluation.baseline_passed)}/${cases.length} · 候选 ${esc(evaluation.candidate_passed)}/${cases.length}</p>
    ${table(["场景", "基线", "候选", "预期", "候选结果"], cases.map(({title, baseline, candidate, expected}) => [
      esc(title), esc(releaseDecisions[baseline] ?? baseline), esc(releaseDecisions[candidate] ?? candidate),
      esc(releaseDecisions[expected] ?? expected), badge(candidate === expected ? "verified" : "failed"),
    ]))}</div>`;
}

function releaseSkillVersion(version, evaluation, project, activeVersion, open) {
  const {id, base_version: base, status, rules, source} = version;
  const canActivate = isOwner() && ["review", "rolled_back"].includes(status) && evaluation?.eligible && base === activeVersion;
  return `<details class="details"${open ? " open" : ""}>
    <summary><span class="mono">${esc(id)}</span> · ${badge(status)}</summary>
    <div class="rail-item">
      <p>${base ? `基于 <span class="mono">${esc(base)}</span> · ` : ""}${rules?.length
        ? `规则 · ${esc(rules.map((rule) => releaseDecisions[rule] ?? rule).join("、"))}` : "默认研判 · 人工核对"}</p>
      ${source ? `<h3>候选来源</h3><p class="body-text">${esc(releaseEnvironments[source.environment] ?? source.environment)}
        · <span class="mono">${esc(source.release)}</span> · 提交组 <span class="mono">${esc(source.group)}</span></p>
        <p class="body-text">${esc(releaseDecisions[source.signal] ?? source.signal)} · ${esc(source.employee)}
          ${source.at ? `· ${esc(time(source.at))}` : ""}</p>
        ${source.run ? `<a href="#delivery/${encodeURIComponent(source.run)}">查看来源交付</a>` : ""}` : ""}
    </div>
    ${version.artifact_sha256 && evaluation?.suite_sha256 && source?.receipt_sha256 ? `<details class="details">
      <summary>核对证据摘要</summary><p class="body-text">Skill 制品 · <span class="mono">${esc(version.artifact_sha256)}</span></p>
      <p class="body-text">固定场景集 · <span class="mono">${esc(evaluation.suite_sha256)}</span></p>
      <p class="body-text">来源回执 · <span class="mono">${esc(source.receipt_sha256)}</span></p></details>` : ""}
    ${evaluation ? releaseSkillEvaluation(evaluation) : ""}
    ${canActivate ? `<div class="rail-item">${btn("批准并启用此版本", "activate_release_skill", {project, version: id}, "primary small")}</div>` : ""}
  </details>`;
}

function selectedCapabilityProject(workspace) {
  const projects = Object.values(workspace.projects);
  return projects.find(({id}) => id === pathParts()[1]) ??
    projects.find(({id}) => Object.keys(workspace.precheck_skills?.[id]?.versions ?? {}).length) ??
    projects.find(({id}) => workspace.precheck_evaluations?.[id]) ??
    projects.find(({id}) => workspace.release_skills?.[id] || workspace.repair_skills?.[id]) ?? projects[0];
}

function capabilityProjectSelector(selected) {
  const projects = Object.values(data.projects);
  return selected ? `<div class="form"><label>能力项目
      <select id="release-skill-project">${projects.map(({id, name}) =>
        `<option value="${esc(id)}"${id === selected.id ? " selected" : ""}>${esc(name)}</option>`).join("")}</select>
    </label></div>` : "";
}

function releaseSkillCard(project) {
  if (!project) return card("发布复盘 Skill", empty("登记项目后可查看发布复盘记录。"));
  const ledger = data.release_skills?.[project];
  const activeVersion = ledger?.active_version ?? "baseline";
  const automatic = ledger?.policy === "automatic";
  const versions = Object.values(ledger?.versions ?? {}).filter(({id}) => id !== "baseline")
    .reverse().sort((a, b) => (b.created_at ?? b.source?.at ?? "").localeCompare(a.created_at ?? a.source?.at ?? ""));
  const replay = ledger?.last_replay;
  const replayEnvironments = replay?.environment === "test" ? data.test_environments : data.preproduction_environments;
  const replayRun = replayEnvironments?.[project]?.releases?.[replay?.release]?.run;
  const policy = btn(automatic ? "切换为人工审批" : "允许自动启用", "set_release_skill_policy",
    {project, policy: automatic ? "review" : "automatic"}, "small", isOwner());
  const rollback = btn("回退 Skill 版本", "rollback_release_skill", {project, version: activeVersion}, "small",
    isOwner() && activeVersion !== "baseline");
  return card("发布复盘 Skill", `<div class="rail-item actions"><p>生效版本 · <span class="mono">${esc(activeVersion)}</span></p>
      ${badge(automatic ? "自动启用" : "人工审批")}${policy}${rollback}</div>
    ${replay ? `<div class="rail-item"><h3>最近复盘</h3>
      <p class="body-text">${esc(releaseDecisions[replay.decision] ?? replay.decision)} · Skill <span class="mono">${esc(replay.version)}</span></p>
      <p class="body-text">${esc(releaseEnvironments[replay.environment] ?? replay.environment)}
        · <span class="mono">${esc(replay.release)}</span> · 提交组 <span class="mono">${esc(replay.group)}</span>
        ${replay.at ? `· ${esc(time(replay.at))}` : ""}</p>
      ${replayRun ? `<a href="#delivery/${encodeURIComponent(replayRun)}">查看复盘交付</a>` : ""}</div>` : ""}
    ${versions.length ? `<div class="rail-item"><h3>版本与评测</h3>${versions.map((version, index) =>
      releaseSkillVersion(version, ledger.evaluations?.[version.evaluation], project, activeVersion, index === 0)).join("")}</div>` :
      empty("可在交付中心复盘已结束的测试或预发布部署。")}`, "", "从测试与预发布的部署回执生成研判建议");
}

function repairSkillRegression(record) {
  const names = {diagnostic: "诊断修复方案", expected: "期望值修复方案", scoped: "表达式修复方案"};
  const details = Object.entries(record.details ?? {});
  return `<div class="rail-item">
    <div class="actions"><h4>${esc(record.title)}</h4>
      ${badge(record.passed === false ? record.verdict === "inconclusive" ? "结果未确认" : "未达标" : "通过")}</div>
    <p>${esc(record.requirement)} · v${esc(record.version)}</p>
    ${record.reason ? `<p>${esc(repairComparisonReasons[record.reason] ?? repairComparisonVerdicts[record.verdict])}</p>` : ""}
    ${table(["方案", "结果", "修复轮数", "耗时（秒）"], Object.entries(record.arms ?? {}).map(([name, arm]) =>
      [esc(names[name] ?? name), esc(repairComparisonOutcomes[arm.outcome] ?? "未记录"), esc(arm.attempts),
       esc(Number.isFinite(arm.elapsed_ms) ? (arm.elapsed_ms / 1000).toFixed(3) : "—")]))}
    ${details.length ? `<ul>${details.map(([name, detail]) =>
      `<li>${esc(names[name] ?? name)} · ${esc(detail)}</li>`).join("")}</ul>` : ""}
    <a href="#delivery/${encodeURIComponent(record.run)}">查看回归交付</a>
    <details class="details"><summary>回归证据摘要</summary>
      <p>失败提交组 · <span class="mono">${esc(record.prior_group)}</span></p>
      ${record.passed !== false && record.fixed_group ? `<p>通过提交组 · <span class="mono">${esc(record.fixed_group)}</span></p>` : ""}
      <p>固定检查点 SHA-256 · <span class="mono">${esc(record.checkpoint_sha256)}</span></p>
      <p>失败回执 SHA-256 · <span class="mono">${esc(record.receipt_sha256)}</span></p>
      <p>联调脚本 SHA-256 · <span class="mono">${esc(record.contract_sha256)}</span></p>
      <p>完整对照报告 SHA-256 · <span class="mono">${esc(record.comparison)}</span></p>
    </details>
    </div>`;
}

function repairSkillVersion(version, project, active, open, block) {
  const {id, source, evaluation, status} = version;
  const regressions = Object.values(version.regressions ?? {});
  const attempts = Object.values(version.unsuccessful_regressions ?? {}).reverse();
  const awaitingRegression = ["expected_field", "scoped_expression"].includes(version.strategy) && !regressions.length;
  const reviewable = ["review", "rolled_back"].includes(status);
  const exploration = data.repair_explorations?.[project];
  const budgetFull = exploration?.enabled && exploration.used_in_window >= exploration.daily_limit;
  const cases = Object.values(data.repair_skills[project]?.known_cases ?? {});
  const required = reviewable && !block && evaluation?.eligible && version.base_version === active;
  const jobs = Object.values(exploration?.jobs ?? {}).reverse();
  const known = (required || version.known_regressions ? cases : []).map(item => {
    const result = version.known_regressions?.[item.id];
    const pending = jobs.find(job => job.known_regression?.candidate === id && job.known_regression?.case === item.id
      && ["queued", "running"].includes(job.status));
    const queued = budgetFull ? "等待评测额度" : pending?.trigger === "automatic" ? "已自动排队" : "已排队";
    const status = pending ? pending.status === "queued" ? queued : "复测中" :
      !item.available ? "原始回执不可复核" : result ? result.passed ? "复测通过" : "复测未通过" : "待复测";
    return {item, result, pending, status};
  });
  const approve = isOwner() && required && !awaitingRegression
    && known.every(({item, result, pending}) => item.available && result?.passed && !pending && result.plan.current === active);
  return `<details class="details"${open ? " open" : ""}>
    <summary><span class="mono">${esc(id)}</span> · ${badge(status)}</summary>
    <div class="rail-item"><h3>${esc(repairStrategies[version.strategy] ?? version.strategy)}</h3>
      <p>基于 <span class="mono">${esc(version.base_version)}</span></p>
      ${version.guidance?.length ? `<ul>${version.guidance.map((item) => `<li class="body-text">${esc(item)}</li>`).join("")}</ul>` : ""}</div>
    ${source ? `<div class="rail-item"><h3>验证来源</h3>
      <p>${esc(source.requirement)} · v${esc(source.version)} · 第 ${esc(source.attempt)} 次修复</p>
      <p>失败提交组 · <span class="mono">${esc(source.prior_group)}</span></p>
      <p>通过提交组 · <span class="mono">${esc(source.fixed_group)}</span></p>
      ${source.run ? `<a href="#delivery/${encodeURIComponent(source.run)}">查看来源交付</a>` : ""}
      ${source.receipt_sha256 ? `<details class="details"><summary>证据摘要</summary>
        <p>失败回执 · <span class="mono">${esc(source.receipt_sha256)}</span></p>
        ${source.verified_sha256 ? `<p>通过回执 · <span class="mono">${esc(source.verified_sha256)}</span></p>` : ""}
        ${version.artifact_sha256 ? `<p>Skill 制品 · <span class="mono">${esc(version.artifact_sha256)}</span></p>` : ""}</details>` : ""}</div>` : ""}
    ${evaluation?.checks?.length ? `<div class="rail-item"><h3>评测依据</h3>
      ${table(["检查", "结果"], evaluation.checks.map(({title, passed}) =>
        [esc(title), badge(passed ? "verified" : "failed")]))}</div>` : ""}
    ${awaitingRegression && reviewable ? `<p class="rail-item">等待登记独立回归证据</p>` : ""}
    ${regressions.length || attempts.length ? `<div class="rail-item"><h3>独立回归</h3>
      ${[...regressions, ...attempts].map(repairSkillRegression).join("")}</div>` : ""}
    ${known.length ? `<div class="rail-item"><h3>已知退化复测</h3>
      ${required && !exploration?.enabled && known.some(({result}) => !result?.passed) ? "<p>开启项目自主评测后，后台会安排尚未尝试的归档复测。</p>" : ""}
      ${known.map(({item, result, pending, status}) => `<div class="rail-item actions">
        <a href="#delivery/${encodeURIComponent(item.run)}">${esc(data.runs[item.run]?.requirement ?? item.run)}</a>
        ${badge(status)}
        ${result ? `<span class="micro mono" title="完整复测报告 SHA-256">${esc(result.id)}</span>` : ""}
        ${required && item.available && !result?.passed && !pending && exploration?.enabled && isOwner()
          ? btn("复跑归档案例", "request_known_skill_regression", {project, version: id, case: item.id}, "small") : ""}
        </div>`).join("")}</div>` : ""}
    ${block ? `<div class="rail-item">
      <p>制品已登记退化，禁止再次启用</p>
      <p>${esc(repairComparisonReasons[block.reason] ?? "复验发现退化")}</p>
      <a href="#delivery/${encodeURIComponent(block.run)}">查看退化来源交付</a>
      <details class="details"><summary>退化证据摘要</summary>
        <p>复验报告 SHA-256 · <span class="mono">${esc(block.revalidation)}</span></p>
        ${block.failure_group ? `<p>失败提交组 · <span class="mono">${esc(block.failure_group)}</span></p>` : ""}
        ${block.receipt_sha256 ? `<p>失败回执 SHA-256 · <span class="mono">${esc(block.receipt_sha256)}</span></p>` : ""}
      </details>
    </div>` : ""}
    ${approve ? `<div class="rail-item">${btn("批准并启用修复 Skill", "approve_repair_skill", {project, version: id}, "primary small")}</div>` : ""}
    </details>`;
}

function repairSkillComparison(record, versions, open) {
  const checkpoint = record.checkpoint ?? {};
  const conclusion = repairComparisonReasons[record.reason] ?? repairComparisonVerdicts[record.verdict] ?? "结果待确认";
  const expected = !!record.arms?.expected;
  const diagnostic = !!record.arms?.diagnostic;
  const scoped = !!record.arms?.scoped;
  const labels = scoped ? [["v1", "v1"], ["scoped", "表达式修复方案"]] :
    expected ? [["diagnostic", "诊断修复方案"], ["expected", "期望值修复方案"]] :
    diagnostic ? [["v1", "v1"], ["diagnostic", "诊断修复方案"]] : [["baseline", "基线"], ["v1", "v1"]];
  const title = scoped || expected || diagnostic ? labels.map(([, name]) => name).join(" 与 ") : "";
  const rows = labels.map(([id, label]) => {
    const arm = record.arms?.[id] ?? {};
    return [
      esc(label), esc(repairComparisonOutcomes[arm.outcome] ?? "未记录"),
      esc(Number.isInteger(arm.attempts) ? arm.attempts : "—"),
      esc(Number.isFinite(arm.elapsed_ms) ? (arm.elapsed_ms / 1000).toFixed(3) : "—"),
    ];
  });
  const candidate = versions[record.candidate] ? record.candidate : null;
  return `<details class="details"${open ? " open" : ""}>
    <summary><span>${title ? `${esc(title)} · ` : ""}${esc(conclusion)}</span>${record.created_at ? ` · ${esc(time(record.created_at))}` : ""}</summary>
    ${table(["Skill", "结果", "修复轮数", "耗时（秒）"], rows)}
    <p class="micro">单次耗时差只作记录。</p>
    ${checkpoint.group?.id ? `<p>共同失败组 · <span class="mono">${esc(checkpoint.group.id)}</span></p>` : ""}
    ${checkpoint.receipt_sha256 ? `<p>失败回执 SHA-256 · <span class="mono">${esc(checkpoint.receipt_sha256)}</span></p>` : ""}
    ${record.run ? `<p><a href="#delivery/${encodeURIComponent(record.run)}">查看对照来源交付</a></p>` : ""}
    ${record.blocked_by ? "<p>候选制品已登记退化，本次未生成待审批版本</p>" :
      candidate ? `<p>评测生成 Skill · ${esc(candidate)} · ${esc(repairSkillStates[versions[candidate]?.status] ?? "")}</p>` : ""}
    </details>`;
}

function repairSkillCard(project) {
  if (!project) return "";
  const ledger = data.repair_skills?.[project];
  const active = ledger?.active ?? "baseline";
  const versions = Object.values(ledger?.versions ?? {}).filter(({id}) => id !== "baseline")
    .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  const comparisons = Object.values(ledger?.comparisons ?? {})
    .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  const history = ledger?.history ?? [];
  const rollback = btn("回退修复 Skill", "rollback_repair_skill", {project, version: active}, "small", isOwner() && active !== "baseline");
  return card("联调修复 Skill", `<div class="rail-item actions"><p>生效版本 · <span class="mono">${esc(active)}</span></p>
      ${badge("人工审批")}${rollback}</div>
      ${versions.length ? versions.map((version, index) => repairSkillVersion(version, project, active, index === 0,
        ledger.activation_blocks?.[version.artifact_sha256])).join("") :
        empty("本机修复通过研发和测试的独立联调后，平台会根据回执生成待审批的更新。")}
      ${comparisons.length ? `<div class="rail-item"><h3>${comparisons.some((record) => record.arms?.diagnostic || record.arms?.scoped) ? "修复方案对照" : "基线与 v1 对照"}</h3>
        ${comparisons.map((record, index) => repairSkillComparison(record, ledger.versions ?? {}, index === 0)).join("")}</div>` : ""}
      ${history.length ? `<details class="details"><summary>版本操作记录</summary>${[...history].reverse().map((row) =>
        `<div class="rail-item"><p>${[row.event, row.version, row.actor?.name ?? row.actor,
          row.at && time(row.at)].filter(Boolean).map(esc).join(" · ")}</p></div>`).join("")}</details>` : ""}`,
    "", "更新经审批后用于新的本机开发任务");
}

const precheckComparisonReasons = {
  candidate_only_delivered: "仅候选完成固定交付",
  fewer_verified_reworks: "候选在通过验收的同时减少返工",
  neither_delivered: "两组均未完成固定交付",
  incomplete_paired_requests: "两组模型回执不齐",
  protected_delivery_unconfirmed: "固定提交验收未确认",
  same_delivery_and_reworks: "两组均通过，返工次数相同",
  control_only_delivered: "仅生效方案完成固定交付",
  more_verified_reworks: "候选通过验收所需返工更多",
};
const precheckStrategies = {entrypoint: "按入口定位修复", "structured-v2": "结构化补丁", "contract-guard-v1": "回执边界校验"};
const precheckHistoryActions = {recorded: "登记待审批版本", approved: "批准并启用", rolled_back: "回退"};
const precheckVersionLabel = (version) => version === "baseline" ? "基线" : version;
const precheckEvidencePath = (project, ...parts) => ["capability", project, ...parts].map(encodeURIComponent).join("/");

function precheckComparisonInputs(cases, inputs, jobId) {
  if (!inputs?.length) return "";
  const byRun = new Map(inputs.map(input => [input.run, input]));
  const rows = cases.map((row, index) => {
    const input = byRun.get(row.run);
    if (!input) return "";
    const evidence = [["基线提交", input.base], ["草稿提交", input.draft],
      ["失败输出 SHA-256", input.failure_sha256], ["检查命令 SHA-256", input.command_sha256],
      ["历史兼容计划 SHA-256", input.compatibility_sha256]];
    return `<div class="rail-item"><h3>${index === 0 ? "主评测" : "独立复测"} · ${esc(row.requirement)} v${esc(row.version)}</h3>
      ${evidence.filter(([, value]) => value).map(([label, value]) =>
        `<p class="micro">${label} · <span class="mono">${esc(value)}</span></p>`).join("")}
      <p>每组最多 ${esc(input.max_calls)} 次模型调用 · 每次最多输出 ${esc(input.max_output_tokens)} 个 token</p></div>`;
  }).join("");
  return rows ? `<details class="details"${jobId ? ` data-precheck-evaluation="${esc(jobId)}"` : ""}>
    <summary>冻结对照输入</summary>${rows}</details>` : "";
}

function precheckCompatibilityEvidence(compatibility) {
  if (!compatibility) return "";
  const phases = [["基线", compatibility.base], ["候选", compatibility.candidate]];
  const failed = phases.filter(([, result]) => result.returncode !== 0).map(([phase]) => phase);
  const summary = failed.length ? `历史兼容性检查失败 · ${failed.join("、")}` : "历史兼容性检查通过";
  return `<details class="details"><summary>${esc(summary)}</summary>
    <p class="micro">计划 SHA-256 · <span class="mono">${esc(compatibility.plan_sha256)}</span></p>
    <p class="micro">检查点摘要 · <span class="mono">${esc(compatibility.checkpoint_digest)}</span></p>
    ${phases.map(([phase, result]) => `<div class="rail-item"><p>${esc(phase)} · 退出码 ${esc(result.returncode)}</p>
      <p class="micro">固定提交 · <span class="mono">${esc(result.commit)}</span></p>
      <p class="micro">输出 SHA-256 · <span class="mono">${esc(result.output_sha256)}</span></p></div>`).join("")}
  </details>`;
}

function precheckSkillUsage(usage) {
  if (!usage?.length) return "";
  return `<div class="rail-item"><h3>实际使用回执</h3>${usage.map(row => {
    const delivery = `${esc(row.requirement)} · v${esc(row.requirement_version)}`;
    const references = [["事件", row.event], ["轨迹", row.trace], ["模型请求", row.request]];
    return `<div class="rail-item"><p>${data.runs?.[row.run]
      ? `<a href="#delivery/${encodeURIComponent(row.run)}">${delivery}</a>` : delivery}
      · ${esc(row.repo)} · 启用轮次 ${esc(row.generation)}${row.verified_at ? ` · ${esc(time(row.verified_at))}` : ""}</p>
      <p class="micro">固定提交 · <span class="mono">${esc(row.commit)}</span></p>
      <p class="micro body-text">${references.filter(([, value]) => value).map(([label, value]) =>
        `${label} <span class="mono">${esc(value)}</span>`).join(" · ")}</p></div>`;
  }).join("")}</div>`;
}

function precheckSkillVersion(project, ledger, version, open) {
  const {active, generation, versions} = ledger;
  const {id, status, previous, available} = version;
  const current = versions[active];
  const fallback = versions[previous?.version];
  const validGeneration = Number.isSafeInteger(generation) && generation >= 0;
  const matches = (pin, row) => row?.available === true && pin.strategy === row.strategy
    && pin.protocol_sha256 === row.protocol_sha256;
  const currentBasis = previous && previous.version === active && previous.generation === generation
    && (active === "baseline" || current?.status === "active" && matches(previous, current));
  const canApprove = isOwner() && validGeneration && status === "review" && available === true && currentBasis;
  const isActive = status === "active" && id === active;
  const hasFallback = previous?.version === "baseline" || fallback?.status === "inactive" && matches(previous, fallback);
  const canRollback = isOwner() && validGeneration && isActive && hasFallback;
  const path = precheckEvidencePath(project, "skill", id);
  const evaluation = version.evaluation && data.precheck_evaluations?.[project]?.jobs?.[version.evaluation];
  const comparisons = (version.comparisons ?? []).map((row, index) => {
    const reason = precheckComparisonReasons[row.reason] ?? repairComparisonVerdicts[row.verdict] ?? "结果未确认";
    const run = data.runs?.[row.run];
    return `<div class="rail-item"><p>${index === 0 ? "主评测" : "独立复测"} · ${esc(reason)}</p>
      ${run ? `<a href="#delivery/${encodeURIComponent(row.run)}">查看交付 · ${esc(run.requirement ?? row.run)}</a>` : '<p class="micro">来源交付不可用</p>'}${precheckCompatibilityEvidence(row.compatibility)}</div>`;
  }).join("");
  return `<details class="details" id="${path}" data-precheck-skill="${path}" tabindex="-1"${open ? " open" : ""}>
    <summary>${esc(id)} · ${esc(precheckStrategies[version.strategy] ?? version.strategy)} ·
      ${esc(repairSkillStates[status] ?? status)}${version.created_at ? ` · ${esc(time(version.created_at))}` : ""}</summary>
    <p class="micro">协议制品 SHA-256 · <span class="mono">${esc(version.protocol_sha256)}</span></p>
    ${previous?.version ? `<p class="micro">上一版本 · ${esc(precheckVersionLabel(previous.version))}</p>` : ""}
    ${available !== true ? '<p><span class="badge warning">当前协议制品不可用</span></p>' : ""}
    ${status === "review" && !currentBasis ? '<p><span class="badge warning">审批依据已变化</span></p>' : ""}
    ${isActive && !hasFallback ? '<p><span class="badge warning">上一版本制品不可用</span></p>' : ""}
    ${evaluation ? `<p><a href="#${precheckEvidencePath(project, version.evaluation)}">查看评测 · ${esc(version.evaluation)}</a></p>` : ""}
    ${comparisons}
    ${precheckSkillUsage(version.usage)}
    ${canApprove || canRollback ? `<div class="rail-item actions">
      ${btn("批准并启用预检 Skill", "approve_precheck_skill", {project, version: id, generation}, "primary small", canApprove)}
      ${btn("回退预检 Skill", "rollback_precheck_skill", {project, version: id, generation}, "small", canRollback)}
    </div>` : ""}
  </details>`;
}

function precheckSkillCard(project) {
  const ledger = data.precheck_skills?.[project];
  const versions = Object.values(ledger?.versions ?? {})
    .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  if (!versions.length) return "";
  const history = ledger.history ?? [];
  const focused = versions.find(({id}) => precheckEvidencePath(project, "skill", id) === location.hash.slice(1));
  return card("单仓预检修复 Skill", `<div class="rail-item actions"><p>生效版本 ·
      <span class="mono">${esc(precheckVersionLabel(ledger.active))}</span> · 启用轮次 ${esc(ledger.generation)}</p></div>
    ${versions.map((version, index) => precheckSkillVersion(project, ledger, version, focused ? version === focused : index === 0)).join("")}
    ${history.length ? `<details class="details"><summary>版本操作记录</summary>${[...history].reverse().map((row) =>
      `<div class="rail-item"><p>${[precheckHistoryActions[row.action] ?? row.action, row.version,
        row.generation != null && `启用轮次 ${row.generation}`,
        row.action === "rolled_back" && row.active_after && `回退至 ${precheckVersionLabel(row.active_after)}`,
        row.actor, row.at && time(row.at)].filter(Boolean).map(esc).join(" · ")}</p></div>`).join("")}</details>` : ""}`);
}

function precheckEvaluationCard(project) {
  const strategies = data.precheck_evaluation_options?.[project] ?? [];
  const jobs = Object.values(data.precheck_evaluations?.[project]?.jobs ?? {}).reverse();
  const selectedJob = pathParts()[2];
  jobs.sort((left, right) => Number(right.id === selectedJob) - Number(left.id === selectedJob));
  if (!strategies.length && !jobs.length) return "";
  const runs = Object.values(data.runs).filter(run => data.requirements[run.requirement]?.project === project
    && run.workflow?.stages.some(step => step.precheck_retry_available));
  const hasIndependent = new Set(runs.map(run => run.requirement)).size >= 2;
  const canQueue = isOwner() && strategies.length && hasIndependent && !jobs.some(job => ["queued", "running"].includes(job.status));
  const runOptions = '<option value="">请选择</option>' + runs.map(run =>
    `<option value="${esc(run.key)}">${esc(data.requirements[run.requirement]?.title ?? run.requirement)} · ${esc(run.requirement)} v${esc(run.version)}</option>`).join("");
  const form = canQueue ? `<form class="form" data-form="action" data-verb="request_precheck_evaluation"
      data-payload="${esc(JSON.stringify({project}))}">
      <label>候选方案<select name="strategy" required>${strategies.map(strategy =>
        `<option value="${esc(strategy)}">${esc(precheckStrategies[strategy] ?? strategy)}</option>`).join("")}</select></label>
      <label>主评测失败交付<select name="primary" required>${runOptions}</select></label>
      <label>独立需求失败交付<select name="independent" required>${runOptions}</select></label>
      <button class="btn primary small" type="submit">安排预检对照</button></form>` : "";
  const labels = {queued: "排队中", running: "评测中", completed: "评测完成", cancelled: "已取消", failed: "执行失败"};
  const outcomes = {delivered: "固定提交通过", precheck_failed: "预检失败", model_rejected: "补丁被拒绝",
    execution_unconfirmed: "执行未确认", preview_passed: "仅预检通过", no_precheck: "未取得预检回执"};
  const firstPrecheck = {passed: "通过", failed: "失败", not_run: "未运行", unconfirmed: "未确认"};
  const history = jobs.map(job => {
    const version = data.precheck_skills?.[project]?.versions?.[job.pending_version];
    const canRetry = canQueue && strategies.includes(job.strategy) && ["failed", "cancelled"].includes(job.status)
      && job.cases.every(row => runs.some(run => run.key === row.run));
    return `<div class="rail-item" id="${precheckEvidencePath(project, job.id)}" tabindex="-1"><div class="actions">${badge(labels[job.status])}
    <strong>${esc(precheckStrategies[job.strategy] ?? job.strategy)}</strong>
    <span class="mono">${esc(job.id)}</span></div>
    ${job.cases.map(row => data.runs[row.run] ? `<p><a href="#delivery/${encodeURIComponent(row.run)}">${esc(row.requirement)} · v${esc(row.version)}</a></p>` : "").join("")}
    ${job.detail ? `<p>${esc(job.detail)}</p>` : ""}
    ${(job.results ?? []).map((result, index) => `<p>${index === 0 ? "主评测" : "独立复测"} ·
      ${esc(precheckComparisonReasons[result.reason] ?? repairComparisonVerdicts[result.verdict])}</p>
      ${table(["方案", "结果", "首个提案预检", "模型调用", "返工", "耗时（秒）"], Object.entries(result.arms).map(([name, arm]) => [
        name === "control" ? "生效方案" : "候选", esc(outcomes[arm.outcome] ?? arm.outcome),
        esc(firstPrecheck[arm.first_proposal_precheck] ?? "—"), esc(arm.calls), esc(arm.reworks),
        arm.elapsed_ms != null ? esc((arm.elapsed_ms / 1000).toFixed(3)) : "—",
      ]))}${precheckCompatibilityEvidence(result.compatibility)}`).join("")}
    ${precheckComparisonInputs(job.cases, job.comparison_inputs, job.id)}
    ${version ? `<p><a href="#${precheckEvidencePath(project, "skill", version.id)}">${esc(version.id)}
      · ${esc(repairSkillStates[version.status] ?? version.status)}</a></p>` : ""}
    ${canRetry ? btn("重新评测", "request_precheck_evaluation", {project, strategy: job.strategy,
      primary: job.cases[0].run, independent: job.cases[1].run, retry_of: job.id}, "small") : ""}</div>`;
  }).join("");
  return card("单仓预检对照", form + history + (!form && !history ? empty("需要同一项目的两条不同需求，且各自有固定的失败预检。") : ""));
}

function precheckEventLinks(workspace, run) {
  const project = workspace.requirements[run.requirement]?.project;
  const events = new Set((run.improvement?.children ?? []).flatMap(child =>
    child.events.filter(event => event.source === "local_model_precheck").map(event => event.id)));
  const jobs = Object.values(workspace.precheck_evaluations?.[project]?.jobs ?? {}).reverse()
    .filter(job => events.has(job.event)).map(({id, event}) => ({id, event}));
  return {project, jobs, options: workspace.precheck_evaluation_options?.[project] ?? []};
}

function precheckEventPreview(payload) {
  const primary = data.runs[payload.primary];
  const event = primary?.improvement?.children.flatMap(child => child.events).find(item => item.id === payload.event);
  const strategies = data.precheck_evaluation_options?.[payload.project] ?? [];
  if (!isOwner() || !strategies.length || !event?.active || event.state !== "open"
      || event.source !== "local_model_precheck" || !event.evidence.draft_commit) return;
  const candidates = Object.values(data.runs).filter(run => run.requirement !== primary.requirement
    && data.requirements[run.requirement]?.project === payload.project
    && run.workflow?.stages.some(step => step.precheck_retry_available));
  if (!candidates.length) return evidenceDialog("预检对照缺少独立需求", "<p>本项目需要另一条含固定预检失败证据的需求。</p>");
  dialog("核对预检对照", "preview_precheck_evaluation",
    `<p>${esc(primary.requirement)} v${esc(primary.version)} · ${esc(event.evidence.repo)}</p>
    <label>独立需求失败交付<select name="independent" required><option value="">请选择</option>
      ${candidates.map(run => `<option value="${esc(run.key)}">${esc(data.requirements[run.requirement].title)} · ${esc(run.requirement)}</option>`).join("")}</select></label>
    <label>候选方案<select name="strategy" required>${strategies.map(strategy =>
      `<option value="${esc(strategy)}">${esc(precheckStrategies[strategy] ?? strategy)}</option>`).join("")}</select></label>`,
    payload, "核对两组证据");
}

function confirmPrecheckEvent(payload, result) {
  const rows = result.cases.map((row, index) => [
    index === 0 ? "当前失败" : "独立需求", `${esc(row.requirement)} v${esc(row.version)}`,
    esc(row.repo), `<span class="mono" title="${esc(row.draft)}">${esc(row.draft.slice(0, 12))}</span>`,
  ]);
  dialog("确认安排预检对照", "request_precheck_evaluation",
    table(["输入", "需求版本", "仓库", "固定草稿"], rows) + precheckComparisonInputs(result.cases, result.comparison_inputs),
    {...payload, preview: result.proof}, "确认排队");
}

function repairExplorationCard(project) {
  if (!project) return "";
  const ledger = data.repair_explorations?.[project];
  if (!ledger && !isOwner()) return "";
  const budgetFull = ledger?.enabled && ledger.used_in_window >= ledger.daily_limit;
  const states = {queued: budgetFull ? "等待评测额度" : "排队中", running: "评测中",
    completed: "已登记", failed: "执行失败", cancelled: "已取消"};
  const skills = data.repair_skills?.[project];
  const activation = (skills?.history ?? []).findLastIndex((record) =>
    record.version === skills.active && ["批准并启用", "回退"].includes(record.event)) + 1;
  const rows = Object.values(ledger?.jobs ?? {}).reverse().map((job) => {
    const plan = job.revalidation;
    const archived = job.known_regression;
    const evidence = skills?.revalidations?.[job.comparison];
    const connectedSkill = job.pending_version ?? job.regression_for ?? plan?.active_version;
    const skillState = repairSkillStates[skills?.versions?.[connectedSkill]?.status];
    const labels = plan ? {previous: `上一批准版本 ${plan.previous_version}`, active: `当前版本 ${plan.active_version}`} :
      archived ? {current: `当前版本 ${archived.current}`, candidate: `候选版本 ${archived.candidate}`} : repairArmLabels;
    const fallbackBlocked = skills?.activation_blocks?.[plan?.previous_sha256];
    const mayRollback = isOwner() && evidence?.verdict === "regressed" && !evidence.resolved_at
      && skills?.active === plan?.active_version && activation === plan?.activation && !fallbackBlocked;
    return `
    <div class="rail-item"><div class="actions"><h3><a href="#delivery/${encodeURIComponent(job.run)}">${esc(job.requirement)} · v${esc(job.version)}</a></h3>
      ${badge(states[job.status])}</div>
      <p>${plan ? "已启用版本复验" : archived ? "已知退化复测" : job.regression_for ? `${esc(job.regression_for)} 独立回归` : "方案对照"}
        · ${job.order.map((name) => esc(labels[name] ?? name)).join(" / ")}
        ${job.trigger === "automatic" ? "· 自动安排" : ""}</p>
      <p class="micro mono">${esc(job.group)}</p>
      ${job.diagnosis_event ? `<p class="micro"><a href="#delivery/${encodeURIComponent(job.run)}">查看来源诊断</a>
        · <span class="mono">${esc(job.diagnosis_event)}</span></p>` : ""}
      ${job.arms ? table(["方案", "结果", "轮次", "耗时（秒）"], Object.entries(job.arms).map(([name, arm]) => [
        esc(labels[name] ?? name), esc(repairComparisonOutcomes[arm.outcome]), esc(arm.attempts), esc((arm.elapsed_ms / 1000).toFixed(3)),
      ])) : ""}
      ${job.verdict ? `<p>${esc(repairComparisonReasons[job.reason] ?? repairComparisonVerdicts[job.verdict])}</p>` : ""}
      ${plan && job.verdict === "regressed" ? badge("发现退化") : ""}
      ${evidence?.resolved_at ? `<p>已依据本次复验回退至 ${esc(plan.previous_version)} · ${esc(time(evidence.resolved_at))}</p>` : ""}
      ${fallbackBlocked && evidence?.verdict === "regressed" && !evidence.resolved_at
        && skills?.active === plan.active_version && activation === plan.activation ? "<p>上一版本制品已登记退化，无法回退至该版本</p>" : ""}
      ${mayRollback ? btn("审查回退", "ui:revalidation_rollback",
        {project, version: plan.active_version, revalidation: evidence.id}, "small") : ""}
      ${skillState ? `<p>Skill ${esc(connectedSkill)} · ${esc(skillState)}</p>` : ""}
      ${job.status === "completed" && job.blocked_by ? "<p>候选制品已登记退化，本次未生成待审批版本</p>" : ""}
      ${job.regression_registered ? "<p>独立回归证据已登记</p>" : ""}
      ${job.regression_registered === false ? "<p>独立回归未达标，结果已登记</p>" : ""}
      ${archived && job.status === "completed" ? badge(job.known_passed ? "复测通过" : "复测未通过") : ""}
      ${job.detail && !job.verdict ? `<p>${esc(job.detail)}</p>` : ""}</div>`;
  }).join("");
  return card("联调修复自主评测", `<p>${ledger?.enabled ? `近 24 小时已用 ${esc(ledger.used_in_window ?? 0)} / ${esc(ledger.daily_limit)} 次` : "未启用"}</p>
      ${rows || empty("符合条件的首份联调失败会进入隔离评测队列。")}`,
    btn("配置自主评测", "ui:repair_exploration_policy", {project}, "small", isOwner()));
}

function projectTemplate(project, workspace = data) {
  return workspace.project_templates?.[project] ?? workspace.template;
}

function projectTemplateNodes(template) {
  return template.nodes ?? {integration_review: {
    id: "integration_review", label: templateNodeLabels.integration_review, kind: "text",
    latest: template.global, inherited: template.global, effective: template.effective,
    override: template.override, conflict: template.conflict,
  }};
}

function projectTemplateVersions(template) {
  return (template.versions ?? [{version: template.version}, ...(template.history ?? [])])
    .slice().sort((a, b) => b.version - a.version);
}

function projectTemplateCard() {
  const template = projectTemplate(templateProject);
  const title = "跨服务需求模板";
  if (!template) return card(title, empty("当前没有可用模板。"));
  const projects = Object.values(data.projects);
  const activeProject = data.projects[template.project];
  const nodes = projectTemplateNodes(template);
  const node = nodes[templateNode] ?? nodes.integration_review ?? Object.values(nodes)[0];
  const versions = projectTemplateVersions(template);
  const inheritedVersion = template.inherited_version ?? template.version;
  const referenceArgs = {project: template.project, version: template.version, project_revision: template.project_revision};
  const nodeArgs = {...referenceArgs, node: node.id};
  const governed = !!node.override?.improvement;
  const approvalOnly = node.approval_only === true || node.id === "recovery_handoff";
  const canEditNode = !approvalOnly && !!activeProject && (node.id === "test_deploy_policy" || governed ? isOwner() : canEdit());
  const nodeValue = (value) => esc(node.options?.find((option) => option.value === value)?.label ?? value);
  const reference = `<div class="rail-item"><div class="actions">
    ${badge(templateModeLabels[template.mode ?? "following"])}
    ${btn("更改模板版本", "ui:set_template_reference", referenceArgs, "small", isOwner() && !!activeProject && !!template.versions)}</div>
    <p>全局最新 v${esc(template.version)} · 项目继承 v${esc(inheritedVersion)}</p>
    ${template.project_revision != null ? `<p class="micro">项目修订 ${esc(template.project_revision)}</p>` : ""}</div>`;
  const history = template.project_history ?? [];
  return card(title, `<div class="form template-selectors">
    ${projects.length ? `<div><label for="template-project">项目</label><select id="template-project">${projects.map(({id, name}) =>
        `<option value="${esc(id)}"${id === template.project ? " selected" : ""}>${esc(name)}</option>`).join("")}</select></div>` : ""}
      <div><label for="template-node">模板节点</label><select id="template-node">${Object.values(nodes).map(({id, label, conflict}) =>
        `<option value="${esc(id)}"${id === node.id ? " selected" : ""}>${esc(label)}${conflict ? "（有冲突）" : ""}</option>`).join("")}
      </select></div></div>${reference}
    <div class="rail-item"><h3>继承值 · v${esc(inheritedVersion)}</h3><p class="body-text">${nodeValue(node.inherited)}</p>
      ${node.latest != null && node.latest !== node.inherited ? `<p class="micro body-text">全局最新值 · ${nodeValue(node.latest)}</p>` : ""}</div>
    <div class="rail-item"><div class="actions"><h3>项目生效值</h3>${badge(node.override ? "项目覆盖" : "模板继承")}</div>
      <p class="body-text">${nodeValue(node.effective)}</p>
      ${node.override ? `<p class="micro body-text">覆盖基准 · v${esc(node.override.base_version)}
        ${node.override.base_value != null ? `· ${nodeValue(node.override.base_value)}` : ""}</p>` : ""}
      ${node.conflict ? '<p class="micro">继承值已变化，项目覆盖仍然生效。</p>' : ""}
      ${approvalOnly ? '<p class="micro">接管指引由已复核的岗位中断事件提出，审批后用于新交付。</p>' : ""}</div>
    <div class="actions lead">
      ${btn("编辑项目覆盖", "ui:template_override", nodeArgs, "small", canEditNode)}
      ${btn("更新全局节点", "ui:publish_template", nodeArgs, "small", !approvalOnly && isOwner() && !!activeProject)}
      ${btn("采用全局值", "resolve_template", {choice: "global", ...nodeArgs}, "small", canEditNode && !!node.override)}
      ${btn("保留项目值", "resolve_template", {choice: "project", ...nodeArgs}, "small", canEditNode && !!node.conflict && !governed)}</div>
    <details class="details"><summary>全局版本记录</summary>${versions.map((item) =>
      `<div class="rail-item"><h3>v${esc(item.version)}${item.version === template.version ? " · 最新" : ""}</h3>
        <p class="micro body-text">${[templateNodeLabels[item.changed_node] ?? item.changed_node, item.published_by, item.at && time(item.at)]
          .filter(Boolean).map(esc).join(" · ")}</p></div>`).join("")}</details>
    ${activeProject && template.project_history ? `<details class="details"><summary>项目变更记录</summary>
      ${history.length ? [...history].reverse().map((item) => `<div class="rail-item"><h3>${esc(item.event)}</h3>
        <p class="micro body-text">${[item.version != null && `v${item.version}`, templateNodeLabels[item.node] ?? item.node, item.actor,
          item.at && time(item.at)].filter(Boolean).map(esc).join(" · ")}</p></div>`).join("") : empty("该项目暂无模板变更。")}</details>` : ""}`,
    Object.values(nodes).some(({conflict}) => conflict) ? badge("template_conflict") : "", "工作空间母版与项目节点覆盖");
}

function caseSkillCard() {
  const skill = data.evolution;
  const evaluation = skill?.evaluation;
  const run = Object.values(data.runs).find((item) => item.version === 2 && item.kind !== "tracked");
  const evaluate = btn("执行独立评测", "evaluate_skill", {}, "primary", !!skill && !evaluation && canEdit());
  const promote = btn("批准并启用", "promote_skill", {}, "primary", !!evaluation?.eligible &&
    ["review", "rolled_back"].includes(skill.status) && isOwner());
  const rollback = btn("回退至基线", "rollback_skill", {}, "", skill?.status === "active" && isOwner());
  const useSkill = btn("运行对账样例", "run_skill", {run: run?.key}, "", !!run && !!evaluation && canEdit());
  const details = evaluation ? table(["场景", "基线", "候选", "结果"], evaluation.cases.map((item) => [
    `<strong>${esc(item.title)}</strong><small>${esc(item.suite)}</small>`, esc(item.baseline.join("、") || "无差异"),
    esc(item.candidate.join("、") || "无差异"), badge(JSON.stringify(item.candidate) === JSON.stringify(item.expected) ? "verified" : "failed"),
  ])) : "";
  return card("跨服务状态对账", skill ? `<p>${esc(skill.finding)}</p><p class="lead">${esc(skill.hypothesis)}</p>
      <p class="micro">${esc(skill.exploration)} · ${esc(skill.employee)} · ${esc(skill.source)} · 启用版本 ${esc(skill.active_version)}</p>
      ${evaluation ? `<p class="lead">基线 ${evaluation.baseline_passed}/${evaluation.cases.length} · 候选 ${evaluation.candidate_passed}/${evaluation.cases.length}</p>${details}` : ""}
      ${skill.last_run ? `<p class="lead">最近运行 · ${esc(skill.last_run.mode)} · ${esc(skill.last_run.findings.join("、") || "转人工核对")}</p>` : ""}
      <div class="actions lead">${evaluate}${promote}${useSkill}${rollback}
        ${run ? link("查看触发场景 AC-06", `requirements/${encodeURIComponent(run.requirement)}/${run.version}/scenarios/AC-06`, "small") : ""}
        ${currentPage() === "capability" ? link("查看 Skill 证据", "skill/SK-017", "small") : ""}</div>` :
      empty("集成验证发现 AC-06 的对账需求后，会自动生成 Skill 候选。"), skill ? badge(skill.status) : badge("等待案例证据"));
}

function skill() {
  if (pathParts()[1] !== data.evolution?.id) return heading("能力中心", "Skill 不存在或超出当前范围", link("返回能力中心", "capability"));
  return heading("SK-017 · 跨服务状态对账", "从 AC-06 运行证据生成，按当前空间策略评测和启用。",
    link("返回能力中心", "capability")) + caseSkillCard();
}

function capability() {
  const selected = selectedCapabilityProject(data);
  return heading("能力中心", entry("capability")[2], capabilityProjectSelector(selected)) +
    `<div class="stack">${qualityGateSkillCard(selected?.id, data, caseUI())}
    ${precheckEvaluationCard(selected?.id)}${precheckSkillCard(selected?.id)}${repairSkillCard(selected?.id)}${repairExplorationCard(selected?.id)}${releaseSkillCard(selected?.id)}
    ${knowledgeEvolutionIndex(data, selected?.id, {esc, card})}
    ${prReviewPolicyCard(selected?.id, data, {esc, card, btn, isOwner: isOwner()})}
    ${conversationSourcesCard(selected?.id, data, {esc, card, btn})}
    <div class="grid-two">${caseSkillCard()}${projectTemplateCard()}</div></div>`;
}

function modelSettingsCard() {
  const rows = data.models.map((model) => {
    const local = model.destination === "local";
    const development = model.configured && model.development_allowed !== false;
    return `<div class="rail-item"><div class="actions"><h3>${esc(model.label)}</h3>
      ${badge(local ? "本机" : "外部")}${model.id === data.default_development_model ? badge("默认开发模型") : ""}</div>
      <p class="body-text">${esc(model.name)} · ${model.configured ? "已配置" : "待配置"}</p>
      ${model.development_allowed !== false ? modelLocation(model) : ""}
      ${model.development_allowed === false ? '<p class="micro">目的地无法固定，开发调用已禁用。</p>' : ""}
      ${!local && development ? `<p class="micro">开发前须审批本次外发范围。</p>` : ""}
      ${btn("测试连接", "model_probe", {model: model.id}, "small", isOwner() && model.configured && model.provider !== "codex")}</div>`;
  }).join("");
  return card("模型连接", `<p>真实交付默认使用本地开发模型。外部模型按交付版本单独审批。</p>
    ${rows || empty("当前工作空间暂无已登记模型。")}`);
}

function settings() {
  const projects = Object.values(data.projects);
  const project = data.projects[policyProject] ?? projects[0];
  const activePolicy = project ? data.skill_policies?.[project.id] ?? data.auto_promote : data.auto_promote;
  return heading("平台设置", entry("settings")[2]) + `<div class="stack">
  ${recoverySettings(data, caseUI())}
  ${projectAccessCard(data, accessSelection, caseUI())}<div class="grid-two"><div class="stack">
    ${maintenanceCard(data, caseUI())}
    ${modelSettingsCard()}
  </div><div class="stack">
    ${card("项目 Skill 启用策略", project ? `<label class="form">业务项目
      <select id="skill-policy-project">${projects.map((item) => `<option value="${esc(item.id)}"${item.id === project.id ? " selected" : ""}>${esc(item.name)}</option>`).join("")}</select></label>
      <p class="lead">评测通过时 ${badge(activePolicy ? "自动启用" : "人工审批")}</p>
      ${btn(activePolicy ? "切换为人工审批" : "允许自动启用", "set_policy",
        {auto_promote: !activePolicy, project: project.id}, "small", isOwner())}` :
      empty("登记业务项目后可以配置项目 Skill 启用方式。"))}
    ${card("本地研发执行", `<p class="lead">真实交付使用已绑定的 Git 仓库和预设测试，交接包保存在当前工作空间。</p>`)}
  </div></div></div>`;
}

async function openDocumentRequirement({requirement, version}) {
  const current = data;
  const route = location.hash;
  try {
    const refreshed = await api("/api/workspace");
    if (current !== data || route !== location.hash) return;
    if (refreshed.workspace !== data.workspace || refreshed.actor.id !== data.actor.id) {
      clearWorkspace();
      return boot();
    }
    data = refreshed;
    selectedRequirement = requirement;
    selectedVersion = version;
    location.hash = "requirements/" + encodeURIComponent(requirement) + "/" + version + "/overview";
  } catch (error) {
    if (error.status === 401) return showLogin({expired:true});
    notify("请重新打开需求中心核对转入结果。", true);
  }
}

function render({followCapabilityLink = false} = {}) {
  if (!data) return;
  const activeElement = document.activeElement;
  const queries = followCapabilityLink ? [] : Array.from(app.querySelectorAll("[data-list-search]"),
    input => ({id:input.id, value:input.value, focus:input === activeElement, caret:input.selectionStart}));
  const type = !followCapabilityLink && document.getElementById("confirm-type")?.value;
  const focusId = activeElement?.id === "workbench-project" || activeElement?.dataset?.metric ? activeElement.id : null;
  const metricPeriod = activeElement?.dataset?.period;
  const metricOpen = app.querySelector("[data-metric-help]")?.open;
  const reviewsOpen = app.querySelector("[data-review-summary]")?.open;
  const revealFailures = followCapabilityLink && activeElement?.classList.contains("dm-cause");
  const workbenchFilter = activeElement?.dataset.workbenchFilter;
  const scenarioFilters = new Map(Array.from(app.querySelectorAll("[data-bg-filter]"),
    select=>[select.dataset.bgFilter,{mode:select.value,focused:select===activeElement}]));
  const detailRows = "[data-improvement-child], [data-template-change], [data-precheck-evaluation], [data-precheck-skill], [data-issue-diff], [data-release-evidence]";
  const detailId = element => element.dataset.improvementChild ?? element.dataset.templateChange ??
    element.dataset.precheckEvaluation ?? element.dataset.precheckSkill ?? element.dataset.issueDiff ??
    element.dataset.releaseEvidence;
  const expanded = new Map([...app.querySelectorAll(detailRows)]
    .filter(element => element.open || element.hasAttribute("data-release-evidence"))
    .map(element => [detailId(element), element.open]));
  const focusedEvidence = !followCapabilityLink && activeElement?.matches("[data-release-evidence] > summary")
    ? activeElement.parentElement.dataset.releaseEvidence : null;
  const page = currentPage();
  const parts=pathParts();
  const isSpace=page==="teams" && (parts.length<=2 || parts[2]==="space");
  const space=isSpace?spaceContext(data,parts):null;
  const ctx=page==="teams" && !space?.team ? teamContext(data,parts) : null;
  const reviewCount=data.product_teams?.reduce((count,t)=>count+(t.reviews?.length||0),0);
  const teamBadge=reviewCount?`<span class="tm-count" aria-hidden="true" title="${reviewCount} 项岗位待复核">${reviewCount}</span>`:"";
  const view = {home: dashboard, teams:()=>space?.team||space?.invalid ? spacePage(data,space,caseUI()) : teamPage(data,ctx,{...caseUI(),journey}), requirements, projects, delivery, task, release, knowledge, employees, capability, skill, settings,
    documents: () => '<div id="documents"></div>',
    metrics: () => renderMetrics(data, readSelection(pathParts()), {esc, heading})}[page];
  const section = parentViews[page] ?? page;
  const project=isSpace ? space.project?.id : contextProject(data,parts) ?? (page==="teams" ? ctx?.project?.id :
    page==="requirements" && !parts[1] ? requirement()?.project : undefined);
  const focusKey=page==="delivery" && data.runs[parts[1]]?.kind==="tracked" ? parts[1] : null;
  if(focusKey!==focusedDelivery || parts[2]==="quality-gates") focusedDelivery=null;
  app.innerHTML=workspaceShell(data,views,{
    page,section,content:view(),project,collapsed:collapsedSidebar,teamBadge
  },{esc,btn,canEdit});
  bindSections(app,!!focusedDelivery,focus=>{ focusedDelivery=focus?focusKey:null; });
  bindJourney(app);
  const hub=app.querySelector(".ps-space");
  if(hub)void mountSpace(hub,space,{...caseUI(),expire:()=>showLogin({expired:true})},
    async payload=>(await api("/api/actions",{action:"read_product_library",payload})).result);
  if(page==="projects" && parts[1]==="project"){
    const target=project && document.getElementById("project-"+project)?.closest("tr");
    if(target){
      target.classList.add("ws-selected-project");
      target.tabIndex=-1;
      target.focus({preventScroll:true});
      target.scrollIntoView({block:"center"});
    }
  }
  const board=app.querySelector("[data-team-board]");
  if (board) void mountTeam(board,ctx,{...caseUI(), notify, evidenceDialog,
    businessPanel:(req,rev,role)=>businessPanel(req,rev,
      Object.values(data.runs).find(r=>r.requirement===req.id && r.version===rev.number),role),
    expire:()=>showLogin({expired:true}),
    denied:async()=>{
      clearWorkspace();
      try { await boot(await api("/api/workspace")); }
      catch { await showLogin({expired:true}); }
    },
    request: async (action,payload)=>(await api("/api/actions",{action,payload})).result});
  if (page === "documents") {
    mountDocuments(document.getElementById("documents"), {
      data, esc, time, notify, refreshWorkspace:refreshWorkflows, expire: () => showLogin({expired:true}), openRequirement: openDocumentRequirement,
      getWorkspace:()=>api("/api/workspace"),
      api: async (action, payload) => (await api("/api/actions", {action, payload})).result,
    });
  }
  for (const select of app.querySelectorAll("[data-bg-filter]")) {
    const saved=scenarioFilters.get(select.dataset.bgFilter);
    if(saved?.mode && Array.from(select.options).some(o=>o.value===saved.mode)){
      select.value=saved.mode;
      filterScenarios(select);
    }
    if(saved?.focused)select.focus({preventScroll:true});
  }
  for (const element of app.querySelectorAll(detailRows)) {
    const key = detailId(element);
    if (expanded.has(key)) element.open = expanded.get(key);
    if (followCapabilityLink && element.classList.contains("mc-rehearsal") && pathParts()[3] === "release") element.open = true;
    if (element.dataset.releaseEvidence === focusedEvidence) element.querySelector("summary").focus({preventScroll: true});
  }
  app.setAttribute("aria-busy", "false");
  for (const query of queries) {
    const input = document.getElementById(query.id);
    if (!input) continue;
    input.value = query.value;
    filterList(input);
    if (query.focus) {
      input.focus({preventScroll: true});
      input.setSelectionRange(query.caret, query.caret);
    }
  }
  bindContractFilters(app);
  if (type && document.getElementById("confirm-type")) document.getElementById("confirm-type").value = type;
  if (metricOpen && page === "metrics") app.querySelector("[data-metric-help]").open = true;
  if (reviewsOpen) app.querySelector("[data-review-summary]")?.setAttribute("open", "");
  const focusedWorkItemControl = focusId ? document.getElementById(focusId) :
    metricPeriod ? app.querySelector(`[data-period="${CSS.escape(metricPeriod)}"]`) :
    workbenchFilter ? app.querySelector(`[data-workbench-filter="${CSS.escape(workbenchFilter)}"]`) : null;
  focusedWorkItemControl?.focus({preventScroll: true});
  if (followCapabilityLink && page==="requirements" && parts[3]==="source") {
    const line=app.querySelector(".source-lines .source-highlight");
    if(line) {
      line.tabIndex=-1;
      line.focus({preventScroll:true});
      line.scrollIntoView({block:"center"});
    }
  }
  if(followCapabilityLink && page==="delivery" && parts[2]==="section" && parts[3]==="acceptance" && parts[4]){
    const scenario=[...app.querySelectorAll(".re-scenario")].find(row=>row.dataset.scenario===parts[4]);
    if(scenario){
      scenario.closest("details").open=true;
      scenario.focus({preventScroll:true});
      scenario.scrollIntoView({block:"center"});
    }
  }
  if (page === "metrics" && revealFailures) {
    const list = app.querySelector(".dm-ledger");
    list.querySelector("select").focus({preventScroll: true});
    list.scrollIntoView({block: "start"});
  }
  if (followCapabilityLink && (page === "capability" || location.hash === "#projects/github-issues" ||
      page === "delivery" && ["quality-gates", "section"].includes(pathParts()[2]))) {
    const target = document.getElementById(location.hash.slice(1));
    target?.focus({preventScroll: true});
    target?.scrollIntoView({block: pathParts()[2] === "section" ? "start" : "nearest"});
  }
  for (const active of app.querySelectorAll(".nav a.active, .delivery-jumps [aria-current]")) {
    const parent = active.parentElement;
    if (parent.scrollWidth > parent.clientWidth) {
      const inset=parent.querySelector(".ws-focus")?.offsetWidth??0;
      parent.scrollLeft+=active.getBoundingClientRect().left-parent.getBoundingClientRect().left-inset-16;
    }
  }
}

function dialog(title, action, body, payload, submit = "保存") {
  const panel = document.getElementById("dialog");
  panel.classList.remove("impact-panel");
  panel.innerHTML = `<div class="inner"><header class="card-head"><h2 id="dialog-title">${esc(title)}</h2></header>
    <form class="form" data-form="action" data-verb="${esc(action)}" data-payload="${esc(JSON.stringify(payload))}">${body}
    <div class="actions">${btn("取消", "ui:close")}<button class="btn primary" type="submit">${esc(submit)}</button></div></form></div>`;
  panel.showModal();
}
function evidenceDialog(title, body) {
  const panel = document.getElementById("dialog");
  panel.classList.add("impact-panel");
  panel.innerHTML = `<div class="inner stack"><header class="card-head"><h2 id="dialog-title">${esc(title)}</h2>
    ${btn("关闭", "ui:close")}</header>${body}</div>`;
  if (!panel.open) panel.showModal();
}

function openServiceMap(view, payload, saved) {
  const panel = document.getElementById("dialog");
  const prior = panel.open && panel.querySelector("[data-service-map]");
  const query = payload.focus || prior && prior.querySelector("#service-map-query")?.value || "";
  const direction = prior && prior.querySelector("#service-map-direction")?.value;
  const status = prior && prior.querySelector("#service-map-status")?.value;
  const message = saved ? {confirmed:"已确认依赖",dismissed:"已排除此项",pending:"决定已撤回"}[payload.status] : "";
  evidenceDialog("跨项目依赖",serviceMapPanel({...view,query,message},caseUI()));
  const content = panel.querySelector("[data-service-map]");
  content.addEventListener("click", event => {
    if (event.target.closest("[data-map-scenario]")) panel.close();
  });
  panel.onclose = () => {
    if (!panel.open && content.isConnected) content.remove();
    panel.onclose = null;
  };
  const select = panel.querySelector("#service-map-direction");
  if (select && direction) select.value = direction;
  if (!saved && status && select) panel.querySelector("#service-map-status").value = status;
  bindServiceMap(panel);
  panel.scrollTop = 0;
  if (saved) {
    const updated = panel.querySelector(`[data-map-row="${CSS.escape(payload.id)}"]`);
    if (updated && !updated.hidden) updated.scrollIntoView({block:"nearest"});
    notify(message);
  }
}

async function openCrossRetest(view, payload, button, route) {
  // A failed retest can invalidate the completion form behind the dialog.
  if (!data || route !== location.hash || !button?.isConnected) return;
  const original = data;
  const updated = await api("/api/workspace");
  if (data !== original || route !== location.hash) return;
  if (updated.workspace !== original.workspace || updated.actor.id !== original.actor.id) {
    clearWorkspace();
    return boot();
  }
  const {run,id} = payload;
  const previous = button?.closest("dialog");
  const open = button?.isConnected && (!previous || previous.open);
  const query = previous?.querySelector("#cross-retest-search")?.value;
  const changed = JSON.stringify(effectiveScope(original)) !== JSON.stringify(effectiveScope(updated))
    || view.group !== updated.runs[run]?.release_evidence?.group;
  data = updated;
  render();
  if (!open || changed) return;
  evidenceDialog("跨项目复验",crossRetestPanel(view,{
    ...caseUI(), crossRetestBlocked:updated.runs[run]?.completion?.cross_retest_blocked===true,
  }));
  const panel = document.getElementById("dialog");
  panel.onclose = () => {
    if (!panel.open && panel.isConnected) {
      panel.replaceChildren();
      document.querySelector('.re-current [data-action="preview_cross_retest"]')?.focus({preventScroll:true});
    }
    panel.onclose = null;
  };
  const row = id && panel.querySelector(`[data-retest-row="${CSS.escape(id)}"]`);
  const search = panel.querySelector("#cross-retest-search");
  if (search && query) {
    search.value = query;
    filterList(search);
    if (row?.hidden) {
      search.value = "";
      filterList(search);
    }
  }
  if (row) {
    row.focus({preventScroll:true});
    row.scrollIntoView({block:"nearest"});
  }
}

function requirementDesignDialog(view, editedItem, message) {
  const {requirement, version, plan} = view;
  const req = data.requirements[requirement];
  const project = data.projects[req?.project];
  const approved = plan?.status === "approved";
  const run = Object.values(data.runs).find(item => item.requirement === requirement && item.version === version);
  const setup = approved && projectDeliverySetup(project, data.tracked_repositories, plan.tasks.map(({repo}) => repo));
  const current = approved && canEdit() && req?.active === version;
  const blocked = current && !run && requiresCases(req,requirementVersion(req,version));
  const canStart = current && setup.ready && !blocked;
  const delivery = approved && run ? link("打开真实交付", `delivery/${encodeURIComponent(run.key)}`, "primary") :
    btn("按设计启动真实交付", "start_delivery", {requirement, version, design_sha256: plan?.sha256}, "primary", canStart);
  evidenceDialog("需求核对与设计", requirementDesignPanel(view, editedItem, message, {esc, btn, badge, empty, table, time}) +
    (blocked ? '<div class="actions"><span>交付前须批准验收用例。</span>'+btn("查看用例","ui:show_acceptance_cases",{},"primary")+"</div>" :
      delivery ? `<div class="actions">${delivery}</div>` : current ? `<p class="micro">${esc(setup.message)}</p>` : ""));
}

function modelScopeFields(run, frozen) {
  const multi = run.tasks.length > 1;
  const fixedPaths=transactionPaths(run);
  const paths = multi ? frozen?.repositories?.flatMap((entry) => entry.paths.map((path) => `${entry.repo}:${path}`)) : frozen?.paths;
  const edges = requirementDesignDependencies(frozen?.repositories ?? run.requirement_design?.tasks);
  const hint = multi ? "每行填 仓库:文件路径" : "每行一个现有仓库文件";
  return `<p class="body-text">交付仓库 · ${esc(run.tasks.map((task) => task.repo).join("、"))}</p>
    ${fixedPaths?`<p class="micro">${transactionSpec(run.business_gate.plan).title}仅授权下列服务文件，测试程序与沙箱配置不可修改。</p>`:""}
    <label>授权文件<textarea name="source_paths" maxlength="${multi ? 16000 : 3000}" required placeholder="${hint}"${fixedPaths?' readonly rows="'+Math.min(run.tasks.length,8)+'"':""}>${esc(fixedPaths??paths?.join("\n"))}</textarea></label>
    ${multi ? `<label>${run.requirement_design ? "冻结仓库依赖" : "仓库依赖"}<textarea name="dependencies" maxlength="4000"
      placeholder="每行填 下游仓库:上游仓库"${run.requirement_design ? " readonly" : ""}>${esc(edges)}</textarea></label>` : ""}`;
}

function templateLaunchPreview(run) {
  const project = data.requirements[run.requirement]?.project;
  const template = data.project_templates?.[project];
  return template?.inherited_version != null && template.project_revision != null
    ? {template_version: template.inherited_version, template_project_revision: template.project_revision,
       template_sha256: data.template_runtime_sha256?.[project]} : null;
}

function modelLaunchOptions(run, retry, staging = "") {
  if (retry) return {fields: "", payload: {run: run.key}};
  const project = data.requirements[run.requirement]?.project;
  const paused = data.template_suspensions?.[project]?.includes("test_deploy_policy");
  const freeze = templateLaunchPreview(run);
  const deploy = run.tasks.length > 1 ? rehearsalOptions(staging, paused) : "";
  const remotes = data.remote_git_repositories ?? [];
  const publish = run.tasks.every((task) => remotes.some((item) => item.repo === task.repo
    && item.id === task.git_source?.id && item.publication_ready)) ?
    '<label class="checkbox"><input type="checkbox" name="publish_pull_requests">推送候选分支并创建远程 PR</label>' : "";
  return {payload: {run: run.key, ...freeze}, fields: publish + deploy + (freeze ? `<p class="micro">启动时冻结模板 v${esc(freeze.template_version)}
    · 项目修订 ${esc(freeze.template_project_revision)}</p>` : "")};
}

function modelDialog(name, payload) {
  const actions = ["ui:model_development", "ui:model_retry", "ui:request_model_approval", "ui:approve_model_approval",
    "ui:reject_model_approval", "ui:revoke_model_approval", "ui:run_model_approval", "ui:switch_development_model"];
  if (!actions.includes(name)) return false;
  const run = data.runs[payload.run];
  if (!run) return true;
  const tx=transactionPlan(run.business_gate?.plan);
  if(tx && !["ui:model_development","ui:model_retry","ui:switch_development_model"].includes(name))return true;
  const mode = modelDevelopmentAction(run);
  const frozen = run.workflow?.development;
  if (name === "ui:switch_development_model") {
    const checkpoint = developmentCheckpoint(run);
    if (!isOwner() || !checkpoint || run.workflow.stages.some(awaitingWorkflowHandover)) return true;
    const models = localDevelopmentModels(run).filter((item) => item.transport === "managed-qwen");
    if (!models.length) return true;
    dialog("从检查点换模型继续", "switch_development_model",
      `<p>从 ${esc(checkpoint.next_repository)} 继续。已检查提交会按原 Git SHA 复核，需求版本和文件授权保持固定。</p>
      <label>接任本机模型<select name="development_model" required><option value="">选择模型</option>
      ${models.map((model) => `<option value="${esc(model.id)}">${esc(model.label)}</option>`).join("")}</select></label>`,
      {run: run.key, checkpoint: checkpoint.id}, "继续开发");
    return true;
  }
  if (name === "ui:model_development" || name === "ui:model_retry") {
    const retry = name === "ui:model_retry";
    if (!isOwner() || mode !== (retry ? "retry_workflow" : "start_workflow")) return true;
    const models = localDevelopmentModels(run);
    const defaultModel = models.find((model) => model.id === data.default_development_model);
    const selected = models.find((model) => model.id === frozen?.model.id) ?? defaultModel;
    if (!models.length || (!retry && !defaultModel)) {
      notify("本地默认模型尚未配置。", true);
      return true;
    }
    const options = models.map((model) => `<option value="${esc(!retry && model === defaultModel ? "default" : model.id)}"${model === selected ? " selected" : ""}>
      ${esc(model.label)}${model === defaultModel ? "（默认 · 本机）" : "（本机）"}</option>`).join("");
    const launch = modelLaunchOptions(run, retry, stagedServicesOption(run, retry));
    const prior = data.runs[run.release_evidence?.iteration?.previous_run]?.workflow?.development;
    dialog(retry ? "重试模型开发" : "启动模型开发", mode,
      `<label>开发模型<select name="development_model" required>${selected ? "" : '<option value="">选择本地模型</option>'}${options}</select></label>
      ${modelScopeFields(run, frozen)}
      ${tx?"":reuseOption(run, {esc, prior})}
      <p>${springPlan(run.business_gate?.plan)?"本机 Qwen 按复核用例修改服务代码。测试岗在独立 Spring Boot 进程核对 MySQL 和接口沙箱，失败时按回执返修。":
        tx?"本机 Qwen 依据本仓的验收标准和边界用例生成事务策略，失败时按回执返修。":
        "本地模型会收到已确认的需求及所列源码文件。"+(run.tasks.length > 1 ? "下游仓库还可读取已通过检查且获授权的上游变更。" : "")}本地模型不可用时暂停开发。</p>
      ${launch.fields}`, launch.payload, retry ? "重试" : "启动");
    const form = document.querySelector("#dialog form");
    bindReuseOption(form, prior);
    bindCanaryOption(form);
    return true;
  }
  if (name === "ui:request_model_approval") {
    const models = eligibleModels("external");
    if (!mode || !canAuthorizeExternalModel() || !models.length || !repositoryWritePermission(data, data.requirements[run.requirement]?.project,
      run.tasks.map((task) => task.repo))) return true;
    dialog("申请外部模型", "request_model_approval", `<label>外部模型<select name="development_model" id="external-model-request" required>
      ${models.map((model) => `<option value="${esc(model.id)}" data-endpoint="${esc(modelRequestAddress(model.endpoint))}">${esc(model.label)} · ${esc(model.name)}</option>`).join("")}</select></label>
      <p class="micro" aria-live="polite">请求地址 · <code class="mono" id="external-model-endpoint">${esc(modelRequestAddress(models[0].endpoint))}</code></p>
      ${modelScopeFields(run, frozen)}<p>${externalModelScope} 提交申请后由另一位工作空间负责人核对，执行前需手动选用审批。</p>`,
    payload, "提交审批");
    return true;
  }
  const record = run.model_approvals?.find((item) => item.id === payload.approval);
  if (!record || !isOwner()) return true;
  const {manifest} = record;
  if (name === "ui:run_model_approval") {
    if (!mode || record.status !== "approved" || record.usable === false) return true;
    const retry = mode === "retry_workflow";
    const launch = modelLaunchOptions(run, retry);
    const multi = run.tasks.length > 1;
    const paths = manifest.repositories.flatMap(({repo, files}) => files.map(({path}) => multi ? `${repo}:${path}` : path));
    const dependencies = manifest.repositories.flatMap(({repo, requires}) => requires.map((upstream) => `${repo}:${upstream}`));
    dialog(retry ? "使用此审批重试开发" : "使用此审批启动开发", mode, modelManifest(run, manifest) + launch.fields,
      {...launch.payload, development_model: manifest.model.id, model_approval: record.id, source_paths: paths.join("\n"),
        ...(multi ? {dependencies: dependencies.join("\n")} : {})}, retry ? "重试" : "启动");
    return true;
  }
  const revoke = name === "ui:revoke_model_approval";
  const approve = name === "ui:approve_model_approval";
  const pending = record.status === "awaiting_approval";
  if (revoke && !pending && record.status !== "approved") return true;
  if (!revoke && (!canAuthorizeExternalModel() || !pending || record.requested?.id === data.actor.id || run.status === "superseded" ||
      (approve && record.usable === false))) return true;
  const title = revoke ? (pending ? "撤回外部模型申请" : "撤销外部模型授权") : approve ? "批准外部模型" : "驳回外部模型申请";
  dialog(title, name.slice(3), modelManifest(run, manifest) +
    '<label>审批说明（可选）<textarea class="compact" name="note" maxlength="500"></textarea></label>',
  payload, revoke ? "确认撤销" : approve ? "确认批准" : "确认驳回");
  return true;
}

function projectPreview(result, product) {
  const rows = result.repos.map((repo) => [esc(repo.name), esc(repo.branch), esc(repo.baseline || "待接入"), esc(repo.gaps.join("、"))]);
  dialog("核对业务基线", "create_project", `<p>${esc(result.name)} · 模板 ${esc(result.template.id)} v${result.template.version}</p>
    <p>产品团队 · ${esc(data.product_teams.find(t=>t.id===product)?.name || "随项目新建同名团队")}</p>
    ${table(["仓库", "分支", "固定基线", "证据缺口"], rows)}
    <details class="details"><summary>查看继承的模板节点</summary>
    ${result.template.nodes.map((node) => `<p>${esc(node.label)} · ${esc(node.options?.find((item) => item.value === node.inherited)?.label || node.inherited)}</p>`).join("")}</details>`,
    {name: result.name, mode: result.mode, repos: result.repos.map((repo) => repo.name).join(","),
      ...(product ? {product} : {}), template_version: result.template.version,
      baseline_commits: Object.fromEntries(result.repos.map((repo) => [repo.name, repo.baseline])),
      git_sources: Object.fromEntries(result.repos.map((repo) => [repo.name, repo.git_source ?? null]))},
    result.mode === "new" ? "确认创建" : "确认接入");
}

const upload = `<label>需求文档<input type="file" name="document" accept=".md,.txt,.docx"></label>
  <label>需求原文<textarea name="source" maxlength="20000" placeholder="也可以直接粘贴需求原文"></textarea></label>`;
let requirementIntake = null;

function editRequirementIntake(draft = {}) {
  dialog("新建需求", "preview_requirement_intake",
    `${btn("从 GitHub Issue 导入", "ui:open_github_issues", {}, "small",
      data.github_issues?.can_manage && data.github_issues.sources.length > 0)}
    <label>需求标题<input name="title" value="${esc(draft.title)}" required maxlength="150"></label>
    <label>业务项目<select name="project" required>${Object.values(data.projects).map(({id, name}) =>
      `<option value="${esc(id)}"${id === draft.project ? " selected" : ""}>${esc(name)}</option>`).join("")}</select></label>
    <label>需求文档<input type="file" name="document" accept=".md,.txt,.docx"></label>
    ${draft.filename ? `<p class="micro">已读取 · ${esc(draft.filename)}</p>` : ""}
    <label>需求原文<textarea name="source" maxlength="20000" placeholder="也可以直接粘贴需求原文">${esc(draft.source)}</textarea></label>`,
    draft.filename ? {filename: draft.filename} : {}, "核对需求");
}

function requirementIntakePreview(result) {
  requirementIntake = result;
  const exact = result.matches.some(match => match.kind === "exact");
  const rows = result.matches.map((match, index) => {
    const {requirement, kind} = match;
    const existing = data.requirements[requirement];
    const latest = existing?.revisions.at(-1);
    const canRevise = !exact && kind === "related" && existing?.project === result.project
      && latest?.number === match.version && latest.status !== "draft" && match.status !== "draft";
    const diff = Array.isArray(match.diff) ? match.diff.join("\n") : match.diff;
    const choice = kind === "exact"
      ? btn("打开已有版本", "ui:apply_requirement_intake", {mode: "reuse", requirement}, "primary small")
      : btn("创建修订", "ui:apply_requirement_intake", {mode: "revise", requirement}, "small", canRevise);
    return `<details class="details"${index === 0 ? " open" : ""}><summary>${esc(match.title)} · ${esc(requirement)} v${esc(match.version)}</summary>
      <div class="rail-item"><div class="actions">${badge(kind === "exact" ? "内容相同" : "相关需求")}${badge(match.status)}${choice}</div>
      ${diff ? pre(diff) : ""}${match.diff_truncated ? '<p class="micro">仅展示部分差异。</p>' : ""}</div></details>`;
  }).join("");
  evidenceDialog("核对需求", `<div><h3>${esc(result.title)}</h3>
    <p>${esc(data.projects[result.project]?.name)}${result.filename ? ` · ${esc(result.filename)}` : ""}</p></div>
    <details class="details"${rows ? "" : " open"}><summary>查看录入内容</summary>
      ${result.sections.length ? result.sections.map(section => `<div class="rail-item"><h3>${esc(section.title)}</h3>
        <p class="body-text">${esc(section.body)}</p></div>`).join("") : pre(result.source)}</details>
    ${rows ? `<div><h3>已有需求</h3>${rows}</div>` : ""}
    <div class="actions">${btn("返回修改", "ui:edit_requirement_intake")}
      ${btn("确认新建需求", "ui:apply_requirement_intake", {mode: "create"}, "primary", !exact)}</div>`);
}

async function action(name, payload, button) {
  if (busy) return;
  busy = true;
  if (button) button.disabled = true;
  const generating=name==="generate_acceptance_cases";
  const reviewing=name==="review_acceptance_cases";
  const answering=name==="answer_assistance";
  const label=button?.textContent;
  if(generating && button){
    button.textContent="本机 Qwen 生成中…";
    button.setAttribute("aria-busy","true");
  }
  let result;
  try {
    if (name === "confirm") {
      const origin = data.document_links?.[payload.requirement + "/" + payload.version];
      if (origin) payload = {...payload, document_digest:origin.confirmation,
        ...(origin.check ? {check_revision:origin.check.revision} : {})};
    }
    const inMap = name === "preview_service_map" || name === "review_service_map";
    const from = location.hash;
    const previous = inMap && button?.closest("dialog");
    if (name === "execute_cross_retest") {
      document.querySelector('[data-action="ui:complete_delivery"]')?.setAttribute("disabled","");
      button.textContent = "正在复验…";
    }
    ({result} = await api("/api/actions", {action: name, payload}));
    if(generating || reviewing || answering){
      const workspace=await api("/api/workspace");
      if(!data || workspace.workspace!==data.workspace || workspace.actor.id!==data.actor.id)return boot();
      data=workspace;
      render();
      if(location.hash===from){
        const panel=app.querySelector(answering?".ask-card":"[data-acceptance-plan]");
        panel?.focus({preventScroll:true});
        panel?.scrollIntoView({block:"nearest"});
      }
      if(answering){
        notify(result?.duplicate?"已找到原答复，未重复派发。":payload.decision==="revise"?"已记录修订要求，本轮不再续跑。":"答复已保存，请在原交付查看续跑进度。");
        return;
      }
      const failed=result.status==="failed"||result.status==="blocked";
      notify(failed?result.reason||"请核对验收标准":
        generating?"已生成候选用例，等待人工复核。":payload.decision==="approve"?"已批准本版验收用例。":"验收用例已退回。",failed);
      return;
    }
    if (retestActions.has(name)) {
      await openCrossRetest(result,payload,button,from);
      return;
    }
    if (inMap) {
      if (location.hash !== from || !button?.isConnected || (previous && !previous.open)) return;
      openServiceMap(result, payload, name === "review_service_map");
      return;
    }
    if (name === "preview_case_context") {
      evidenceDialog(`模型 ${result.model} · 续跑上下文`,
        `<p>前序窗口已使用 ${result.used_window}% · 当前输入 ${result.characters}/${result.budget} 字符</p>
        <p>保留 ${esc(result.included.join("、"))}</p>
        ${result.excluded.length ? `<p>按需回查 ${esc(result.excluded.join("、"))}</p>` : ""}${pre(result.summary)}`);
      return;
    }
    if (name === "preview_project") {
      projectPreview(result,payload.product);
      return;
    }
    if (name === "preview_service_catalog" || name === "review_service_catalog") {
      const saved = name === "review_service_catalog";
      if (saved && data.projects[result.project]) {
        data.projects[result.project].reviewed_services = result.reviewed.length;
        render();
      }
      evidenceDialog("服务核对", catalogPanel(result, saved, caseUI()));
      document.getElementById("dialog").scrollTop = 0;
      return;
    }
    if (name === "preview_requirement_intake") {
      requirementIntakePreview(result);
      return;
    }
    if (Object.hasOwn(requirementDesignMessages, name)) {
      const next = name === "review_requirement_item" ? result.items.find(row => row.decision === "pending") : null;
      const editor = document.querySelector('[data-verb="save_requirement_design"]');
      const draft = editor && name === "review_requirement_item" ? new FormData(editor) : null;
      const search = draft && document.getElementById("clause-search")?.value;
      const pending = draft && document.getElementById("clause-pending")?.checked;
      requirementDesignDialog(result, next?.id ?? payload.item, requirementDesignMessages[name]);
      const form = document.querySelector('[data-verb="save_requirement_design"]');
      if (draft && form) {
        for (const [key,value] of draft) form.elements.namedItem(key).value = value;
      }
      if (name === "review_requirement_item") {
        const panel = document.getElementById("dialog");
        const input = panel.querySelector("#clause-search");
        input.value = search || "";
        panel.querySelector("#clause-pending").checked = !!pending;
        const shown = filterDesign(panel);
        const target = shown.find(row => row.dataset.decision === "pending");
        if (target) target.open = true;
        const focus = target?.querySelector("summary") ?? (pending || search ? input : form?.elements.dependencies);
        focus?.focus();
        focus?.scrollIntoView({block:"center"});
      } else if (name === "preview_requirement_design") {
        document.getElementById("dialog").scrollTop = 0;
      } else {
        document.querySelector("#dialog [data-action='start_delivery'], #dialog [data-action='approve_requirement_design']")
          ?.scrollIntoView({block:"center"});
      }
      return;
    }
    if (name === "preview_precheck_evaluation") {
      confirmPrecheckEvent(payload, result);
      return;
    }
    if (name === "preview_case") {
      casePreview = {...result, run: payload.run};
      render();
      notify(result.result.passed ? "试跑通过，提交组合已固定" : "试跑未通过");
      return;
    }
    let destination;
    if (name==="register_product") destination=teamRoute(result.id);
    if (name==="link_product_project") destination=spaceLink(result.id,payload.project);
    if (name==="create_project" && currentPage()==="teams" && payload.product) destination=spaceLink(payload.product,result.id);
    if (name === "create_requirement") {
      selectedRequirement = result.id;
      selectedVersion = null;
      destination = "requirements/" + encodeURIComponent(result.id);
    }
    if (name === "confirm") selectedVersion = result.number;
    if (currentPage() === "requirements" && ["demo_revision", "revise"].includes(name)) {
      const id = name === "demo_revision" ? "REQ-042" : payload.requirement;
      destination = `requirements/${encodeURIComponent(id)}/${result.number}/${name === "demo_revision" ? "versions" : "overview"}`;
    }
    if (name === "start_delivery") {
      selectedRun = result.key;
      if (result.kind === "tracked" || currentPage() === "requirements") {
        destination = `delivery/${encodeURIComponent(result.key)}${result.kind !== "tracked" && result.version === 2 ? "/AC-03" : ""}`;
      }
    }
    data = await api("/api/workspace");
    if (destination) location.hash = destination;
    if (name === "apply_requirement_intake") {
      requirementIntake = null;
      selectedRequirement = result.requirement;
      selectedVersion = result.version;
      location.hash = `requirements/${encodeURIComponent(result.requirement)}/${encodeURIComponent(result.version)}/overview`;
    }
    if (name === "import_github_issue") {
      const issue = data.github_issues?.subscriptions.find(row => row.source === payload.source && row.issue === payload.issue);
      if (issue?.requirement && Object.hasOwn(data.requirements, issue.requirement)) {
        const version = issue.requirement_version ? `/${encodeURIComponent(issue.requirement_version)}` : "";
        location.hash = `requirements/${encodeURIComponent(issue.requirement)}${version}`;
      }
    }
    if (name === "replay_release_skill") location.hash = "capability/" + encodeURIComponent(result.project);
    if (["approve_precheck_skill", "rollback_precheck_skill"].includes(name)) {
      location.hash = "capability/" + encodeURIComponent(payload.project);
    }
    if (name === "request_precheck_evaluation" && result.event) {
      location.hash = `capability/${encodeURIComponent(payload.project)}/${encodeURIComponent(result.id)}`;
    }
    render();
    if (result?.access_token) showMaintenanceToken(result, {esc, btn});
    const success = {register_product:"业务线产品已登记，四岗模板已建立",link_product_project:"项目已关联",
      review_document_suggestions:"核对已保存，请确认需求版本", complete_delivery: "已记录人工上线确认", sync_git_repository: "已同步 Git 分支并固定提交",
      acknowledge_canary_alert: "已认领灰度告警",
      record_delivery_feedback: "人工反馈已保存",
      review_delivery_friction: "摩擦复核已保存",
      route_delivery_improvement: "研判结果已保存", resolve_delivery_improvement: "改进子任务已处理",
      record_conversation_outcome: "返工结果已保存", review_template_followup: "同套件失败复核已保存",
      review_native_recovery: "岗位中断复核已保存", record_native_recovery_followup: "后续独立交付回执已登记",
      set_pr_review_automation: "本机研判策略已保存", retry_pr_review_automation: "评论已重新排队",
      set_github_subscription: payload.enabled ? "GitHub 订阅已启用" : "GitHub 订阅已停止",
      subscribe_github_issue: "GitHub Issue 订阅已启用", unsubscribe_github_issue: "GitHub Issue 订阅已停止",
      import_github_issue: "GitHub Issue 已导入需求草稿",
      review_quality_gate: "质量门禁复核已登记", retry_quality_gate: "已请求重新检查质量门禁",
      propose_quality_gate_skill: "质量门禁修复候选已生成", evaluate_quality_gate_skill: "已请求独立评测",
      approve_quality_gate_skill: "质量门禁修复 Skill 已批准并启用", rollback_quality_gate_skill: "质量门禁修复 Skill 已回退",
      set_conversation_source: "会话来源授权已保存",
      set_conversation_semantic_policy: "本机语义研判授权已保存",
      propose_delivery_knowledge: "知识候选已保存", evaluate_delivery_knowledge: "独立校验已完成",
      approve_delivery_knowledge: "知识版本已生效", reject_delivery_knowledge: "知识候选已驳回",
      rollback_delivery_knowledge: "知识版本已回退",
      propose_template_improvement: "模板改进候选已提交", evaluate_template_improvement: "模板独立核对已登记",
      approve_template_improvement: "项目模板已更新", reject_template_improvement: "模板候选已驳回",
      rollback_template_improvement: "项目模板已回退",
      set_access_grant: "项目授权已保存", revoke_access_grant: "项目授权已撤销", restore_directory_grant: "组织授权已恢复",
      set_test_approval_policy: "测试发布审批策略已保存", request_test_approval: "测试发布申请已提交",
      approve_test_approval: "测试发布已批准", reject_test_approval: "测试发布已驳回",
      request_managed_baseline: "基线更新申请已提交", approve_managed_baseline: "托管 Git 基线已更新",
      reject_managed_baseline: "基线更新申请已驳回",
      request_model_approval: "外部模型审批申请已提交", approve_model_approval: "外部模型已批准",
      reject_model_approval: "外部模型申请已驳回", revoke_model_approval: "外部模型授权已撤销",
      approve_repair_skill: "联调修复 Skill 已启用", rollback_repair_skill: "联调修复 Skill 已回退",
      approve_precheck_skill: "预检修复 Skill 已启用", rollback_precheck_skill: "预检修复 Skill 已回退",
      request_precheck_evaluation: "单仓预检对照已排队",
      set_repair_exploration_policy: "自主评测策略已保存", request_known_skill_regression: "已知退化复测已入队"};
    const obsolete = name === "approve_test_approval" && result?.status === "obsolete";
    const intakeStatus = {create: "需求草稿已创建", revise: "需求修订已创建", reuse: "已打开现有需求"};
    notify(name === "model_probe" ? `连接成功 · ${result.response}` :
      name === "apply_requirement_intake" ? intakeStatus[result.mode] ?? "操作已保存" :
      name === "retry_workflow" && payload.guidance_sha256 ? "已确认冻结指引并重新排队" :
      obsolete ? "提交组已变化，请重新申请测试发布" : success[name] ?? "操作已保存", obsolete);
  } catch (error) {
    if (error.status === 401) return showLogin({expired:true});
    if ((reviewing || answering) && ![403,404,409].includes(error.status))throw error;
    if(answering)document.getElementById("dialog")?.close();
    if (result?.access_token) {
      showMaintenanceToken(result, {esc, btn});
      notify("令牌已签发，页面暂时无法刷新", true);
      return;
    }
    if (retestActions.has(name) || (name === "preview_service_map" || name === "review_service_map") && [403,404,409].includes(error.status)) {
      const dialog = button?.closest("dialog");
      dialog?.close();
      dialog?.replaceChildren();
    }
    if (["register_product","link_product_project"].includes(name) && [400,409].includes(error.status)) {
      const form=button?.form;
      if (form) {
        const message=form.querySelector("[role=alert]") || document.createElement("p");
        message.setAttribute("role","alert");
        message.textContent=error.message;
        form.append(message);
        message.scrollIntoView({block:"nearest"});
        return;
      }
    }
    if (name==="review_document_suggestions") {
      const panel=button?.closest("dialog");
      if ([403,404,409].includes(error.status)) {
        panel?.close();
        panel?.replaceChildren();
      } else if (panel?.open) {
        const warning=panel.querySelector("[data-check-error]");
        warning.hidden=false;
        warning.textContent=error.message;
        return;
      }
    }
    if (name === "review_service_catalog" && [400,409,422].includes(error.status)) {
      const feedback = document.querySelector("[data-catalog-error]");
      if (feedback) {
        feedback.hidden = false;
        feedback.querySelector("p").textContent = error.message;
        feedback.scrollIntoView({block:"center"});
        return;
      }
    }
    const isDesignAction = Object.hasOwn(requirementDesignMessages, name) ||
      (name === "start_delivery" && payload.design_sha256);
    if (isDesignAction && [400, 409, 422].includes(error.status)) {
      const feedback = document.getElementById("dialog")?.querySelector("[data-requirement-design-error]");
      if (feedback) {
        feedback.hidden = false;
        feedback.querySelector("[role=alert]").textContent = error.message;
        return;
      }
    }
    if (name === "complete_delivery" && error.status === 400) {
      const message = document.querySelector("[data-completion-error]");
      if (message) {
        message.hidden = false;
        message.textContent = error.message;
        return;
      }
    }
    const refreshOnConflict = ["review_document_suggestions","confirm","review_service_map","preview_service_map","complete_delivery", "restore_directory_grant", "revoke_access_grant", "set_access_grant", "set_member_status", "accept_handoff", "activate_release_skill", "rollback_release_skill",
      "acknowledge_canary_alert",
      "approve_repair_skill", "rollback_repair_skill", "approve_precheck_skill", "rollback_precheck_skill",
      "request_precheck_evaluation", "preview_precheck_evaluation",
      "template_override", "publish_template", "resolve_template", "set_template_reference",
      "request_test_approval", "approve_test_approval", "reject_test_approval",
      "request_model_approval", "approve_model_approval", "reject_model_approval", "revoke_model_approval",
      "deploy", "retry_release", "deploy_test", "request_preproduction", "approve_preproduction", "reject_preproduction",
      "retry_workflow", "switch_development_model", "review_delivery_friction", "set_pr_review_automation", "set_conversation_source",
      "set_github_subscription",
      "set_conversation_semantic_policy", "record_conversation_outcome", "review_template_followup",
      "review_native_recovery", "record_native_recovery_followup", "review_quality_gate", "retry_quality_gate",
      "retry_pr_review_automation"].includes(name)
      || Object.hasOwn(managedBaselineActions, name) || githubIssueActions.has(name) || qualityGateSkillActions.has(name)
      || name.endsWith("_delivery_knowledge") || name.endsWith("_delivery_improvement") || name.endsWith("_template_improvement")
      || (name === "start_workflow" && (payload.template_version != null || payload.development_model != null));
    if (generating || reviewing || answering || retestActions.has(name) || [403, 404].includes(error.status) || refreshOnConflict && error.status === 409) {
      try {
        if (Object.hasOwn(managedBaselineActions, name) || githubIssueActions.has(name) || qualityGateSkillActions.has(name)) {
          document.getElementById("dialog")?.close();
        }
        data = await api("/api/workspace");
        if (currentPage() === "knowledge") await loadKnowledge();
        else render();
      } catch (refreshError) {
        if (refreshError.status === 401) return showLogin({expired:true});
      }
    }
    notify(error.message, true);
  } finally {
    busy = false;
    if (button) button.disabled = false;
    if(generating && button){
      button.textContent=label;
      button.removeAttribute("aria-busy");
    }
  }
}

async function downloadRecovery(id, button) {
  if (busy || !canExportRecovery(data, id)) return;
  const panel = button.closest("dialog");
  busy = button.disabled = true;
  button.textContent = "正在打包并校验…";
  try {
    const {blob, sha256} = await fetchRecoveryPackage(id);
    if (!button.isConnected || !panel?.open) return;
    const anchor = document.createElement("a");
    anchor.download = `recovery-${id}-${sha256.slice(0,12)}.zip`;
    anchor.href = URL.createObjectURL(blob);
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(anchor.href), 60000);
    evidenceDialog("恢复包校验通过", `<p class="body-text">已请求下载 ${esc(anchor.download)}。请将以下摘要和恢复包分开保管。</p>
      <div><h3>恢复包 SHA-256</h3><code class="mono">${sha256}</code></div>
      <div class="actions">${btn("复制摘要","ui:copy_digest",{sha256},"primary")}</div>`);
  } catch (error) {
    if (error.status === 401) return showLogin({expired:true});
    if (!button.isConnected || !panel?.open) return;
    panel.close();
    notify(error.message, true);
    if ([403,404,409].includes(error.status)) await boot();
  } finally {
    busy = button.disabled = false;
    button.textContent = "校验并下载";
  }
}

window.addEventListener("keydown",event=>{
  if(!data||event.defaultPrevented||event.isComposing||!(event.ctrlKey||event.metaKey)||
     event.key.toLowerCase()!=="k"||event.target.closest("input,textarea,select,[contenteditable],dialog,#documents"))return;
  event.preventDefault();
  app.querySelector("[data-find]")?.click();
});
app.addEventListener("click", async (event) => {
  if(event.target.closest("[data-collapse]")){
    const control=event.target.closest("[data-collapse]");
    collapsedSidebar=app.querySelector(".shell").classList.toggle("is-compact");
    control.title=collapsedSidebar?"展开侧栏":"收起侧栏";
    control.setAttribute("aria-label",control.title);
    control.setAttribute("aria-expanded",String(!collapsedSidebar));
    return;
  }
  if(event.target.closest("[data-find],[data-all]")){
    openNavigator(data,views,!!event.target.closest("[data-all]"),{esc,requests:!!event.target.closest("[data-requests]")});
    return;
  }
  const jump = event.target.closest("[data-design-jump]");
  if (jump) {
    const section = document.getElementById(jump.dataset.designJump);
    if (section.tagName === "H3") section.tabIndex = -1;
    section.focus({preventScroll:true});
    section.scrollIntoView({block:"start"});
    return;
  }
  const hint = event.target.closest("[data-owner-hint]");
  if (hint) {
    const field = hint.form.elements.owner;
    field.value = hint.dataset.ownerHint;
    hint.form.dataset.dirty = "true";
    field.focus();
    return;
  }
  const suggestion = event.target.closest("[data-suggest-dependencies]");
  if (suggestion) {
    const field = suggestion.form.elements.dependencies;
    field.value = mergeDependencies(field.value, JSON.parse(suggestion.dataset.suggestDependencies));
    field.focus();
    return;
  }
  const target = event.target.closest("[data-action]");
  if (!target) return;
  const name = target.dataset.action;
  const payload = JSON.parse(target.dataset.payload || "{}");
  if (name === "preview_service_catalog" && target.closest(".sc-tabs") &&
      document.querySelector('[data-form="service-catalog"][data-dirty]')) {
    const warning = document.querySelector("[data-catalog-error]");
    warning.hidden = false;
    warning.querySelector("p").textContent = "当前服务有未保存的修改，切换前请先保存。";
    const drop = warning.querySelector("button");
    drop.textContent = "放弃修改并切换到 " + payload.repo;
    drop.dataset.payload = JSON.stringify(payload);
    warning.scrollIntoView({block:"center"});
    return;
  }
  if (name === "confirm" && document.getElementById("confirm-type")?.value) {
    payload.work_type = document.getElementById("confirm-type").value;
  }
  if (!name.startsWith("ui:")) return action(name, payload, target);
  if (["ui:team_register","ui:team_link"].includes(name) && isOwner())
    return teamDialog(name,data,payload,{esc,dialog});
  if (name==="ui:show_acceptance_cases"){
    target.closest("dialog")?.close();
    const panel=app.querySelector("[data-acceptance-plan]");
    panel?.focus({preventScroll:true});
    panel?.scrollIntoView({block:"center"});
    return;
  }
  if(name==="ui:answer_assistance" && !busy){
    const run=data.runs[payload.run];
    if(run?.assistance && run.assistance.id===payload.assistance && runPermission(data,run,"test","read"))
      openAnswer(document.getElementById("dialog"),run,caseUI(),values=>action("answer_assistance",values));
    return;
  }
  if(name==="ui:review_acceptance_cases" && !busy){
    const req=data.requirements[payload.requirement];
    const rev=req?.revisions.find(r=>r.number===payload.version);
    if(rev && data.projects[req.project]?.delivery_repositories_accessible)
      openReview(document.getElementById("dialog"),req,rev,caseUI(),values=>action("review_acceptance_cases",values));
    return;
  }
  if (name==="ui:team_edit") return; // Handled by the mounted version panel.
  const requestedAction = name.slice(3);
  if (name === "ui:export_recovery" && canExportRecovery(data, payload.project)) {
    return evidenceDialog("下载项目恢复包", recoveryPrompt(data.projects[payload.project], caseUI()));
  }
  if (name === "ui:download_recovery") return downloadRecovery(payload.project, target);
  if (name === "ui:copy_recovery" || name === "ui:copy_digest") {
    const text = name === "ui:copy_digest" ? payload.sha256 : recoveryProof(data);
    if (!text || !isOwner()) return;
    try {
      await navigator.clipboard.writeText(text);
      notify("已复制校验信息");
    } catch {
      evidenceDialog("请手动复制校验信息", `<textarea class="mono" aria-label="校验信息" readonly>${esc(text)}</textarea>`);
      document.querySelector("#dialog textarea").select();
    }
    return;
  }
  if (name === "ui:logout") {
    if (busy || !canLeaveDocuments()) return;
    busy = target.disabled = true;
    try {
      await api("/api/logout", {});
      history.replaceState(null, "", "#login");
      await showLogin({logout:true});
    } catch (error) {
      if (error.status === 401) await showLogin({expired:true});
      else notify("退出未完成，请重试。", true);
    } finally {
      busy = target.disabled = false;
    }
    return;
  }
  if (name === "ui:directory_project" && isOwner()) {
    accessSelection = {kind:"member", project:payload.project, subject:payload.subject};
    render();
    document.getElementById("access-subject")?.focus();
    document.querySelector(".directory-grant")?.scrollIntoView({block:"center"});
    return;
  }
  if (name === "ui:open_github_issues") {
    document.getElementById("dialog")?.close();
    location.hash = "projects/github-issues";
    return;
  }
  if (githubIssueActions.has(requestedAction)) return githubIssueDialog(name, payload, data, {...caseUI(), dialog});
  if (qualityGateSkillActions.has(requestedAction)) return qualityGateSkillDialog(requestedAction, payload, data, {...caseUI(), dialog});
  if (name === "ui:review_quality_gate") {
    return qualityGateReviewDialog(payload, data.runs[payload.run], {...caseUI(), dialog});
  }
  if (Object.hasOwn(managedBaselineActions, requestedAction)) {
    return managedBaselineDialog(requestedAction, payload, data.runs[payload.run], data.actor, {...caseUI(), dialog});
  }
  if (handleMaintenanceDialog(name, payload, data, {esc, btn, dialog, notify})) return;
  if (accessDialog(name, payload, data, {esc, dialog})) return;
  if (modelDialog(name, payload)) return;
  if (name === "ui:enable_github_subscription") {
    if (!canManageGitHubSubscription(data.runs[payload.run])) return;
    dialog("启用 GitHub 订阅", "set_github_subscription",
      `<p>平台会在后台持续读取这组固定提交的 PR 状态和 CI 回执。</p>
       <label class="checkbox"><input type="checkbox" name="public">公开仓库使用匿名读取</label>`,
      {run: payload.run, enabled: true}, "确认启用");
    return;
  }
  if (name === "ui:record_delivery_feedback") {
    const trace = data.runs[payload.run]?.trace;
    if (!trace || !canEdit()) return;
    const references = trace.events.filter(event => event.kind !== "feedback").map(event => {
      const label = traceReferenceLabel(event);
      return `<option value="${esc(event.id)}">${esc(label.slice(0, 100))}</option>`;
    }).join("");
    dialog("记录人工反馈", "record_delivery_feedback",
      `<label>反馈类型<select name="category" required>${Object.entries(traceCategories).map(([key, label]) =>
        `<option value="${esc(key)}">${esc(label)}</option>`).join("")}</select></label>
       ${references ? `<label>关联记录<select name="reference"><option value="">不选关联记录</option>${references}</select></label>` : ""}
       <label>反馈说明<textarea name="note" maxlength="400" required></textarea></label>`,
      {...payload, submission: crypto.randomUUID()});
    return;
  }
  if (name === "ui:route_delivery_improvement" || name === "ui:resolve_delivery_improvement") {
    return improvementDialog(name === "ui:route_delivery_improvement", payload, {dialog, esc, run: data.runs[payload.run]});
  }
  if (name === "ui:preview_precheck_evaluation") {
    return precheckEventPreview(payload);
  }
  if (name === "ui:record_conversation_outcome") {
    return conversationOutcomeDialog(payload, {dialog, esc, run: data.runs[payload.run]});
  }
  if (name === "ui:review_template_followup") {
    return templateFollowupReviewDialog(payload, {dialog, esc, time, canEdit: canEdit(), run: data.runs[payload.run]});
  }
  if (name === "ui:review_native_recovery" || name === "ui:record_native_recovery_followup") {
    const run = data.runs[payload.run];
    return nativeRecoveryDialog(name === "ui:record_native_recovery_followup", payload,
      {dialog, esc, time, run, canEdit: !!run && canEdit() && runPermission(data, run, "test", "read")});
  }
  if (name === "ui:set_pr_review_automation") {
    return prReviewPolicyDialog(data.pr_review_policies?.[payload.project], payload, {dialog, esc});
  }
  if (name === "ui:set_conversation_source") {
    const {project, source, revision, enabled} = payload;
    return dialog(enabled ? "授权会话反馈来源" : "撤销会话来源授权", "set_conversation_source",
      `<p>${esc(source)} · ${enabled ? "允许来源转发已选中的交付反馈回执。" : "移除该来源的会话关联，停止接收新反馈。"}</p>`,
      {project, source, revision, enabled}, enabled ? "确认授权" : "确认撤销");
  }
  if (name === "ui:set_conversation_semantic_policy") {
    const {project, source, revision, grant_revision, enabled} = payload;
    return dialog(enabled ? "授权本机语义研判" : "撤销本机语义授权", "set_conversation_semantic_policy",
      `<p>${esc(source)} · ${enabled ? "允许来源提交选定节选，由本机 Qwen 研判。平台只保存类别和证据定位。"
        : "停止研判该来源的节选，并撤销依赖语义研判的复核候选。"}</p>`,
      {project, source, revision, grant_revision, enabled}, enabled ? "确认授权" : "确认撤销");
  }
  if (name.startsWith("ui:") && name.endsWith("_template_improvement")) {
    return templateImprovementDialog(name.slice(3), payload, data.runs[payload.run], {dialog, esc});
  }
  if (name.startsWith("ui:") && name.endsWith("_delivery_knowledge")) {
    return knowledgeEvolutionDialog(name.slice(3), payload, data.runs[payload.run], {esc, dialog});
  }
  if (name === "ui:review_delivery_friction") {
    const board = data.runs[payload.run]?.friction;
    const row = board?.candidates.find(item => item.id === payload.candidate);
    if (!row || !canEdit()) return;
    const confirmed = payload.status === "confirmed";
    const latest = row.history.at(-1);
    const references = (data.runs[payload.run].knowledge_evolution?.snapshot ?? []).map(item =>
      `<option value="${esc(item.id)}"${latest?.knowledge === item.id ? " selected" : ""}>${esc(item.title)} v${esc(item.version)}</option>`).join("");
    const options = Object.entries(board.classifications).map(([id, label]) =>
      `<option value="${esc(id)}"${id === latest?.classification ? " selected" : ""}>${esc(label)}</option>`).join("");
    dialog(confirmed ? "确认摩擦" : "排除摩擦候选", "review_delivery_friction",
      `${confirmed ? `<label>问题分类<select name="classification" required><option value="">请选择</option>${options}</select></label>` : ""}
       ${confirmed && references ? `<label>关联复发的知识<select name="knowledge"><option value="">无关联</option>${references}</select></label>` : ""}
       <label>复核依据<textarea name="reason" maxlength="400" required></textarea></label>`,
      {...payload, revision: row.revision});
    return;
  }
  if (name === "ui:revalidation_rollback") {
    const evidence = data.repair_skills?.[payload.project]?.revalidations?.[payload.revalidation];
    if (!isOwner() || !evidence || evidence.resolved_at) return;
    dialog("确认 Skill 回退", "rollback_repair_skill",
      `<p>将 ${esc(evidence.plan.active_version)} 回退到已批准的 ${esc(evidence.plan.previous_version)}。</p>
       <p>${esc(repairComparisonReasons[evidence.reason] ?? repairComparisonVerdicts[evidence.verdict])}</p>`,
      payload, "确认回退");
    return;
  }
  if (name === "ui:repair_exploration_policy") {
    const policy = data.repair_explorations?.[payload.project];
    dialog("配置自主评测", "set_repair_exploration_policy",
      `<label>自动评测<select name="enabled">
        <option value="false"${policy?.enabled ? "" : " selected"}>关闭</option>
        <option value="true"${policy?.enabled ? " selected" : ""}>启用</option>
      </select></label>
      <label>每 24 小时的评测次数上限<input type="number" name="daily_limit" min="1" max="5" value="${esc(policy?.daily_limit ?? 1)}" required></label>
      <p>实验使用离线本机模型。通过评测的更新进入 Skill 审批。</p>`, payload);
    return;
  }
  if (name === "ui:case_context") return action("preview_case_context", payload, target);
  if (name === "ui:case_impact") {
    const req = requirement();
    const rev = requirementVersion(req, pathParts()[2]);
    const run = Object.values(data.runs).find((item) => item.requirement === req.id && item.version === rev.number);
    return evidenceDialog("版本影响 · 仓库、评审与场景", requirementImpact(data, req, rev, run, caseUI()));
  }
  if (name === "ui:copy_commit") {
    try {
      await navigator.clipboard.writeText(payload.commit);
    } catch {
      return notify("无法复制 Git 提交号", true);
    }
    return notify("已复制完整 Git 提交号");
  }
  if (name==="ui:review_document_suggestions") {
    const body=documentCheckPanel(data,payload.requirement,payload.version,esc);
    if (!body) return notify("当前版本不可核对，请刷新后重试",true);
    evidenceDialog("核对规则与仓库",body);
    bindDocumentCheck(document.getElementById("dialog"));
    return;
  }
  if (name === "ui:close") {
    const panel=document.getElementById("dialog");
    if (panel.querySelector("[data-form=document-check],[data-form=team-output],[data-form=team-rule]") && !panel.dispatchEvent(new Event("cancel",{cancelable:true}))) return;
    panel.close();
  }
  if (name === "ui:version") { selectedVersion = payload.version; render(); }
  if (name === "ui:requirement") { selectedRequirement = payload.id; selectedVersion = null; render(); }
  if (name === "ui:run") { selectedRun = payload.key; render(); }
  if (name === "ui:open_tracked") { location.hash = "delivery/" + payload.key; render(); }
  if (name === "ui:close_tracked") { selectedRun = null; location.hash = "delivery"; render(); }
  if (name === "ui:approve_test_approval" || name === "ui:reject_test_approval") {
    const approve = name === "ui:approve_test_approval";
    dialog(approve ? "批准测试发布" : "驳回测试发布", name.slice(3),
      `<p class="body-text">测试发布申请 · ${esc(payload.approval)}</p>
      <label>审批说明（可选）<textarea class="compact" name="note" maxlength="500"></textarea></label>`,
      payload, approve ? "确认批准" : "确认驳回");
  }
  if (name === "ui:approve_preproduction" || name === "ui:reject_preproduction") {
    const approve = name === "ui:approve_preproduction";
    dialog(approve ? "批准预发布晋级" : "驳回预发布申请", name.slice(3),
      `<p class="body-text">晋级记录 · ${esc(payload.release)}</p>
      <label>审批说明（可选）<textarea class="compact" name="note" maxlength="500"></textarea></label>`,
      payload, approve ? "批准并部署" : "驳回");
  }
  if (name === "ui:prepare_handoff") dialog("新建交接包", "prepare_handoff",
    '<label>接手岗位<select name="target_role"><option>产品</option><option>业务系统开发</option><option>研发</option><option>测试</option><option>发布</option></select></label>' +
    '<label>下一步<textarea name="next_step" maxlength="500" required></textarea></label>', payload);
  if (name === "ui:complete_delivery") {
    if (busy) return;
    notification.hidden = true;
    const run = data.runs[payload.run];
    return completionDialog(run, data.requirements[run?.requirement]?.title, dialog, esc);
  }
  if (name === "ui:tracked_commit") {
    const task = data.runs[payload.run]?.tasks.find(item => item.repo === payload.repo);
    const length = task?.base?.length === 64 ? 64 : 40;
    dialog("登记真实 Git 提交", "tracked_commit", `<label>完整提交标识
      <input name="commit" pattern="[a-f0-9]{${length}}" minlength="${length}" maxlength="${length}" required></label>`, payload);
  }
  if (name === "ui:project") {
    const mode = payload.mode === "new" ? "new" : "existing";
    dialog(mode === "new" ? "从模板创建" : "接入已有业务", "preview_project",
      `${productField(data,payload.product,esc)}<label>项目名称<input name="name" required maxlength="100"></label>
        <label>仓库名称<input name="repos" required maxlength="600" placeholder="store-order,stock-service,promotion-service"></label>`,
      {mode}, "预览基线");
  }
  if (name === "ui:create") {
    if (currentPage() === "documents" && !canLeaveDocuments()) return;
    if (currentPage() === "documents") {
      history.replaceState(null, "", "#requirements");
      render();
    }
    requirementIntake = null;
    editRequirementIntake({project: payload.project});
  }
  if (name === "ui:manage_project_access") {
    accessSelection = {project: payload.project, kind: "employee"};
    location.hash = "settings";
  }
  if (name === "ui:edit_requirement_intake" && requirementIntake) editRequirementIntake(requirementIntake);
  if (name === "ui:apply_requirement_intake" && requirementIntake) {
    const {project, title, source, filename, proof} = requirementIntake;
    const {mode, requirement} = payload;
    return action("apply_requirement_intake", {project, title, source, filename, preview: proof, mode,
      ...(requirement ? {requirement} : {})}, target);
  }
  if (name === "ui:revise") dialog("创建需求修订", "revise", upload, payload);
  if (name === "ui:template_override" || name === "ui:publish_template") {
    const verb = name.slice(3);
    const node = projectTemplateNodes(projectTemplate(payload.project))[payload.node];
    if (!node || node.approval_only === true || node.id === "recovery_handoff") return;
    const override = verb === "template_override";
    const fieldLabel = node.id === "integration_review" ? "联调检查要求" : node.label;
    const value = override ? node.effective : node.latest ?? node.inherited;
    const input = node.kind === "choice" ? `<select name="text" required>${node.options.map((option) =>
      `<option value="${esc(option.value)}"${option.value === value ? " selected" : ""}>${esc(option.label)}</option>`).join("")}</select>`
      : `<textarea class="compact" name="text" maxlength="500" required>${esc(value)}</textarea>`;
    dialog(override ? "编辑项目覆盖" : "更新全局节点", verb, `<label>${esc(fieldLabel)}${input}</label>`, payload);
  }
  if (name === "ui:set_template_reference") {
    const template = projectTemplate(payload.project);
    const pinned = template.mode === "pinned";
    dialog("更改模板版本", "set_template_reference", `<label>项目模板版本
      <select name="reference_version"><option value=""${pinned ? "" : " selected"}>跟随最新（当前 v${esc(template.version)}）</option>
        ${projectTemplateVersions(template).map(({version}) =>
          `<option value="${esc(version)}"${pinned && version === template.inherited_version ? " selected" : ""}>固定 v${esc(version)}</option>`).join("")}
      </select></label>`, payload);
  }
});

app.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.matches("[data-form]")) return;
  event.preventDefault();
  if (form.dataset.form==="document-check") {
    if (busy || form.inert) return;
    const payload=documentCheckPayload(form);
    if (!payload) return;
    form.inert=true;
    try {
      await action("review_document_suggestions",payload,form.querySelector("button[type=submit]"));
    } finally {form.inert=false;}
    return;
  }
  const fields = new FormData(form);
  if (form.dataset.form === "knowledge") {
    await loadKnowledge(Object.fromEntries(fields));
    return;
  }
  if (form.dataset.form === "login") {
    try {
      await api("/api/session", {token: fields.get("token")});
      clearWorkspace();
      if (pathParts()[0] === "login") history.replaceState(null, "", "#home");
      await boot();
    }
    catch (error) { notify(error.message, true); }
    return;
  }
  const stored = JSON.parse(form.dataset.payload || "{}");
  if (form.dataset.form === "service-map-review") {
    const submitter = event.submitter;
    if (submitter?.name !== "status") return;
    return action("review_service_map", {...stored, note:fields.get("note"), status:submitter.value},submitter);
  }
  if (form.dataset.form === "service-catalog") {
    return action("review_service_catalog", {...stored, owner:fields.get("owner"),
      data_scope:fields.get("data_scope"), environment:fields.get("environment"), selected:fields.getAll("selected")},
      form.querySelector("button[type=submit]"));
  }
  if (form.dataset.form === "access") return action(form.dataset.verb, grantPayload(stored, fields), form.querySelector("button[type=submit]"));
  if (form.dataset.form === "requirement-design-item") {
    const decision = fields.get("decision");
    return action(form.dataset.verb, {...stored, decision, repos: decision === "adopted" ? fields.getAll("repos") : [],
      note: fields.get("note")}, form.querySelector("button[type=submit]"));
  }
  const payload = {...stored, ...Object.fromEntries(fields)};
  if (form.dataset.verb === "register_product") payload.projects=fields.getAll("projects");
  if (form.dataset.verb === "subscribe_github_issue") payload.issue = Number(payload.issue);
  if (form.dataset.verb === "review_template_followup" && payload.resolution === "dismiss") delete payload.recovery;
  if (form.dataset.verb === "record_native_recovery_followup") {
    const option = form.elements.trace?.selectedOptions[0];
    if (!option?.dataset.run) return;
    payload.followup = option.dataset.run;
  }
  if (["evaluate_delivery_knowledge", "evaluate_template_improvement"].includes(form.dataset.verb)) {
    const [requirement, version] = payload.fixture.split(":");
    delete payload.fixture;
    Object.assign(payload, {requirement, version: Number(version)});
  }
  const deploy = form.querySelector('input[type="checkbox"][name="deploy_to_test"]');
  if (deploy) payload.deploy_to_test = deploy.checked;
  const staged = form.querySelector('input[type="checkbox"][name="staged_services"]');
  if (staged) payload.staged_services = staged.checked;
  const canary = form.querySelector('input[type="checkbox"][name="canary_enabled"]');
  if (canary) payload.canary_enabled = staged?.checked === true && canary.checked;
  const publish = form.querySelector('input[type="checkbox"][name="publish_pull_requests"]');
  if (publish) payload.publish_pull_requests = publish.checked;
  const reuse = form.querySelector('input[type="checkbox"][name="reuse_previous"]');
  if (reuse) payload.reuse_previous = reuse.checked;
  if (form.dataset.verb === "set_github_subscription") payload.public = fields.has("public");
  if (form.dataset.verb === "set_template_reference") {
    payload.mode = payload.reference_version ? "pinned" : "following";
    if (payload.mode === "following") delete payload.reference_version;
  }
  if (["set_repair_exploration_policy", "set_pr_review_automation"].includes(form.dataset.verb)) {
    payload.enabled = payload.enabled === "true";
    payload.daily_limit = Number(payload.daily_limit);
  }
  const file = fields.get("document");
  delete payload.document;
  try {
    if (file?.size) {
      if (file.size > 1_048_576) throw new Error("请选择 1 MB 以内的文档");
      payload.filename = file.name;
      if (file.name.toLowerCase().endsWith(".docx")) {
        const bytes = new Uint8Array(await file.arrayBuffer());
        let binary = "";
        for (let start = 0; start < bytes.length; start += 8192) {
          binary += String.fromCharCode(...bytes.subarray(start, start + 8192));
        }
        payload.docx = btoa(binary);
      } else {
        payload.source = await file.text();
      }
    }
    await action(form.dataset.verb, payload, form.querySelector("button[type=submit]"));
  } catch (error) { notify(error.message, true); }
});

app.addEventListener("input", (event) => {
  if (event.target.matches("[data-list-search]")) filterList(event.target);
  if (event.target.matches("#clause-search,#clause-pending")) filterDesign(event.target.closest("dialog"));
  if (event.target.form?.dataset.form === "service-catalog" && event.target.name) {
    event.target.form.dataset.dirty = "true";
  }
});

app.addEventListener("change", (event) => {
  if(event.target.matches("[data-bg-filter]"))return filterScenarios(event.target);
  if (event.target.id==="team-product") {
    location.hash=teamRoute(event.target.value);
    return;
  }
  if (event.target.id==="team-requirement" || event.target.id==="team-version") {
    const ctx=teamContext(data,pathParts());
    const req=event.target.id==="team-requirement"?data.requirements[event.target.value]:ctx.requirement;
    const version=event.target.id==="team-version"?event.target.value:req.revisions.at(-1).number;
    location.hash=teamRoute(ctx.team.id,req.id,version,ctx.role.id);
    return;
  }
  if (event.target.dataset.metric) {
    const field = event.target.dataset.metric;
    const next = {...readSelection(pathParts()), [field]: event.target.value};
    if (field !== "focus") next.focus = "all";
    location.hash = metricsRoute(next);
    return;
  }
  if (event.target.id === "workbench-project") {
    location.hash = workbenchRoute(event.target.value, workbenchSelection().kind);
    return;
  }
  if (event.target.id === "template-improvement-node") {
    const {run} = JSON.parse(event.target.form.dataset.payload);
    updateTemplateImprovementValue(event.target, data.runs[run], esc);
  }
  updateRepositoryAccess(event.target);
  if (event.target.id === "external-model-request") {
    document.getElementById("external-model-endpoint").textContent = event.target.selectedOptions[0]?.dataset.endpoint ?? "";
  }
  if (event.target.hasAttribute("data-knowledge-scope")) {
    const filters = Object.fromEntries(new FormData(event.target.form));
    if (event.target.name === "project") {
      filters.requirement = "";
      filters.repo = "";
    }
    filters.version = "";
    filters.compare_version = "";
    void loadKnowledge(filters);
  }
  if (event.target.hasAttribute("data-knowledge-environment")) {
    const filters = Object.fromEntries(new FormData(event.target.form));
    filters.compare_version = "";
    void loadKnowledge(filters);
  }
  const accessField = {"access-project": "project", "access-kind": "kind", "access-subject": "subject"}[event.target.id];
  if (accessField) {
    accessSelection[accessField] = event.target.value;
    if (accessField === "kind") accessSelection.subject = null;
    render();
    document.getElementById(event.target.id)?.focus();
  }
  if (event.target.id === "release-skill-project") {
    location.hash = "capability/" + encodeURIComponent(event.target.value);
  }
  if (event.target.id === "skill-policy-project") {
    policyProject = event.target.value;
    render();
    document.getElementById("skill-policy-project").focus();
  }
  if (event.target.id === "template-project") {
    templateProject = event.target.value;
    templateNode = "integration_review";
    render();
    document.getElementById("template-project").focus();
  }
  if (event.target.id === "template-node") {
    templateNode = event.target.value;
    render();
    document.getElementById("template-node").focus();
  }
});
function visibleWorkflowRuns(workspace) {
  if (currentPage() === "settings" && workspace.maintenance?.directory) return [workspace.maintenance, workspace.access];
  if (currentPage() === "metrics") return [workspace.delivery_metrics, workspace.workbench.projects, conversationStats(workspace)];
  if (currentPage() === "employees") return [workspace.native_dispatch, ...Object.values(workspace.runs).filter((run) => run.workflow)];
  if (currentPage() === "capability") {
    const project = selectedCapabilityProject(workspace);
    return [workspace.projects, project?.id, workspace.quality_gate_skills?.[project?.id], workspace.release_skills?.[project?.id], workspace.repair_skills?.[project?.id],
      workspace.precheck_skills?.[project?.id],
      workspace.precheck_evaluations?.[project?.id], workspace.precheck_evaluation_options?.[project?.id],
      workspace.repair_explorations?.[project?.id], workspace.pr_review_policies?.[project?.id], workspace.conversation_sources?.[project?.id],
      Object.values(workspace.runs).filter(run => workspace.requirements[run.requirement]?.project === project?.id)
        .map(run => [run.improvement, run.workflow?.stages.map(step => step.precheck_retry_available)]),
      projectTemplate(templateProject, workspace)];
  }
  const page = currentPage();
  const issues = workspace.github_issues;
  if (page==="teams") {
    const path=pathParts();
    if(path.length<=2 || path[2]==="space"){
      const scope=spaceContext(workspace,path);
      return [workspace.product_teams,scope.project,scope.docs?.map(({doc})=>doc),scope.list,
        scope.rows?.map(r=>r.run),workspace.document_projects,
        scope.rows?.map(r=>workspace.document_links?.[r.req.id+"/"+r.rev.number])];
    }
    const ctx=teamContext(workspace,path);
    const linked=ctx.team?.repair_revision && ctx.runs.map(r=>[r.key,r.status,r.workflow?.status,
      r.code_revision,r.evidence_revision,r.commit_group?.id,r.completion?.confirmation]);
    return [ctx.run,linked,ctx.revision?.acceptance_review,workspace.product_teams, Object.values(workspace.requirements)
    .map(r=>[r.id,r.revisions.length,r.revisions.at(-1)?.status])];
  }
  if (page === "projects" || page === "requirements") {
    const visible = issues?.sources.length || issues?.subscriptions.length ? [issues] : [];
    if (page === "requirements") {
      const id = pathParts()[1] || selectedRequirement || Object.keys(workspace.requirements)[0];
      const review=requirementVersion(workspace.requirements[id],pathParts()[2])?.acceptance_review;
      if(review)visible.push(review);
      for (const run of Object.values(workspace.runs)) {
        if (run.requirement === id) visible.push(run);
      }
    }
    return visible;
  }
  if (!["delivery", "release", "home"].includes(page)) return [];
  if (page === "home") {
    const {mode, clients} = workspace.native_dispatch ?? {};
    const notices=workspace.product_teams?.map(t=>[t.id,t.reviews]);
    if (!showsCaseDashboard(workspace)) return [notices,workspace.workbench, workspace.delivery_metrics, mode, clients];
    return [notices,workspace.workbench, ...Object.values(workspace.runs).filter((run) => run.kind !== "tracked")];
  }
  const key = pathParts()[1];
  const summaries = key ? [] : Object.values(workspace.runs).filter(r => r.completion||r.assistance).map(r => [r.key, r.status, r.completion, r.assistance?.id, r.assistance?.status]);
  const run = key ? workspace.runs[key] : Object.values(workspace.runs)
    .filter((item) => item.kind !== "tracked").sort((a, b) => b.version - a.version)[0];
  if (!run) return summaries;
  return run.kind === "tracked"
    ? [run, run.commit_group ? testEnvironment(workspace, run) : null, preproductionEnvironment(workspace, run),
        precheckEventLinks(workspace, run), managedBaselineFollowers(run, workspace.runs).map(item => item.key),
        issues?.subscriptions.filter(row => row.requirement === run.requirement),
        run.quality_gate?.skill_source ? workspace.quality_gate_skills?.[workspace.requirements[run.requirement]?.project] : null]
    : [run, ...summaries];
}

function effectiveScope(workspace) {
  return [workspace.actor.role, workspace.access?.effective, Object.keys(workspace.projects)];
}

async function refreshWorkflows() {
  const retesting = !!document.querySelector("dialog[open] [data-cross-retest]");
  if (!data || (busy && !retesting) || refreshingWorkflow || document.hidden) return;
  const restricted = retesting || !!document.querySelector("#ws-switch[open]") || currentPage() === "teams" || currentPage() === "documents" || data.actor.role !== "owner" || !!data.maintenance?.directory
    || !!document.querySelector("dialog[open] [data-service-map],dialog[open] [data-form=document-check],dialog[open] [data-form=acceptance-review],dialog[open] [data-form=assistance],dialog[open] .tm-library");
  if (!restricted && document.querySelector("dialog[open]")) return;
  const original = data;
  const route = location.hash;
  const visible = visibleWorkflowRuns(original);
  const documentsBeforePoll = original.documents;
  if (!restricted && currentPage() !== "employees" && !visible.length) return;
  refreshingWorkflow = true;
  try {
    const updated = await api("/api/workspace");
    if ((busy && !retesting) || data !== original || location.hash !== route) return;
    if (updated.workspace !== original.workspace || updated.actor.id !== original.actor.id) {
      clearWorkspace();
      return boot();
    }
    const answering = document.querySelector("dialog[open] [data-form=assistance]")?.dataset.run;
    if(answering && JSON.stringify(original.runs[answering]?.assistance)!==JSON.stringify(updated.runs[answering]?.assistance)){
      data=updated;
      render();
      notify("求助状态或权限已变化，请查看最新交付记录。",true);
      return;
    }
    const inDocuments = currentPage() === "documents";
    const scopeChanged = restricted && (JSON.stringify(effectiveScope(original)) !== JSON.stringify(effectiveScope(updated))
      || inDocuments && (JSON.stringify(original.document_projects) !== JSON.stringify(updated.document_projects) ||
        JSON.stringify(original.document_create_tokens) !== JSON.stringify(updated.document_create_tokens)));
    if (scopeChanged) {
      void bindDrafts(updated);
      casePreview = null;
      if (inDocuments && !document.querySelector("dialog[open]") &&
          refreshDocumentLibrary(original, updated, documentsBeforePoll, true)) {
        data = updated;
        return;
      }
      resetDocuments();
      data = updated;
      if (currentPage() === "knowledge") await loadKnowledge();
      else render();
    } else if (inDocuments) {
      refreshDocumentLibrary(original, updated, documentsBeforePoll);
    } else if (!document.querySelector("dialog[open]") &&
        JSON.stringify(visible) !== JSON.stringify(visibleWorkflowRuns(updated))) {
      data = updated;
      render();
    }
  } catch (error) {
    if ([401,403,404].includes(error.status) && data===original) await showLogin({expired:true});
  } finally {
    refreshingWorkflow = false;
  }
}

window.addEventListener("hashchange", event => {
  if (!data) return;
  const from = new URL(event.oldURL).hash.slice(1).split("/");
  const teamPanel=document.querySelector("dialog[open]:has([data-form=team-output],[data-form=team-rule],[data-form=acceptance-review],[data-form=assistance])");
  if (teamPanel && !teamPanel.dispatchEvent(new Event("cancel",{cancelable:true}))) {
    history.replaceState(null,"",event.oldURL);
    return;
  }
  if (from[0] === "documents" && !canLeaveDocuments()) {
    history.replaceState(null, "", event.oldURL);
    return;
  }
  const to = pathParts();
  if (from[0] !== to[0] || (to[0]==="teams" && (to[2]==="space"||from[2]==="space"||from[1]!==to[1])) || (["requirements", "delivery"].includes(to[0]) && from[1] !== to[1])) {
    window.scrollTo(0, 0);
  }
  if (currentPage() === "knowledge") void loadKnowledge();
  else render({followCapabilityLink: true});
});
window.setInterval(()=>{
  if (currentPage() !== "documents" || !streamingDocument() || document.querySelector("#ws-switch[open]")) void refreshWorkflows();
}, 1000);
function clearWorkspace() {
  resetDocuments();
  collapsedSidebar=false;
  focusedDelivery=null;
  data = null;
  selectedRequirement = "REQ-042";
  selectedRun = selectedVersion = templateProject = policyProject = casePreview = requirementIntake = null;
  templateNode = "integration_review";
  accessSelection = {};
  knowledgeFilters = {};
  knowledgeResult = null;
  knowledgePending = false;
  knowledgeError = "";
  knowledgeRequest++;
  app.replaceChildren();
  notification.hidden = true;
  notification.textContent = "";
}

async function showLogin({expired = false, logout = false} = {}) {
  clearWorkspace();
  await purgeDrafts(!logout);
  app.setAttribute("aria-busy", "true");
  const config = await api("/api/enterprise/login").catch(() => null);
  if (data) return;
  app.innerHTML = loginCard(config, {expired, failed:location.hash === "#login/enterprise-error"}, {esc});
  app.setAttribute("aria-busy", "false");
}

async function boot(workspace) {
  try {
    data = workspace || await api("/api/workspace");
    await bindDrafts(data);
    if (currentPage() === "knowledge") await loadKnowledge();
    else render({followCapabilityLink: true});
  } catch (error) {
    if (error.status===401 || (!data && [403,404].includes(error.status))) return showLogin();
    if (!data && (!error.status || error.status>=500) &&
        await mountOfflineDocument(app,{mountDocuments,resetDocuments,esc,time,notify,boot})) return;
    clearWorkspace();
    app.innerHTML = `<main class="loading">${empty(error.message)}</main>`;
    app.setAttribute("aria-busy", "false");
  }
}
boot();
