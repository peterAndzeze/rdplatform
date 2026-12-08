const statuses = {submitted: "待审", approved: "已批准", rejected: "已驳回", rolled_back: "已回退"};
const screens = {eligible: "已配置联调的新交付", ineligible: "缺少联调配置", legacy: "旧版启动入口", explicit_manual: "明确选择手动",
  guidance: "岗位接管指引", stage: "适用岗位"};
const rowValue = (spec, value) => spec?.options?.find(option => option.value === value)?.label ?? value;
const title = (item, board) => `${board.nodes[item.node].label} · ${rowValue(board.nodes[item.node], item.value)}`;

const handoffNodes = new Set(["requirements_review", "integration_review"]);
const checkStages = {review: "联调检查", test: "测试验收"};
const recoveryNode = "recovery_handoff";
const recoveryStages = {development: "业务系统开发", review: "研发", test: "测试"};

export function availableRecoveryTemplateSource(board, event) {
  const source = board?.sources?.[event];
  if (source?.kind === "native_recovery" && !board.candidates.some(item =>
    item.source.event === event && (item.status === "submitted" || item.active))) return source;
}

function fixedCheckEvidence(receipt, esc) {
  return `${receipt.group ? `<p class="micro mono">提交组 ${esc(receipt.group)}</p>` : ""}
    ${Object.entries(receipt.commits ?? {}).map(([repo, commit]) => `<p class="micro mono">${esc(repo)} · ${esc(commit)}</p>`).join("")}
    ${Object.entries(receipt.suites ?? {}).map(([key, suite]) => {
      const label = receipt.failing_suites?.[key] === suite ? "失败套件" : "套件";
      const target = key === "integration" ? "跨仓联调" : key.replace(/^repo:/, "");
      return `<p class="micro body-text">${label} · ${esc(target)} · ${esc(suite)}</p>`;
    }).join("")}`;
}

function failureBaselineEvidence(receipt, esc) {
  return `<p class="micro mono">失败回执 ${esc(receipt.id)} · ${esc(checkStages[receipt.stage] ?? receipt.stage)}</p>
    ${receipt.at ? `<p class="micro">检查时间 <time datetime="${esc(receipt.at)}">${esc(receipt.at)}</time></p>` : ""}
    ${fixedCheckEvidence(receipt, esc)}
    ${receipt.integration_script_sha256 ? `<p class="micro mono">联调脚本 SHA-256 ${esc(receipt.integration_script_sha256)}</p>` : ""}`;
}

function proposalFailureField(source, node, esc) {
  const hidden = handoffNodes.has(node) ? "" : " hidden";
  if (source?.kind === "friction" && source.failure_baseline) {
    return `<div data-template-improvement-failure${hidden}>
      <p class="micro">提交时关联该摩擦直接引用的本机 Git 失败回执。</p>
      <details class="details"><summary>查看摩擦引用的失败回执</summary>
        ${failureBaselineEvidence(source.failure_baseline, esc)}</details></div>`;
  }
  if (source?.kind !== "pr_review") return "";
  const options = source.failure_options ?? [];
  if (!options.length) return `<p class="micro" data-template-improvement-failure${hidden}>暂无可关联的本机 Git 失败回执。</p>`;
  return `<div data-template-improvement-failure${hidden}>
    <label>失败基线（可选）<select name="failure"${hidden ? " disabled" : ""}>
      <option value="">暂不关联失败回执</option>
      ${options.map(check => `<option value="${esc(check.id)}">${esc(checkStages[check.stage] ?? check.stage)} · ${esc(check.id)}</option>`).join("")}
    </select></label>
    <p class="micro">关联本机 Git 失败回执后，可比较后续同套件检查。留空仍可提交候选。</p>
    <details class="details"><summary>查看可关联的失败回执</summary>
      ${options.map(check => `<div class="rail-item">${failureBaselineEvidence(check, esc)}</div>`).join("")}</details></div>`;
}

export function templateFollowupCheckEvidence(check, esc) {
  const stage = checkStages[check.stage] ?? check.stage;
  const references = [["检查回执", check.trace], ["交接包", check.handoff], ["冻结模板 SHA-256", check.template_sha256]];
  return `<p class="micro">${esc(stage)}${check.round != null ? ` · 第 ${esc(check.round)} 轮` : ""}</p>
    ${references.filter(([, value]) => value).map(([label, value]) =>
      `<p class="micro mono">${label} ${esc(value)}</p>`).join("")}
    ${fixedCheckEvidence(check, esc)}`;
}

