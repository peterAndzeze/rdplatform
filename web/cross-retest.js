import {searchable} from "./navigation.js";

export const retestActions=new Set(["preview_cross_retest","create_cross_retest","execute_cross_retest"]);

const states={
  unavailable:["待补齐","warning"], ready:["可生成任务","info"], queued:["待执行","info"],
  failed:["复验失败","danger"], passed:["复验通过","success"], unknown:["回执待核实","warning"]
};

function verified(receipt,affected=[]) {
  const rows=receipt?.scenarios;
  if (receipt?.passed!==true || receipt.error || !/^CG-[a-f0-9]{64}$/.test(receipt.group)
      || !Array.isArray(rows) || !affected.length) return false;
  const ids=new Set(rows.map(r=>r?.id));
  return ids.size===rows.length && affected.every(id=>ids.has(id)) &&
    rows.every(r=>/^AC-\d{1,8}$/.test(r?.id) && r.passed===true);
}

function resultState(row) {
  if (row.status==="passed" && !verified(row.receipt,row.scenarios)) return "unknown";
  return Object.hasOwn(states,row.status) ? row.status : "unknown";
}

function control(view,row,btn) {
  if (!row.proof || !row.id || !view.run || typeof row.proof!=="string") return "";
  const payload={run:view.run,id:row.id,proof:row.proof};
  if (row.action==="create" && row.status==="ready")
    return btn("生成复验任务","create_cross_retest",payload,"primary");
  if (row.action==="execute" && ["queued","failed"].includes(row.status))
    return btn(row.status==="failed" ? "重新复验" : "执行复验","execute_cross_retest",payload,"primary");
  return "";
}

function commits(label,group,rows,esc) {
  return `<div><b>${label}</b><code>${esc(group || "提交组待补齐")}</code>
    ${rows.map(r=>`<div>${esc(r.repo)}<code>${esc(r.commit)}</code></div>`).join("")}</div>`;
}

function result(record,affected,titles,{esc,time},history=false) {
  const valid=verified(record,affected);
  const title=history ? valid ? "通过" : record.passed===false ? "失败" : "待核实" : "完整场景回执";
  const elapsed=Number.isFinite(record.elapsed_ms) && record.elapsed_ms>=0 ? `${record.elapsed_ms} ms` : "";
  const at=Number.isFinite(Date.parse(record.at)) ? time(record.at) : "";
  const rows=Array.isArray(record.scenarios) ? [...record.scenarios] : [];
  if (!history) {
    const present=new Set(rows.map(item=>item?.id));
    for (const id of affected) if (!present.has(id)) rows.push({id});
  }
  return `<div class="cr-receipt"${history?"":" data-retest-receipt"}>
    <div><b>${title}</b><small>${esc(at)}</small><small>${elapsed}</small></div>
    ${rows.map(item=>{
      const [label,tone]=item?.passed===false ? ["失败","danger"] : item?.passed===true ? ["通过","success"] : ["待核实",""];
      const description=titles.get(item?.id) ?? (affected.includes(item?.id) ? "" : "随套件执行");
      return `<div class="cr-scenario"${history?"":` data-retest-scenario="${esc(item?.id)}"`}>
        <span class="cr-check ${tone}">${esc(item?.id)} · ${label}</span>${esc(description)}</div>`;
    }).join("")}
    ${record.error ? `<p class="cr-error">${esc(record.error)}</p>` : ""}
    <small>联合提交组 <code>${esc(record.group || "待核实")}</code></small>
  </div>`;
}

function consumer(view,row,ui) {
  const {esc,btn}=ui;
  const {scenarios=[],source_commits:source=[],target_commits:target=[]}=row;
  const status=resultState(row);
  const stale=status==="ready" || status==="unavailable";
  const history=stale && row.receipt ? [row.receipt,...(row.history ?? [])] : row.history ?? [];
  const [label,tone]=states[status];
  const titles=new Map((row.cases ?? []).map(item=>[item.id,item.title]));
  const current=row.receipt && !stale;
  const requirement=row.requirement && row.version ?
    `<a href="#requirements/${esc(encodeURIComponent(row.requirement))}/${esc(encodeURIComponent(row.version))}">${esc(row.title || row.requirement)} v${esc(row.version)}</a>` : "";
  const delivery=row.run ? `<a href="#delivery/${esc(encodeURIComponent(row.run))}/section/acceptance">消费方交付 ↗</a>` : "";
  return `<article tabindex="-1" data-retest-row="${esc(row.id)}" data-status="${status}" data-list-row>
    <header><small>消费方</small><h3>${esc(row.name)}</h3><span class="badge ${tone}">${label}</span></header>
    <div class="cr-links">${requirement}${delivery}</div>
    <div class="cr-impact">
      ${row.links.map(link=>`<div><b>${esc(link.provider)} → ${esc(link.consumer)}</b>
        <code>${esc(link.value)}</code>${link.risk===true ? '<span class="badge danger">契约风险</span>' : ""}</div>`).join("")}
      ${current ? "" : `<small>受影响场景</small>${scenarios.map(id=>
        `<div class="cr-scenario"><b class="cr-case">${esc(id)}</b>${esc(titles.get(id))}</div>`).join("") || "暂未匹配"}`}
    </div>
    ${row.reason ? `<p class="cr-note">${esc(row.reason)}</p>` : ""}
    ${current ? result(row.receipt,scenarios,titles,ui) : ""}
    <div class="cr-details">
      <details data-retest-commits><summary>核对两端提交 · ${source.length+target.length} 仓</summary>
        <div class="cr-commits">${commits("提供方",view.group,source,esc)}${commits("消费方",row.group,target,esc)}</div>
        ${current && row.receipt.script_sha256 ? `<small>脚本 SHA-256 <code>${esc(row.receipt.script_sha256)}</code></small>` : ""}
      </details>
      ${history.length ? `<details data-retest-history><summary>历史回执 · ${history.length}</summary>
        ${history.map(record=>result(record,scenarios,titles,ui,true)).join("")}</details>` : ""}
    </div>
    <footer>
      <div>${row.employee ? `<b>测试 · ${esc(row.employee)}</b>` : ""}
        ${row.suite ? `<span>${esc(row.suite)}</span>` : ""}
        ${row.task ? `<small data-retest-task>${stale ? "原任务":"任务"} <code>${esc(row.task)}</code></small>` : ""}
      </div>${control(view,row,btn)}
    </footer>
  </article>`;
}

export function crossRetestPanel(view,ui) {
  const {esc,btn,empty}=ui;
  const rows=view.rows ?? [];
  const cards=rows.map(row=>consumer(view,row,ui)).join("");
  return `<div data-cross-retest>
    <div class="cr-bar">
      <div><small>提供方</small><strong>${esc(view.name)}</strong>
        <code title="${esc(view.group)}">${esc(view.group?.slice(0,15))}</code></div>
      ${btn("刷新","preview_cross_retest",{run:view.run},"small")}
    </div>
    <p class="micro">按已确认的跨项目依赖匹配。执行时固定两端提交，运行消费方完整验收场景。上线仍需人工确认。</p>
    ${ui.crossRetestBlocked===true ? '<p class="cr-error" role="alert">本组不能标记完成。请处理未通过的场景并重新复验，或使用新的提交组。</p>'
      : rows.length && view.message ? `<p class="cr-feedback" role="status">${esc(view.message)}</p>` : ""}
    ${rows.length>3 ? searchable("cross-retest-search","搜索消费方、仓库、接口或场景",cards) :
      cards || empty(view.message || "当前授权范围内暂无匹配项。请先在项目管理中核对跨项目依赖。")}
  </div>`;
}
