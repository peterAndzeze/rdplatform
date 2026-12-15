import {directoryOwner} from "./maintenance.js";

const environments = {test: "测试环境", preproduction: "预发布环境"};
const permissions = {
  read: "查看证据",
  test: "执行测试",
  request: "申请发布",
  approve: "审批发布",
  deploy: "执行部署",
  recover: "执行恢复",
};
const environmentPermissions = {
  test: Object.keys(permissions),
  preproduction: ["read", "request", "approve"],
};
const completionHelp = '<p class="micro">确认上线需要空间管理员，或能查看本次交付全部仓库且拥有预发布环境「审批发布」权限的编辑者。点击「完成」仅记录外部 CI/CD 的上线结果。</p>';
const subjectTypes = {member: "工作空间成员", employee: "AI 员工"};

export function environmentPermission(data, project, environment, permission) {
  if (data.actor?.role === "owner") return true;
  const grants = data.access?.effective?.[project]?.environments?.[environment] ?? [];
  if (permission === "read") return grants.length > 0;
  return data.actor?.role === "editor" && grants.includes(permission);
}

export function runPermission(data, run, environment, permission) {
  const project = data.requirements[run.requirement]?.project;
  if (!environmentPermission(data, project, environment, permission)) return false;
  if (data.actor.role === "owner" || permission === "read") return true;
  const grantedRepos = data.access?.effective?.[project]?.repos ?? [];
  const repos = run.commit_group?.commits?.map((entry) => entry.repo) ?? run.tasks.map((task) => task.repo);
  return repos.length > 0 && repos.every((repo) => grantedRepos.includes(repo));
}

export function repositoryWritePermission(data, project, repos) {
  if (data.actor?.role === "owner") return true;
  const grant = data.access?.effective?.[project];
  const writable = grant?.write_repos ?? [];
  return data.actor?.role === "editor" && repos.every((repo) => writable.includes(repo));
}

function subjects(data, kind) {
  if (kind === "employee") return data.access?.employees ?? [];
  const managed = directoryOwner(data);
  return (data.maintenance?.members ?? []).filter(member => member.role !== "owner" && (!managed || member.organization));
}

function selectField(label, id, options, value, esc) {
  return `<label>${label}<select id="${id}">${options.map(([key, name]) =>
    `<option value="${esc(key)}"${key === value ? " selected" : ""}>${esc(name)}</option>`).join("")}</select></label>`;
}

function checkbox(label, name, value, checked, esc, accessibleLabel = null) {
  return `<label class="checkbox"><input type="checkbox" name="${name}" value="${esc(value)}"${checked ? " checked" : ""}
    ${accessibleLabel ? `aria-label="${esc(accessibleLabel)}"` : ""}>${esc(label)}</label>`;
}

function permissionList(values, esc) {
  return esc((values ?? []).map((value) => permissions[value]).filter(Boolean).join("、") || "无");
}

function effectiveCard(data, {esc, card, table, empty}) {
  const editor = data.actor.role === "editor";
  const rows = Object.values(data.projects).flatMap((project) => {
    const grant = data.access?.effective?.[project.id];
    if (!grant) return [];
    const writable = editor ? grant.write_repos ?? [] : [];
    const actions = Object.keys(environments).map((environment) => {
      const granted = grant.environments?.[environment] ?? [];
      return permissionList(editor ? granted : granted.length ? ["read"] : [], esc);
    });
    return [[esc(project.name), esc(grant.repos.join("、") || "无"), esc(writable.join("、") || "无"), ...actions]];
  });
  return card("我的项目权限", rows.length ? table(["业务项目", "可查看仓库", "可改动 Git", ...Object.values(environments)], rows) +
    (editor ? completionHelp : "") :
    empty("当前没有项目授权。"));
}

