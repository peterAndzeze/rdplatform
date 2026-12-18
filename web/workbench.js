import {assistanceSummary,canAnswer} from "./assistance.js";
import {reviewStep} from "./acceptance-review.js";
import {holdsCompletion} from "./business-gate.js";
import {searchable} from "./navigation.js";

const kinds = {
  attention: "需处理",
  confirmation: "待确认",
  approval: "待审批",
  resume: "待推进",
  execution: "执行中",
};

const symbols = {
  inbox: "M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2l2 8v4a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-4zM2 14h6l2 3h4l2-3h6",
  project: "M3 7V5a1 1 0 0 1 1-1h5l3 3h8a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 11h18",
  down: "m6 9 6 6 6-6",
  metrics: "M4 3v17h17M9 16v-5m5 5V5m5 11V9",
  clients: "M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM8 21h8m-4-4v4M6 9l2 2-2 2m5 0h4",
  search: "M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5 5 6",
  teams: "M13 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM2 20v-1a4 4 0 0 1 4-4h6a4 4 0 0 1 4 4v1m1-15a4 4 0 0 1 0 7m2 3a4 4 0 0 1 3 4v1",
  confirmation: "M14 3H5v18h14V8zm0 0v5h5M9 12h6m-6 4h4",
  approval: "M9 4h6v4H9zM8 6H5v15h14V6h-3m-7 8 2 2 4-4",
  attention: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 8v5m0 3h.01",
  execution: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM10 8l5 4-5 4Z",
  resume: "m4 12 5-2 5 5-2 5 9-17ZM4 12l8 8m-4-4 13-13",
  history: "M3 5v5h5M3 10a9 9 0 1 1 1 7m8-10v5l3 2",
};

function icon(name) {
  return `<svg class="wb-icon" aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="${symbols[name]}"/></svg>`;
}

export function workbenchRoute(project = "all", kind = "all") {
  return `#home/project/${encodeURIComponent(project)}/${Object.hasOwn(kinds, kind) ? kind : "all"}`;
}

function actionPath(path) {
  if (typeof path !== "string" || !/^#?(?:requirements|delivery|release|task|capability|skill|employees|projects)(?:\/(?:[A-Za-z0-9_.~!-]|%[\dA-Fa-f]{2})+)*$/.test(path)) {
    return "";
  }
  try {
    decodeURIComponent(path);
    return path.startsWith("#") ? path : `#${path}`;
  } catch {
    return "";
  }
}

// The server's action queue excludes the time between confirmation and dispatch.
// Reuse only authorized version observations, never derive hidden runs from a requirement alone.
function continuations(workspace, observations, items) {
  if (!["owner", "editor"].includes(workspace.actor?.role)) return [];
  const occupied = new Set(items.map(item => actionPath(item.path)));
  const result = [];
  for (const row of observations) {
    const req = workspace.requirements?.[row.requirement];
    const project = workspace.projects?.[row.project];
    const latest = req?.revisions?.at(-1);
    if (project?.id !== row.project || project?.delivery_repositories_accessible !== true ||
        row.accepted || !req || req.id !== row.requirement || req.project !== row.project || req.sample ||
        req.active !== row.version || latest?.number !== row.version || latest?.status !== "confirmed") continue;
    const source = `requirements/${encodeURIComponent(req.id)}/${row.version}`;
    if (occupied.has("#"+source)) continue;
    let path = source, detail = "需求已确认，待准备交付", action = "准备交付";
    const acceptance=reviewStep(req,latest);
    if(!row.run && acceptance){
      detail="业务验收用例 · "+acceptance.label;
      action="查看用例";
    }
    if (row.run) {
      const run = workspace.runs?.[row.run];
      path = "delivery/"+encodeURIComponent(row.run);
      if (!run || run.key !== row.run || run.kind !== "tracked" || run.requirement !== req.id || run.version !== row.version ||
          run.workflow || occupied.has("#"+path)) continue;
      if (run.status === "tracked_started") {
        const tasks = run.tasks ?? [];
        detail = tasks.length ? `仓库提交已登记 ${tasks.filter(t=>t.change).length} / ${tasks.length}` : "等待登记提交";
        action = "查看提交";
      } else if (run.status === "tracked_ready") {
        detail = "仓库提交已齐，待验证";
        action = "查看交付";
      } else if (run.status === "tracked_failed") {
        detail = "仓库验证未通过";
        action = "查看失败";
        path += "/section/tests";
      } else continue;
      if (run.status !== "tracked_failed") path += "/section/overview";
    }
    occupied.add("#"+source);
    result.push({id:"resume:"+req.id+":"+row.version, project:row.project, kind:"resume",
      path, action, title:req.title, detail});
  }
  return result;
}

