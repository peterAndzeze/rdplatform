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
  const payload = {run: run.key, gate: current?.id};
  const actions = current ? btn("复核质量门禁", "ui:review_quality_gate", payload, "primary small", gate.can_review === true) +
    btn("重试质量门禁", "retry_quality_gate", payload, "small", gate.can_retry === true) : "";
  const history = (gate.history ?? []).filter(record => record.id !== current?.id);
  return `<div id="${esc(qualityGateRoute(run))}" tabindex="-1">${card("交付质量门禁", `<div class="stack">
    <p>冻结策略 <code class="mono">${esc(gate.policy)}</code></p>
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
  return `<article class="rail-item">${evidenceDetails(event, esc)}
    <p class="micro">${esc(time(event.at))} · ${esc(statuses[event.state])}</p>
    ${link("查看失败门禁回执", qualityGateRoute(run, event.evidence.gate), "small")}
    ${qualityGateReview(event.evidence.review, ui)}${qualityGateReplacement(event.resolved_by, run, ui)}</article>`;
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
