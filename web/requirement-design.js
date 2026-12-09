const kinds = {requirement: "需求", rule: "规则", scenario: "验收场景", service: "服务影响", clarification: "待澄清事项"};
const decisions = {pending: "待核对", adopted: "已采纳", dismissed: "已排除", clarify: "待澄清"};
const decisionChoices = {adopted: "采纳", dismissed: "排除", clarify: "需要澄清"};
const impactDesignStates = {missing: "尚无设计", draft: "设计待批准", stale: "设计草稿已过期", approved: "设计已批准", restricted: "当前授权不可见"};
const impactDeliveryStates = {missing: "尚无交付", unrecorded: "尚无匹配的远程回执", recorded: "已存档远程回执", restricted: "当前授权不可见"};
const impactStages = {development: "开发岗", review: "研发岗", test: "测试岗", archive: "已归档的 CI 运行"};
const ciStates = {queued: "待运行", in_progress: "运行中", completed: "已完成", success: "通过", failure: "失败",
  cancelled: "已取消", skipped: "已跳过", timed_out: "超时", action_required: "待处理", neutral: "中性结果", stale: "已过期"};

export const requirementDesignMessages = {
  preview_requirement_design: "",
  review_requirement_item: "已保存条目核对",
  save_requirement_design: "已保存设计草稿",
  approve_requirement_design: "已批准需求设计",
};

export function requirementDesignDependencies(tasks = []) {
  return tasks.flatMap(({repo, requires}) => (requires ?? []).map(upstream => `${repo}:${upstream}`)).join("\n");
}

export function projectDeliverySetup(project, trackedRepositories = [], repositories = project?.repos.map(repo => repo.name) ?? []) {
  if (!project || project.delivery_repositories_accessible === false) {
    return {ready: false, message: "启动真实交付需要读取此项目的全部仓库。"};
  }
  if (!repositories.length) return {ready: false, message: "此项目还没有可交付的仓库。"};
  const missing = repositories.filter(name => {
    const repo = project.repos.find(candidate => candidate.name === name);
    if (!repo) return true;
    if (project.mode === "new") return repo.binding_status !== "托管 Git 已绑定";
    return project.mode !== "existing" || repo.binding_status === "Git 来源已变化" || !trackedRepositories.includes(name);
  });
  if (!missing.length) return {ready: true, message: ""};
  const names = missing.join("、");
  return {ready: false, message: project.mode === "new"
    ? `请负责人检查 ${names} 的托管 Git 基线后再启动真实交付。`
    : `请负责人核对 ${names} 的 Git 绑定和分支同步状态后再启动真实交付。`};
}

function designTasks(tasks, {esc, table}) {
  return table(["仓库", "固定基线", "上游依赖", "关联条目"], tasks.map(({repo, baseline, requires, items}) => [
    esc(repo), baseline ? `<code class="mono">${esc(baseline)}</code>` : "—",
    esc(requires.join("、") || "—"), `<span class="mono">${esc(items.join("、") || "—")}</span>`,
  ]));
}

function approvalDetails(plan, {esc, time}) {
  const approver = plan.approved_by?.name ?? plan.approved_by?.id ?? plan.approved_by;
  const details = [approver && `批准人 ${approver}`, plan.approved_at && time(plan.approved_at)].filter(Boolean);
  return `<p class="micro">设计 SHA-256 · <code class="mono">${esc(plan.sha256)}</code></p>
    ${details.length ? `<p class="micro">${details.map(esc).join(" · ")}</p>` : ""}`;
}

function designNotes(plan, {esc}) {
  return `<div class="rail-item"><h3>兼容性说明</h3><p class="body-text">${esc(plan.compatibility)}</p></div>
    <div class="rail-item"><h3>发布说明</h3><p class="body-text">${esc(plan.release)}</p></div>`;
}

export function frozenRequirementDesign(run, ui) {
  const plan = run.requirement_design;
  if (!plan) return "";
  return ui.card("冻结需求设计", `<details class="details"><summary>核对仓库基线、依赖与发布说明</summary>
    ${approvalDetails(plan, ui)}${designTasks(plan.tasks, ui)}${designNotes(plan, ui)}</details>`);
}

function itemEditor(item, view, payload, {esc}) {
  const selected = item.decision === "pending" ? item.proposed_repos : item.repos;
  const repos = view.repo_options.map(repo => `<label class="checkbox">
    <input type="checkbox" name="repos" value="${esc(repo)}"${selected.includes(repo) ? " checked" : ""}>
    ${esc(repo)}</label>`).join("");
  return `<form class="form rail-item" data-form="requirement-design-item" data-verb="review_requirement_item"
      data-payload="${esc(JSON.stringify({...payload, item: item.id}))}">
    <label>核对结论<select name="decision" required>
      ${item.decision === "pending" ? '<option value="" disabled selected>请选择结论</option>' : ""}
      ${Object.entries(decisionChoices).map(([decision, label]) =>
        `<option value="${decision}"${item.decision === decision ? " selected" : ""}>${label}</option>`).join("")}</select></label>
    ${repos ? `<div role="group" aria-label="采纳时涉及的仓库"><p>采纳时涉及的仓库</p>${repos}</div>` : ""}
    <label>核对说明${item.kind === "clarification" ? "（必填）" : "（排除或需澄清时必填）"}
      <textarea class="compact" name="note" maxlength="500"${item.kind === "clarification" ? " required" : ""}>${esc(item.note)}</textarea></label>
    <div class="actions"><button class="btn small" type="submit">保存条目</button></div></form>`;
}