function workItem(item, projectName, workspace, {esc, time}) {
  const base = actionPath(item.path);
  const category = item.id?.split(":")[0];
  const section = {completion: "overview", assistance:"workflow", workflow: "workflow", release: "release", "model-approval": "approval",
    "test-approval": "release", "preproduction-approval": "release"}[category];
  const path = section && base.startsWith("#delivery/") ? `${base}/section/${section}` : base;
  const [, key, version] = base.split("/");
  const run = base.startsWith("#delivery/") ? workspace.runs?.[key] : null;
  const req = workspace.requirements?.[run?.requirement ?? key];
  const context = [item.title !== projectName ? projectName : "", req?.id, run?.version || version ? `v${run?.version ?? version}` : ""]
    .filter(Boolean).join(" · ");
  const action = category === "assistance" ? (canAnswer(run,{isOwner:()=>workspace.actor?.role==="owner"})?"答复求助":"查看求助") :
    category === "completion" ? "确认上线" : item.kind === "resume" ? item.action :
    {execution:"查看进度", attention:"查看阻塞", confirmation:"核对需求", approval:"查看审批"}[item.kind];
  const timestamp = typeof item.at === "string" && Number.isFinite(Date.parse(item.at))
    ? `<time datetime="${esc(item.at)}">${esc(time(item.at))}</time>` : "";
  const detail = category === "assistance" ? assistanceSummary(run) || item.detail :
    category === "confirmation" && item.detail === `需求 v${version} 待确认` ? "" : item.detail;
  const contents = `<span class="wb-symbol ${item.kind}">${icon(item.kind)}</span>
    <div class="real-workbench-item-copy">
      <div class="wb-subject"><strong>${esc(item.title)}</strong><span class="real-workbench-item-kind ${item.kind}">${kinds[item.kind]}</span></div>
      <div class="real-workbench-item-context">${esc(context)}</div>
      ${detail ? `<p>${esc(detail)}</p>` : ""}
    </div>
    <div class="real-workbench-item-end">${path ? `<span class="real-workbench-arrow">${esc(action)} →</span>` : ""}${timestamp}</div>`;
  return `<li data-list-row="${esc(item.id)}">${path ? `<a href="${esc(path)}">${contents}</a>` : `<div class="real-workbench-item-static">${contents}</div>`}</li>`;
}

function clientSummary(dispatch, esc) {
  const {configured, online} = dispatch?.clients ?? {};
  const hasCounts = dispatch?.mode === "process" && Number.isSafeInteger(configured) &&
    configured > 0 && Number.isSafeInteger(online) && 0 <= online && online <= configured;
  const builtIn = dispatch?.mode === "thread" ||
    (dispatch?.mode == null && Number.isSafeInteger(dispatch?.workers) && dispatch.workers > 0);
  const status = hasCounts
    ? `<span class="real-workbench-client-status"><strong>${esc(online)}</strong> / ${esc(configured)} 在线</span>`
    : builtIn ? "内置执行模式" : "当前无客户端状态";
  const capacity = Number.isSafeInteger(dispatch?.workers) && dispatch.workers > 0
    ? `<span>岗位并发上限 ${dispatch.workers}</span>` : "";
  return `<section class="wb-panel real-workbench-client" aria-label="本机执行客户端">
    <div class="wb-side-heading"><h2>${icon("clients")}AI 执行</h2><a href="#employees">查看岗位派发 →</a></div>
    <div class="wb-mode"><span>本机执行客户端</span><b>${status}</b></div>
    ${hasCounts ? `<progress aria-label="在线客户端" value="${online}" max="${configured}"></progress>` : ""}
    ${capacity ? `<div class="wb-capacity">${capacity}</div>` : ""}
  </section>`;
}

