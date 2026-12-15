import {availableRecoveryTemplateSource, conversationReworkEvidence, templateFollowupCheckEvidence} from "./template-improvements.js";

const statuses = {open: "待处理", done: "已处理", withdrawn: "已撤销"};
const sources = {
  confirmed_friction: "已确认摩擦",
  conversation_feedback: "签名会话反馈",
  reviewed_conversation_feedback: "已复核会话反馈",
  local_validation: "固定提交本机检查",
  local_model_precheck: "开发候选仓库预检",
  pull_request_review_comment: "PR 评审评论",
  reviewed_pr_comment: "已研判的 PR 评论",
  knowledge_source_recheck: "知识来源待复核",
  template_source_recheck: "模板改进待复核",
  template_followup_failure: "模板生效后的同套件失败",
  security_quality_gate: "安全与质量门禁失败",
  workflow_run: "远程 CI 失败",
};

const categories = {knowledge: "知识改进", diagnosis: "执行诊断", workflow: "流程与工具改进", dismiss: "无需跟进"};
const conversationKinds = {session: "研发会话", group: "群聊"};
const feedbackTypes = {correction: "纠正", context: "补充上下文", progress: "推进或阻塞"};
const followupRecoveryKinds = {rerun: "失败相关提交未变", changed_commit: "变更提交后通过"};
const ciConclusions = {success: "通过", failure: "失败", timed_out: "超时", action_required: "需处理"};
const turnStatuses = {collecting: "收集片段", evidence_only: "已重建", awaiting_repeat: "等待重复信号",
  awaiting_semantics: "等待本机研判", candidate: "已生成复核任务", reviewed: "已复核", withdrawn: "已撤回", stale: "证据已换版"};
const nativeRecoverySource = "native_role_interruption";
const nativeStages = {development: "业务系统开发", review: "研发", test: "测试"};
const nativeReasons = {lease_expired: "执行租约到期", executor_interrupted: "执行器意外中断",
  executor_stalled: "执行客户端长时间无进展"};
const analysisStatuses = {queued: "等待研判", running: "研判中", retry_wait: "等待重试", handover: "需人工接管",
  suggested: "建议待确认", manual: "已人工处理"};
const failureLabels = {lease_expired: "上次执行中断", model_unavailable: "本机模型暂不可用",
  model_reply: "模型答复缺少可信引用", permission_changed: "研发员工授权已变化",
  permission_missing: "缺少获准读取仓库和测试证据的研发员工",
  policy_changed: "自动研判策略已更新", source_changed: "原评论或冻结提交已变化",
  source_unavailable: "评论来源暂不可用", ambiguous_edit: "同一时刻收到不同正文，请核对原 PR", comment_limit: "评论正文超出研判范围", manual_retry: "人工重新排队"};

const qualityGateStatuses = {pending: "待执行", failed: "阻塞", reviewed: "阻塞 · 已人工复核", retrying: "重新检查中", passed: "已通过"};

function qualityGateRoute(run, gate) {
  return `delivery/${encodeURIComponent(run.key)}/quality-gates${gate ? `/${encodeURIComponent(gate)}` : ""}`;
}

function qualityGateReview(review, {esc, time}) {
  if (!review) return "";
  return `<p class="micro">人工复核 · ${esc(review.actor.name || review.actor.id)} · ${esc(time(review.at))}</p>
    <p class="body-text">${esc(review.reason)}</p>`;
}

function qualityGateReplacement(proof, run, {esc, link}) {
  if (!proof) return "";
  return `<div class="actions"><p class="micro">后续通过提交组 <code class="mono">${esc(proof.group)}</code></p>
    ${link("查看后续通过回执", qualityGateRoute(run, proof.gate), "small")}</div>`;
}

function qualityGateReceipt(record, run, ui, controls = "") {
  const {esc, time, table, badge} = ui;
  const commits = (record.commits ?? []).map(({repo, commit}) => [esc(repo), `<code class="mono">${esc(commit)}</code>`]);
  const checks = (record.checks ?? []).map(row => [esc(row.repo), badge(row.passed ? "verified" : "failed"),
    esc(row.scanned_files), esc(row.binary_files), esc(row.scanned_bytes)]);
  const findings = (record.findings ?? []).map(row => [esc(row.repo), `<code class="mono">${esc(row.path)}</code>${row.line > 0
    ? ` · 第 ${esc(row.line)} 行` : ""}`, `<code class="mono">${esc(row.rule)}</code>`, esc(row.message)]);
  return `<article class="rail-item" id="${esc(qualityGateRoute(run, record.id))}" tabindex="-1"
      data-quality-gate="${esc(record.id)}">
    <div class="actions"><h3>${record.passed ? "门禁检查通过" : "门禁检查失败"}</h3>${badge(record.passed ? "verified" : "failed")}</div>
    <p class="micro">第 ${esc(record.round)} 轮 · ${esc(time(record.at))} · <code class="mono">${esc(record.id)}</code></p>
    <p class="micro">固定提交组 <code class="mono">${esc(record.group)}</code></p>
    ${commits.length ? table(["仓库", "固定 Git 提交"], commits) : ""}
    ${checks.length ? `<h4>安全扫描</h4>${table(["仓库", "结果", "扫描文件", "跳过的二进制文件", "扫描字节"], checks)}` : ""}
    ${findings.length ? `<h4>规则命中</h4>${table(["仓库", "文件位置", "规则", "发现"], findings)}` : ""}
    ${record.findings_truncated ? '<p class="micro">回执仅保留部分发现。</p>' : ""}
    ${qualityGateReview(record.review, ui)}${qualityGateReplacement(record.replacement, run, ui)}${controls}</article>`;
}

export function qualityGateCard(run, ui) {
  const gate = run.quality_gate;
  if (!gate) return "";
  const {esc, card, badge, empty, btn, link} = ui;
  const current = gate.current;
  const frozenSkill = run.workflow?.stages.find(step => step.id === "development")?.quality_gate_skill;
  const payload = {run: run.key, gate: current?.id};
  const actions = current ? btn("复核质量门禁", "ui:review_quality_gate", payload, "primary small", gate.can_review === true) +
    btn("重试质量门禁", "retry_quality_gate", payload, "small", gate.can_retry === true) : "";
  const history = (gate.history ?? []).filter(record => record.id !== current?.id);
  return `<div id="${esc(qualityGateRoute(run))}" tabindex="-1">${card("交付质量门禁", `<div class="stack">
    <p>冻结策略 <code class="mono">${esc(gate.policy)}</code></p>
    ${frozenSkill ? `<p class="micro">本轮重试固定的 Skill <code class="mono">${esc(frozenSkill.id)}</code> · v${esc(frozenSkill.version)}</p>` : ""}
    ${run.validation?.length ? link("查看固定提交测试回执", `${qualityGateRoute(run)}/tests`, "small") : ""}
    ${current ? qualityGateReceipt(current, run, ui, actions ? `<div class="actions">${actions}</div>` : "") :
      empty("尚未产生固定提交组的门禁回执。")}
    ${history.length ? `<h3>历史门禁回执</h3>${[...history].reverse().map(record => qualityGateReceipt(record, run, ui)).join("")}` : ""}
    </div>`, badge(qualityGateStatuses[gate.status] ?? gate.status))}</div>`;
}