function directoryGrant(data, member, grant, payload, {btn, esc}) {
  const org = member.organization;
  const blocked = org.blocked_projects?.includes(payload.project);
  const active = org.active && member.status === "active";
  const detail = active && grant && !blocked ? `<dl>
    <div><dt>可查看仓库</dt><dd>${esc(grant.repos.join("、") || "无")}</dd></div>
    <div><dt>可改动 Git</dt><dd>${esc(grant.write_repos?.join("、") || "无")}</dd></div>
    ${Object.entries(environments).map(([id,label]) =>
      `<div><dt>${label}</dt><dd>${permissionList(grant.environments?.[id], esc)}</dd></div>`).join("")}
  </dl>` : "";
  const restore = btn("恢复组织授权", "ui:restore_directory_grant",
    {subject:member.id, project:payload.project}, "small", active && blocked === true);
  const revoke = btn("撤销授权", "ui:revoke_access_grant", payload, "small", org.active && !!grant && !blocked);
  const state = !org.active ? "目录停用" : !active ? "空间账号已禁用" : blocked ? "已撤销本项目授权" :
    grant ? "已授权" : "组织未授予此项目权限";
  return `<section class="directory-grant" aria-label="组织授权">
    <header><h3>${esc(member.name)} · ${esc(org.department)} · ${esc(org.position)}</h3>
      <span class="badge ${active && grant && !blocked ? "success" : ""}">${state}</span></header>
    <p class="micro">权限来自组织同步。部门、岗位和授权范围由企业目录管理。</p>
    ${detail}<div class="actions">${revoke}${restore}</div>
  </section>`;
}

export function projectAccessCard(data, selection, ui) {
  const {esc, card, badge, empty, btn} = ui;
  if (!data.access) return "";
  if (data.actor.role !== "owner") return effectiveCard(data, ui);
  const projects = Object.values(data.projects);
  const project = data.projects[selection.project] ?? projects[0];
  if (!project) return card("项目访问权限", empty("登记业务项目后可以配置成员和 AI 员工权限。"));
  const kind = selection.kind === "employee" ? "employee" : "member";
  const subjectList = subjects(data, kind);
  const subject = subjectList.find((item) => item.id === selection.subject);
  const grant = subject && data.access.grants?.[project.id]?.[kind]?.[subject.id];
  const policy = data.access.approval?.[project.id]?.test === true;
  const options = subjectList.map(({id, name, role}) => {
    const supplied = Object.hasOwn(data.access.grants?.[project.id]?.[kind] ?? {}, id);
    const title = kind === "employee" ? `${name} · ${role} · ${id}` : `${name} · ${id}`;
    return [id, `${title}${supplied ? " · 已授权" : ""}`];
  });
  const selectors = `<div class="form access-selectors">
    ${selectField("授权项目", "access-project", projects.map(({id, name}) => [id, name]), project.id, esc)}
    ${selectField("主体类型", "access-kind", Object.entries(subjectTypes), kind, esc)}
    ${selectField("授权主体", "access-subject", [["", "选择授权主体"], ...options], subject?.id ?? "", esc)}
    </div>`;
  const payload = subject && {project: project.id, kind, subject: subject.id};
  const edit = kind === "member" && subject?.organization ? directoryGrant(data, subject, grant, payload, ui) :
    subject ? `<form class="form access-form" data-form="access" data-verb="set_access_grant"
    data-payload="${esc(JSON.stringify(payload))}">
    <div class="access-fieldsets">
      <fieldset><legend>仓库</legend>${project.repos.length ? project.repos.map(({name}) =>
        `<div class="access-repo">${checkbox(name, "repos", name, grant?.repos.includes(name), esc)}
          ${checkbox("允许改动 Git", "write_repos", name, (grant?.write_repos ?? []).includes(name), esc,
            `${name} 允许改动 Git`)}</div>`).join("") : "<p>当前项目暂无仓库。</p>"}</fieldset>
      ${Object.entries(environments).map(([environment, label]) => `<fieldset><legend>${label}</legend>
        ${environmentPermissions[environment].filter((value) => kind === "member" || !["request", "approve"].includes(value))
          .map((value) => checkbox(permissions[value], environment, value,
            grant?.environments?.[environment]?.includes(value), esc)).join("")}</fieldset>`).join("")}
    </div>
    <p class="micro">授予任一环境操作会同时授予该环境的查看权限。</p>
    <div class="actions"><button class="btn primary" type="submit">保存授权</button>
      ${btn("撤销授权", "ui:revoke_access_grant", payload, "", !!grant)}
      ${badge(grant ? "已授权" : "未授权")}</div></form>` :
    empty(subjectList.length ? "选择成员或 AI 员工后配置授权。" :
      kind === "member" ? "邀请工作空间成员后可以配置授权。" : "配置 AI 员工后可以分配项目权限。");
  return card("项目访问权限", `<div class="stack">${selectors}${edit}
    ${kind === "member" ? completionHelp : ""}
    <div class="rail-item access-policy"><div><h3>测试发布审批</h3>
      <p>${policy ? "本地测试部署前需要另一位有权限的成员批准。" : "拥有部署权限的成员可以直接部署到本地测试环境。"}</p></div>
      <div class="actions">${badge(policy ? "需要审批" : "直接发布")}
        ${btn(policy ? "关闭测试发布审批" : "开启测试发布审批", "ui:set_test_approval_policy",
          {project: project.id, required: !policy}, "small")}</div></div>
    </div>`, "", "按工作空间成员或 AI 员工配置项目、仓库和环境权限");
}

