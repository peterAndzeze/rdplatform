import {searchable} from "./navigation.js";

const kinds = {
  confirmation: "待确认",
  approval: "待审批",
  execution: "执行中",
  attention: "需处理",
};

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

function clientSummary(dispatch, esc) {
  const {configured, online} = dispatch?.clients ?? {};
  const hasCounts = dispatch?.mode === "process" && Number.isSafeInteger(configured) &&
    configured > 0 && Number.isSafeInteger(online) && 0 <= online && online <= configured;
  const builtIn = dispatch?.mode === "thread" ||
    (dispatch?.mode == null && Number.isSafeInteger(dispatch?.workers) && dispatch.workers > 0);
  const status = hasCounts
    ? `<span class="real-workbench-client-status"><strong>${esc(online)}</strong> / ${esc(configured)} 在线</span>`
    : builtIn ? "内置执行模式" : "当前无客户端状态";
  return `<div class="real-workbench-client">
    <div><span class="real-workbench-caption">本机执行客户端</span><div>${status}</div></div>
    <a href="#employees">查看岗位派发</a>
  </div>`;
}

function workItem(item, projectName, workspace, {esc, time}) {
  const base = actionPath(item.path);
  const category = item.id?.split(":")[0];
  const section = {completion: "overview", workflow: "workflow", release: "release", "model-approval": "approval",
    "test-approval": "release", "preproduction-approval": "release"}[category];
  const path = section && base.startsWith("#delivery/") ? `${base}/section/${section}` : base;
  const [, key, version] = base.split("/");
  const run = base.startsWith("#delivery/") ? workspace.runs?.[key] : null;
  const req = workspace.requirements?.[run?.requirement ?? key];
  const context = [req?.id, run?.version || version ? `v${run?.version ?? version}` : "",
    item.title !== projectName ? projectName : ""].filter(Boolean).join(" · ");
  const action = category === "completion" ? "确认上线" : {execution:"查看进度", attention:"处理阻塞", confirmation:"核对需求", approval:"查看审批"}[item.kind];
  const timestamp = typeof item.at === "string" && Number.isFinite(Date.parse(item.at))
    ? `<time datetime="${esc(item.at)}">${esc(time(item.at))}</time>` : "";
  const contents = `<div class="real-workbench-item-copy">
    <div class="real-workbench-item-context"><span class="real-workbench-item-kind ${item.kind}">${kinds[item.kind]}</span>
      <span>${esc(context)}</span></div>
    <strong>${esc(item.title)}</strong>
    ${item.detail ? `<p>${esc(item.detail)}</p>` : ""}
  </div><div class="real-workbench-item-end">${timestamp}${path ? `<span class="real-workbench-arrow">${action} →</span>` : ""}</div>`;
  return `<li data-list-row="${esc(item.id)}">${path ? `<a href="${esc(path)}">${contents}</a>` : `<div class="real-workbench-item-static">${contents}</div>`}</li>`;
}

