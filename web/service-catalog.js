import {searchable} from "./navigation.js";

const kinds = {route:"提供接口", call:"调用接口", publish:"发布事件", subscribe:"订阅事件", table:"数据表"};
const reasons = {added:"新增场景", changed:"变更场景", removed:"移除场景", retest:"建议复验"};

export function mergeDependencies(current, suggested) {
  const rows = current.trimEnd().split("\n").filter(Boolean);
  return [...rows, ...suggested.filter(edge => !rows.some(line => line.trim() === edge))].join("\n");
}

function ownership(view, {esc}) {
  const {review, owner_hint:hint, can_review:edit} = view;
  const field = (key, title, tip, length) => `<label>${title}${edit ?
    `<input name="${key}" value="${esc(review?.[key])}" placeholder="${tip}" maxlength="${length}" required>` :
    `<span>${esc(review?.[key] || "待登记")}</span>`}</label>`;
  return `<div class="sc-profile">
    ${field("owner", "服务负责人", "负责人或负责团队", 80)}
    ${field("environment", "部署环境", "填写环境名称", 100)}
    ${field("data_scope", "数据范围", "例如订单行、库存流水", 300)}</div>
    ${hint ? `<div class="sc-hint">负责人线索 <b>${esc(hint.value)}</b> · ${esc(hint.path)} 第 ${hint.line} 行
      ${edit ? `<button type="button" class="btn small" data-owner-hint="${esc(hint.value)}">填入负责人</button>` : ""}</div>` : ""}`;
}

function facts(view, {esc, empty}) {
  const selected = new Set(view.review?.facts.map(row => row.id));
  const rows = view.candidates.map(row => {
    const checked = selected.has(row.id);
    const tag = view.can_review ? "label" : "div";
    return `<${tag} class="sc-fact" data-list-row>
      ${view.can_review ? `<input type="checkbox" name="selected" value="${esc(row.id)}"${checked?" checked":""}>` : ""}
      <span class="sc-kind sc-${row.kind}">${kinds[row.kind]}</span><span class="sc-source">
        <strong>${esc(row.value)}</strong><small>${esc(row.path)} · 第 ${row.line} 行</small></span>
      <small>${checked ? "已核实" : "待核实"}</small></${tag}>`;
  }).join("");
  return rows ? searchable("catalog-query","搜索接口、事件、数据表或文件",`<div class="sc-rows">${rows}</div>`) :
    empty("本次扫描未发现支持的静态声明。可先登记负责人、环境和数据范围。");
}

function relationships(links, {esc}) {
  return `<section class="sc-links"><h3>跨仓依赖线索 <small>${links.length}</small></h3>
    ${links.length ? links.map(link => `<div class="sc-edge">
      <strong>${esc(link.upstream)}</strong> <span>→</span> <strong>${esc(link.downstream)}</strong>
      <code>${esc(link.value)}</code></div>`).join("") : ""}
    <p class="micro">已核实的接口或事件匹配到唯一提供方后，按上游到下游展示。保存设计前仍需核对。</p></section>`;
}

export function catalogPanel(view, saved, ui) {
  const {esc, btn, time} = ui;
  const {project, repo, review, revision, proof} = view;
  const fields = {project, repo, proof, expected_revision:revision};
  const tabs = view.repos.map(name => `<button type="button" data-action="preview_service_catalog"
    data-payload="${esc(JSON.stringify({project,repo:name}))}"${name===repo?' aria-current="true"':''}>
    <i class="${view.reviewed.includes(name) ? "done" : ""}"></i>${esc(name)}</button>`).join("");
  const changed = review && review.proof !== proof;
  return `<div class="sc-catalog">
    <div class="sc-title"><strong>${esc(view.name)}</strong><span>已核对 ${view.reviewed.length} / ${view.repos.length} 个服务</span></div>
    <nav aria-label="项目仓库" class="sc-tabs">${tabs}</nav>
    <div data-catalog-error role="alert" hidden><p></p>${btn("重新读取", "preview_service_catalog",{project,repo},"small")}</div>
    ${saved ? '<p role="status" class="sc-ok">已保存核对结果。新核对的需求版本可以引用这些证据。</p>' : ""}
    ${view.gap ? `<p class="sc-warn">${esc(view.gap)}</p>` : `
    <div class="sc-meta"><b>${esc(view.branch)}</b> <code>${esc(view.baseline)}</code>
      <small>读取 ${view.files} 个文件</small></div>
    ${view.limited || changed ? `<p class="sc-warn">${changed ? "发现结果已变化，请重新核实。 " : ""}
       ${view.limited ? "扫描范围有限，部分文件或长行未纳入。":""}</p>` : ""}
    <form class="form" data-form="service-catalog" data-payload="${esc(JSON.stringify(fields))}">
      ${ownership(view,ui)}
      <div class="sc-title"><h3>服务证据 <small>${view.candidates.length}</small></h3>
        ${view.can_review ? '<span>只勾选已核实的条目</span>' : '<span>仅空间负责人可核实</span>'}</div>
      ${facts(view,ui)}
      ${relationships(view.links,ui)}
      <details class="details"><summary>查看发现范围和限制</summary>
        <p>只读接入提交中的 Python、Go、Java、Kotlin、JavaScript、TypeScript 与 SQL 静态声明。包括 Go 标准库、Gin 和 Spring 的常见单行映射，以及客户端、消息主题和建表语句。动态拼接、路由分组、自定义框架和多行注解需人工核查。</p>
        <p>每仓最多选取 300 个文件、4 MB，单文件不超过 192 KB，最多展示 80 条。跳过符号链接和部分测试、构建及依赖目录。环境名称仅作登记。</p></details>
      <footer class="sc-footer">
        <small>${review ? `第 ${revision} 版 · ${esc(review.reviewer)} · ${esc(time(review.at))}` : "尚未核对"} </small>
        ${view.can_review ? `<button type="submit" class="btn primary">保存服务核对</button>` : ""}
      </footer>
    </form>`}
  </div>`;
}

export function serviceReferences(rows, {esc}) {
  if (!rows?.length) return "";
  return `<div class="sc-refs"><strong>原文匹配的服务证据</strong>${rows.map(row => `<div>
    <span class="sc-kind sc-${row.kind}">${kinds[row.kind]}</span> <b>${esc(row.value)}</b> · ${esc(row.repo)} · ${esc(row.owner)}
    <small>${esc(row.path)} 第 ${row.line} 行 · <code>${esc(row.baseline)}</code></small></div>`).join("")}</div>`;
}

export function scenarioTrace(impact, {esc}) {
  if (!impact?.scenarios?.length) return "";
  const list = impact.scenarios.map(row => `<div class="sc-trace" data-list-row>
      <span class="sc-kind">v${row.version} · ${reasons[row.reason]}</span>
      <b>${esc(row.text)}</b><small>原文第 ${row.line} 行</small>
      ${row.targets.map(t => `<p>${esc(t.path.join(" → "))} · ${t.pull ?
        `<a href="https://github.com/${esc(t.repository)}/pull/${t.pull}" target="_blank" rel="noopener noreferrer">${esc(t.repository)} #${t.pull}</a> <code>${esc(t.commit.slice(0,12))}</code>` :
        "无匹配 PR"}</p>`).join("")}</div>`).join("");
  return `<details class="details"><summary>场景与 PR 追溯 · ${impact.scenarios.length} 条版本记录</summary>
    <p class="micro">按核对条款和两版设计的仓库依赖列出复验建议。仅关联与批准设计和固定提交组一致的 PR。</p>
    ${searchable("impact-query","搜索场景、仓库或 PR",list)}</details>`;
}