export function grantPayload(payload, fields) {
  return {...payload, repos: fields.getAll("repos"), write_repos: fields.getAll("write_repos"),
    environments: Object.fromEntries(Object.keys(environments).map((environment) => [environment, fields.getAll(environment)]))};
}

export function updateRepositoryAccess(field) {
  if (!field.form?.matches(".access-form") || !["repos", "write_repos"].includes(field.name)) return;
  const opposite = field.name === "repos" ? "write_repos" : "repos";
  const related = [...field.form.elements].find((item) => item.name === opposite && item.value === field.value);
  if (!related) return;
  if (field.name === "repos" && !field.checked) related.checked = false;
  if (field.name === "write_repos" && field.checked) related.checked = true;
}

export function accessDialog(action, payload, data, {dialog, esc}) {
  if (!["ui:revoke_access_grant", "ui:restore_directory_grant", "ui:set_test_approval_policy"].includes(action)) return false;
  if (data.actor.role !== "owner") return true;
  const project = data.projects[payload.project];
  if (!project) return true;
  if (action === "ui:set_test_approval_policy") {
    const title = payload.required ? "开启测试发布审批" : "关闭测试发布审批";
    dialog(title, "set_test_approval_policy", `<p>${esc(project.name)} · ${payload.required ?
      "测试部署将要求另一位有审批权限的成员批准。" : "拥有部署权限的成员将可以直接发布到测试环境。"}</p>`,
    payload, payload.required ? "确认开启" : "确认关闭");
    return true;
  }
  const subject = subjects(data, payload.kind).find((item) => item.id === payload.subject);
  if (action === "ui:restore_directory_grant") {
    if (subject?.organization?.active && subject.status === "active" &&
        subject.organization.blocked_projects?.includes(project.id)) {
      dialog("恢复组织授权", "restore_directory_grant",
        `<p>按当前组织规则恢复 ${esc(subject.name)} 在 ${esc(project.name)} 的权限。请核对成员岗位和项目。</p>`,
        {subject:subject.id, project:project.id}, "确认恢复");
    }
    return true;
  }
  if (subject) dialog("撤销项目授权", "revoke_access_grant",
    `<p>${esc(subject.name)} 在 ${esc(project.name)} 的仓库和环境权限将被撤销。</p>`, payload, "确认撤销");
  return true;
}

function matchesCurrentApproval(record, run) {
  if (run.commit_group) return record.group?.id === run.commit_group.id;
  const entries = Object.entries(run.test_commits ?? {});
  return entries.length > 0 && Object.keys(record.commits ?? {}).length === entries.length &&
    entries.every(([repo, commit]) => record.commits[repo] === commit);
}

function matchingTestApprovals(run) {
  return (run.test_approvals ?? []).filter((record) => record.status !== "obsolete" && matchesCurrentApproval(record, run));
}

export function approvedTestRelease(run) {
  return matchingTestApprovals(run).findLast((record) => record.status === "approved" && record.usable !== false);
}

export function testApprovalRequest(data, run, ui, ready) {
  const matching = matchingTestApprovals(run);
  const pending = matching.some((record) => record.status === "awaiting_approval" && record.usable !== false);
  const existing = approvedTestRelease(run);
  return ui.btn(matching.length ? "重新申请测试发布" : "申请测试发布", "request_test_approval", {run: run.key}, "primary",
    ready && !!run.test_approval_required && runPermission(data, run, "test", "request") && !pending && !existing);
}

