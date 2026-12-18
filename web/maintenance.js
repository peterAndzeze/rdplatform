const roles = {owner: "管理员", editor: "编辑者", viewer: "查看者"};
const statuses = {active: "可登录", disabled: "已禁用", unconfigured: "未配置登录"};

export function loginCard(config, {expired, failed}, {esc}) {
  const enterprise = config?.enabled === true;
  const message = failed ? "企业登录未完成。请重试或联系管理员检查账号授权。" :
    expired ? "会话已失效，请重新登录。" : "";
  return `<main class="session-login">
    <div class="ws-welcome">
      <section class="ws-intro" aria-label="平台介绍">
        <div><img width="38" height="38" src="/mark.svg" alt="">AI 研发平台</div>
        <p>从一份需求，到团队交付。</p>
        <div class="ws-diagram" aria-hidden="true">
          <svg viewBox="0 0 360 220" fill="none" preserveAspectRatio="none">
            <path d="M72 30h85q23 0 23 24v112q0 24 24 24h86M72 190h85q23 0 23-24V54q0-24 24-24h86"
              stroke="#aab2fa" stroke-width="2" stroke-dasharray="4 5"/>
            <circle cx="180" cy="110" r="53" stroke="#d2d6ff"/>
            <circle cx="180" cy="110" r="41" fill="#e0e4ff" stroke="#c5c7fc"/>
          </svg>
          <img src="/mark.svg" width="55" height="55" alt="">
          <span>需求分析</span><span>产品设计</span><span>跨仓开发</span><span>联调测试</span>
        </div>
      </section>
      <section class="card" aria-labelledby="login-heading">
      <img class="ws-signin-mark" alt="" src="/mark.svg" width="40" height="40">
      <h1 id="login-heading">登录 AI 研发平台</h1>
      ${message ? `<p class="login-alert" role="alert">${message}</p>` : ""}
      ${enterprise ? `<div class="login-provider">
        ${config.label && config.label !== "企业统一登录" ? `<p>${esc(config.label)}</p>` : ""}
        <a class="btn primary" data-enterprise-login href="/api/enterprise/start">企业统一登录</a>
      </div><p class="login-separator">或使用访问令牌</p>` : ""}
      <form class="form" data-form="login">
        <label>访问令牌<input type="password" name="token" autocomplete="off" required></label>
        <button class="btn ${enterprise ? "" : "primary"}" type="submit">进入工作台</button>
      </form>
    </section></div>
  </main>`;
}

function directorySummary(directory, esc) {
  if (!directory) return "";
  const {version, synced_at: at, history = []} = directory;
  const timestamp = stamp => esc(new Date(stamp).toLocaleString("zh-CN", {hour12:false}));
  const changes = row => `新增 ${esc(row.added)} · 调岗 ${esc(row.transferred)} · 停用 ${esc(row.disabled)} · 恢复 ${esc(row.restored)}`;
  return `<section class="org-sync" data-directory aria-label="组织同步">
    <header><h3>组织同步</h3><span class="badge info">${at ? "版本 " + esc(version) : "等待首次同步"}</span></header>
    <p>${esc(directory.label)}</p>
    ${at ? `<p class="micro">上次同步 ${timestamp(at)}</p>
      <div class="org-counts"><span>目录在职 <b>${esc(directory.active)}</b></span><span>目录停用 <b>${esc(directory.disabled)}</b></span></div>
      <p class="micro">本次变更　${changes(directory.changes)}</p>` : ""}
    ${history.length ? `<details data-directory-history data-release-evidence="directory-history">
      <summary>查看同步记录</summary><ol>${history.map(row =>
        `<li><strong>版本 ${esc(row.version)}</strong> · ${timestamp(row.at)}<p>${changes(row)}</p></li>`).join("")}</ol>
    </details>` : ""}
  </section>`;
}

export function directoryOwner(data) {
  return data.actor?.role === "owner" &&
    !!data.maintenance?.members?.some(item => item.id === data.actor.id && item.organization);
}

export function maintenanceCard(data, {esc, btn, card, table}) {
  const space = data.maintenance;
  if (!space) return "";
  const canManageLocal = space.can_manage && !directoryOwner(data);
  const memberRows = space.members.map((member) => {
    const org = member.organization;
    const departed = org && !org.active;
    const blocks = space.can_manage && org?.active ? (org.blocked_projects ?? []).filter(id => Object.hasOwn(data.projects, id)) : [];
    const identity = `<strong>${esc(member.name)}</strong>${member.id === data.actor.id ? "（当前账号）" : ""}
      ${org ? `<small class="directory-person">${esc(org.department)} · ${esc(org.position)}</small>` : ""}
      <small class="mono">${esc(member.id)}</small>
      ${blocks.length ? `<small class="org-paused">已撤销的项目</small>
        ${blocks.map(project=>btn(data.projects[project].name, "ui:directory_project",
          {project,subject:member.id}, "small subtle org-project")).join("")}` : ""}`;
    const columns = [identity, esc(roles[member.role]), departed ? "目录停用" : esc(statuses[member.status])];
    if (space.can_manage) {
      const enabled = member.status === "active";
      const action = enabled ? "禁用" : "启用";
      const payload = {member: member.id};
      columns.push(departed ? "由组织管理" : !org && !canManageLocal ? "由本地管理员管理" : `<div class="actions">${btn("改角色", "ui:maintenance:role", payload, "small", !org)}
        ${btn(action, "ui:maintenance:status", payload, "small", member.status !== "unconfigured")}</div>`);
    }
    return columns;
  });
  const headers = space.can_manage ? ["成员", "角色", "状态", "操作"] : ["成员", "角色", "状态"];
  const audits = space.can_manage ? data.activity.filter((item) => item.kind === "maintenance").slice(-10).reverse() : [];
  const audit = audits.length ? `<details class="rail-item"><summary>近期维护记录</summary>
    ${table(["时间", "操作", "操作人"], audits.map((item) => [
      esc(new Date(item.at).toLocaleString("zh-CN")),
      `<strong>${esc(item.title)}</strong><small>${esc(item.detail)}</small>`,
      item.actor ? `${esc(item.actor.name)}<small class="mono">${esc(item.actor.id)}</small>` : "未记录",
    ]))}</details>` : "";
  return card("工作空间与成员", `<div class="rail-item"><h3>${esc(space.name)}</h3><p class="mono">${esc(space.id)}</p>
    <div class="actions">${btn("更改空间名称", "ui:maintenance:rename", {}, "small", space.can_manage)}
      ${btn("新建空白空间", "ui:maintenance:create", {}, "small", canManageLocal)}
      ${btn("切换工作空间", "ui:maintenance:switch", {}, "small")}</div></div>
    ${space.can_manage ? directorySummary(space.directory, esc) : ""}
    <div class="rail-item space-members"><div class="card-head"><h3>${space.can_manage ? "成员" : "我的空间权限"}</h3>
      ${btn("邀请成员", "ui:maintenance:invite", {}, "small", canManageLocal)}</div>
      ${table(headers, memberRows)}</div>${audit}`);
}