export function renderWorkbench(workspace, {project = "all", kind = "all"}, {esc, heading, card, empty, time}) {
  const {projects = [], items = [], sample_available: sampleAvailable = false} = workspace.workbench ?? {};
  const projectNames = new Map(projects.map(({id, name}) => [id, name]));
  const currentProject = projectNames.has(project) ? project : "all";
  const currentKind = Object.hasOwn(kinds, kind) ? kind : "all";
  const scopedItems = items.filter((item) => projectNames.has(item.project) && Object.hasOwn(kinds, item.kind) &&
    (currentProject === "all" || currentProject === item.project));
  const counts = Object.fromEntries(Object.keys(kinds).map((category) => [category, 0]));
  for (const item of scopedItems) counts[item.kind]++;
  const visibleItems = scopedItems.filter((item) => currentKind === "all" || currentKind === item.kind);
  const active = (category) => currentKind === category ? ' aria-current="true"' : "";
  const workspaceName = workspace.maintenance?.name ?? workspace.workspace;
  const projectsLink = '<a class="btn" href="#projects">查看项目</a>';
  const clients = clientSummary(workspace.native_dispatch, esc);
  const scope = `<section class="card real-workbench-scope" aria-label="当前工作区和执行客户端">
    <div class="real-workbench-scope-copy">
      <div><span class="real-workbench-caption">工作空间</span><strong>${esc(workspaceName)}</strong></div>
      <div><span class="real-workbench-caption">当前成员</span><strong>${esc(workspace.actor?.name)}</strong></div>
      ${projects.length ? `<label for="workbench-project"><span class="real-workbench-caption">项目范围</span>
        <select id="workbench-project">
          <option value="all"${currentProject === "all" ? " selected" : ""}>全部可见项目</option>
          ${projects.map(({id, name}) =>
            `<option value="${esc(id)}"${currentProject === id ? " selected" : ""}>${esc(name)}</option>`).join("")}
        </select>
      </label>` : ""}
    </div>
    ${clients}
  </section>`;
  const filters = `<nav class="real-workbench-filters" aria-label="事项类型">
    ${Object.entries(kinds).map(([category, label]) =>
      `<a class="real-workbench-filter" data-workbench-filter="${category}" href="${esc(workbenchRoute(currentProject, category))}"${active(category)}>
        <span>${label}</span><strong>${counts[category]}</strong>
      </a>`).join("")}
  </nav>`;
  const noProjects = card("开始使用工作台",
    `${empty("当前空间没有你可访问的业务项目。你可以在项目页登记项目，或由空间管理员为你授权。")}${projectsLink}`);
  const queue = card("项目事项", visibleItems.length
    ? searchable("queue-query", "搜索事项、项目或需求编号", `<ul class="real-workbench-items">${visibleItems.map((item) =>
      workItem(item, projectNames.get(item.project), workspace, {esc, time})).join("")}</ul>`)
    : empty(currentKind === "all" ? "当前项目范围暂无待办或进行中的事项。" : `当前项目范围暂无${kinds[currentKind]}事项。`),
    `<a class="btn small" data-workbench-filter="all" href="${esc(workbenchRoute(currentProject))}"${active("all")}>全部事项 <strong>${scopedItems.length}</strong></a>`,
    currentKind === "all" ? "显示全部事项" : `显示${kinds[currentKind]}事项`);
  const caseLink = sampleAvailable
    ? '<footer class="real-workbench-case"><a href="#home/case">查看门店订单部分取消案例</a></footer>' : "";
  const completions = (workspace.workbench?.recent_completions ?? []).filter(row =>
    projectNames.has(row.project) && (currentProject === "all" || row.project === currentProject)
    && workspace.runs?.[row.run]?.completion?.current).slice(0, 4);
  const online = completions.length ? `<div class="recent-versions">${card("最近人工确认上线", completions.map(row => {
    const run = workspace.runs[row.run];
    const title = workspace.requirements?.[run.requirement]?.title || run.requirement;
    return `<a href="#delivery/${encodeURIComponent(row.run)}/section/overview"><span><b>${esc(title)}</b>
      <small>${esc(projectNames.get(row.project))} · ${esc(run.requirement)} · v${esc(run.version)} · ${esc(time(row.at))}</small></span>
      <span>上线记录 →</span></a>`;
  }).join(""), "", "按人工确认时间排序")}</div>` : "";
  const recent = (workspace.delivery_metrics ?? []).filter(row => row.run && row.accepted &&
    (currentProject === "all" || row.project === currentProject)).slice(0, 4);
  const history = recent.length ? `<div class="recent-versions">${card("最近通过验收", recent.map(row =>
    `<a href="#delivery/${encodeURIComponent(row.run)}"><span><b>${esc(row.title)}</b>
    <small>${esc(row.requirement)} · v${row.version} · ${row.first ? "首轮通过" : row.rework ? `返工 ${row.rework} 次` : "已验收"}</small></span>
    <span>${row.deployment === "passed" ? "测试部署通过" : "查看交付"} →</span></a>`).join(""),
    "", "按需求确认时间排序")} </div>` : "";
  return `<div class="real-workbench">
    ${heading("交付工作台", "跟进需求确认、交付执行、审批和待处理事项。", projects.length ?
      projectsLink + `<a class="btn primary" href="#metrics/${encodeURIComponent(currentProject)}/all/30/all">查看交付效能</a>` : "")}
    ${scope}
    ${projects.length ? filters + queue : noProjects}
    ${online}
    ${history}
    ${caseLink}
  </div>`;
}