export function qualityGateReviewDialog(payload, run, ui) {
  const board = run?.quality_gate;
  if (board?.can_review !== true || !board.current || board.current.id !== payload.gate || board.current.passed) return;
  const {dialog, esc} = ui;
  return dialog("复核质量门禁", "review_quality_gate", `<p>核对失败提交组 <code class="mono">${esc(board.current.group)}</code>。</p>
    <p>复核记录核对结果。门禁须经机器重新检查才能通过。</p>
    <label>复核依据<textarea name="reason" class="compact" maxlength="400" required></textarea></label>`,
    {run: run.key, gate: board.current.id}, "确认复核");
}

function qualityGateImprovementEvent(event, run, ui) {
  const {esc, time, link} = ui;
  const skillSource = run.quality_gate?.skill_source?.gate === event.evidence.gate
    ? link("查看修复 Skill 来源", qualityGateRoute(run, "skill-source"), "small") : "";
  return `<article class="rail-item">${evidenceDetails(event, esc)}
    <p class="micro">${esc(time(event.at))} · ${esc(statuses[event.state])}</p>
    ${link("查看失败门禁回执", qualityGateRoute(run, event.evidence.gate), "small")}
    ${qualityGateReview(event.evidence.review, ui)}${qualityGateReplacement(event.resolved_by, run, ui)}${skillSource}</article>`;
}

export const qualityGateSkillActions = new Set(["propose_quality_gate_skill", "evaluate_quality_gate_skill",
  "approve_quality_gate_skill", "rollback_quality_gate_skill"]);

const qualityGateSkillStatuses = {pending_evaluation: "待独立评测", pending_approval: "待人工审批", active: "已启用", inactive: "已停用"};
const qualityGateStrategyV2 = "scoped-quality-findings-v2";
const qualityGateStrategies = {"scoped-quality-findings-v1": "修复策略 v1", [qualityGateStrategyV2]: "修复策略 v2"};

function qualityGateSkillRoute(project, skill) {
  return `capability/${encodeURIComponent(project)}/${encodeURIComponent(skill)}`;
}

function qualityGateSkillProvenance(source, ui, visibleRuns) {
  const {esc, link} = ui;
  const {issue, run} = source;
  const issuePath = issue?.repository && Number.isSafeInteger(issue.number) && issue.number > 0
    ? `https://github.com/${issue.repository}/issues/${issue.number}` : "";
  const issueReference = issue?.number ? `<span>Issue #${esc(issue.number)}</span>` : "";
  const issueLink = issuePath && /^[A-Za-z0-9._-]+\/[A-Za-z0-9._-]+$/.test(issue.repository) && issue.url === issuePath
    ? `<a href="${esc(issuePath)}" target="_blank" rel="noopener noreferrer">查看 GitHub Issue</a>` : "";
  const traceLinks = run && (!visibleRuns || Object.hasOwn(visibleRuns, run)) ? `<div class="actions">
    ${link("查看失败门禁回执", qualityGateRoute({key: run}, source.gate), "small")}
    ${link("查看通过门禁回执", qualityGateRoute({key: run}, source.fixed_gate), "small")}</div>` : "";
  return `<div class="rail-item"><div class="actions">${issueReference}${issueLink}</div>
    ${issue?.revision ? `<p class="micro">Issue 固定版本 <code class="mono">${esc(issue.revision)}</code></p>` : ""}
    <p class="micro">来源需求 <code class="mono">${esc(source.requirement)}</code> · v${esc(source.version)}</p>
    <p class="micro">失败提交组 <code class="mono">${esc(source.group)}</code></p>
    <p class="micro">通过提交组 <code class="mono">${esc(source.fixed_group)}</code></p>
    <p class="micro">测试部署 <code class="mono">${esc(source.deployment)}</code></p>
    ${qualityGateReview(source.review, ui)}${traceLinks}</div>`;
}

export function qualityGateSkillSource(run, ui, project, ledger) {
  const source = run.quality_gate?.skill_source;
  if (!source) return "";
  const {card, btn, link, esc} = ui;
  const candidate = !source.variants && ledger?.versions.find(item => item.source.run === run.key && item.source.gate === source.gate);
  const payload = {run: run.key, gate: source.gate};
  const controls = source.variants ? "" : btn("生成待评测 Skill", "ui:propose_quality_gate_skill", payload,
    "primary small", source.can_propose === true && !candidate);
  const variants = (source.variants ?? []).map(variant => {
    const label = qualityGateStrategies[variant.strategy] ?? variant.strategy;
    return `<div class="actions rail-item" data-quality-skill-strategy="${esc(variant.strategy)}"><p>${esc(label)}</p>
      ${variant.skill && project ? link(`查看 ${label} 的 Skill`, qualityGateSkillRoute(project, variant.skill), "small") : ""}
      ${btn(`生成${label}候选`, "ui:propose_quality_gate_skill", {...payload, strategy: variant.strategy}, "primary small",
        ledger?.can_manage === true && variant.available === true && !variant.skill)}</div>`;
  }).join("");
  return `<div id="${esc(qualityGateRoute(run, "skill-source"))}" tabindex="-1">${card("质量门禁修复来源",
    qualityGateSkillProvenance(source, ui) + variants + (candidate && project
      ? link("查看关联 Skill", qualityGateSkillRoute(project, candidate.id), "small") : ""), controls)}</div>`;
}

function qualityGateSkillMayApprove(version) {
  return version.can_approve === true && version.status === "pending_approval" && version.evaluation?.status === "passed" &&
    version.evaluation?.report?.eligible === true && version.evaluation.report.verdict === "improved";
}

function qualityGateSkillHoldouts(version, ledger, data) {
  if (version.can_evaluate !== true) return [];
  const used = new Set((version.evaluations ?? []).map(row => row.requirement));
  return (ledger.holdouts ?? []).filter(row => row.requirement !== version.source.requirement && row.group !== version.source.group &&
    (version.strategy !== qualityGateStrategyV2 || row.v2_eligible === true) &&
    !used.has(row.requirement) && Object.hasOwn(data.runs, row.run) && (!version.scope || row.scope &&
      row.scope.policy === version.scope.policy && row.scope.repositories.join("\n") === version.scope.repositories.join("\n") &&
      row.scope.rules.every(rule => version.scope.rules.includes(rule))));
}

function qualityGateTiming(arms, esc, table) {
  const rows = [];
  for (const [label, arm] of arms) {
    const calls = arm.requests;
    if (!Array.isArray(calls) || !calls.length || calls.length !== arm.calls ||
        !Number.isSafeInteger(arm.elapsed_ms) || !calls.every(call =>
          Number.isSafeInteger(call?.elapsed_ms) && call.elapsed_ms >= 0 &&
          Number.isSafeInteger(call.input_tokens) && call.input_tokens > 0)) continue;
    const model = calls.reduce((sum, call) => sum + call.elapsed_ms, 0);
    if (model > arm.elapsed_ms) continue;
    const tokens = calls.reduce((sum, call) => sum + call.input_tokens, 0);
    rows.push([esc(label), (model / 1000).toFixed(3), ((arm.elapsed_ms - model) / 1000).toFixed(3), esc(tokens)]);
  }
  if (!rows.length) return "";
  return `<details class="details"><summary>耗时与模型输入</summary>
    ${table(["方案", "模型耗时（秒）", "其他环节（秒）", "输入 Token"], rows)}
    <p class="micro">其他环节耗时为总耗时扣除本机模型调用时间，包含岗位交接、检查、部署和等待。</p></details>`;
}

