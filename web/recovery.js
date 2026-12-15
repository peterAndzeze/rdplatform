function recoveryRecord(data) {
  const record = data.recovery;
  if (data.actor?.role !== "owner" || !record || !Object.hasOwn(data.projects, record.project) ||
      !Array.isArray(record.repositories) || !record.repositories.length) return null;
  return record;
}

export function recoveryProof(data) {
  const record = recoveryRecord(data);
  if (!record) return null;
  const {source_workspace, project, generation, run, deployment, group, approval, approved_at, created_at,
    restored_at, package_sha256, repositories, accepted_at, acceptance_sha256, source_sha256} = record;
  return JSON.stringify({source_workspace, project, generation, run, deployment, group, approval, approved_at,
    created_at, restored_at, package_sha256, accepted_at, acceptance_sha256, source_sha256,
    repositories: repositories.map(({repo, base, commit, artifact_sha256, tree_sha256}) =>
      ({repo, base, commit, artifact_sha256, tree_sha256}))}, null, 2);
}

export function projectRecoveryCard(data, {esc, btn, link}) {
  const record = recoveryRecord(data);
  if (!record) return "";
  const project = data.projects[record.project];
  const later = project.baseline_generation > record.generation;
  const target = {project:project.id};
  const stamp = value => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString("zh-CN", {hour12:false}) : "暂无时间";
  const field = (title, value) => `<div><dt>${title}</dt><dd class="mono">${esc(value)}</dd></div>`;
  const rows = record.repositories.map(item => `<article>
    <h3>${esc(item.repo)}</h3><dl>
      ${field("原 Git 基线", item.base)}${field("恢复提交", item.commit)}
      ${field("制品 SHA-256", item.artifact_sha256)}${field("文件树 SHA-256", item.tree_sha256)}
    </dl></article>`).join("");
  const test = data.access?.approval?.[project.id]?.test ? "新交付发布到测试环境前需重新审批。" : "请先核对当前测试发布策略。";
  return `<section class="card recovery-card" aria-label="项目恢复回执" data-recovery>
    <header><div><p class="micro">项目恢复回执 · ${esc(project.id)}</p>
      <h2>${esc(project.name)}</h2></div><span class="badge success">原测试环境验收通过</span></header>
    <dl class="recovery-origin">
      ${field("来源空间", record.source_workspace)}
      ${field("原交付", record.run)}
      ${field("恢复基线", "第 " + record.generation + " 代 · " + record.repositories.length + " 个仓库")}
      ${field("恢复时间", stamp(record.restored_at))}
    </dl>
    <p>${later ? "项目基线已更新，此处保留恢复时的提交。" : ""}原授权、旧任务和发布审批未迁入。${test}</p>
    <div class="actions">
      ${!data.access?.employees?.length ? link("配置 AI 员工","employees","small") : ""}
      ${btn("重新授权","ui:manage_project_access",target,"small primary")}
      ${btn("新建需求","ui:create",target,"small")}
    </div>
    <details data-release-evidence="recovery">
      <summary>核对提交组与制品</summary>
      <div class="recovery-package">
        <dl>${field("恢复包 SHA-256", record.package_sha256)}</dl>
        ${btn("复制校验信息","ui:copy_recovery",{},"small")}
      </div>
      <dl class="recovery-facts">
        ${field("提交组", record.group)}${field("测试部署", record.deployment)}
        ${field("基线审批", record.approval)}${field("批准时间", stamp(record.approved_at))}
        ${field("验收时间", stamp(record.accepted_at))}${field("打包时间", stamp(record.created_at))}
      </dl>
      <dl class="recovery-checks">
        ${field("验收输出 SHA-256", record.acceptance_sha256)}${field("审批来源 SHA-256", record.source_sha256)}
      </dl>
      <div class="recovery-repos">${rows}</div>
    </details>
  </section>`;
}

export function recoverySettings(data, {esc, link}) {
  const record = recoveryRecord(data);
  if (!record) return "";
  const project = data.projects[record.project];
  const grants = data.access?.grants?.[project.id];
  const policy = data.access?.approval?.[project.id]?.test ? "测试发布需审批" : "测试发布无需审批";
  return `<section class="recovery-settings" aria-label="恢复项目授权">
    <div><h2>${esc(project.name)} · 恢复后授权</h2>
      <p>项目授权记录　成员 ${Object.keys(grants?.member ?? {}).length} · AI 员工 ${Object.keys(grants?.employee ?? {}).length} · ${policy}</p></div>
    <div class="actions">
      ${!data.access?.employees?.length ? link("配置 AI 员工","employees","small") : ""}
      ${link("查看恢复回执","projects","small")}
    </div>
  </section>`;
}

export function canExportRecovery(data, id) {
  const project = data.projects[id];
  return data.actor?.role === "owner" && project?.mode === "new" &&
    project.baseline_generation > 0 && !!data.test_environments?.[id]?.healthy;
}

export async function fetchRecoveryPackage(project, fetcher = fetch) {
  const response = await fetcher("/api/recovery/package", {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({project}),
    redirect:"error", cache:"no-store",
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw Object.assign(new Error(error?.error || "无法生成恢复包"), {status:response.status});
  }
  const sha256 = response.headers.get("X-Recovery-SHA256");
  if (!/^application\/zip(?:;|$)/i.test(response.headers.get("Content-Type")) || !/^[a-f0-9]{64}$/.test(sha256)) {
    throw new Error("恢复包类型或摘要无效，已停止下载。");
  }
  const content = await response.arrayBuffer();
  if (!content.byteLength || !globalThis.crypto?.subtle) throw new Error("无法校验恢复包，已停止下载。");
  const actual = new Uint8Array(await crypto.subtle.digest("SHA-256", content));
  if (Array.from(actual, n => n.toString(16).padStart(2, "0")).join("") !== sha256) {
    throw new Error("恢复包 SHA-256 不匹配，已停止下载。");
  }
  return {sha256, blob:new Blob([content], {type:"application/zip"})};
}

export function recoveryPrompt(project, {esc, btn}) {
  return `<div class="recovery-prompt"><h3>${esc(project.name)} · 第 ${esc(project.baseline_generation)} 代基线</h3>
    <p>恢复包包含私有源码和部署证据，请妥善保管。请将校验摘要单独保存在可信位置。</p>
    <p>只可恢复到新空间。旧任务、授权和发布审批不会迁入。</p></div>
    <div class="actions">${btn("校验并下载","ui:download_recovery",{project:project.id},"primary")}</div>`;
}
