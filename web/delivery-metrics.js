// Only server-projected observations are available to the dashboard.
export const workTypes = {feature: "产品需求", technical: "技术改造", fix: "缺陷修复"};
const types = {...workTypes, unknown: "未分类"};
const periods = {"7": "近 7 天", "30": "近 30 天", "90": "近 90 天", all: "全部时间"};
const causes = {integration: "跨仓联调", test: "仓库测试", gate: "质量门禁"};
const buckets = {preparation: "开工前", queue: "排队", execution: "岗位处理", human: "等待人工", other: "其余时间"};
const focusLabels = {all: "全部", failed: "首轮未通过", pending: "缺首轮结果", rework: "有返工", ...causes};
const dayMs = 86400000;
const beijingToday = () => new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);

export function readSelection(parts) {
  const [, raw = "all", type, period, focus] = parts;
  let project;
  try { project = decodeURIComponent(raw); } catch { project = ""; }
  return {project, type: Object.hasOwn(types, type) ? type : "all",
    period: Object.hasOwn(periods, period) ? period : "30",
    focus: Object.hasOwn(focusLabels, focus) ? focus : "all"};
}

export function metricsRoute({project = "all", type = "all", period = "30", focus = "all"} = {}) {
  return `#metrics/${encodeURIComponent(project)}/${type}/${period}/${focus}`;
}

export function selectRows(rows, filters, today = beijingToday()) {
  const {project, type, period} = filters;
  const since = period === "all" ? null : new Date(Date.parse(today) - (Number(period) - 1) * dayMs).toISOString().slice(0, 10);
  return rows.filter(row => (project === "all" || row.project === project) && (type === "all" || row.type === type) &&
    (!since || (row.day && row.day >= since && row.day <= today)));
}

export function summarize(rows) {
  const times = rows.map(row => row.lead).filter(Number.isFinite).sort((a,b) => a - b);
  const half = times.length / 2;
  const count = field => rows.reduce((n, item) => n + (Number(item[field]) || 0), 0);
  const timing = Object.fromEntries(Object.keys(buckets).map(k =>
    [k, rows.reduce((n, row) => n + (row.timing?.[k] || 0), 0)]));
  return {total: rows.length, auto: count("automated"), checked: rows.filter(row => typeof row.first === "boolean").length,
    first: count("first"), rework: count("rework"), reviews: count("reviews"), feedback: count("feedback"),
    measured: times.length, median: times.length ? (times[Math.floor(half)] + times[Math.ceil(half)-1]) / 2 : null,
    timing, accepted: count("accepted")};
}

