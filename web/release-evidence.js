import {searchable} from "./navigation.js";

export function reuseOption(run, {esc, prior}) {
  const plan = run.release_evidence?.iteration;
  if (run.workflow || !plan?.previous_release) return "";
  const eligible = plan.repositories.filter(row => row.action === "reuse");
  if (!eligible.length) return "";
  return `<fieldset class="re-opt-in">
    <legend>版本迁移</legend>
    <label class="checkbox"><input type="checkbox" name="reuse_previous" aria-describedby="reuse-explanation">
      沿用 v${esc(plan.version)} 已验收的提交和制品</label>
    <ul>${eligible.map(row => `<li>${esc(row.repo)} · <code>${esc(row.previous_commit.slice(0,12))}</code></li>`).join("")}</ul>
    <p class="micro" id="reuse-explanation">这些仓库跳过模型改码，重新执行检查、联调和部署验收。请重新核对文件授权。${prior?.remote_pr
      ? "需同时勾选下方的远程 PR，使用原 CI 配置。" : "上版未创建远程 PR，复用时请保留原设置。"}</p>
    ${prior?.repositories?.length ? '<button type="button" data-fill-prior-paths class="btn small">填入上版文件清单</button>' : ""}
  </fieldset>`;
}

export function bindReuseOption(form, prior) {
  const {reuse_previous: reuse, publish_pull_requests: publish, source_paths: paths} = form.elements;
  if (!reuse || !prior) return;
  const check = () => {
    const conflict = reuse.checked && Boolean(publish?.checked) !== Boolean(prior.remote_pr);
    reuse.setCustomValidity(conflict ? (prior.remote_pr
      ? "复用时请同时授权推送候选分支并创建远程 PR。" : "复用时请取消远程 PR，或取消复用后按新范围启动。") : "");
  };
  reuse.addEventListener("change", check);
  publish?.addEventListener("change", check);
  form.querySelector("[data-fill-prior-paths]")?.addEventListener("click", () => {
    const existing = paths.value.split("\n").map(s => s.trim()).filter(Boolean);
    const previous = prior.repositories.flatMap(r => r.paths.map(p => `${r.repo}:${p}`));
    paths.value = [...new Set([...existing, ...previous])].join("\n");
    paths.focus();
  });
}

const stages = {review:"研发", test:"测试", deployment:"部署"};
const kinds = {route:"接口", call:"调用", publish:"发布事件", subscribe:"订阅事件", table:"数据表"};
const deployments = {
  queued:["排队中","info"], installing:["安装中","info"], accepting:["验收中","info"],
  passed:["部署通过","success"], failed:["部署失败","danger"], rolling_back:["回滚中","warning"],
  rolled_back:["已回滚","warning"], rollback_failed:["回滚失败","danger"]
};

function tag(text, tone="") {
  return `<span class="badge ${tone}">${text}</span>`;
}

function verdict(value, success="通过", failed="失败") {
  if (value === true) return tag(success,"success");
  if (value === false) return tag(failed,"danger");
  return tag("待回执");
}

function stamp(at, {time, esc}) {
  return at && Number.isFinite(Date.parse(at)) ? `<small>${esc(time(at))}</small>` : "";
}

function github(url, label) {
  return `<a href="https://github.com/${url}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`;
}

const positive = n => Number.isSafeInteger(n) && n > 0;
function hasPR(row) {
  return positive(row.pull) && typeof row.repository === "string" &&
    /^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/.test(row.repository);
}

function stageChecks(row, stage) {
  return (row.ci ?? []).filter(c => c.stage === stage);
}

function verifiedStatus(row, status) {
  return hasPR(row) && /^[a-f0-9]{40}(?:[a-f0-9]{24})?$/.test(row.commit) &&
    status?.sha === row.commit && status.state === "success" && positive(status.id) &&
    positive(status.creator_id) && typeof status.context === "string" && status.context.trim().length > 0;
}

function hasDualCI(row) {
  if (!hasPR(row) || !row.commit) return false;
  return ["review","test"].every(stage => {
    const records = stageChecks(row, stage);
    return records.length > 0 && records.every(c => c.status ? verifiedStatus(row,c.status) : c.conclusion === "success" &&
      positive(c.workflow_id) && positive(c.id) && positive(c.run_attempt));
  });
}