function templateFollowup(followup, esc) {
  if (!followup) return "";
  const {frozen, accepted, checked, passed, failed, pending_review, verified_recovery, dismissed_review, checks = []} = followup;
  const coverage = `可见交付 · 已冻结 ${esc(frozen)} · 已接手 ${esc(accepted)}`;
  if (followup.comparison === "missing_baseline") {
    return `<div class="rail-item"><h3>后续交付核对</h3><p class="micro">${coverage}</p>
      <p class="micro">缺少失败基线，无法比较后续同套件检查。</p></div>`;
  }
  const latest = checks.map(check => `<details class="details">
    <summary><span class="body-text">${esc(check.requirement)}</span> · v${esc(check.version)} ·
      <span class="badge ${check.passed ? "success" : "danger"}">${check.passed ? "通过" : "失败"}</span></summary>
    <p class="micro mono"><a href="#delivery/${esc(encodeURIComponent(check.run))}">交付 ${esc(check.run)}</a></p>
    ${check.at ? `<p class="micro">检查时间 <time datetime="${esc(check.at)}">${esc(check.at)}</time></p>` : ""}
    ${templateFollowupCheckEvidence(check, esc)}</details>`).join("");
  return `<div class="rail-item"><h3>后续交付核对</h3>
    <p class="micro">${coverage} · 已检查 ${esc(checked)}</p>
    <p class="micro">通过 ${esc(passed)} · 失败 ${esc(failed)} · 同一交付可计入通过和失败</p>
    ${pending_review != null ? `<p class="micro">失败事件 · 待复核 ${esc(pending_review)} · 恢复已核实 ${esc(verified_recovery)} · 已排除 ${esc(dismissed_review)}</p>` : ""}
    ${checks.length ? `<details class="details"><summary>最近 ${esc(checks.length)} 条检查回执</summary>${latest}</details>`
      : '<p class="micro">暂无同套件检查回执。</p>'}</div>`;
}

export function conversationReworkEvidence(proof, esc, time = value => value) {
  if (!proof?.failed || !proof.passed) return "";
  const checks = [["失败回执", proof.failed], ["通过回执", proof.passed]];
  return `<div class="rail-item">
    <p class="body-text">已验证返工</p>
    ${checks.map(([label, receipt]) => `<p class="micro mono">${label} ${esc(receipt.id)}</p>`).join("")}
    ${proof.reviewed_by ? `<p class="micro">会话复核 ${esc(proof.reviewed_by.name)}${proof.reviewed_at ? ` · ${esc(time(proof.reviewed_at))}` : ""}</p>` : ""}
    <details class="details"><summary>查看固定提交与检查套件</summary>
      ${proof.intake ? `<p class="micro mono">会话证据 ${esc(proof.intake)}</p>` : ""}
      ${checks.map(([label, receipt]) => `<p class="micro">${label} · ${esc(checkStages[receipt.stage] ?? receipt.stage)}</p>
        ${fixedCheckEvidence(receipt, esc)}`).join("")}
    </details></div>`;
}

function recoverySourceEvidence(proof, esc) {
  if (!proof) return "";
  const refs = [["原交付的恢复回执", proof.original], ["独立交付的通过回执", proof.followup]];
  return `<div class="rail-item"><p class="micro">适用岗位 · ${esc(recoveryStages[proof.stage] ?? proof.stage)}</p>
    ${proof.reviewed_by ? `<p class="micro">原事件复核 · ${esc(proof.reviewed_by.name)}</p>` : ""}
    ${refs.filter(([,receipt]) => receipt?.trace).map(([label, receipt]) =>
      `<p class="micro mono">${receipt.run ? `<a href="#delivery/${encodeURIComponent(receipt.run)}">${label}</a>` : label}
        · ${esc(receipt.trace)}</p>`).join("")}</div>`;
}

function recoveryUsage(usage, esc) {
  if (!usage) return "";
  const examples = (usage.examples ?? []).map(row => `<p class="micro body-text">
    <a href="#delivery/${encodeURIComponent(row.run)}">${esc(row.run)}</a> · ${esc(recoveryStages[row.stage] ?? row.stage)}
    ${row.acknowledged_by ? ` · ${esc(row.acknowledged_by.name)}` : ""}
    ${row.at ? ` · <time datetime="${esc(row.at)}">${esc(row.at)}</time>` : ""}
    ${row.trace ? ` · <span class="mono">${esc(row.trace)}</span>` : ""}</p>`).join("");
  return `<div class="rail-item"><h3>接管指引引用</h3>
    <p class="micro">可见交付 · 已冻结 ${esc(usage.frozen)} · 已展示 ${esc(usage.guided)} · 已确认 ${esc(usage.acknowledged)}</p>
    ${examples ? `<details class="details"><summary>查看接管记录</summary>${examples}</details>` : ""}</div>`;
}