function scopePicker(projects, currentProject, esc) {
  return `<label class="real-workbench-scope" for="workbench-project">${icon("project")}
    <select id="workbench-project" aria-label="项目范围">
      <option value="all"${currentProject === "all" ? " selected" : ""}>全部可见项目</option>
      ${projects.map(({id, name}) =>
        `<option value="${esc(id)}"${currentProject === id ? " selected" : ""}>${esc(name)}</option>`).join("")}
    </select>${icon("down")}</label>`;
}

function inbox(items, project, kind, ui) {
  const {esc} = ui;
  const counts = Object.fromEntries(Object.keys(kinds).map(key => [key, 0]));
  for (const item of items) counts[item.kind]++;
  const visible = kind === "all" ? items : items.filter(item => item.kind === kind);
  const filters = `<nav class="real-workbench-filters" aria-label="事项类型">
    ${Object.entries({all:"全部", ...kinds}).map(([key, label]) =>
      `<a class="real-workbench-filter" data-workbench-filter="${key}" href="${esc(workbenchRoute(project,key))}"${key===kind?' aria-current="true"':""}>
        ${label}<strong>${key==="all" ? items.length : counts[key]}</strong>
      </a>`).join("")}
  </nav>`;
  const list = visible.length
    ? `<ul class="real-workbench-items">${visible.map(item=>workItem(item, ui.names.get(item.project), ui.workspace, ui)).join("")}</ul>`
    : `<div class="wb-empty">${icon("inbox")}<p>${kind==="all"?"当前范围内暂无项目事项":`暂无${kinds[kind]}事项`}</p>
      ${kind==="all" ? '<a href="#requirements">查看需求中心 →</a>' :
        `<a href="${esc(workbenchRoute(project))}">返回全部事项 →</a>`}</div>`;
  const search = visible.length ? searchable("queue-query","搜索事项、项目或需求编号",filters+list) : filters+list;
  return `<section class="wb-panel wb-inbox" aria-label="项目事项">
    <h2>${icon("inbox")}事项收件箱</h2>${visible.length?icon("search"):""}${search}</section>`;
}

function projectTeam(workspace, scope, names, esc, current) {
  const teams = (workspace.product_teams ?? []).filter(team=>team.projects.some(scope));
  if (!teams.length) return "";
  return `<section class="wb-panel wb-teams">
    <div class="wb-side-heading"><h2>${icon("teams")}产品团队</h2><a href="#projects">查看项目 →</a></div>
    ${teams.slice(0,4).map(team => `<a class="wb-team" href="#teams/${encodeURIComponent(team.id)}${team.projects.length>1 && team.projects.includes(current)?"/space/"+encodeURIComponent(current):""}">
      <span class="wb-monogram" aria-hidden="true">${esc(team.name.slice(0,1))}</span>
      <span><b>${esc(team.name)}</b><small>${team.projects.filter(scope).map(id=>esc(names.get(id))).join(" · ")}</small></span>
      <span aria-hidden="true">→</span></a>`).join("")}
    ${teams.length>4?'<a href="#teams">全部产品团队 →</a>':""}
  </section>`;
}