function ciStage(row, stage, {esc}) {
  const checks = stageChecks(row, stage).map(c => {
    if (c.status) {
      const valid = verifiedStatus(row,c.status);
      const link = valid ? github(`${row.repository}/commit/${row.commit}`,`状态 #${c.status.id}`) : "";
      return `<div>${verdict(valid ? true : null)} ${link}<small>独立 CI · ${esc(c.status.context)}</small></div>`;
    }
    const verified = hasPR(row) && positive(c.id) && positive(c.run_attempt) && positive(c.workflow_id);
    const passed = c.conclusion === "success" ? (verified ? true : null) : c.conclusion ? false : null;
    const link = verified ? github(`${row.repository}/actions/runs/${c.id}/attempts/${c.run_attempt}`,
      `#${c.id} · 第 ${c.run_attempt} 次`) : "";
    return `<div>${verdict(passed)} ${link}<small>工作流 ${esc(c.workflow_id ?? "未记录")}</small></div>`;
  });
  return `<div class="re-ci"><small>${stages[stage]}核对</small>${checks.join("") || verdict(null)}</div>`;
}

function repository(row, ui) {
  const pr = hasPR(row) ? github(`${row.repository}/pull/${row.pull}`,`${row.repository} #${row.pull}`) : "无匹配 PR";
  return `<div class="re-repo">
    <div><b>${ui.esc(row.repo)}</b> · ${pr}<code>${ui.esc(row.commit ?? "提交待登记")}</code></div>
    ${ciStage(row,"review",ui)}${ciStage(row,"test",ui)}
  </div>`;
}

function migration(run, ui) {
  const {esc} = ui;
  const plan = run.release_evidence.iteration;
  if (!plan || !positive(plan.version) || plan.version >= run.version || !run.requirement ||
      plan.previous_run !== `${run.requirement.toLowerCase()}-v${plan.version}`) return "";
  const {previous_run,previous_release,previous_group,version,repositories=[]} = plan;
  const candidates = new Map((run.release_evidence.repositories ?? []).map(r=>[r.repo,r.commit]));
  const rows = repositories.map(row=>({...row, installed:row.action==="reuse" &&
    !!previous_release && row.reused_from===previous_release && /^[a-f0-9]{64}$/.test(row.sha256) &&
    /^[a-f0-9]{40}(?:[a-f0-9]{24})?$/.test(row.commit) && row.commit===row.previous_commit &&
    candidates.get(row.repo)===row.commit}));
  const planned = rows.filter(r=>r.action==="reuse").length;
  const installed = rows.filter(r=>r.installed).length;
  const meta = planned ? `计划复用 ${planned} 仓 · 实际复用 ${installed} 仓` : `${rows.length} 个仓库`;
  const body = `<div class="re-iteration">
    <div class="re-origin"><b>v${version} → v${esc(run.version)}</b>
      ${plan.status==="superseded" ? tag("旧版已被替代") : ""}
      <a href="#delivery/${encodeURIComponent(previous_run)}/section/acceptance">查看 v${version} 验收回执 →</a>
    </div>
    <small>上版提交组 · <code>${esc(previous_group || "未登记")}</code></small>
    <small>上版部署 · <code>${esc(previous_release || "无部署回执")}</code></small>
    <p>复用制品仍需研发和测试按本轮提交组重新核对。</p>
  </div>${filterable(rows,migrationRow,{...ui,key:run.key},"release-repos","搜索仓库、提交或变更原因","暂无迁移明细。")}`;
  return section(esc(run.key),"Δ","版本迁移",meta,body,true);
}

function migrationRow(row,{esc,key}) {
  const action = row.installed ? tag("已复用制品","success")
    : row.reused_from || row.sha256 ? tag("复用待核实","warning")
    : row.action==="reuse" ? tag("计划复用","info")
    : row.action==="change" ? tag("变更","info") : row.action==="retest" ? tag("复验") : tag("待核对");
  const short = value=>esc(String(value).slice(0,12));
  return `<div class="re-migration" data-list-row>
    <div><b>${esc(row.repo)}</b>${action}</div>
    <small>${esc(row.reason)}</small>
    <details class="re-proof" data-release-evidence="${esc(key)}-proof-${esc(row.repo)}">
      <summary><span class="mono">${row.previous_commit ? short(row.previous_commit) : "无上版提交"} →
        ${row.commit ? short(row.commit) : "待提交"}</span> · ${row.installed ? "核对制品" : "核对提交"}</summary>
      <small>上版提交 · <code>${esc(row.previous_commit || "未登记")}</code></small>
      <small>本轮提交 · <code>${esc(row.commit || "待提交")}</code></small>
      ${row.installed ? `<small>来源部署 · <code>${esc(row.reused_from)}</code></small>
        <small>归档 SHA-256 · <code>${esc(row.sha256)}</code></small>` : ""}
    </details>
  </div>`;
}