function qualityGateSkillMetrics(evaluation, data, {esc, table, link}, strategy) {
  if (!evaluation) return "";
  const states = {queued: "已固定，等待本机评测", running: "评测中", passed: "评测已归档", completed: "评测已归档", failed: "评测已归档"};
  const report = evaluation.report;
  const candidate = qualityGateStrategies[strategy] ?? "候选 Skill";
  const arms = [["普通重试", report?.arms?.ordinary], [candidate, report?.arms?.candidate]].filter(([, arm]) => arm);
  const metrics = arms.length ? table(["方案", "首轮通过", "返工次数", "耗时（秒）", "模型调用", "输出 Token"], arms.map(([label, arm]) => [
    esc(label), typeof arm.first_round_passed === "boolean" ? arm.first_round_passed ? "通过" : "未通过" : "未记录",
    esc(arm.reworks ?? "未记录"), Number.isFinite(arm.elapsed_ms) ? esc((arm.elapsed_ms / 1000).toFixed(3)) : "未记录",
    esc(arm.calls ?? "未记录"), esc(arm.output_tokens ?? "未记录"),
  ])) : "";
  const attempts = arms.flatMap(([label, arm]) => (arm.attempts ?? []).map(attempt => [label, attempt]));
  const hasConstraints = attempts.some(([, attempt]) => Array.isArray(attempt.constrained_repositories));
  const coverage = attempts.flatMap(([label, attempt]) => (attempt.commits ?? []).map(row => [
    esc(label), esc(attempt.round ?? "—"), esc(row.repo), `<code class="mono">${esc(row.commit)}</code>`,
    `<code class="mono">${esc(attempt.group)}</code>`, `<code class="mono">${esc(attempt.gate)}</code>`,
    ...(hasConstraints ? [Array.isArray(attempt.constrained_repositories)
      ? attempt.constrained_repositories.includes(row.repo) ? "已应用约束" : "未应用约束" : "未记录"] : []),
  ]));
  const observed = report?.duration_delta_ms;
  const followup = evaluation.run && Object.hasOwn(data.runs, evaluation.run)
    ? link("查看独立评测的失败回执", qualityGateRoute({key: evaluation.run}, evaluation.gate), "small") : "";
  return `<div class="rail-item"><h4>独立评测</h4>
    <p>${esc(states[evaluation.status] ?? evaluation.status)} · <code class="mono">${esc(evaluation.id)}</code></p>
    ${evaluation.group ? `<p class="micro">固定失败提交组 <code class="mono">${esc(evaluation.group)}</code></p>` : ""}
    ${evaluation.receipt_sha256 ? `<p class="micro">失败回执 SHA-256 <code class="mono">${esc(evaluation.receipt_sha256)}</code></p>` : ""}
    ${evaluation.acceptance_sha256 ? `<p class="micro">验收脚本 SHA-256 <code class="mono">${esc(evaluation.acceptance_sha256)}</code></p>` : ""}
    ${evaluation.smoke_sha256 ? `<p class="micro">部署后验收脚本 SHA-256 <code class="mono">${esc(evaluation.smoke_sha256)}</code></p>` : ""}
    ${evaluation.budget ? `<p class="micro">每组预算 ${esc(evaluation.budget.max_calls)} 次调用 · 每次最多 ${esc(evaluation.budget.max_output_tokens)} 输出 Token</p>` : ""}
    ${report?.report_sha256 ? `<p class="micro">评测回执 SHA-256 <code class="mono">${esc(report.report_sha256)}</code></p>` : ""}
    ${metrics ? `<p class="micro">本机 Qwen · 固定失败输入对照</p>${metrics}` : ""}
    ${Number.isFinite(observed) ? `<p class="micro">单次耗时观察 · 候选减普通重试 ${esc((observed / 1000).toFixed(3))} 秒</p>` : ""}
    ${qualityGateTiming(arms, esc, table)}
    ${report?.verdict === "equivalent" ? '<p class="micro">两组均通过且返工次数相同。单次耗时差不作为启用依据。</p>' : ""}
    ${coverage.length ? `<details class="details"><summary>逐仓评测证据</summary>
      ${table(["方案", "轮次", "仓库", "提交", "提交组", "门禁回执", ...(hasConstraints ? ["修复约束"] : [])], coverage)}</details>` : ""}
    ${report ? `<p>${report.eligible ? "达到晋升条件" : "未达到晋升条件"}</p>` : ""}
    ${evaluation.error ? `<p class="body-text">${esc(evaluation.error)}</p>` : ""}${followup}</div>`;
}

export function qualityGateSkillCard(project, data, ui) {
  const ledger = data.quality_gate_skills?.[project];
  if (!ledger || !ledger.versions.length) return "";
  const {esc, time, card, badge, btn, empty} = ui;
  const rows = ledger.versions.map(version => {
    const payload = {project, skill: version.id};
    const approve = btn("批准并启用 Skill", "ui:approve_quality_gate_skill", {...payload, evaluation: version.evaluation?.id},
      "primary small", qualityGateSkillMayApprove(version));
    const rollback = btn("回退质量门禁修复 Skill", "ui:rollback_quality_gate_skill", payload, "small",
      version.can_rollback === true && ledger.active === version.id);
    const holdouts = qualityGateSkillHoldouts(version, ledger, data).map(row => `<div class="actions rail-item">
      <p class="micro">${esc(row.requirement)} · v${esc(row.version)} · <code class="mono">${esc(row.group)}</code></p>
      ${btn("运行独立评测", "ui:evaluate_quality_gate_skill", {...payload, run: row.run, gate: row.gate}, "small")}</div>`).join("");
    const approval = version.approval;
    const restored = version.rollback;
    const earlier = (version.evaluations ?? []).filter(item => item.id !== version.evaluation?.id);
    return `<article class="rail-item" id="${esc(qualityGateSkillRoute(project, version.id))}" tabindex="-1" data-quality-gate-skill="${esc(version.id)}">
      <div class="actions"><h3>${esc(version.id)} · v${esc(version.version)}</h3>${badge(qualityGateSkillStatuses[version.status] ?? version.status)}</div>
      ${version.strategy ? `<p class="micro">${esc(qualityGateStrategies[version.strategy] ?? version.strategy)}</p>` : ""}
      ${qualityGateSkillProvenance(version.source, ui, data.runs)}
      ${version.scope ? `<p class="micro">适用范围 ${esc(version.scope.policy)} · ${esc(version.scope.repositories.join("、"))}
        · ${esc(version.scope.rules.join("、"))}</p>` : ""}
      ${qualityGateSkillMetrics(version.evaluation, data, ui, version.strategy)}
      ${earlier.length ? `<details class="details"><summary>历史独立评测</summary>
        ${[...earlier].reverse().map(item => qualityGateSkillMetrics(item, data, ui, version.strategy)).join("")}</details>` : ""}
      ${version.evaluation_blocked_reason ? `<p class="body-text">${esc(version.evaluation_blocked_reason)}</p>` : ""}
      ${holdouts ? `<h4>可选独立需求</h4>${holdouts}` : version.can_evaluate ? empty("暂无具备固定失败回执的独立需求。") : ""}
      ${approval?.actor ? `<p class="micro">审批记录 · ${esc(approval.actor.name || approval.actor.id)} · ${esc(time(approval.at))}
        ${approval.evaluation ? ` · <code class="mono">${esc(approval.evaluation)}</code>` : ""}</p>` : ""}
      ${restored?.actor ? `<p class="micro">回退记录 · ${esc(restored.actor.name || restored.actor.id)} · ${esc(time(restored.at))}
        · 恢复至 <code class="mono">${esc(restored.target === "baseline" ? "基础流程" : restored.target)}</code></p>` : ""}
      ${approve || rollback ? `<div class="actions">${approve}${rollback}</div>` : ""}</article>`;
  });
  return card("质量门禁修复 Skill", `<p class="micro">当前生效版本 ${esc(ledger.active === "baseline" ? "基础流程" : ledger.active)}
    · 启用代次 ${esc(ledger.generation)}</p>${rows.join("")}`);
}