function recentVersions(workspace, observations, {names, scope, esc, time}) {
  const completions = (workspace.workbench?.recent_completions ?? []).filter(row =>
    scope(row.project) && workspace.runs?.[row.run]?.completion?.current && !holdsCompletion(workspace.runs[row.run])).slice(0, 4);
  const online = completions.length ? `<section class="wb-panel recent-versions"><h2>${icon("history")}最近人工确认上线</h2>
    ${completions.map(row => {
      const run = workspace.runs[row.run];
      const title = workspace.requirements?.[run.requirement]?.title || run.requirement;
      return `<a href="#delivery/${encodeURIComponent(row.run)}/section/overview"><b>${esc(title)}</b>
        <small>${esc(names.get(row.project))} · ${esc(run.requirement)} · v${esc(run.version)} · ${esc(time(row.at))}</small>
        <span>上线记录 →</span></a>`;
    }).join("")}</section>` : "";
  const recent = observations.filter(row => {
    const run = workspace.runs?.[row.run];
    return row.accepted && !holdsCompletion(run) && run?.key === row.run && run?.kind==="tracked" && row.requirement===run.requirement && row.version===run.version &&
      workspace.requirements?.[run.requirement]?.project === row.project;
  }).slice(0,4);
  const history = recent.length ? `<section class="wb-panel recent-versions"><h2>${icon("history")}最近通过验收</h2>
    ${recent.map(row =>
      `<a href="#delivery/${encodeURIComponent(row.run)}"><b>${esc(row.title)}</b>
        <small>${esc(row.requirement)} · v${esc(row.version)} · ${row.first ? "首轮通过" : row.rework ? `返工 ${esc(row.rework)} 次` : "已验收"}</small>
        <span>${row.deployment === "passed" ? "测试部署通过" : "查看交付"} →</span></a>`).join("")}</section>` : "";
  return online+history;
}

export function renderWorkbench(workspace, {project = "all", kind = "all"}, ui) {
  const {esc, heading, time} = ui;
  const {projects = [], items = [], sample_available: sampleAvailable} = workspace.workbench ?? {};
  const names = new Map(projects.map(({id, name}) => [id, name]));
  const currentProject = names.has(project) ? project : "all";
  const currentKind = Object.hasOwn(kinds, kind) ? kind : "all";
  const scope = id => names.has(id) && (currentProject === "all" || id === currentProject);
  const observations = (workspace.delivery_metrics ?? []).filter(row=>scope(row.project));
  const queue = items.filter(item=>{
    if(!scope(item.project) || !Object.hasOwn(kinds,item.kind) || item.kind==="resume")return false;
    if(item.id?.startsWith("completion:")){
      const [,key]=actionPath(item.path).split("/");
      if(holdsCompletion(workspace.runs?.[decodeURIComponent(key)]))return false;
    }
    return true;
  });
  queue.push(...continuations(workspace, observations, queue));
  const team = projectTeam(workspace, scope, names, esc, currentProject);
  const actions = projects.length ? scopePicker(projects, currentProject, esc) +
    `<a class="btn wb-metrics" href="#metrics/${encodeURIComponent(currentProject)}/all/30/all">${icon("metrics")}查看交付效能</a>` : "";
  const noProjects = `<section class="wb-panel wb-empty"><h2>开始使用工作台</h2>
    <p>当前空间没有你可访问的业务项目。可在项目页登记项目，或由空间管理员授权。</p>
    <a class="btn primary" href="#teams">产品工作空间</a> <a class="btn" href="#projects">查看项目</a></section>`;
  const sample = sampleAvailable ? '<a href="#home/case">查看门店订单部分取消案例 →</a>' : "";
  const summary = [workspace.maintenance?.name ?? workspace.workspace, workspace.actor?.name,
    currentProject==="all" ? `${projects.length} 个项目` : names.get(currentProject)].filter(Boolean).join(" · ");
  return `<div class="real-workbench">
    ${heading("交付工作台",summary,actions)}
    <div class="wb-layout">
      ${projects.length ? inbox(queue,currentProject,currentKind,{...ui,names,workspace}) : noProjects}
      <div class="wb-side">
        ${clientSummary(workspace.native_dispatch,esc)}
        ${team}
        ${recentVersions(workspace,observations,{names,scope,esc,time})}
        <footer class="real-workbench-case">${!team && projects.length ? '<a href="#projects">查看项目 →</a>' : ""}${sample}</footer>
      </div>
    </div>
  </div>`;
}