export function testApprovalCard(data, run, ui) {
  const {card, esc, badge, table, btn, time} = ui;
  const records = run.test_approvals ?? [];
  if (!runPermission(data, run, "test", "read") || !run.test_approval_required && !records.length) return "";
  const matching = matchingTestApprovals(run);
  const current = approvedTestRelease(run) ?? matching.at(-1);
  const statuses = {awaiting_approval: "待审批", approved: "已批准", rejected: "已驳回", obsolete: "申请已失效"};
  const label = (record) => record?.usable === false ? "授权已失效" : statuses[record?.status] ?? record?.status;
  const mayReview = runPermission(data, run, "test", "approve");
  const actor = data.actor;
  const history = [...records].reverse().map((record) => {
    const pending = matching.includes(record) && record.status === "awaiting_approval" && record.usable !== false;
    const self = record.requested?.id === actor.id && record.requested?.kind !== "employee";
    const review = pending && mayReview && !self;
    const payload = {run: run.key, approval: record.id};
    const lines = Object.entries(record.commits ?? {}).map(([repo, commit]) => [esc(repo),
      `<code class="mono">${esc(commit)}</code>`]);
    const author = record.requested;
    const decision = record.decision;
    const unavailable = record.unavailable_reason ?? record.error;
    const person = (entry) => `${esc(entry.name || entry.id)}${entry.at ? ` · ${esc(time(entry.at))}` : ""}`;
    return `<details class="details"${record === current ? " open" : ""}>
      <summary><span class="mono">${esc(record.id)}</span> · ${esc(label(record))}</summary>
      ${author ? `<p class="body-text">申请人 · ${person(author)}</p>` : ""}
      ${decision ? `<p class="body-text">审批人 · ${person(decision)}</p>` : ""}
      ${decision?.note ? `<p class="body-text">审批说明 · ${esc(decision.note)}</p>` : ""}
      ${unavailable ? `<p class="body-text">${esc(unavailable)}</p>` : ""}
      ${record.group?.id ? `<p class="body-text">固定提交组 · <code class="mono">${esc(record.group.id)}</code></p>` : ""}
      ${lines.length ? table(["仓库", "已冻结提交"], lines) : ""}
      ${self && pending && mayReview ? '<p class="micro body-text">请由另一位有审批权限的成员处理。</p>' : ""}
      ${review ? `<div class="actions">
        ${btn("批准测试发布", "ui:approve_test_approval", payload, "primary small")}
        ${btn("驳回测试发布", "ui:reject_test_approval", payload, "small")}
      </div>` : ""}
    </details>`;
  });
  const status = run.test_approval_required ? badge(label(current) ?? "待申请") : badge("直接发布");
  return card("测试发布审批", history.join("") || ui.empty("当前需求版本暂无测试发布申请。"), status);
}

const managedBaselineStatuses = {pending: "待独立审批", approved: "已更新项目基线", rejected: "已驳回",
  obsolete: "申请已失效", failed: "更新失败"};

export const managedBaselineActions = {
  request_managed_baseline: "申请采用托管基线",
  approve_managed_baseline: "批准基线更新",
  reject_managed_baseline: "驳回基线更新",
};

function managedBaselinePermissions({eligible, can_request, can_decide, deployment, request}, actor) {
  const actorId = actor?.id;
  return {
    requestable: !!actorId && eligible === true && can_request === true && !!deployment,
    reviewable: !!actorId && can_decide === true && request?.status === "pending" && !!request.requested_by?.id &&
      request.requested_by.id !== actorId,
  };
}

function baselineRepositoryTable(repositories, {esc, table}, approved = false) {
  return table(["仓库", "原 Git 基线", approved ? "已采用的 Git 基线" : "拟采用的 Git 提交"], repositories.map(({repo, base, commit}) => [
    esc(repo), `<code class="mono">${esc(base)}</code>`, `<code class="mono">${esc(commit)}</code>`,
  ]));
}

export function managedBaselineFollowers(run, runs) {
  const request = run.managed_baseline?.request;
  if (request?.status !== "approved") return [];
  return Object.values(runs).filter(({managed_baseline: baseline}) =>
    baseline?.source_run === run.key && baseline?.source_request === request.id);
}