export function duration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${seconds} 秒`;
  const [size, unit] = seconds >= dayMs / 1000 ? [86400, "天"] : seconds >= 3600 ? [3600, "小时"] : [60, "分钟"];
  return `${+(seconds / size).toFixed(1)} ${unit}`;
}

const ratio = (part, total) => total ? `${+(100 * part / total).toFixed(1)}%` : "—";
const segment = (width, name, start = 0) => `<rect x="${start}%" width="${width}%" height="100%" class="dm-${name}" />`;
const bar = segments => `<svg class="dm-bar" width="100%" height="10" aria-hidden="true">${segments}</svg>`;
const url = encodeURIComponent;

function indicator(title, value, description, icon) {
  return `<section class="card dm-stat"><div><h2>${title}</h2><svg width="20" height="20" viewBox="0 0 24 24"
    fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" aria-hidden="true">
    <path d="${icon}"/></svg></div><strong>${value}</strong><p>${description}</p></section>`;
}

function timingPanel(stats) {
  const total = Object.values(stats.timing).reduce((a,b) => a+b, 0);
  let start = 0;
  const segments = Object.entries(stats.timing).map(([key, time]) => {
    const share = total ? time * 100 / total : 0;
    const rect = segment(share, key, start);
    start += share;
    return rect;
  }).join("");
  const meta = stats.measured ? `${stats.measured} 条 · 累计 ${duration(total)}` : "待验收";
  return `<section class="card dm-panel"><div><h2>交付时间分布</h2><span>${meta}</span></div>
    ${bar(segments)}<ul>${Object.entries(buckets).map(([k,label]) => `<li><i class="dm-${k}"></i>${label}
    <b>${stats.measured ? duration(stats.timing[k]) : "—"}</b></li>`).join("")}</ul></section>`;
}

function failurePanel(rows, selection, stats) {
  const failed = stats.checked - stats.first;
  return `<section class="card dm-panel"><div><h2>首轮失败环节</h2><span>${failed} 个版本</span></div>
    ${Object.entries(causes).map(([key, label]) => {
      const count = rows.filter(r => r.failure === key).length;
      const contents = `<span>${label}</span>${bar(segment(failed ? count * 100 / failed : 0, key))}<b>${count}</b>`;
      return count ? `<a class="dm-cause" href="${metricsRoute({...selection, focus:key})}" aria-label="筛选${label}失败的 ${count} 个版本">${contents}</a>` :
        `<div class="dm-cause">${contents}</div>`;
    }).join("")}</section>`;
}

function matches(row, key) {
  if (key === "all") return true;
  if (key === "rework") return row.rework > 0;
  if (key === "pending") return row.first == null;
  if (key === "failed") return row.first === false;
  return row.failure === key;
}

export function conversationStats(workspace) {
  return (workspace.delivery_metrics ?? []).map(row => {
    const board = workspace.runs?.[row.run]?.improvement;
    return [board?.conversation_review, board?.conversation_outcomes?.measured];
  });
}

function reviewPanel(workspace, rows, esc) {
  const entries = rows.filter(row => row.run && workspace.runs?.[row.run]?.improvement?.conversation_review);
  if (!entries.length) return "";
  let reviewed = 0, adopted = 0, pending = 0, receipts = 0;
  const links = entries.map(row => {
    const board = workspace.runs[row.run].improvement;
    const counts = board.conversation_review;
    reviewed += counts.reviewed;
    pending += counts.pending;
    adopted += counts.adopted;
    receipts += board.conversation_outcomes?.measured ?? 0;
    return `<li><a href="#delivery/${url(row.run)}/section/improve">${esc(row.title)} · v${row.version}</a>
      <span>待复核 ${counts.pending} 条 · 已复核 ${counts.reviewed} 条</span></li>`;
  });
  return `<details class="card dm-reviews" data-review-summary><summary>会话改进
    <span>待复核 ${pending} 条</span>
    <span>${reviewed ? `采纳率 ${ratio(adopted, reviewed)}（${adopted} / ${reviewed}）` : "暂无复核结果"}</span>
    <span>已核验返工回执 ${receipts} 条</span></summary>
    <p>按各需求版本记录的会话复核决定统计，未复核的候选不进入分母。回执单独计数，不重复加入岗位返工。</p>
    <ul>${links.join("")}</ul></details>`;
}

function record(row, name, esc) {
  const first = row.first == null ? "暂无结果" : row.first ? "首轮通过" : (causes[row.failure] ?? "检查") + "失败";
  const state = {passed:row.first === false ? "修复后部署通过" : "测试部署通过", failed:"部署失败", rolled_back:"已回滚", rollback_failed:"回滚失败",
    installing:"安装中", accepting:"部署验收中", queued:"部署排队中", rolling_back:"回滚中"}[row.deployment] ??
    ({blocked:"阻塞", superseded:"历史版本", active:"执行中", tracked_failed:"检查失败"}[row.status] ??
      (row.accepted ? "验收通过" : row.run ? "待验收" : "未启动"));
  return `<li class="dm-record"><div><a href="#requirements/${url(row.requirement)}/${row.version}">${esc(row.title)}</a>
    <small>${esc(row.requirement)} · v${row.version} · ${esc(types[row.type])}${row.issue ? ` · Issue #${esc(row.issue)}` : ""}</small>
    <small>${name && name !== row.title ? esc(name) + " · " : ""}${esc(row.day ?? "确认时间缺失")}</small></div>
    <div><span class="badge ${row.first === true ? "success" : row.first === false ? "danger" : ""}">${first}</span>
    <small>${row.automated ? "自动流程" : "未登记自动流程"}</small></div>
    <div><span>${row.rework} 次返工</span><small>${row.reviews} 次门禁复核</small></div>
    <div><span>${duration(row.lead)}</span><small>${state}</small></div>
    ${row.run ? `<a class="dm-open" href="#delivery/${url(row.run)}" aria-label="查看${esc(row.title)}交付证据">查看证据 →</a>` :
      `<a class="dm-open" href="#requirements/${url(row.requirement)}/${row.version}">查看需求 →</a>`}</li>`;
}

export function renderMetrics(workspace, selection, {esc, heading}) {
  const projects = workspace.workbench.projects;
  const projectNames = new Map(projects.map(p => [p.id, p.name]));
  const rows = selectRows(workspace.delivery_metrics ?? [], selection);
  const s = summarize(rows);
  const options = (entries, value) => entries.map(([key,label]) =>
    `<option value="${esc(key)}"${value === key ? " selected" : ""}>${esc(label)}</option>`).join("");
  const projectOptions = [["all","全部可见项目"], ...projectNames];
  if (selection.project !== "all" && !projectNames.has(selection.project)) projectOptions.push([selection.project,"项目已不可见"]);
  const filtered = rows.filter(row => matches(row, selection.focus));
  return `<div class="delivery-metrics">${heading("交付效能", "按确认日期查看真实需求版本，追溯每次验收与返工。",
    `<a class="btn" href="#home/project/${url(selection.project)}/all">返回工作台</a>`)}
    <section class="card dm-filters" aria-label="统计范围">
      <label>业务项目<select id="metrics-project" data-metric="project">${options(projectOptions, selection.project)}</select></label>
      <label>需求类型<select id="metrics-type" data-metric="type">${options(Object.entries({all:"全部类型",...types}), selection.type)}</select></label>
      <div class="dm-period" aria-label="确认日期">${Object.entries(periods).map(([key,label]) =>
        `<a href="${metricsRoute({...selection, period:key, focus:"all"})}" data-period="${key}"${selection.period===key?' aria-current="true"':""}>${label}</a>`).join("")}</div>
    </section>
    <div class="dm-stats">
      ${indicator("首轮通过率", ratio(s.first,s.checked), `${s.first} / ${s.checked} 个有首轮结果的版本`, "M21 12a9 9 0 1 1-5-8 M8 11l4 4 9-10")}
      ${indicator("自动流程占比", ratio(s.auto,s.total), `${s.auto} / ${s.total} 个已确认版本`, "M12 2 4 14h7l-1 8 10-13h-8z")}
      ${indicator("返工次数", s.rework, `门禁复核 ${s.reviews} 次 · 反馈 ${s.feedback} 条`, "M3 10h12a6 6 0 1 1 0 12h-5 M9 4l-6 6 6 6")}
      ${indicator("交付耗时中位数", duration(s.median), `${s.measured} / ${s.accepted} 个通过版本可计时`, "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 6v6l4 3")}
    </div>
    ${rows.length ? `<div class="dm-panels">${timingPanel(s)}${failurePanel(rows,selection,s)}</div>` : ""}
    ${reviewPanel(workspace, rows, esc)}
    <section class="card dm-ledger"><div class="dm-toolbar"><h2>版本明细 <span>${filtered.length}</span></h2>
      <label>筛选明细<select id="metrics-focus" data-metric="focus">${options(Object.entries(focusLabels),selection.focus)}</select></label></div>
      ${filtered.length ? `<div class="dm-record dm-columns" aria-hidden="true"><span>需求与来源</span><span>首轮验收</span><span>返工与复核</span><span>耗时与状态</span><span>追溯</span></div>
        <ul>${filtered.map(row => record(row, projectNames.get(row.project), esc)).join("")}</ul>` :
        `<div class="dm-empty"><strong>${rows.length ? "没有符合筛选条件的明细" : "此范围暂无已确认的真实需求"}</strong>
        <p>${rows.length ? "明细筛选不会改变上方统计。" : "案例不计入统计。需要项目全部仓库和测试环境的读取权限。"}</p>
        <a href="#metrics/all/all/all/all">查看全部可见版本</a> · <a href="#requirements">打开需求中心</a></div>`}
    </section>
    <details class="card dm-help" data-metric-help><summary>统计口径与数据范围</summary>
      <p>按北京时间的确认日期筛选，每个已确认的非案例版本计一次。缺确认时间的记录仅列入全部时间。自动流程按登记岗位接力的版本计算，包含人工审批的流程。</p>
      <p>首轮结果以首次研发联调失败或测试结论为准，要求门禁的版本还要核对同轮、同组提交。仅研发通过、缺回执、未验收均不计入首轮分母。测试环境部署单列。</p>
      <p>返工统计新增的岗位轮次及明确登记的人工重试、接棒操作，门禁复核按实际复核回执计数。交付耗时从确认到第一次验收通过，阻塞与缺少时间戳的记录不估算时长。</p>
      <p>等待人工按模型审批和门禁复核的已记录区间统计。开工前从需求确认到流程启动，岗位处理从接单到完成，含工具及 CI 等待。排队从岗位就绪到接单。重叠区间按上述顺序只计一次，未归属的时间单列。</p>
    </details></div>`;
}
