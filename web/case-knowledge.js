const baselineScope = "repository_baseline";
const environments = [
  ["workspace", "工作空间记录"],
  [baselineScope, "接入基线"],
  ["local_verified", "本地已验证环境"],
  ["test_verified", "当前已验收测试环境"],
  ["preproduction_verified", "当前已验收预发布环境"],
];
const stages = {promotion: "营销侧验证", integration: "三仓联调", release: "本地发布复验",
  engineering: "研发", testing: "测试", repository: "仓库测试"};
const changeLabels = {added: "新增", removed: "删除"};

export function knowledgeScope(data, scope = {}) {
  const project = scope.project || Object.keys(data.projects)[0] || "";
  const environment = scope.environment || "workspace";
  const baseline = environment === baselineScope;
  return {project, environment, q: scope.q || "", repo: baseline ? scope.repo || "" : "",
    version: baseline ? "" : scope.version || "", requirement: baseline ? "" : scope.requirement || "",
    compare_version: baseline ? "" : scope.compare_version || ""};
}

export function knowledgeQueryString(scope) {
  return new URLSearchParams(["project", "version", "environment", "q", "requirement", "compare_version", "repo"]
    .map((key) => [key, scope[key] ?? ""]).filter(([, value]) => value !== "")).toString();
}

function searchForm(data, scope, esc) {
  const option = (value, label, selected) =>
    `<option value="${esc(value)}"${String(value) === String(selected) ? " selected" : ""}>${esc(label)}</option>`;
  const projects = Object.values(data.projects);
  const baseline = scope.environment === baselineScope;
  const repositories = data.projects[scope.project]?.repos ?? [];
  const requirements = Object.values(data.requirements).filter((req) => req.project === scope.project && req.active);
  const versions = [...new Set(requirements.filter((req) => !scope.requirement || req.id === scope.requirement)
    .flatMap((req) => req.revisions.filter((rev) => rev.status === "confirmed").map((rev) => rev.number)))].sort((a, b) => b - a);
  return `<form class="form" data-form="knowledge">
    <div class="form template-selectors">
      <label>业务项目<select name="project" data-knowledge-scope required>${projects.map((p) =>
        option(p.id, `${p.name} · ${p.id}`, scope.project)).join("")}</select></label>
      ${baseline ? `<label>仓库<select name="repo" data-knowledge-scope>${option("", "全部授权仓库", scope.repo)}${repositories.map((repo) =>
        option(repo.name, repo.name, scope.repo)).join("")}</select></label>` : `
      <label>需求<select name="requirement" data-knowledge-scope>${option("", "项目内全部需求", scope.requirement)}${requirements.map((req) =>
        option(req.id, `${req.title} · ${req.id}`, scope.requirement)).join("")}</select></label>
      <label>需求版本<select name="version">${option("", "全部已确认版本", scope.version)}${versions.map((v) =>
        option(v, `v${v}`, scope.version)).join("")}</select></label>`}
      <label>证据环境<select name="environment" data-knowledge-environment>${environments.map(([value, label]) =>
        option(value, label, scope.environment)).join("")}</select></label>
      ${scope.requirement && scope.environment === "workspace" && versions.length > 1 ? `
        <label>对比基准版本<select name="compare_version">${option("", "不比较", scope.compare_version)}${versions.map((v) =>
          option(v, `v${v}`, scope.compare_version)).join("")}</select></label>` : ""}
    </div>
    <label>搜索业务或代码<input name="q" maxlength="200" value="${esc(scope.q)}" placeholder="${baseline ? "输入文件名、代码符号或关键词" : "例如：过期券、首次受理或 AC-03"}"></label>
    <div class="actions"><button class="btn primary" type="submit">搜索</button></div>
  </form>`;
}