function comparison(proof, spec, esc) {
  const values = Object.keys(proof.after).filter(key => key !== "value");
  const label = value => typeof value === "boolean" ? (value ? "自动排队" : "不自动排队") : (value ?? "岗位默认提示");
  return `<div class="rail-item">
    <p>${esc(proof.requirement)} v${esc(proof.version)} · ${proof.passed ? "独立核对通过" : "独立核对未通过"}
      · ${esc(proof.by.name)}</p>
    <p class="body-text">预期 ${esc(rowValue(spec, proof.expected.value))} · ${esc(proof.reason)}</p>
    ${proof.excerpt ? `<p class="micro">需求原文 ${esc(proof.excerpt)}</p>` : ""}
    ${values.map(key => `<p class="micro">${esc(screens[key] ?? "岗位交接")} ·
      ${esc(label(proof.before[key]))} → ${esc(label(proof.after[key]))}</p>`).join("")}
    <p class="micro">其余节点 ${proof.untouched_nodes ? "保持原值" : "发生变化"}</p>
    <p class="micro mono">${esc(proof.source_sha256)}</p></div>`;
}

export function templateImprovementCard(run, ui) {
  const board = run.template_improvement;
  if (!board) return "";
  const {esc, btn, card, empty, canEdit, isOwner, actor} = ui;
  const entries = [...board.candidates].reverse().map(item => {
    const payload = {run: run.key, change: item.id};
    const pr = item.source.pr;
    const rework = item.source.kind === "conversation_rework" ? item.source.conversation : null;
    const recovery = item.source.kind === "native_recovery" ? item.source.native_recovery : null;
    const source = pr ? `${pr.repo} · PR #${pr.pull} · 评论 #${pr.comment} · 来源 v${item.source.revision}`
      : rework ? `会话返工来源 v${item.source.revision}` : recovery ? `岗位中断复核 v${item.source.revision}` : `摩擦复核 v${item.source.revision}`;
    const active = item.active ? item.suspended ? " · 暂停使用" : " · 生效中" : "";
    const controls = [
      btn("独立核对", "ui:evaluate_template_improvement", payload, "small", item.usable && canEdit && item.author.id !== actor),
      btn("批准模板变更", "ui:approve_template_improvement", payload, "small",
          item.usable && isOwner && (!recovery || item.author.id !== actor) && item.evaluations.at(-1)?.passed),
      btn("驳回模板候选", "ui:reject_template_improvement", payload, "small", isOwner && item.status === "submitted"),
      btn("回退模板变更", "ui:rollback_template_improvement", payload, "small", isOwner && item.can_rollback),
    ].join("");
    const spec = board.nodes[item.node];
    return `<details class="details" data-template-change="${esc(item.id)}">
      <summary>${esc(title(item, board))} · ${esc(statuses[item.status])}${esc(active)}</summary>
      <div class="rail-item"><p class="body-text">原值 ${esc(rowValue(spec, item.before.node.effective))} ·
        项目修订 ${esc(item.before.project_revision)}</p>
      <p class="body-text">${esc(item.reason)}</p><p class="micro">${esc(source)}</p>
      ${pr ? `<p class="micro mono">${esc(pr.group)} · ${esc(pr.head)}</p>` : ""}
      ${conversationReworkEvidence(rework, esc)}
      ${recoverySourceEvidence(recovery, esc)}
      ${!rework && handoffNodes.has(item.node) && item.failure_baseline ? `<details class="details"><summary>查看失败基线</summary>
        ${failureBaselineEvidence(item.failure_baseline, esc)}</details>` : ""}
      ${item.status === "submitted" && !item.usable ? '<p class="micro">模板或事件来源已变化，请依据当前记录重提。</p>' : ""}
      ${item.active && item.suspended ? `<p class="micro">改进暂停用于新交付。${item.node === "test_deploy_policy" ? "测试部署使用手动方式。" : "岗位交接使用默认指引。"}历史交付保留冻结值。</p>` : ""}
      ${item.rollback ? `<p class="body-text">${esc(item.rollback.reason)}</p>` : ""}
      ${item.evaluations.length ? `<details class="details"><summary>独立核对记录</summary>
        ${item.evaluations.map(proof => comparison(proof, spec, esc)).join("")}</details>` : ""}
      ${templateFollowup(item.followup, esc)}
      ${recoveryUsage(item.recovery_usage, esc)}
      <div class="actions">${controls}</div></div></details>`;
  }).join("");
  return card("事件驱动模板改进", entries || empty("从已确认的流程事件提交候选。"));
}