export function qualityGateSkillDialog(action, payload, data, ui) {
  const {dialog, esc} = ui;
  if (action === "propose_quality_gate_skill") {
    const run = data.runs[payload.run];
    const source = run?.quality_gate?.skill_source;
    if (!source || source.gate !== payload.gate) return;
    const target = {run: run.key, gate: source.gate};
    let strategy = "";
    if (source.variants) {
      const project = data.requirements?.[run.requirement]?.project;
      const variant = source.variants.find(row => row.strategy === payload.strategy);
      if (data.quality_gate_skills?.[project]?.can_manage !== true || variant?.available !== true || variant.skill) return;
      target.strategy = variant.strategy;
      strategy = qualityGateStrategies[variant.strategy] ?? variant.strategy;
    } else if (source.can_propose !== true || payload.strategy) return;
    return dialog("生成质量门禁修复候选", action, (strategy ? `<p>${esc(strategy)}</p>` : "") +
      qualityGateSkillProvenance(source, ui, data.runs), target, "生成待评测 Skill");
  }
  const ledger = data.quality_gate_skills?.[payload.project];
  const version = ledger?.versions.find(row => row.id === payload.skill);
  if (!version) return;
  const target = {project: payload.project, skill: version.id};
  if (action === "evaluate_quality_gate_skill") {
    const holdout = qualityGateSkillHoldouts(version, ledger, data).find(row => row.run === payload.run && row.gate === payload.gate);
    if (!holdout) return;
    return dialog("运行独立评测", action, `<p>用本机 Qwen 对照普通重试和候选 Skill。</p>
      <p>独立需求 <code class="mono">${esc(holdout.requirement)}</code> · 固定提交组 <code class="mono">${esc(holdout.group)}</code></p>`,
      {...target, run: holdout.run, gate: holdout.gate}, "开始评测");
  }
  if (action === "approve_quality_gate_skill") {
    if (!qualityGateSkillMayApprove(version) || version.evaluation.id !== payload.evaluation) return;
    return dialog("批准并启用 Skill", action, `<p>请核对该版本的独立评测回执。批准后，本项目中符合策略、仓库和规则范围的质量门禁重试可以使用此 Skill。</p>
      ${qualityGateSkillMetrics(version.evaluation, data, ui, version.strategy)}`, {...target, evaluation: version.evaluation.id}, "确认启用");
  }
  if (action === "rollback_quality_gate_skill" && version.can_rollback === true && ledger.active === version.id) {
    return dialog("回退质量门禁修复 Skill", action,
      `<p>回退后，后续交付将恢复使用上一批准版本或基础流程。已记录的评测与原有回执仍可核查。</p>`, target, "确认回退");
  }
}

function analysisDetails(analysis, esc) {
  if (!analysis) return "";
  const suggestion = analysis.suggestion;
  return `<p class="micro">本机研判 · ${esc(analysisStatuses[analysis.status])} · 已尝试 ${esc(analysis.attempts)} 次
    ${analysis.reason ? ` · ${esc(failureLabels[analysis.reason] ?? analysis.reason)}` : ""}</p>
    ${suggestion ? `<p class="body-text">建议 ${esc(categories[suggestion.category])} · ${suggestion.method === "rule" ? "规则初筛" : esc(suggestion.model)}</p>
    ${suggestion.request ? `<p class="micro mono">${esc(suggestion.request)}</p>` : ""}` : ""}
    ${analysis.history?.length ? `<details class="details"><summary>查看研判记录</summary>${analysis.history.map(row =>
      `<p class="micro">${esc(failureLabels[row.kind] ?? ({claimed: "已领取", suggested: "已生成建议"})[row.kind] ?? row.kind)}
         · 第 ${esc(row.attempt)} 次${row.request ? ` · ${esc(row.request)}` : ""}</p>`).join("")}</details>` : ""}`;
}

function evidenceDetails(event, esc) {
  const ref = event.evidence;
  if (event.source === "template_followup_failure") {
    return `<p class="body-text">${esc(sources[event.source])}</p>
      <p class="micro">模板变更 <span class="mono">${esc(ref.change)}</span> · 节点 <span class="mono">${esc(ref.node)}</span></p>
      <details class="details"><summary>查看检查回执</summary>${templateFollowupCheckEvidence(ref, esc)}</details>`;
  }
  const coordinates = [ref.repo, ref.stage, ref.suite, ref.pull ? `PR #${ref.pull}` : "",
    ref.comment ? `评论 #${ref.comment}` : "",
    ref.workflow_id ? `工作流 ${ref.workflow_id} · 执行 ${ref.id} · 第 ${ref.run_attempt} 次 · ${ref.conclusion}` : "",
    ref.revision ? `摩擦复核 ${ref.revision}` : ""].filter(Boolean).join(" · ");
  return `<p class="body-text">${esc(sources[event.source])}${coordinates ? ` · ${esc(coordinates)}` : ""}</p>
    ${ref.conversation_source ? `<p class="micro">${esc(conversationKinds[ref.conversation_kind])} · ${esc(ref.conversation_source)}
      · ${esc(feedbackTypes[ref.category])}</p><p class="micro mono">来源回执 ${esc(ref.message)}</p>
      <p class="micro mono">关联证据 ${esc(ref.reference)}</p>` : ""}
    ${ref.turn_ids ? `<p class="micro">轮次识别 · ${esc(ref.turn_ids.length)} 轮 · ${esc(ref.turn_receipts.length)} 份回执</p>
      ${ref.turn_ids.map(id => `<p class="micro mono">轮次 ${esc(id)}</p>`).join("")}` : ""}
    ${ref.turn_semantics ? `<p class="micro">本机 Qwen 语义建议</p>` : ""}
    ${[ref.group, ref.head, ref.base, ref.request, ref.trace, ref.affected_knowledge, ref.affected_template,
      ...(ref.evidence ?? []), ...(event.knowledge_items ?? (event.knowledge ? [event.knowledge] : []))].filter(Boolean).map(id =>
      `<p class="micro mono">${esc(id)}</p>`).join("")}
    ${Object.entries(ref.commits ?? {}).map(([repo, commit]) => `<p class="micro mono">${esc(repo)} · ${esc(commit)}</p>`).join("")}`;
}

function followupRecoveryEvidence(recovery, label, esc, time) {
  if (!recovery) return "";
  if (typeof recovery === "string") return `<p class="micro mono">${label} ${esc(recovery)}</p>`;
  const kind = followupRecoveryKinds[recovery.kind];
  return `<details class="details"><summary>${label}${kind ? ` · ${kind}` : ""}</summary>
    ${recovery.at ? `<p class="micro">检查时间 ${esc(time(recovery.at))}</p>` : ""}
    ${templateFollowupCheckEvidence(recovery, esc)}</details>`;
}

function followupDecisionDetails(review, esc, time) {
  return `<p class="micro">${review.resolution === "verified" ? "恢复已核实" : "已排除"}
    · ${esc(review.actor.name)} · ${esc(time(review.at))}</p>
    <p class="body-text">${esc(review.reason)}</p>
    ${review.failure ? `<details class="details"><summary>查看当时的失败回执</summary>
      ${templateFollowupCheckEvidence(review.failure, esc)}</details>` : ""}
    ${followupRecoveryEvidence(review.recovery, "查看复核采用的通过回执", esc, time)}`;
}