function sourceCard(result, {card, esc, empty}) {
  return card("已确认业务规则", result.rules.length ? result.rules.map((row) => `
    <article class="rail-item" id="${esc(row.anchor)}" tabindex="-1">
      <h3>${esc(row.requirement_title)} · ${esc(row.title)}</h3>
      <p class="body-text">${esc(row.body)}</p>
      <p class="micro">${esc(row.requirement)} · v${esc(row.version)} · ${esc(row.filename)} · 第 ${esc(row.from_line)}–${esc(row.to_line)} 行</p>
      <p><a href="${esc(row.source_href)}">打开需求原文</a></p>
    </article>`).join("") : empty("当前范围内没有匹配的已确认规则。"));
}

function codeCard(result, {card, esc, pre, empty}) {
  const baseline = result.scope.environment === baselineScope;
  const commits = result.commits.map((row) => `<article class="rail-item" id="${esc(row.anchor)}" tabindex="-1">
    <h3>${esc(row.repo)} · ${esc(row.review)}</h3>
    <p class="mono">${baseline ? esc(row.branch) : `v${esc(row.version)}`} · ${esc(row.commit)}</p>
    ${row.base ? `<p class="micro mono">基线 · ${esc(row.base)}</p>` : ""}
    <p><a href="${esc(baseline ? row.project_href : row.delivery_href)}">${baseline ? "打开业务基线" : "打开交付版本"}</a></p>
  </article>`).join("");
  const lines = result.code.map((row) => `<article class="rail-item" id="${esc(row.anchor)}" tabindex="-1">
    <p class="mono">${esc(row.repo)} · ${esc(row.commit)} · ${esc(row.path)}:${esc(row.line)}${row.change ? ` · ${esc(changeLabels[row.change])}` : ""}</p>
    ${pre(row.content)}
  </article>`).join("");
  const hint = baseline && commits && !lines ? empty(result.scope.q ? "基线中暂无匹配的文本行。" : "输入关键词检索接入时的源文件。") : "";
  return card(baseline ? "接入代码" : "Git 证据", commits + lines + hint || empty("当前范围内没有可引用的固定 Git 提交。"));
}

function acceptanceCard(result, {card, esc, pre, badge, empty}) {
  const rows = result.acceptance.map((row) => `<article class="rail-item" id="${esc(row.anchor)}" tabindex="-1">
    <div class="actions"><h3>${esc(row.id)} · ${esc(stages[row.stage])}</h3>${badge(row.passed ? "verified" : "failed")}</div>
    <p>${esc(row.title)}</p>
    ${pre(`预期 ${JSON.stringify(row.expected)}\n实际 ${JSON.stringify(row.observed)}`)}
    ${Object.entries(row.commits).map(([repo, commit]) => `<p class="mono">${esc(repo)} · ${esc(commit)}</p>`).join("")}
    <p><a href="${esc(row.delivery_href)}">打开验收所在交付</a></p>
  </article>`).join("");
  const sample = result.scope.requirement === "REQ-042" || (result.acceptance.length && result.acceptance.every((row) => row.id === "AC-03"));
  return card(sample ? "AC-03 验收证据" : "验收证据", rows || empty("当前范围内暂无匹配的验收回执。"));
}

function releaseCard(release, {card, esc, badge, empty}) {
  if (!release) return card("本地发布证据", empty("当前范围内暂无完成验证的本地发布。"));
  return card("本地发布证据", `<article id="${esc(release.anchor)}" tabindex="-1">
    <p>需求 v${esc(release.version)} · ${esc(release.environment || release.label)}${release.flag_open ? " · 功能开关已开启" : " · 部署验收通过"}</p>
    <p class="micro">${esc([release.id, release.verified_at].filter(Boolean).join(" · "))}</p>
    ${release.group ? `<p class="micro mono">${esc(release.group)}</p>` : ""}
    <p><a href="${esc(release.delivery_href)}">打开发布记录</a></p>
  </article>${release.artifacts.map((row) => `<article class="rail-item">
    <h3>${esc(row.repo)} · ${esc(row.path)}</h3>
    <p class="mono">${esc(row.commit)}</p>
    <p class="mono">SHA-256 ${esc(row.sha256)}</p>
  </article>`).join("")}`, badge("发布已验证"));
}

