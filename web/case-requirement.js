const encoded = encodeURIComponent;

function base(req, rev) {
  return `requirements/${encoded(req.id)}/${rev.number}`;
}

export function requirementSource(req, rev, ui, line) {
  return ui.card("需求原文",
    `<p class="micro">${ui.esc(rev.filename || "在线录入")} · ${ui.esc(req.id)} · v${rev.number}</p>
    <ol class="source-lines">${rev.source.split("\n").map((item, index) => `<li${index + 1 === line ? ' class="source-highlight"' : ""}><code>${ui.esc(item)}</code></li>`).join("")}</ol>`);
}

export function requirementImpact(data, req, rev, run, ui) {
  const path = base(req, rev);
  const previous = data.runs["req-042-v1"];
  return ui.table(["任务与服务", "评审证据", "处理方式", "关联验收"], data.case_catalog.tasks.map((task) => {
    const current = run?.tasks.find((item) => item.id === task.id);
    const initial = previous?.tasks.find((item) => item.id === task.id);
    const record = current?.change ?? (task.id !== "T-03" ? initial?.change : null);
    return [
      `<strong>${ui.esc(task.id)} · ${ui.esc(task.title)}</strong><small>${ui.esc(task.repo || "三个仓库")}</small>`,
      record ? (run && current?.change ? `<a href="#task/${encoded(run.key)}/${task.id}/AC-03">${ui.esc(record.review)}</a>` : `<strong>${ui.esc(record.review)}</strong>`)
        + `<small class="mono">${ui.esc(record.commit.slice(0, 12))}</small>` : ui.esc(task.id === "T-03" ? "计划登记 PR-103" : "待形成证据"),
      ui.esc((current?.reused ? "已复用。 " :
        current?.change && task.id !== "T-03" ? "本轮新建提交。 " : "") + task.reason),
      task.cases.map((id) => `<a href="#${path}/scenarios/${id}">${id}</a>`).join("、"),
    ];
  }));
}

function scenarioPage(data, req, rev, run, focus, preview, ui) {
  const path = base(req, rev);
  const scenarios = data.case_catalog.scenarios;
  const selector = `<nav class="segmented" aria-label="验收场景">${scenarios.map((item) =>
    `<a href="#${path}/scenarios/${item.id}" class="btn small ${item.id === focus ? "chosen" : ""}"${item.id === focus ? ' aria-current="page"' : ""}>${item.id}</a>`).join("")}</nav>`;
  const scenario = scenarios.find((item) => item.id === focus);
  if (!scenario) {
    return ui.card("验收场景", selector + ui.table(["场景", "触发条件", "联调结果"], scenarios.map((item) => [
      `<a href="#${path}/scenarios/${item.id}">${item.id} · ${ui.esc(item.title)}</a>`,
      ui.esc(item.condition),
      ui.badge(run?.tests?.some((test) => test.id === item.id && test.passed) ? "verified" : "待验证"),
    ])));
  }
  const rule = data.case_catalog.rules.find((item) => item.id === scenario.rule);
  const actual = run?.tests?.find((item) => item.id === scenario.id);
  const trial = preview?.run === run?.key && preview?.result?.id === scenario.id ? preview : null;
  const finished = run?.release?.recovery_tests?.find((item) => item.id === scenario.id);
  const canPreview = ui.canEdit() && run && run.status !== "superseded" && run.tasks.every((item) => item.change);
  return `<div class="stack">${selector}
    ${ui.card(`${scenario.id} · ${scenario.title}`, `<p>${ui.esc(scenario.condition)}</p>
      <p class="lead"><strong>${ui.esc(rule.id)} · ${ui.esc(rule.title)}</strong> ${ui.esc(rule.text)}</p>
      ${rule.fixture_rule ? `<p class="micro">${ui.esc(rule.fixture_rule)}</p>` : ""}
      ${ui.link(`查看原文第 ${rule.source_line} 行`, `${path}/source/${rule.source_line}`, "small")}
      <div class="grid-two case-results"><div><h3>预期结果</h3>${ui.pre(JSON.stringify(scenario.expected, null, 2))}</div>
      <div><h3>${actual ? "联调实测" : trial ? "试跑实测" : "实际结果"}</h3>
      ${actual || trial ? ui.pre(JSON.stringify((actual || trial.result).observed, null, 2)) : ui.empty("当前版本尚未执行固定提交验证。")}</div></div>
      ${trial ? `<p>试跑结果 ${ui.badge(trial.result.passed ? "verified" : "failed")} · 提交组合已固定</p>` : ""}
      <div class="actions">${ui.btn("试跑当前场景", "preview_case", {run: run?.key, case: scenario.id}, "primary", canPreview)}
        ${run ? ui.link("查看跨仓任务", `delivery/${encoded(run.key)}/${scenario.id}`) : ""}
        ${run?.release ? ui.link("查看环境复验", `release/${encoded(run.key)}/${scenario.id}`) : ""}
        ${finished ? ui.badge(finished.passed ? "发布复验通过" : "发布复验失败") : ""}</div>`,
      ui.badge(actual ? (actual.passed ? "verified" : "failed") : "待联调"))}
    ${ui.card("关联任务", data.case_catalog.tasks.filter((item) => scenario.tasks.includes(item.id)).map((item) =>
      `<div class="rail-item"><h3>${run ? `<a href="#task/${encoded(run.key)}/${item.id}/${scenario.id}">${item.id} · ${ui.esc(item.title)}</a>` : `${item.id} · ${ui.esc(item.title)}`}</h3><p>${ui.esc(item.reason)}</p></div>`).join(""))}
  </div>`;
}