function followupReviewDetails(event, esc, time) {
  const previous = event.followup_history ?? [];
  const history = previous.length ? `<details class="details"><summary>以往复核记录</summary>
    ${[...previous].reverse().map(review => `<div class="rail-item">${followupDecisionDetails(review, esc, time)}</div>`).join("")}</details>` : "";
  if (event.state === "open") {
    const pending = event.recovery ? `<p class="micro">已找到可比通过回执，待人工复核。</p>
      ${followupRecoveryEvidence(event.recovery, "查看可比通过回执", esc, time)}`
      : '<p class="micro">暂无可比通过回执，待人工复核。</p>';
    return pending + history;
  }
  return (event.followup_review ? followupDecisionDetails(event.followup_review, esc, time) : "") + history;
}

function nativeReceipt(check, title, esc, time) {
  return `<details class="details"><summary>${title}</summary>
    <p class="micro">${esc(time(check.at))} · 自动恢复 ${esc(check.automatic_restarts)} 次</p>
    ${templateFollowupCheckEvidence({...check, stage: "test"}, esc)}
  </details>`;
}

function nativeActions(event) {
  return {
    review: event.active && event.state === "open" && !event.native_review,
    followup: event.active && event.native_review?.resolution === "verified"
      && !event.native_followup && !event.followup_unavailable && !!event.followup_options?.length,
  };
}

function nativeRecoveryEvent(event, run, {esc, time, btn, canEdit}) {
  const evidence = event.evidence;
  const review = event.native_review;
  const followup = event.followup_unavailable ? null : event.native_followup;
  const actions = nativeActions(event);
  const payload = {run: run.key, event: event.id, revision: event.native_revision};
  const template = event.active && availableRecoveryTemplateSource(run.template_improvement, event.id);
  const coordinates = [["Git 基线", evidence.baselines], ["中断时固定的提交", evidence.commits]];
  return `<article class="rail-item">
    <p class="body-text">岗位中断事件 · ${esc(nativeStages[evidence.stage])} · 第 ${esc(evidence.round)} 轮</p>
    <p class="micro">${esc(nativeReasons[evidence.reason])} · 自动恢复 ${esc(evidence.automatic_restarts)} 次 · ${esc(time(event.at))}</p>
    <details class="details"><summary>查看中断证据</summary>
      <p class="micro mono">交付轨迹 ${esc(evidence.trace)}</p>
      ${coordinates.flatMap(([label, refs]) => Object.entries(refs ?? {}).map(([repo, commit]) =>
        `<p class="micro mono">${label} · ${esc(repo)} · ${esc(commit)}</p>`)).join("")}
    </details>
    ${event.recovery ? nativeReceipt(event.recovery, event.recovery_current ? "同轮通过回执" : "历史恢复回执", esc, time)
      : '<p class="micro">暂无同轮通过回执。</p>'}
    ${review ? `<p class="micro">${review.resolution === "verified" ? "已核实恢复" : "已排除"} · ${esc(review.actor.name)} · ${esc(time(review.at))}</p>
      <p class="body-text">${esc(review.reason)}</p>` : ""}
    ${followup ? `<p class="micro"><a href="#delivery/${encodeURIComponent(followup.run)}">查看后续独立交付</a>
      · ${esc(followup.recorded_by.name)}</p>
      ${nativeReceipt(followup, event.followup_current ? "已登记的后续回执" : "历史后续回执", esc, time)}` : ""}
    ${event.followup_unavailable ? '<p class="micro">后续回执已登记，当前权限仅可查看本次交付。</p>' : ""}
    ${btn("复核岗位中断", "ui:review_native_recovery", payload, "small", canEdit && actions.review)}
    ${btn("登记独立交付", "ui:record_native_recovery_followup", payload, "small", canEdit && actions.followup)}
    ${btn("提交接管指引候选", "ui:propose_template_improvement",
      {...payload, revision: template?.revision}, "small", canEdit && !!template)}
  </article>`;
}

export function nativeRecoveryDialog(followup, payload, {dialog, esc, run, time, canEdit}) {
  if (!canEdit) return;
  const event = run?.improvement?.children.filter(child => child.kind === "native_recovery_review").flatMap(child => child.events)
    .find(item => item.id === payload.event && item.source === nativeRecoverySource);
  if (!event || event.native_revision !== payload.revision) return;
  const actions = nativeActions(event);
  const target = {run: run.key, event: event.id, revision: event.native_revision};
  if (followup) {
    if (!actions.followup) return;
    const options = event.followup_options.map(item => `<option value="${esc(item.trace)}" data-run="${esc(item.run)}">${esc(item.title)} · ${esc(item.requirement)} · 自动恢复 ${esc(item.automatic_restarts)} 次</option>`);
    return dialog("登记后续独立交付", "record_native_recovery_followup",
      `<label>同仓库、同套件和检查定义的通过回执<select name="trace" required><option value="">请选择交付</option>
        ${options.join("")}</select></label>`, target, "登记回执");
  }
  if (!actions.review) return;
  const recovery = event.recovery_current === true ? event.recovery : null;
  return dialog("复核岗位中断", "review_native_recovery",
    `${recovery ? nativeReceipt(recovery, "同轮通过回执", esc, time) : '<p class="micro">等待同轮通过回执后可确认恢复。</p>'}
     <label>复核结果<select name="resolution" required><option value="">请选择</option>
       ${recovery ? '<option value="verified">确认恢复</option>' : ""}<option value="dismiss">排除该事件</option>
     </select></label>
     <label>复核依据<textarea name="reason" maxlength="400" required></textarea></label>`, target, "保存复核");
}

function repairEvaluation(job, ui) {
  if (!job) return "";
  const {esc, table, project, repairLabels} = ui;
  const states = {queued: "已排队", running: "进行中", completed: "已登记", failed: "执行失败", cancelled: "已取消"};
  const labels = job.revalidation ? {previous: `上一批准版本 ${job.revalidation.previous_version}`,
    active: `当前版本 ${job.revalidation.active_version}`} : repairLabels.arms;
  const conclusion = repairLabels.reasons[job.reason] ?? repairLabels.verdicts[job.verdict] ?? job.detail;
  return `<div class="stack" id="${esc(job.id)}"><p class="body-text">隔离修复评测 · ${esc(states[job.status])}
    ${job.skill ? ` · Skill ${esc(job.skill.version)} ${esc(repairLabels.skills[job.skill.status] ?? job.skill.status)}` : ""}</p>
    <p class="micro mono">${esc(job.id)} · ${esc(job.receipt_sha256)}</p>
    ${job.arms ? table(["方案", "结果", "轮次", "耗时（秒）"], Object.entries(job.arms).map(([key, arm]) => [
      esc(labels[key] ?? key), esc(repairLabels.outcomes[arm.outcome]), esc(arm.attempts),
      esc((arm.elapsed_ms / 1000).toFixed(3)),
    ])) : ""}
    ${conclusion ? `<p class="micro">${esc(conclusion)}</p>` : ""}
    ${job.regression_registered !== undefined ? `<p class="micro">${job.regression_registered ? "独立回归通过" : "独立回归未达标"}</p>` : ""}
    ${job.comparison ? `<p class="micro mono">${esc(job.comparison)}</p>` : ""}
    <a href="#capability/${encodeURIComponent(project)}">查看修复评测和 Skill</a></div>`;
}