function reviewItem(item, view, payload, open, ui) {
  const {esc, badge} = ui;
  const headline = item.text.split("\n")[0].slice(0, 80);
  const line = item.start_line === item.end_line ? item.start_line : `${item.start_line}–${item.end_line}`;
  return `<details class="details"${open ? " open" : ""}><summary>
      ${esc(kinds[item.kind] ?? item.kind)} · ${esc(headline)} ${badge(decisions[item.decision] ?? item.decision)}</summary>
    <p class="micro">第 ${esc(line)} 行 · <code class="mono">${esc(item.id)}</code></p>
    ${item.text === headline ? "" : `<p class="body-text">${esc(item.text)}</p>`}
    ${item.proposed_repos.length ? `<p class="micro">建议仓库 · ${esc(item.proposed_repos.join("、"))}</p>` : ""}
    ${view.editable ? itemEditor(item, view, payload, ui) : `
      ${item.repos.length ? `<p>已选仓库 · ${esc(item.repos.join("、"))}</p>` : ""}
      ${item.note ? `<p class="body-text">${esc(item.note)}</p>` : ""}`}</details>`;
}

function impactClause(clause, {esc}) {
  if (!clause) return "—";
  const {kind, text, start_line, end_line, repos, note} = clause;
  const lines = start_line === end_line ? start_line : `${start_line}–${end_line}`;
  return `<p class="body-text">${esc(text)}</p><p class="micro">${esc(kinds[kind] ?? kind)} · 第 ${esc(lines)} 行</p>
    ${repos.length ? `<p class="body-text">仓库 ${esc(repos.join("、"))}</p>` : ""}
    ${note ? `<p class="body-text">${esc(note)}</p>` : ""}`;
}

function impactTask(task, {esc}) {
  if (!task) return "—";
  return `${task.baseline ? `<p>基线 <code class="mono">${esc(task.baseline)}</code></p>` : ""}
    <p class="body-text">上游依赖 ${esc(task.requires.join("、") || "无")}</p>`;
}

function impactChangeRows(changes) {
  return [
    ...changes.added.map(after => ["新增", null, after]),
    ...changes.removed.map(before => ["移除", before, null]),
    ...changes.changed.map(({before, after}) => ["变更", before, after]),
  ];
}