function sequenceCard(diagram, {card, esc}) {
  if (!diagram) return "";
  const steps = diagram.steps.map((step, index) => `<li>
    <small>第 ${index + 1} 步</small><h3>${esc(step.title)}</h3><p>${esc(step.detail)}</p>
    <p>${step.refs.map((ref) => `<a href="#${esc(ref.anchor)}" data-knowledge-anchor="${esc(ref.anchor)}">${esc(ref.label)}</a>`).join(" · ")}</p>
  </li>`).join("");
  return card(diagram.title, `<figure><ol class="timeline">${steps}</ol><figcaption class="micro">${esc(diagram.note)}</figcaption></figure>`);
}

function comparisonCard(comparison, {card, esc, pre}) {
  if (!comparison) return "";
  const repos = comparison.repositories.map((item) => `<article class="rail-item">
    <h3>${esc(item.repo)}</h3><p class="mono">${esc(item.from_commit)} → ${esc(item.to_commit)}</p>
    <p><a href="${esc(item.from_href)}">打开基准交付</a> · <a href="${esc(item.to_href)}">打开对照交付</a></p>
    ${item.lines.length ? pre(item.lines.map((row) =>
      `${changeLabels[row.change]} ${row.path}:${row.line} ${row.content}`).join("\n")) : "<p>无可显示的文本变更。</p>"}
  </article>`).join("");
  return card(`需求版本对照 v${comparison.from_version} → v${comparison.to_version}`,
    (comparison.rules_diff.length ? pre(comparison.rules_diff.join("\n")) : "<p>需求原文相同。</p>") +
    repos + comparison.gaps.map((gap) => `<p>${esc(gap)}</p>`).join(""));
}

export function caseKnowledge(data, result, ui) {
  const {heading, card, empty, esc, pending, error} = ui;
  const scope = knowledgeScope(data, ui.scope ?? result?.scope);
  const download = !pending && !error && result
    ? `<a class="btn" href="/api/knowledge/export?${esc(knowledgeQueryString(result.scope))}" download>下载图文（HTML）</a>` : "";
  const title = heading("业务知识", "按项目、需求版本和环境检索规则、Git 提交与验收回执。", download);
  if (!scope.project) return title + card("业务与代码检索", empty("当前工作空间暂无可检索项目。"));
  const picker = card("业务与代码检索", searchForm(data, scope, esc));
  if (pending || error || !result) {
    const status = pending ? "正在核对当前范围的证据…" : (error?.message ?? error);
    return title + `<div class="stack">${picker}${status ? `<div role="status">${empty(status)}</div>` : ""}</div>`;
  }
  const gaps = result.gaps.length ? card("待补证据", result.gaps.map((gap) => `<p class="lead">${esc(gap)}</p>`).join("")) : "";
  if (scope.environment === baselineScope) {
    return title + `<div class="stack">${picker}
      <p class="lead">${esc(result.project_name)} · ${esc(result.environment_label)}${scope.repo ? ` · ${esc(scope.repo)}` : ""}</p>
      <div class="grid-two"><div>${codeCard(result, ui)}</div><div class="stack">${sequenceCard(result.diagram, ui)}${gaps}</div></div></div>`;
  }
  return title + `<div class="stack">${picker}
    <p class="lead">${esc(result.project_name)} · ${esc(result.scope.project)} · ${result.scope.version ? `需求 v${esc(result.scope.version)}` : "全部已确认版本"} · ${esc(result.environment_label)}</p>
    ${comparisonCard(result.comparison, ui)}
    <div class="grid-two"><div class="stack">${sourceCard(result, ui)}${codeCard(result, ui)}</div>
      <div class="stack">${sequenceCard(result.diagram, ui)}${acceptanceCard(result, ui)}${releaseCard(result.release, ui)}${gaps}</div>
    </div></div>`;
}

if (typeof document !== "undefined") {
  document.addEventListener("click", (event) => {
    const link = event.target.closest?.("[data-knowledge-anchor]");
    if (!link) return;
    const target = document.getElementById(link.dataset.knowledgeAnchor);
    if (target) {
      event.preventDefault();
      target.focus();
    }
  });
}