function ciAttemptArchive(archive, esc, time) {
  if (!archive) return "";
  const count = archive.attempts.length;
  const rows = archive.attempts.map(attempt => `<article class="rail-item">
    <h3 class="body-text">${esc(attempt.repo)} · 工作流 ${esc(attempt.workflow_id)} · ${esc(ciConclusions[attempt.conclusion] ?? attempt.conclusion)}</h3>
    <p class="micro body-text">运行 ${esc(attempt.id)} · 第 ${esc(attempt.run_attempt)} 次 · PR #${esc(attempt.pull)}
      · ${esc(time(attempt.observed_at))} · 托管 API${attempt.channels.includes("webhook") ? " · 签名通知" : ""}</p>
    <p class="micro mono">${esc(attempt.group)}</p>
    <p class="micro mono">${esc(attempt.branch)} · ${esc(attempt.head)}</p></article>`).join("");
  return `<details class="details"><summary>托管 CI 尝试归档 · ${esc(archive.total)} 条</summary>
    ${count < archive.total ? `<p class="micro">显示最近 ${esc(count)} 条。</p>` : ""}${rows}</details>`;
}

function conversationReviewSummary(board, esc) {
  const review = board?.conversation_review;
  if (!review) return "";
  const adoption = review.reviewed > 0
    ? `人工采纳 ${esc(review.adopted)} / ${esc(review.reviewed)} · 采纳率 ${esc(
      (100 * review.adopted / review.reviewed).toLocaleString("zh-CN", {maximumFractionDigits: 1}))}% · 驳回 ${esc(review.dismissed)}`
    : "尚无复核结果";
  return `<p class="micro">会话语义候选 · 待复核 ${esc(review.pending)} · ${adoption}
    ${board.conversation_outcomes ? ` · 已验证返工 ${esc(board.conversation_outcomes.measured)}` : ""}
    ${review.withdrawn ? ` · 已撤销 ${esc(review.withdrawn)}` : ""}</p>`;
}

export function improvementCard(run, ui) {
  const board = run.improvement;
  if (!board) return "";
  const {esc, card, btn, time, canEdit, precheck} = ui;
  const children = board.children.map(child => {
    const editable = canEdit && child.status === "open";
    const conversation = child.kind === "conversation_review";
    const review = child.kind === "review" || conversation;
    const payload = {run: run.key, child: child.id, revision: child.revision};
    const canRecordOutcome = canEdit && conversation && Boolean(child.conversation_outcome_options);
    const events = child.events.map(event => {
      if (event.source === nativeRecoverySource) return nativeRecoveryEvent(event, run, ui);
      if (event.source === "security_quality_gate") return qualityGateImprovementEvent(event, run, ui);
      const followup = event.source === "template_followup_failure";
      const source = run.knowledge_evolution?.pr_sources?.[event.id];
      const workflow = run.template_improvement?.sources?.[event.id];
      const rework = workflow?.kind === "conversation_rework" ? workflow.conversation : null;
      const proof = followup ? null : event.resolved_by;
      const outcome = event.conversation_outcome;
      const hosted = event.channels?.includes("actions_api");
      const precheckJob = precheck?.jobs.find(job => job.event === event.id);
      const canPreview = precheck?.available && editable && event.source === "local_model_precheck"
        && event.active && event.state === "open" && event.evidence.draft_commit && event.evidence.check_sha256;
      const result = proof?.knowledge ? `替换知识 ${proof.knowledge}`
        : proof?.template_change ? `项目模板变更 ${proof.template_change}`
        : proof?.repair_attempt ? `交付已通过 · 第 ${proof.repair_attempt} 次修复 · ${proof.trace} · ${proof.group}`
        : proof?.conversation_reference ? (event.active ? `已关联原诊断 ${proof.conversation_reference}` : "")
        : proof?.via === "actions_api" ? `托管 API 复核通过 · CI ${proof.id} · 第 ${proof.run_attempt} 次`
        : proof ? `后续通过回执 ${proof.trace ?? `CI ${proof.id} · 第 ${proof.run_attempt} 次`}` : "";
      return `<article class="rail-item">
        ${evidenceDetails(event, esc)}${analysisDetails(event.analysis, esc)}
        ${hosted ? `<p class="body-text">托管 API 已确认失败${event.channels.includes("webhook") ? " · 已收到签名通知" : ""}</p>` : ""}
        ${hosted && event.state === "open" ? '<p class="micro">等待托管 API 核实同一提交组的重跑结果。</p>' : ""}
        <p class="micro">${esc(time(event.at))} · ${esc(statuses[event.state])}</p>
        ${result ? `<p class="micro">${esc(result)}</p>` : ""}
        ${followup ? followupReviewDetails(event, esc, time) : ""}
        ${outcome ? `<p class="micro">已验证返工 · ${esc(outcome.recorded_by.name)} · ${esc(time(outcome.at))}</p>
          <p class="micro mono">失败 ${esc(outcome.failed.id)} · 通过 ${esc(outcome.passed.id)}</p>
          <p class="body-text">${esc(outcome.reason)}</p>` : ""}
        ${(event.conversation_links ?? []).map(link => `<p class="micro">关联${esc(conversationKinds[link.conversation_kind])}反馈
          · ${esc(feedbackTypes[link.category])} · <span class="mono">${esc(link.message)}</span></p>`).join("")}
        ${repairEvaluation(event.repair_evaluation, ui)}
        ${precheckJob ? `<p class="micro"><a href="#capability/${encodeURIComponent(precheck.project)}/${encodeURIComponent(precheckJob.id)}">查看预检对照 · ${esc(precheckJob.id)}</a></p>` : ""}
        ${btn("核对预检对照", "ui:preview_precheck_evaluation", {project: precheck?.project, primary: run.key, event: event.id},
          "small", canPreview)}
        ${conversationReworkEvidence(rework, esc, time)}
        ${btn("复核同套件失败", "ui:review_template_followup", {...payload, event: event.id}, "small",
          followup && editable && event.active && event.state === "open" && run.status !== "superseded")}
        ${btn("提交 PR 知识候选", "ui:propose_delivery_knowledge",
          {run: run.key, candidate: event.id, source_kind: "pr_review", revision: source?.revision}, "small",
          editable && event.state === "open" && !!source)}
        ${btn(rework ? "按返工证据提交模板改进" : "提交模板改进", "ui:propose_template_improvement",
          {run: run.key, event: event.id, revision: workflow?.revision}, "small",
          editable && event.state === "open" && !!workflow)}
        </article>`;
    }).join("");
    const analysis = review ? child.events.find(event => event.active)?.analysis : null;
    const decisions = child.decisions.map(decision => `<article class="rail-item">
      <p class="micro">${esc(decision.actor.name)} · ${esc(time(decision.at))}</p><p class="body-text">${esc(decision.reason)}</p>
    </article>`).join("");
    const hasRework = child.events.some(event => run.template_improvement?.sources?.[event.id]?.kind === "conversation_rework");
    return `<details class="details" data-improvement-child="${esc(child.id)}"><summary>${esc(child.label)}${child.repo ? ` · ${esc(child.repo)}` : ""}
      · ${esc(statuses[child.status])}${hasRework ? " · 已验证返工" : ""}</summary>
      <p class="micro">负责岗位 ${esc(child.role)} · 来源事件 ${child.event_count} 条</p>${events}
      ${decisions ? `<details class="details"><summary>处理记录</summary>${decisions}</details>` : ""}
      ${btn(conversation ? "复核会话反馈" : review ? analysis?.suggestion ? "复核分派建议" : "研判评论" : "标记已处理",
        review ? "ui:route_delivery_improvement" : "ui:resolve_delivery_improvement", payload, "small",
        !["native_recovery_review", "quality_gate_review"].includes(child.kind) && editable && (review || child.manual_resolution_available))}
      ${btn("登记返工结果", "ui:record_conversation_outcome", payload, "small", canRecordOutcome)}
      ${btn("重新排队", "retry_pr_review_automation", payload, "small", editable && analysis?.status === "handover" && analysis.reason !== "ambiguous_edit")}
    </details>`;
  }).join("");
  const summary = `${board.status === "completed" ? "已汇总" : "进行中"} · 待处理 ${board.summary.open} · 已处理 ${board.summary.done} · 已撤销 ${board.summary.withdrawn}`;
  const reviewCounts = run.conversation_turn_summary ? "" : conversationReviewSummary(board, esc);
  return card("事件驱动改进", reviewCounts + children + ciAttemptArchive(board.ci_attempts, esc, time) +
    (board.truncated ? '<p class="micro">优先显示待处理，本页显示前 60 个子任务。</p>' : ""), "", summary);
}