function fieldStatus(schema) {
  if (schema.passed===false || schema.issues?.length) return false;
  if (schema.passed===true && Number.isSafeInteger(schema.checked) && schema.checked>=0 &&
      Array.isArray(schema.issues)) return true;
  return null;
}

function contractStatus(row) {
  if (!row.schema || row.passed===false) return row.passed;
  const fields = fieldStatus(row.schema);
  return fields === true ? row.passed : fields;
}

function schemaResult(schema,esc) {
  if (!schema) return '<small>仅核对静态声明，未验证字段兼容性。</small>';
  const passed = fieldStatus(schema);
  const issues = Array.isArray(schema.issues) ? schema.issues : [];
  const count = Number.isSafeInteger(schema.checked) && schema.checked>=0 ? ` · 核对 ${schema.checked} 个字段` : "";
  return `<div class="re-schema${passed===false ? " re-schema-error" : ""}">
    ${verdict(passed,"字段兼容","字段不兼容")}<span>${esc(schema.path)}${count}</span>
    ${issues.length ? `<ul>${issues.map(problem=>`<li>${esc(problem)}</li>`).join("")}</ul>` : ""}
  </div>`;
}

function contract(row, {esc}) {
  const reason = row.schema?.issues?.includes(row.reason) ? "" : row.reason;
  return `<div class="re-item" data-list-row>
    <div><b>${esc(kinds[row.kind] ?? "契约")} · ${esc(row.value)}</b>${verdict(contractStatus(row))}</div>
    <small>${esc(row.repo)} · ${esc(row.path)}${positive(row.line) ? ` · 第 ${row.line} 行` : ""}</small>
    ${reason ? `<p>${esc(reason)}</p>` : ""}
    ${schemaResult(row.schema,esc)}
  </div>`;
}

function scenario(row, {esc}) {
  return `<div class="re-scenario" data-list-row>
    <div><b>${esc(row.id)}</b> ${esc(row.title)}</div>
    ${Object.entries(stages).map(([key,label]) => `<span><small>${label}</small>${verdict(row[key])}</span>`).join("")}
  </div>`;
}

function deployment(row, group, ui) {
  const {esc} = ui;
  const rollback = row.rollback;
  const state = Object.hasOwn(deployments, row.status) ? deployments[row.status] : ["状态待核实"];
  const target = rollback?.group || rollback?.target;
  return `<div class="re-item">
    <div><b>${esc(row.id)}</b>${tag(...state)}${stamp(row.at,ui)}</div>
    <small>${row.group && row.group === group ? "本提交组" : "部署提交组"} · ${esc(row.group ?? "未记录")}</small>
    ${row.scenarios?.length ? `<div>${row.scenarios.map(s=>`<span>${esc(s.id)} ${verdict(s.passed)}</span>`).join("")}</div>` : ""}
    ${rollback ? `<div class="re-recovery">${verdict(rollback.passed,"恢复验证通过","恢复失败")}
      <span>${rollback.passed === true ? "已恢复至" : "恢复目标"} ${esc(rollback.target ?? (target ? "" : "初始状态"))}</span>
      ${rollback.group ? `<code>${esc(rollback.group)}</code>` : ""}</div>` : ""}
  </div>`;
}

function history(row, ui) {
  return `<div class="re-item">
    <div><b>第 ${ui.esc(row.round ?? "—")} 轮 · ${ui.esc(stages[row.stage] ?? "岗位")}核对</b>
      ${verdict(row.passed)}${stamp(row.at,ui)}</div>
    <small>${ui.esc(row.group ?? "提交组未记录")}</small>
    ${row.error ? `<p>${ui.esc(row.error)}</p>` : ""}
  </div>`;
}

function section(id, index, label, meta, content, open=false) {
  return `<details class="re-section" data-release-evidence="${id}-${index}"${open ? " open" : ""}>
    <summary><i aria-hidden="true">${index}</i><b>${label}</b><span>${meta}</span></summary>
    <div class="re-body">${content}</div>
  </details>`;
}

function filterable(rows, render, ui, id, label, empty) {
  if (!rows.length) return `<p class="micro">${empty}</p>`;
  const body = rows.map(row => render(row,ui)).join("");
  return rows.length > 4 ? searchable(id,label,body) : body;
}