function valueInput(spec, field, label, esc) {
  return spec.options
    ? `<label>${esc(label)}<select name="${field}" required><option value="">请选择</option>${spec.options.map(row =>
      `<option value="${esc(row.value)}">${esc(row.label)}</option>`).join("")}</select></label>`
    : `<label>${esc(label)}<textarea name="${field}" maxlength="500" required></textarea></label>`;
}

export function updateTemplateImprovementValue(select, run, esc) {
  const spec = run?.template_improvement?.nodes[select.value];
  const field = select.form.querySelector("[data-template-improvement-value]");
  if (spec && field) field.innerHTML = valueInput(spec, "value", "候选值", esc);
  const baseline = select.form.querySelector("[data-template-improvement-failure]");
  if (!baseline) return;
  baseline.hidden = !handoffNodes.has(select.value);
  const failure = baseline.querySelector('[name="failure"]');
  if (failure) {
    failure.disabled = baseline.hidden;
    if (failure.disabled) failure.value = "";
  }
}

export function templateImprovementDialog(name, payload, run, ui) {
  const {dialog, esc} = ui;
  const board = run?.template_improvement;
  if (!board) return;
  const reason = '<label>处理依据<input name="reason" maxlength="400" required></label>';
  if (name === "propose_template_improvement") {
    const source = board.sources?.[payload.event];
    if (!source) return;
    const rework = source?.kind === "conversation_rework";
    const recovery = source.kind === "native_recovery";
    if (recovery && (!availableRecoveryTemplateSource(board, payload.event) || source.revision !== payload.revision)) return;
    const options = Object.entries(board.nodes).filter(([id]) =>
      recovery ? id === recoveryNode : id !== recoveryNode && (!rework || handoffNodes.has(id)));
    if (!options.length) return;
    return dialog(recovery ? "提交接管指引候选" : "提交模板改进候选", name,
      `${rework ? conversationReworkEvidence(source.conversation, esc) : ""}${recoverySourceEvidence(source.native_recovery, esc)}
      <label>模板节点<select id="template-improvement-node" name="node" required>
      ${options.map(([id, spec]) => `<option value="${esc(id)}">${esc(spec.label)}</option>`).join("")}</select></label>
      <div data-template-improvement-value>${valueInput(options[0][1], "value", "候选值", esc)}</div>
      ${proposalFailureField(source, options[0][0], esc)}${reason}`, payload, "提交候选");
  }
  const item = board.candidates.find(row => row.id === payload.change);
  if (!item) return;
  if (name === "evaluate_template_improvement") {
    const recovery = item.source.native_recovery;
    const fixtures = board.targets.filter(req => !recovery ||
      ![run.requirement, recovery.requirement, recovery.followup?.requirement].includes(req.id))
      .map(req => `<option value="${esc(req.id)}:${esc(req.version)}">${esc(req.title)} · v${esc(req.version)}</option>`).join("");
    return dialog("独立核对模板改进", name, `<p class="body-text">引用同项目另一条已确认需求，填写独立预期并预演模板设置。</p>
      ${recovery && !fixtures ? '<p class="micro">等待同项目另一条尚未作为来源或对照的已确认需求。</p>' : ""}
      <label>独立需求<select name="fixture" required><option value="">请选择</option>${fixtures}</select></label>
      <label>支持独立预期的需求原文<input name="excerpt" maxlength="240" required></label>
      ${valueInput(board.nodes[item.node], "expected", "独立预期", esc)}${reason}`, payload, "执行核对");
  }
  if (name === "approve_template_improvement") {
    return dialog("批准项目模板变更", name, `<p class="body-text">${esc(title(item, board))} 将用于该项目新启动的交付。</p>`, payload, "确认批准");
  }
  if (name === "reject_template_improvement") return dialog("驳回模板候选", name, reason, payload, "确认驳回");
  if (name === "rollback_template_improvement") {
    return dialog("回退项目模板变更", name, `<p class="body-text">将尝试恢复该节点原来的项目覆盖或继承关系。</p>${reason}`, payload, "确认回退");
  }
}
