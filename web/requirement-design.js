import {scenarioTrace, serviceReferences} from "./service-catalog.js";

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

export const githubIssueActions = new Set(["subscribe_github_issue", "unsubscribe_github_issue", "import_github_issue"]);

const githubIssueStatuses = {
  waiting: "等待首次读取", available: "待核对导入", imported: "已导入", update_pending: "远端更新待核对",
  stopped: "已停止订阅", retrying: "读取失败，等待重试",
};

function issueSources(data, project) {
  return (data.github_issues?.sources ?? []).filter((source) => Object.hasOwn(data.projects, source.project) &&
    (!project || source.project === project));
}

function issueSubscriptions(data, project) {
  return (data.github_issues?.subscriptions ?? []).filter((row) => Object.hasOwn(data.projects, row.project) &&
    (!project || row.project === project));
}

function issueSource(row, data) {
  return issueSources(data, row.project).find(source => source.alias === row.source);
}

function issueLinkUrl(row, source, comment = false) {
  const value = comment ? row.writeback?.url : row.url;
  if (!source || typeof value !== "string") return "";
  try {
    const url = new URL(value);
    if (url.origin !== "https://github.com" || url.username || url.password || url.search ||
      url.pathname.toLowerCase() !== `/${source.repository}/issues/${row.issue}`.toLowerCase()) return "";
    if (comment ? !/^#issuecomment-[1-9]\d*$/.test(url.hash) : url.hash) return "";
    return url.href;
  } catch {
    return "";
  }
}

function issueDetails(row, data, {esc, time}) {
  const source = issueSource(row, data);
  const issue = issueLinkUrl(row, source);
  const comment = issueLinkUrl(row, source, true);
  const stage = {confirmed: "需求确认", deployed: "测试部署"}[row.writeback?.stage];
  const written = row.writeback?.status === "posted";
  return `<div class="actions"><span class="mono">${esc(source?.repository ?? row.source)} #${esc(row.issue)}</span>
    ${issue ? `<a href="${esc(issue)}" target="_blank" rel="noopener noreferrer">查看 GitHub Issue</a>` : ""}</div>
    ${row.revision ? `<p class="micro">当前 Issue 版本 <code class="mono">${esc(row.revision)}</code></p>` : ""}
    ${row.imported_revision ? `<p class="micro">已导入 Issue 版本 <code class="mono">${esc(row.imported_revision)}</code></p>` : ""}
    ${stage ? `<div class="actions"><p class="micro"><span>${stage}${written ? "已回写" : "待回写"}</span>
      ${written && row.writeback.id ? ` · 回写 #${esc(row.writeback.id)}` : ""}
      ${row.writeback.at ? ` · ${esc(time(row.writeback.at))}` : ""}</p>
      ${written && comment ? `<a href="${esc(comment)}" target="_blank" rel="noopener noreferrer">查看 GitHub 回写</a>` : ""}</div>` : ""}`;
}

function issueImportable(row) {
  return row.enabled === true && row.can_import === true && row.status === "available" && !row.requirement &&
    !!row.revision && typeof row.snapshot?.body === "string";
}

export function githubIssuesBoard(data, ui, project) {
  const {esc, time, card, btn, badge, empty, link, pre} = ui;
  const sources = issueSources(data, project);
  const rows = issueSubscriptions(data, project);
  const canManage = data.github_issues?.can_manage === true;
  if (!rows.length && (!canManage || !sources.length)) return "";
  const controls = btn("订阅 GitHub Issue", "ui:subscribe_github_issue", project ? {project} : {}, "primary small",
    canManage && sources.length > 0);
  return card("GitHub Issues", rows.map(row => {
    const payload = {source: row.source, issue: row.issue};
    const scopedSource = sources.some(source => source.alias === row.source && source.project === row.project);
    const req = data.requirements[row.requirement];
    const status = row.status === "waiting" && row.revision ? "等待重新读取" : githubIssueStatuses[row.status];
    const importedRoute = row.requirement_version ? `/${encodeURIComponent(row.requirement_version)}` : "";
    const requirement = req?.project === row.project ? `<span class="micro">${req.active
      ? `需求已确认 v${esc(req.active)}` : "需求待确认"}</span>${link("查看已导入的需求", `requirements/${encodeURIComponent(req.id)}${importedRoute}`, "small")}` : "";
    const comparison = canManage && row.status === "update_pending" && row.imported_snapshot && row.snapshot
      ? `<details class="details" data-issue-diff="${esc(`${row.source}#${row.issue}`)}"><summary>核对 Issue 版本差异</summary>
        <h4>已导入 · ${esc(row.imported_snapshot.title)}</h4>${pre(row.imported_snapshot.body)}
        <h4>远端当前 · ${esc(row.snapshot.title)}</h4>${pre(row.snapshot.body)}</details>` : "";
    return `<div class="rail-item" data-github-issue="${esc(`${row.source}#${row.issue}`)}">
      <div class="actions"><h3>${esc(row.title || `Issue #${row.issue}`)}</h3>${badge(status)}</div>
      ${issueDetails(row, data, ui)}
      ${row.last_checked ? `<p class="micro">上次读取 · ${esc(time(row.last_checked))}</p>` : ""}
      ${row.status === "retrying" && Number.isFinite(row.next_poll) ? `<p class="micro">下次重试 · ${esc(time(row.next_poll * 1000))}</p>` : ""}
      ${row.error ? `<p class="body-text">${esc(row.error)}</p>` : ""}${comparison}
      <div class="actions">${requirement}
        ${btn("核对并导入", "ui:import_github_issue", {...payload, revision: row.revision}, "primary small",
          canManage && scopedSource && issueImportable(row))}
        ${btn(row.enabled ? "停止订阅" : "恢复订阅", row.enabled ? "ui:unsubscribe_github_issue" : "subscribe_github_issue",
          payload, "small", canManage && scopedSource)}</div></div>`;
  }).join("") || empty("选择已配置的仓库和 Issue 编号，订阅读取最新内容。"), controls);
}

export function githubIssueEvidence(data, requirement, ui, version) {
  const req = data.requirements[requirement];
  if (!req) return "";
  const rows = issueSubscriptions(data, req.project).filter(row => row.requirement === requirement);
  return rows.length ? ui.card("GitHub Issue 来源", rows.map(row => `<div class="rail-item">
    ${row.requirement_version && row.requirement_version !== version
      ? `<p class="micro">此 Issue 的回写记录对应导入的需求 v${ui.esc(row.requirement_version)}。</p>` : ""}
    ${ui.badge(githubIssueStatuses[row.status])}${issueDetails(row, data, ui)}</div>`).join("")) : "";
}

export function githubIssueDialog(name, payload, data, ui) {
  if (data.github_issues?.can_manage !== true || !name.startsWith("ui:")) return;
  const action = name.slice(3);
  const {dialog, esc, pre} = ui;
  if (action === "subscribe_github_issue") {
    const sources = issueSources(data, payload.project);
    if (!sources.length) return;
    return dialog("订阅 GitHub Issue", action, `<label>Issue 来源<select name="source" required>
      ${sources.map(({alias, project, repository}) => `<option value="${esc(alias)}">${esc(repository)} · ${esc(data.projects[project].name)}</option>`).join("")}
      </select></label><label>Issue 编号<input name="issue" inputmode="numeric" pattern="[1-9][0-9]*" maxlength="10" required></label>`,
      {}, "开始订阅");
  }
  const row = issueSubscriptions(data).find(item => item.source === payload.source && item.issue === payload.issue);
  if (!row || !issueSource(row, data)) return;
  const target = {source: row.source, issue: row.issue};
  if (action === "unsubscribe_github_issue" && row.enabled) {
    return dialog("停止订阅", action, `<p>停止读取 Issue #${esc(row.issue)}，保留已导入的需求与回写记录。</p>`, target, "确认停止");
  }
  if (action === "import_github_issue" && issueImportable(row) && row.revision === payload.revision) {
    return dialog("核对 GitHub Issue", action,
      `<h3>${esc(row.snapshot.title)}</h3>${issueDetails(row, data, ui)}${pre(row.snapshot.body)}`,
      {...target, revision: row.revision}, "导入为需求草稿");
  }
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
      data-payload="${esc(JSON.stringify({...payload, item: item.id, catalog_sha256:view.catalog?.sha256}))}">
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
  const notes = item.document_notes ?? [];
  const terms = [kinds[item.kind],item.text,item.note,...item.proposed_repos,...item.repos,...notes].join(" ");
  return `<details class="details" data-design-row="${esc(terms)}" data-decision="${esc(item.decision)}"${open ? " open" : ""}><summary>
      ${esc(kinds[item.kind] ?? item.kind)} · ${esc(headline)} ${badge(decisions[item.decision] ?? item.decision)}</summary>
    <p class="micro">第 ${esc(line)} 行 · <code class="mono">${esc(item.id)}</code></p>
    ${item.text === headline ? "" : `<p class="body-text">${esc(item.text)}</p>`}
    ${notes.length ? `<div class="do-source-notes"><strong>文档核对依据</strong>${notes.map(note=>`<p>${esc(note)}</p>`).join("")}</div>` : ""}
    ${serviceReferences(item.references, ui)}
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
      ${run ? ` · <a href="#delivery/${encodeURIComponent(run)}">打开 v${esc(version)} 交付证据</a>` : ""}
      ${run && evidence.has_acceptance ? ` · <a href="#delivery/${encodeURIComponent(run)}/section/acceptance">核对契约、场景与回滚</a>` : ""}</p>
    ${prs.length ? table(["仓库与 PR", "候选提交", "CI 回执"], prs.map(pr => [
      `<p class="body-text">${esc(pr.repository || pr.repo)} #${esc(pr.pull)}</p>`,
      `<code class="mono">${esc(pr.commit)}</code>`,
      pr.ci.length ? pr.ci.map(({stage, checks, commit_status:status}) => `<div class="rail-item"><p>${esc(impactStages[stage] ?? stage)}</p>
        ${status ? `<p class="body-text">独立 CI · ${esc(status.context)} #${esc(status.id)} · ${esc(ciStates[status.state] ?? status.state)}</p>` :
        checks.length ? checks.map(check => `<p class="body-text">工作流 ${esc(check.workflow_id)} / ${esc(check.id)} · 第 ${esc(check.run_attempt)} 次 ·
          ${esc(ciStates[check.conclusion || check.status] ?? (check.conclusion || check.status || "状态未记录"))}</p>`).join("") : "<p>无工作流运行回执</p>"}</div>`).join("")
        : "尚无匹配的 CI 回执",
    ])) : ""}</div>`;
}

const migrationStates = {pending:"未完成", candidate:"已有候选提交", recorded:"已登记提交", unverified:"提交待核实", new:"无上版任务"};
const migrationActions = {pending:"待补设计", change:"按新版重做", retest:"下游复验", remove:"移除待核对", new:"新建任务", review:"无变化待核对"};

function migrationPreview(preview, previous, {esc}) {
  if (!preview?.repositories?.length || !preview.run) return "";
  const rows = preview.repositories;
  const warning = preview.status === "active" ? "确认新版会归档上版交付，请先核对未完成的工作。"
    : preview.status === "archived" ? "上版交付已归档。" : "上版已完成。";
  const unsubmitted = rows.filter(r => r.state === "pending").length;
  const blocked = rows.filter(r => r.failed_contracts?.length).length;
  const changed = rows.filter(r => r.action === "change" || r.action === "retest").length;
  return `<details class="details" data-migration-preview open>
    <summary>任务迁移预览 · 上版未提交 ${unsubmitted}${blocked ? ` · 契约失败涉及 ${blocked} 仓` : ""} · 重做或复验 ${changed}</summary>
    <p class="${preview.status === "active" ? "sc-warn" : "micro"}">${warning}本页仅供核对，不迁移任务或复用提交。</p>
    ${rows.map(row => `<div class="rail-item" data-migration-repo="${esc(row.repo)}"
        data-migration-state="${esc(row.state)}" data-migration-action="${esc(row.action)}">
      <div class="sc-edge"><b>${esc(row.repo)}</b>
        <span class="sc-kind${row.action === "retest" ? " sc-subscribe" : ""}">${migrationActions[row.action] ?? "待核对"}</span>
        <small>${row.task ? esc(row.task)+" · " : ""}${migrationStates[row.state] ?? "进度待核实"}</small>
        ${row.commit ? `<code title="${esc(row.commit)}">${esc(row.commit.slice(0,12))}</code>` : ""}</div>
      <div class="micro">${esc(row.reason)}</div>
      ${row.failed_contracts?.length ? `<div class="sc-warn">上版契约失败涉及本仓 · ${esc(row.failed_contracts.join("、"))}
        <a href="#delivery/${encodeURIComponent(preview.run)}/section/acceptance">核对失败回执</a></div>` : ""}</div>`).join("")}
    <div class="actions"><a href="#delivery/${encodeURIComponent(preview.run)}">查看 v${esc(previous)} 交付任务</a>
      <button type="button" class="btn small" data-design-jump="design-notes-title">核对新版设计</button></div>
  </details>`;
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
    ${migrationPreview(impact.migration, previous, ui)}
    <details class="details" open><summary>采纳条目变化 · 新增 ${clauses.added.length} · 移除 ${clauses.removed.length} · 变更 ${clauses.changed.length}</summary>
      ${clauseRows.length ? table(["变化", oldLabel, currentLabel], clauseRows) : '<p class="micro">暂无可对照的采纳条目变化。</p>'}
      ${clauses.unchanged ? `<p class="micro">另有 ${esc(clauses.unchanged)} 项保持一致。</p>` : ""}</details>
    <details class="details"><summary>受影响仓库与依赖 · ${repositories.affected.length} 个仓库</summary>
      ${repositories.affected.length ? `<p class="body-text">${esc(repositories.affected.join("、"))}</p>` : ""}
      ${repositoryRows.length ? table(["仓库", "变化", oldLabel, currentLabel], repositoryRows)
        : '<p class="micro">暂无可对照的仓库基线或依赖变化。</p>'}</details>
    ${scenarioTrace(impact, ui)}
    <details class="details"><summary>远程 PR 与 CI</summary>
      ${previous == null ? "" : impactDelivery(previous, delivery.previous, ui)}${impactDelivery(version, delivery.current, ui)}</details>
    ${gaps.length ? `<details class="details" open><summary>证据缺口 · ${gaps.length} 项</summary>
      <ul>${gaps.map(gap => `<li class="body-text">${esc(gap)}</li>`).join("")}</ul></details>` : ""}</section>`;
}

export function filterDesign(panel) {
  const words = panel.querySelector("#clause-search").value.trim().toLowerCase().split(/\s+/);
  const pending = panel.querySelector("#clause-pending").checked;
  const shown = [];
  for (const row of panel.querySelectorAll("[data-design-row]")) {
    row.hidden = (pending && !["pending","clarify"].includes(row.dataset.decision)) ||
      !words.every(word => row.dataset.designRow.toLowerCase().includes(word));
    if (!row.hidden) shown.push(row);
  }
  panel.querySelector("[data-clause-count]").textContent = `显示 ${shown.length} 项`;
  panel.querySelector("[data-no-clauses]").hidden = shown.length > 0;
  return shown;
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
  const edges = view.catalog?.dependencies ?? [];
  const editor = view.editable && plan?.status !== "approved" ? `
    <form class="form rail-item" data-form="action" data-verb="save_requirement_design" data-payload="${esc(JSON.stringify(payload))}">
      ${edges.length ? `<div class="sc-hint">按已核实的接口和事件建议 ${esc(edges.join("、"))}
        <button type="button" class="btn small" data-suggest-dependencies="${esc(JSON.stringify(edges))}">填入依赖建议</button></div>` : ""}
      <label>仓库依赖<textarea class="compact" name="dependencies" maxlength="4000" placeholder="每行填 下游仓库:上游仓库">${esc(requirementDesignDependencies(plan?.tasks))}</textarea></label>
      <label>兼容性说明<textarea class="compact" name="compatibility" maxlength="1000" required>${esc(plan?.compatibility)}</textarea></label>
      <label>发布说明<textarea class="compact" name="release" maxlength="1000" required>${esc(plan?.release)}</textarea></label>
      ${canDraft ? "" : '<p class="micro">先处理待澄清条款，并至少为一项已采纳的需求选择仓库。</p>'}
      <div class="actions"><button class="btn primary small" type="submit"${canDraft ? "" : " disabled"}>保存设计草稿</button></div>
    </form>` : "";
  return `<nav class="sc-jumps" aria-label="核对与设计定位">
      ${impact ? '<button type="button" data-design-jump="requirement-impact-title">版本影响</button>' : ""}
      <button type="button" data-design-jump="clause-search">需求条目 · ${items.length}</button>
      <button type="button" data-design-jump="design-notes-title">技术设计</button>
    </nav><p>${esc(requirement)} · v${esc(version)} · 核对版本 ${esc(revision)}</p>
    ${message ? `<p role="status">${esc(message)}</p>` : ""}
    <div data-requirement-design-error hidden><p role="alert" class="body-text"></p>
      ${btn("重新加载核对内容", "preview_requirement_design", request, "small")}</div>
    ${view.catalog ? `<p class="sc-hint">${revision ? "已固定服务核对记录" : "首次保存条目时固定服务核对记录"} · ${esc(view.catalog.sha256.slice(0,12))}。建议仓库可手动调整。</p>` : ""}
    ${requirementImpactPanel(impact, version, ui)}
    <section><h3>需求条目</h3><p class="micro">已采纳 ${adopted} 项 · 待处理 ${unresolved} 项</p>
      <div class="sc-clause-filter">
        <input id="clause-search" type="search" aria-label="搜索需求条目" placeholder="搜索原文、场景编号或仓库">
        <label><input id="clause-pending" type="checkbox"> 仅待处理</label>
        <small data-clause-count role="status">显示 ${items.length} 项</small>
      </div>
      <p data-no-clauses class="empty" hidden>没有匹配条目，请更换关键词或取消筛选。</p>
      ${items.length ? items.map(item => reviewItem(item, view, payload, item.id === focused, ui)).join("")
        : empty("当前版本没有可核对的条目。")}</section>
    <section><div class="actions"><h3 id="design-notes-title">技术设计</h3>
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