export function releaseVerdict(run, fallback) {
  const evidence = run.release_evidence;
  if (!evidence || run.status !== "tracked_verified") return fallback(run.status);
  const current = evidence.releases?.find(row => row.group === evidence.group);
  if (current && Object.hasOwn(deployments, current.status)) {
    return tag(current.status === "passed" ? "测试部署通过" : deployments[current.status][0], deployments[current.status][1]);
  }
  return evidence.passed === true ? tag("联调通过 · 待部署","info") : tag("待核对");
}

function recoveryNote(release, esc, route) {
  if (!release || !["rolled_back","rollback_failed","rolling_back","failed"].includes(release.status)) return "";
  const failed = (release.scenarios ?? []).filter(s => s.passed === false).map(s => esc(s.id));
  const recovered = release.status === "rolled_back" && release.rollback?.passed === true;
  const summary = recovered ? "部署未通过，已恢复上一组" : deployments[release.status][0];
  const detail = recovered ? "恢复后已重新验收，当前运行上一组提交。" : "请在部署记录中核对失败原因和环境状态。";
  return `<div class="re-notice"><div><b>${summary}</b>
    <span>${failed.length ? failed.join("、")+" 未通过。 " : ""}${detail}</span></div>
    <a href="${route}release">查看部署详情 →</a></div>`;
}

export function releaseEvidenceCard(run, ui) {
  const evidence = run.release_evidence;
  if (!evidence) return "";
  const {esc,card} = ui;
  const {group, repositories=[], contracts=[], scenarios=[], releases=[], history:records=[]} = evidence;
  const id = esc(run.key);
  const route = "#delivery/" + encodeURIComponent(run.key) + "/section/";
  const coverage = repositories.length ? `PR ${repositories.filter(hasPR).length}/${repositories.length} · 双岗 CI ${repositories.filter(hasDualCI).length}/${repositories.length}` : "待登记";
  const checked = scenarios.filter(s => s.review === true && s.test === true).length;
  const verified = contracts.filter(c => contractStatus(c) === true).length;
  const failed = contracts.filter(c => contractStatus(c) === false).length;
  const fields = contracts.filter(c => c.schema).length;
  const contractSummary = contracts.length ? [
    `${verified}/${contracts.length} 通过`,
    fields ? `字段检查 ${fields} 项` : "仅静态声明",
    failed ? `${failed} 项失败` : ""
  ].filter(Boolean).join(" · ") : "待核对";
  const latest = releases.find(r=>r.group===group);
  const current = `<div class="re-current"><b>本轮候选提交组</b><code>${esc(group || "等待提交组")}</code></div>`;
  const body = `<div class="release-evidence">
    ${recoveryNote(latest,esc,route)}
    ${current}${evidence.error ? `<p class="re-error">${esc(evidence.error)}</p>` : ""}
    ${migration(run,ui)}
    ${section(id,"01","提交与 PR / CI", coverage,
      repositories.map(row=>repository(row,ui)).join("") || '<p class="micro">未收到同组仓库回执。</p>', true)}
    ${section(id,"02","接口契约",contractSummary,
      filterable(contracts,contract,ui,"release-contracts","搜索仓库、接口或事件","尚无契约检查回执。"), failed > 0)}
    ${section(id,"03","验收场景", scenarios.length ? `双岗通过 ${checked}/${scenarios.length}` : "待核对",
      filterable(scenarios,scenario,ui,"release-scenarios","搜索场景编号或标题","尚无场景回执。"), scenarios.length > 0)}
    ${releases.length ? section(id,"04","发布与回滚",`${releases.length} 次部署`,
      releases.map(row=>deployment(row,group,ui)).join(""),true) : ""}
    ${records.length ? section(id,"↺","历史核对",`${records.length} 条回执`, records.map(row=>history(row,ui)).join("")) : ""}
    <div class="re-actions">
      <a href="${route}workflow">查看执行与联调 →</a>
      <a href="${route}release">查看部署与基线 →</a>
    </div>
  </div>`;
  const passed = failed || evidence.passed===false ? false : verified===contracts.length ? evidence.passed : null;
  const outcome = latest && Object.hasOwn(deployments,latest.status)
    ? tag(...deployments[latest.status]) : verdict(passed,"交付前核对通过","交付前核对失败");
  return card("跨仓验收", body, outcome,
    `需求 v${esc(run.version)} · 按提交组追溯双岗核对和部署回执`);
}