export function caseRequirement(data, req, rev, run, route, preview, ui) {
  const path = base(req, rev);
  const [tab = "overview", focus] = route;
  const tabs = [["overview", "概览"], ["versions", "版本差异"], ["scenarios", "验收场景"],
    ["delivery", "交付"], ["release", "发布验证"]];
  const nav = `<nav class="requirement-tabs" aria-label="需求详情">${tabs.map(([id, label]) =>
    `<a href="#${path}/${id}"${id === tab || id === "overview" && tab === "source" ? ' aria-current="page"' : ""}>${label}</a>`).join("")}</nav>`;
  let body;
  if (tab === "versions") {
    const previous = req.revisions.find((item) => item.number === rev.number - 1);
    body = ui.card(previous ? `v${previous.number} → v${rev.number}` : "初始版本",
      `<p>${previous ? "v2 明确以首次受理时间判断券有效期，过期券关闭绑定。" : "v1 确认取消规则、订单事件与库存释放口径。"}</p>
      ${rev.diff?.length ? ui.pre(rev.diff.join("\n")) : ""}
      <div class="actions">${ui.link("查看版本原文", `${path}/source`, "small")}
      ${previous ? ui.link("查看 v1 原文", `${base(req, previous)}/source`, "small") : ""}
      ${rev.number === 2 ? ui.btn("查看影响", "ui:case_impact", {}, "primary") : ""}</div>`)
      + (rev.number === 2 ? ui.card("影响预览", requirementImpact(data, req, rev, run, ui)) : "");
  } else if (tab === "source") {
    body = requirementSource(req, rev, ui, Number(focus));
  } else if (tab === "scenarios") {
    body = rev.number === 2 ? scenarioPage(data, req, rev, run, focus, preview, ui)
      : requirementSource(req, rev, ui);
  } else if (tab === "delivery" || tab === "release") {
    const release = tab === "release";
    body = ui.card(release ? "版本发布验证" : "版本交付",
      run ? `<p>${ui.esc(run.id)} · 需求 v${rev.number} ${ui.badge(run.status)}</p>
        ${release ? `<p>门店入口 ${ui.badge(run.release?.flag_open ? "已开启" : "关闭")}</p>` : ""}
        ${ui.link(release ? "查看发布详情" : "查看交付详情", `${tab}/${encoded(run.key)}${rev.number === 2 ? "/AC-03" : ""}`, "primary")}` :
        ui.empty("此版本还没有交付记录。"));
  } else {
    body = `<div class="grid-two"><div class="stack">${ui.card("业务规则", rev.number === 2 ? data.case_catalog.rules.map((rule) =>
      `<div class="rail-item"><h3>${ui.esc(rule.id)} · ${ui.esc(rule.title)}</h3><p>${ui.esc(rule.text)}</p></div>`).join("") : rev.sections.map((section) =>
      `<div class="rail-item"><h3>${ui.esc(section.title)}</h3><p>${ui.esc(section.body)}</p></div>`).join(""),
      ui.link("需求原文", `${path}/source`, "small"))}
      ${rev.number === 2 ? ui.card("本次变更", "<p>营销侧补充过期券规则，复验订单的首次受理时间、库存释放和返券结果。</p>",
        ui.link("对比 v1 和 v2", `${path}/versions`, "small")) : ""}</div>
      ${rev.number === 2 ? ui.card("验收场景", data.case_catalog.scenarios.map((item) =>
        `<div class="rail-item"><a href="#${path}/scenarios/${item.id}">${item.id} · ${ui.esc(item.title)}</a></div>`).join("")) : ""}</div>`;
  }
  return nav + `<div class="stack">${body}</div>`;
}