export function templateFollowupReviewDialog(payload, {dialog, esc, run, time, canEdit}) {
  if (!canEdit || run?.status === "superseded") return;
  const child = run?.improvement?.children.find(item => item.id === payload.child);
  if (!child || child.status !== "open" || child.revision !== payload.revision) return;
  const event = child.events.find(item => item.id === payload.event && item.source === "template_followup_failure");
  if (!event?.active || event.state !== "open") return;
  const recovery = event.recovery?.trace ? event.recovery : null;
  const target = {run: run.key, child: child.id, event: event.id, revision: child.revision};
  return dialog("复核同套件失败", "review_template_followup",
    `<details class="details"><summary>查看失败回执</summary>${templateFollowupCheckEvidence(event.evidence, esc)}</details>
     ${recovery ? followupRecoveryEvidence(recovery, "查看可比通过回执", esc, time) : '<p class="micro">暂无可比通过回执。</p>'}
     <label>复核结果<select name="resolution" required><option value="">请选择</option>
       ${recovery ? '<option value="verified">确认恢复</option>' : ""}
       <option value="dismiss">排除该失败事件</option>
     </select></label>
     <label>复核依据<textarea name="reason" maxlength="400" required></textarea></label>`,
    recovery ? {...target, recovery: recovery.trace} : target, "保存复核");
}

export function conversationOutcomeDialog(payload, {dialog, esc, run}) {
  const child = run?.improvement?.children.find(item => item.id === payload.child);
  if (!child?.conversation_outcome_options) return;
  const {failed, passed} = child.conversation_outcome_options;
  const options = rows => rows.map(row => `<option value="${esc(row.id)}">${esc(Object.values(row.commits)
    .map(commit => commit.slice(0, 12)).join(" · "))}</option>`).join("");
  return dialog("登记返工结果", "record_conversation_outcome",
    `<p>选择该候选关联的失败回执，以及人工分派后同阶段、新提交的通过回执。也可直接输入回执编号。</p>
    <label>失败检查回执<input name="failed" list="conversation-failed" maxlength="80" required
      value="${failed.length === 1 ? esc(failed[0].id) : ""}"></label>
    <datalist id="conversation-failed">${options(failed)}</datalist>
    <label>通过检查回执<input name="passed" list="conversation-passed" maxlength="80" required></label>
    <datalist id="conversation-passed">${options(passed)}</datalist>
    <label>返工说明<input name="reason" maxlength="400" required></label>`, payload, "保存返工结果");
}

export function improvementDialog(route, payload, ui) {
  const {dialog, esc, run} = ui;
  const child = run?.improvement?.children.find(child => child.id === payload.child);
  const conversation = child?.kind === "conversation_review";
  const suggestion = child?.events.find(event => event.active)?.analysis?.suggestion;
  const options = Object.entries(categories).map(([key, label]) =>
    `<option value="${key}"${suggestion?.category === key ? " selected" : ""}>${esc(label)}</option>`).join("");
  const help = conversation ? '<p class="body-text">请核对来源回执和关联交付证据。选择执行诊断可补充已有诊断。</p>' :
    suggestion ? '<p class="body-text">请核对来源 PR 中的评论，再确认或调整建议。</p>' : "";
  return dialog(conversation ? "复核会话反馈" : route ? "研判 PR 评论" : "完成改进子任务",
    route ? "route_delivery_improvement" : "resolve_delivery_improvement",
    `${route ? help + `<label>研判结果<select name="resolution" required>${options}</select></label>` : ""}
    <label>处理依据<input name="reason" maxlength="400" required></label>`,
    {resolution: "done", ...payload}, route ? "保存研判" : "确认完成");
}

export function conversationSourcesCard(project, data, ui) {
  const rows = data.conversation_sources?.[project] ?? [];
  if (!rows.length) return "";
  const {esc, card, btn} = ui;
  return card("会话反馈来源", rows.map(row => `<div class="rail-item"><div class="actions">
    <h3>${esc(row.source)}</h3><span>${esc(conversationKinds[row.kind])} · ${row.enabled ? "已授权" : "未授权"}</span></div>
    <p class="micro">授权版本 ${esc(row.revision)}${row.configured ? "" : " · 来源配置已移除"}</p>
    ${row.enabled ? `<p class="micro">本机语义研判${row.semantic_enabled ? "已授权" : "未授权"} · 授权版本 ${esc(row.semantic_revision)}</p>` : ""}
    ${btn("授权接收", "ui:set_conversation_source", {project, ...row, enabled: true}, "small", row.configured && !row.enabled)}
    ${btn("撤销授权", "ui:set_conversation_source", {project, ...row, enabled: false}, "small", row.previously_enabled)}
    ${row.enabled ? btn(row.semantic_enabled ? "撤销语义授权" : "授权本机语义研判", "ui:set_conversation_semantic_policy",
      {project, source: row.source, revision: row.semantic_revision, grant_revision: row.revision,
        enabled: !row.semantic_enabled}, "small") : ""}
    </div>`).join(""));
}

export function conversationTurnsCard(run, {esc, card, table}) {
  const rows = run.conversation_turns;
  if (!rows?.length) return "";
  const summary = run.conversation_turn_summary;
  const summaryMarkup = summary ? `<p class="micro">共 ${esc(summary.total)} 轮
    ${summary.total > rows.length ? ` · 显示最近 ${esc(rows.length)} 轮` : ""}
    · 已完成研判 ${esc(Object.values(summary.classified).reduce((total, count) => total + count, 0))}
    · 普通或证据不足 ${esc(summary.classified.neutral)} · 判为催办 ${esc(summary.classified.progress)}
    · 补充上下文 ${esc(summary.classified.context)} · 纠正 ${esc(summary.classified.correction)}</p>
    <p class="micro">收集片段 ${esc(summary.collecting)} · 待研判 ${esc(summary.awaiting_analysis)}
    · 研判中 ${esc(summary.running)} · 待重试 ${esc(summary.retry)}
    · 仅结构化轮次 ${esc(summary.structured)} · 已撤回或失效 ${esc(summary.inactive)}</p>
    ${conversationReviewSummary(run.improvement, esc)}` : "";
  return card("授权会话轮次", summaryMarkup + table(["来源和回执", "片段", "状态"], rows.map(row => [
    `<strong>${esc(row.source)}</strong><small class="mono">${esc(row.id)}</small>`,
    row.expected == null ? "—" : `${esc(row.received)} / ${esc(row.expected)}`,
    `${esc(turnStatuses[row.status])}${feedbackTypes[row.signal] ? ` · ${esc(feedbackTypes[row.signal])}` : ""}
      ${row.semantic ? `<small>${row.semantic.method === "rule" ? "缺少可定位片段" : "本机 Qwen 已研判"}</small>` : ""}`,
  ])));
}