function impactDelivery(version, evidence, {esc, table}) {
  const {run, status, prs} = evidence;
  return `<div class="rail-item"><h3>v${esc(version)} 远程 PR 与 CI</h3>
    <p class="micro">${esc(impactDeliveryStates[status] ?? "证据状态未记录")}
      ${run ? ` · <a href="#delivery/${encodeURIComponent(run)}">打开 v${esc(version)} 交付证据</a>` : ""}</p>
    ${prs.length ? table(["仓库与 PR", "候选提交", "CI 回执"], prs.map(pr => [
      `<p class="body-text">${esc(pr.repository || pr.repo)} #${esc(pr.pull)}</p>`,
      `<code class="mono">${esc(pr.commit)}</code>`,
      pr.ci.length ? pr.ci.map(({stage, checks}) => `<div class="rail-item"><p>${esc(impactStages[stage] ?? stage)}</p>
        ${checks.length ? checks.map(check => `<p class="body-text">工作流 ${esc(check.workflow_id)} / ${esc(check.id)} · 第 ${esc(check.run_attempt)} 次 ·
          ${esc(ciStates[check.conclusion || check.status] ?? (check.conclusion || check.status || "状态未记录"))}</p>`).join("") : "<p>无工作流运行回执</p>"}</div>`).join("")
        : "尚无匹配的 CI 回执",
    ])) : ""}</div>`;
}

function requirementImpactPanel(impact, version, ui) {
  if (impact?.current_version !== version) return "";
  const {esc, table} = ui;
  const {previous_version: previous, clauses, repositories, designs, delivery, gaps} = impact;
  const oldLabel = previous == null ? "无上一版本" : `v${previous}`;
  const currentLabel = `v${version}`;
  const clauseRows = impactChangeRows(clauses).map(([label, before, after]) =>
    [label, impactClause(before, ui), impactClause(after, ui)]);
  const repositoryRows = impactChangeRows(repositories).map(([label, before, after]) =>
    [esc((after ?? before).repo), label, impactTask(before, ui), impactTask(after, ui)]);
  return `<section aria-labelledby="requirement-impact-title"><h3 id="requirement-impact-title">版本影响与证据</h3>
    <p class="micro">${previous == null ? "没有上一版本" : `${esc(oldLabel)} ${esc(impactDesignStates[designs.previous] ?? "状态未记录")} · `}
      ${esc(currentLabel)} ${esc(impactDesignStates[designs.current] ?? "状态未记录")}</p>
    <details class="details" open><summary>采纳条目变化 · 新增 ${clauses.added.length} · 移除 ${clauses.removed.length} · 变更 ${clauses.changed.length}</summary>
      ${clauseRows.length ? table(["变化", oldLabel, currentLabel], clauseRows) : '<p class="micro">暂无可对照的采纳条目变化。</p>'}
      ${clauses.unchanged ? `<p class="micro">另有 ${esc(clauses.unchanged)} 项保持一致。</p>` : ""}</details>
    <details class="details"><summary>受影响仓库与依赖 · ${repositories.affected.length} 个仓库</summary>
      ${repositories.affected.length ? `<p class="body-text">${esc(repositories.affected.join("、"))}</p>` : ""}
      ${repositoryRows.length ? table(["仓库", "变化", oldLabel, currentLabel], repositoryRows)
        : '<p class="micro">暂无可对照的仓库基线或依赖变化。</p>'}</details>
    <details class="details"><summary>远程 PR 与 CI</summary>
      ${previous == null ? "" : impactDelivery(previous, delivery.previous, ui)}${impactDelivery(version, delivery.current, ui)}</details>
    ${gaps.length ? `<details class="details" open><summary>证据缺口 · ${gaps.length} 项</summary>
      <ul>${gaps.map(gap => `<li class="body-text">${esc(gap)}</li>`).join("")}</ul></details>` : ""}</section>`;
}

export function requirementDesignPanel(view, editedItem, message, ui) {
  const {esc, badge, btn, empty} = ui;
  const {requirement, version, revision, items, plan, impact} = view;
  const request = {requirement, version, impact: true};
  const payload = {...request, expected_revision: revision};
  const focused = editedItem ?? items.find(item => item.decision === "pending")?.id ?? items[0]?.id;
  const adopted = items.filter(item => item.decision === "adopted").length;
  const unresolved = items.filter(item => ["pending", "clarify"].includes(item.decision)).length;
  const canDraft = items.some(item => item.decision === "adopted" && item.repos.length) &&
    !items.some(item => item.decision === "clarify" || (item.kind === "clarification" && item.decision === "pending"));
  const stale = plan?.status === "draft" && plan.based_on !== revision;
  const canApprove = view.can_approve && plan?.status === "draft" && !stale && unresolved === 0;
  const editor = view.editable && plan?.status !== "approved" ? `
    <form class="form rail-item" data-form="action" data-verb="save_requirement_design" data-payload="${esc(JSON.stringify(payload))}">
      <label>仓库依赖<textarea class="compact" name="dependencies" maxlength="4000" placeholder="每行填 下游仓库:上游仓库">${esc(requirementDesignDependencies(plan?.tasks))}</textarea></label>
      <label>兼容性说明<textarea class="compact" name="compatibility" maxlength="1000" required>${esc(plan?.compatibility)}</textarea></label>
      <label>发布说明<textarea class="compact" name="release" maxlength="1000" required>${esc(plan?.release)}</textarea></label>
      ${canDraft ? "" : '<p class="micro">先处理待澄清条款，并至少为一项已采纳的需求选择仓库。</p>'}
      <div class="actions"><button class="btn primary small" type="submit"${canDraft ? "" : " disabled"}>保存设计草稿</button></div>
    </form>` : "";
  return `<p>${esc(requirement)} · v${esc(version)} · 核对版本 ${esc(revision)}</p>
    ${message ? `<p role="status">${esc(message)}</p>` : ""}
    <div data-requirement-design-error hidden><p role="alert" class="body-text"></p>
      ${btn("重新加载核对内容", "preview_requirement_design", request, "small")}</div>
    ${requirementImpactPanel(impact, version, ui)}
    <section><h3>需求条目</h3><p class="micro">已采纳 ${adopted} 项 · 待处理 ${unresolved} 项</p>
      ${items.length ? items.map(item => reviewItem(item, view, payload, item.id === focused, ui)).join("")
        : empty("当前版本没有可核对的条目。")}</section>
    <section><div class="actions"><h3>技术设计</h3>
      ${plan ? badge(plan.status === "approved" ? "已批准" : stale ? "设计草稿已过期" : "待批准设计稿") : ""}</div>
      ${stale && !unresolved ? '<p class="micro">条目核对已更新，请重新保存设计草稿后再批准。</p>' : ""}
      ${plan?.status === "draft" && unresolved ? '<p class="micro">逐条处理待核对和待澄清的条款，保存最新设计后再批准。</p>' : ""}
      ${plan?.status === "draft" && !stale && !unresolved && !view.can_approve
        ? '<p class="micro">确认需求版本后，由工作空间负责人批准设计。</p>' : ""}
      ${plan ? approvalDetails(plan, ui) + designTasks(plan.tasks, ui) + (editor ? "" : designNotes(plan, ui)) : ""}
      ${editor || (plan ? "" : empty("此版本尚未保存设计。"))}
      ${canApprove ? `<div class="actions">${btn("批准需求设计", "approve_requirement_design",
        {...payload, plan_sha256: plan.sha256}, "primary")}</div>` : ""}</section>`;
}
