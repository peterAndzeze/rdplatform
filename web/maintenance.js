const roles = {owner: "管理员", editor: "编辑者", viewer: "查看者"};
const statuses = {active: "可登录", disabled: "已禁用", unconfigured: "未配置登录"};

export function maintenanceCard(data, {esc, btn, card, table}) {
  const space = data.maintenance;
  if (!space) return "";
  const memberRows = space.members.map((member) => {
    const identity = `<strong>${esc(member.name)}</strong>${member.id === data.actor.id ? "（当前账号）" : ""}
      <small class="mono">${esc(member.id)}</small>`;
    const columns = [identity, esc(roles[member.role]), esc(statuses[member.status])];
    if (space.can_manage) {
      const enabled = member.status === "active";
      const action = enabled ? "禁用" : "启用";
      const payload = {member: member.id};
      columns.push(`<div class="actions">${btn("改角色", "ui:maintenance:role", payload, "small")}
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
      `${esc(item.actor.name)}<small class="mono">${esc(item.actor.id)}</small>`,
    ]))}</details>` : "";
  return card("工作空间与成员", `<div class="rail-item"><h3>${esc(space.name)}</h3><p class="mono">${esc(space.id)}</p>
    <div class="actions">${btn("更改空间名称", "ui:maintenance:rename", {}, "small", space.can_manage)}
      ${btn("新建空白空间", "ui:maintenance:create", {}, "small", space.can_manage)}
      ${btn("切换工作空间", "ui:maintenance:switch", {}, "small")}</div></div>
    <div class="rail-item"><div class="card-head"><h3>${space.can_manage ? "成员" : "我的空间权限"}</h3>
      ${btn("邀请成员", "ui:maintenance:invite", {}, "small", space.can_manage)}</div>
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
    if (!member) return true;
    const target = {member: member.id};
    if (name === "ui:maintenance:role") {
      dialog("更改成员角色", "set_member_role", `<p>${esc(member.name)}</p>${roleField(member.role)}`, target);
    } else if (name === "ui:maintenance:status" && member.status !== "unconfigured") {
      const disable = member.status === "active";
      dialog(disable ? "禁用空间成员" : "启用空间成员", "set_member_status",
        `<p>${esc(member.name)}${disable ? "在禁用期间无法访问此空间。" : "可以再次使用原访问令牌登录此空间。"}</p>`,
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