export function managedBaselineCard(run, data, ui) {
  const baseline = run.managed_baseline;
  if (!baseline) return "";
  const {card, esc, btn, badge, time, link} = ui;
  const {request, source_run: source, source_request: sourceRequest, generation} = baseline;
  const {requestable, reviewable} = managedBaselinePermissions(baseline, data.actor);
  const self = request?.requested_by?.id === data.actor?.id;
  const linkedSource = source && sourceRequest && Object.hasOwn(data.runs, source);
  const followers = managedBaselineFollowers(run, data.runs);
  const controls = btn(managedBaselineActions.request_managed_baseline, "ui:request_managed_baseline",
    {run: run.key, deployment: baseline.deployment}, "primary small", requestable);
  const review = reviewable ? `<div class="actions">${["approve", "reject"].map((decision) => {
    const action = `${decision}_managed_baseline`;
    return btn(managedBaselineActions[action], `ui:${action}`, {run: run.key, baseline_request: request.id},
      decision === "approve" ? "primary small" : "small");
  }).join("")}</div>` : "";
  const people = request ? [
    ["申请人", request.requested_by, request.requested_at],
    ["审批人", request.decided_by, request.decided_at],
  ].filter(([, user]) => user).map(([role, user, at]) =>
    `<p class="micro body-text">${role} · ${esc(user.name || user.id)}${at ? ` · ${esc(time(at))}` : ""}</p>`).join("") : "";
  const history = request ? `<div class="rail-item" data-baseline-request="${esc(request.id)}">
    <p>${badge(managedBaselineStatuses[request.status] ?? request.status)} · <code class="mono">${esc(request.id)}</code></p>
    <p class="micro">申请基线代次 ${esc(request.generation)} · ${request.deployment.startsWith("MC-") ? "上线确认" : "测试部署"} <code class="mono">${esc(request.deployment)}</code></p>
    <p class="micro">固定提交组 <code class="mono">${esc(request.group)}</code></p>${people}
    ${baselineRepositoryTable(request.repositories, ui, request.status === "approved")}
    ${request.status === "pending" && self ? '<p class="micro">请由另一位已登记且具备审批权限的成员处理。</p>' : ""}${review}</div>` : "";
  const lineage = linkedSource || followers.length ? `<div class="rail-item actions">
    ${linkedSource ? `${link("查看来源交付", `delivery/${encodeURIComponent(source)}`, "small")}
      <span class="micro">来源审批 <code class="mono">${esc(sourceRequest)}</code></span>` : ""}
    ${followers.map(item => link("查看继承基线的交付", `delivery/${encodeURIComponent(item.key)}`, "small")).join("")}</div>` : "";
  const reason = baseline.reason && (!request || request.status === "pending")
    ? `<p class="body-text">${esc(baseline.reason)}</p>` : "";
  return card("托管 Git 基线更新", `<p class="micro">当前项目基线代次 ${esc(generation)}</p>${reason}${history}${lineage}`,
    controls);
}

export function managedBaselineDialog(action, payload, run, actor, ui) {
  if (!run?.managed_baseline || !Object.hasOwn(managedBaselineActions, action)) return;
  const baseline = run.managed_baseline;
  const {requestable, reviewable} = managedBaselinePermissions(baseline, actor);
  const title = managedBaselineActions[action];
  if (action === "request_managed_baseline") {
    if (!requestable || payload.deployment !== baseline.deployment) return;
    return ui.dialog(title, action,
      baseline.deployment.startsWith("MC-")
        ? `<p>请另一位成员审核已通过双岗联调并由人工确认上线的整组提交。</p>
          <p class="micro">确认编号 <code class="mono">${ui.esc(baseline.deployment)}</code></p>`
        : `<p>请另一位已登记且具备审批权限的成员审核整组通过测试部署验收的提交。部署编号 <code class="mono">${ui.esc(baseline.deployment)}</code></p>`,
      {run: run.key, deployment: baseline.deployment}, "提交申请");
  }
  if (!reviewable || payload.baseline_request !== baseline.request.id) return;
  const approving = action === "approve_managed_baseline";
  return ui.dialog(title, action,
    `<p>${approving ? "审核原基线与拟采用提交。批准后，后续交付使用更新后的项目基线。" : "确认驳回这一组托管基线更新申请。"}</p>
      ${baselineRepositoryTable(baseline.request.repositories, ui)}`,
    {run: run.key, baseline_request: baseline.request.id}, approving ? "批准并更新基线" : "确认驳回");
}