export function prReviewPolicyCard(project, data, ui) {
  const {esc, card, btn, isOwner} = ui;
  const policy = data.pr_review_policies?.[project];
  if (!policy) return "";
  const pending = Object.values(data.runs).filter(run => data.requirements[run.requirement]?.project === project)
    .flatMap(run => (run.improvement?.children ?? []).filter(child => child.kind === "review" && child.status === "open")
      .map(child => ({run, child})));
  const rows = pending.slice(0, 12).map(({run, child}) => {
    const state = child.events.find(event => event.active)?.analysis?.status;
    return `<div class="rail-item"><a href="#delivery/${encodeURIComponent(run.key)}">${esc(run.requirement)} v${esc(run.version)}</a>
      <p class="micro">${esc(child.repo)} · ${esc(analysisStatuses[state] ?? (policy.enabled ? policy.used_today >= policy.daily_limit ? "等待额度" : "等待研判" : "等待人工研判"))}</p></div>`;
  }).join("");
  const metrics = policy.metrics;
  const report = metrics ? `<p class="micro">最近 24 小时 · 模型建议 ${esc(metrics.local_suggestions)} · 规则建议 ${esc(metrics.rule_suggestions)}
    · 人工采纳 ${esc(metrics.model_adopted)} / ${esc(metrics.model_reviewed)} 条已复核模型建议 · 人工改派 ${esc(metrics.human_overrides)}
    · 当前待接管 ${esc(metrics.awaiting_handover)}</p>` : "";
  return card("PR 评论自动研判",
    `<p class="body-text">${policy.enabled ? "本机研判已开启" : "人工研判"} · 最近 24 小时 ${esc(policy.used_today)} / ${esc(policy.daily_limit)} 次</p>
    ${report}${rows}${pending.length > 12 ? '<p class="micro">显示 12 个待研判子任务。</p>' : ""}`,
    btn("配置研判策略", "ui:set_pr_review_automation", {project, revision: policy.revision}, "small", isOwner));
}

export function prReviewPolicyDialog(policy, payload, ui) {
  if (!policy) return;
  return ui.dialog("配置 PR 评论研判", "set_pr_review_automation", `
    <label>自动研判<select name="enabled"><option value="false"${policy.enabled ? "" : " selected"}>关闭</option>
      <option value="true"${policy.enabled ? " selected" : ""}>使用本机 Qwen</option></select></label>
    <label>每 24 小时的尝试上限<input type="number" name="daily_limit" min="1" max="100" value="${ui.esc(policy.daily_limit)}" required></label>`, payload);
}

const pollStates = {active:["读取成功","success"], retrying:["等待重试","warning"], stopped:["读取已停止",""],
  cooldown:["共享限流","warning"]};
const senderStates = {queued:["排队中","info"], retrying:["待重试","warning"], delivered:["已送达","success"], stopped:["已停止",""]};
const subscriptionStates = {active:["订阅中","success"], retrying:["等待重试","warning"], stopped:["订阅已停止",""]};
const monitorCount = value => Number.isSafeInteger(value) && value >= 0 ? value : "—";
function monitorStatus(states, status) {
  const [label, tone] = typeof status === "string" && Object.hasOwn(states,status) ? states[status] : ["待核实","warning"];
  return `<span class="badge ${tone}">${label}</span>`;
}

const monitorDate = new Intl.DateTimeFormat("zh-CN", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit"});
function monitorTime(value) {
  if (!Number.isFinite(value) || value <= 0) return "";
  const date = new Date(value * 1000);
  if (!Number.isFinite(date.getTime())) return "";
  return `<time datetime="${date.toISOString()}">${monitorDate.format(date)}</time>`;
}

function monitorGap(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "";
  if (seconds < 1) return "不足 1 秒";
  const whole = Math.floor(seconds);
  return `${whole >= 60 ? Math.floor(whole / 60) + " 分 " : ""}${whole % 60} 秒`;
}

function monitorHistory(history, stream, key) {
  const github = stream === "github";
  if (!Array.isArray(history) || !history.length) {
    return `<p class="micro">${github ? "尚无读取记录" : "当前授权下暂无队列记录"}</p>`;
  }
  const name = github ? "读取" : "选段投递";
  return `<details data-release-evidence="monitor-${stream}-${key}">
    <summary>最近${name}记录（${history.length}）</summary>
    <ol>${history.map(row=>{
      let detail = "";
      if (!github) detail = `尝试 ${monitorCount(row.attempts)} 次 · 已确认 ${monitorCount(row.acknowledged)} 个请求`;
      else if (row.status === "cooldown") detail = "本轮未发请求";
      else if (row.status === "active" || row.status === "retrying") detail = `读取 ${monitorCount(row.repositories)} 个 PR`;
      return `<li>${monitorTime(row.at) || "时间待核实"} ${monitorStatus(github ? pollStates : senderStates,row.status)}
        <span>${detail}</span></li>`;
    }).join("")}</ol></details>`;
}

function githubMonitor(run, data, key) {
  const failure = monitorTime(data.last_failure), recovery = monitorTime(data.last_recovery);
  const gap = monitorGap(data.last_gap_seconds);
  return `<section data-subscription="github">
    <header><h3>GitHub PR 与 CI</h3>${monitorStatus(subscriptionStates,run.github_subscription?.status)}</header>
    <p>读取 ${monitorCount(data.polls)} 轮 · 失败 ${monitorCount(data.failures)} 轮 · 恢复 ${monitorCount(data.recoveries)} 次</p>
    ${failure ? `<p class="micro">上次失败 ${failure}</p>` : ""}
    ${recovery ? `<p class="micro">上次恢复 ${recovery}${gap ? " · 中断 " + gap : ""}</p>` : ""}
    ${monitorHistory(data.history,"github",key)}
  </section>`;
}

function conversationMonitor(data, key) {
  const next = monitorTime(data.next_attempt);
  const enabled = data.enabled === 0 ? "当前没有启用的会话来源" : `启用 ${monitorCount(data.enabled)} 个来源`;
  const status = !data.managed ? ["队列未托管",""] : data.available === false ? ["队列暂不可读","warning"] : ["队列已托管","info"];
  return `<section data-subscription="conversation">
    <header><h3>授权会话</h3><span class="badge ${status[1]}">${status[0]}</span></header>
    <p>项目${enabled} · 本机研判授权 ${monitorCount(data.semantic)} 个</p>
    <p class="micro">本次交付累计收到 ${monitorCount(data.received)} 轮 · 当前有效且已研判 ${monitorCount(data.classified)} 轮</p>
    ${data.managed && data.available !== false ? `
      <p class="micro">当前授权 · 已送达 ${monitorCount(data.delivered)}（其中补收 ${monitorCount(data.recovered)}）</p>
      <p class="micro">排队 ${monitorCount(data.queued)} · 待重试 ${monitorCount(data.retrying)} · 已停止 ${monitorCount(data.stopped)}</p>
      ${next ? `<p class="micro">下次尝试 ${next}</p>` : ""}
      ${monitorHistory(data.history,"conversation",key)}` : ""}
  </section>`;
}

export function subscriptionMonitorCard(run, {esc,card}) {
  const {github,conversation} = run.subscription_monitor ?? {};
  if (!github && !conversation) return "";
  const key = esc(run.key);
  return card("订阅与补收", `<div class="subscription-monitor">
    ${github ? githubMonitor(run,github,key) : ""}
    ${conversation ? conversationMonitor(conversation,key) : ""}
  </div>`);
}