function roleField(selected = "editor") {
  return `<label>空间角色<select name="role">${Object.entries(roles).map(([role, name]) =>
    `<option value="${role}"${role === selected ? " selected" : ""}>${name}</option>`).join("")}</select></label>`;
}

function showSwitchDialog(btn) {
  const panel = document.getElementById("dialog");
  panel.innerHTML = `<div class="inner"><header class="card-head"><h2 id="dialog-title">切换工作空间</h2></header>
    <form class="form" data-form="login"><label>访问令牌<input type="password" name="token" autocomplete="off" required></label>
      <div class="actions">${btn("取消", "ui:close")}<button class="btn primary" type="submit">进入工作空间</button></div>
    </form></div>`;
  panel.showModal();
}

async function copyToken(notify) {
  const field = document.getElementById("maintenance-secret");
  if (!field) return;
  try {
    await navigator.clipboard.writeText(field.value);
    notify("已复制访问令牌");
  } catch {
    field.focus();
    field.select();
    notify("已选中令牌，可手动复制");
  }
}

export function handleMaintenanceDialog(name, payload, data, {esc, btn, dialog, notify}) {
  if (!name.startsWith("ui:maintenance:")) return false;
  const space = data.maintenance;
  if (name === "ui:maintenance:switch") showSwitchDialog(btn);
  else if (name === "ui:maintenance:copy") void copyToken(notify);
  else if (!space?.can_manage) return true;
  else if (directoryOwner(data) && ["ui:maintenance:create", "ui:maintenance:invite"].includes(name)) return true;
  else if (name === "ui:maintenance:rename") {
    dialog("更改空间名称", "rename_workspace",
      `<label>空间名称<input name="name" maxlength="120" required value="${esc(space.name)}"></label>`, {});
  } else if (name === "ui:maintenance:create") {
    dialog("新建空白空间", "create_workspace", `<label>空间名称<input name="name" maxlength="120" required></label>
      <label>新空间管理员姓名<input name="owner_name" maxlength="120" required value="${esc(data.actor.name)}"></label>`, {}, "创建空间");
  } else if (name === "ui:maintenance:invite") {
    dialog("邀请空间成员", "invite_member", `<label>成员姓名<input name="name" maxlength="120" required></label>
      ${roleField()}`, {}, "生成访问令牌");
  } else {
    const member = space.members.find((item) => item.id === payload.member);
    if (!member || (member.organization ? !member.organization.active : directoryOwner(data))) return true;
    const target = {member: member.id};
    if (name === "ui:maintenance:role" && !member.organization) {
      dialog("更改成员角色", "set_member_role", `<p>${esc(member.name)}</p>${roleField(member.role)}`, target);
    } else if (name === "ui:maintenance:status" && member.status !== "unconfigured") {
      const disable = member.status === "active";
      const notice = disable ? "在禁用期间无法访问此空间。" : member.organization
        ? "可通过企业统一登录重新进入此空间。已撤销的项目权限仍需单独恢复。"
        : "可以再次使用原访问令牌登录此空间。";
      dialog(disable ? "禁用空间成员" : "启用空间成员", "set_member_status",
        `<p>${esc(member.name)}${notice}</p>`,
        {...target, status: disable ? "disabled" : "active"}, disable ? "确认禁用" : "确认启用");
    }
  }
  return true;
}

export function showMaintenanceToken(result, {esc, btn}) {
  if (!result?.access_token) return;
  const panel = document.getElementById("dialog");
  panel.innerHTML = `<div class="inner"><header class="card-head"><h2 id="dialog-title">访问令牌</h2></header>
    <div class="form"><p>${esc(result.member.name)} · ${esc(roles[result.member.role])} · ${esc(result.workspace)}</p>
      <p>请现在复制令牌。关闭后无法再次查看。</p>
      <label>访问令牌<input id="maintenance-secret" class="mono" readonly autocomplete="off" spellcheck="false"></label>
    </div><div class="actions">${btn("复制令牌", "ui:maintenance:copy", {}, "primary")}${btn("关闭", "ui:close")}</div></div>`;
  panel.querySelector("#maintenance-secret").value = result.access_token;
  panel.addEventListener("close", () => panel.replaceChildren(), {once: true});
  if (!panel.open) panel.showModal();
}
