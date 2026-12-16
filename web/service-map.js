const states = {pending:"待核实",confirmed:"已确认",dismissed:"已排除",stale:"需复核"};
const labels = {confirmed:"确认依赖",dismissed:"排除此项"};

function endpoint(side,label,current,esc) {
  return `<div class="sm-side">
    <div><small>${label}</small>${side.project===current ? '<span>当前项目</span>' : ""}</div>
    <strong>${esc(side.name)}</strong>
    <p><b>${esc(side.repo)}</b> · ${esc(side.owner)}</p>
  </div>`;
}

function source(side,label,esc) {
  return `<div><b>${label} · ${esc(side.repo)}</b>
    <span>${esc(side.project)} · 服务核对 v${esc(side.revision)}</span>
    <code>${esc(side.path)} · 第 ${esc(side.line)} 行</code>
    <code>${esc(side.baseline)}</code></div>`;
}

function related(row,esc) {
  const scenarios = row.scenarios ?? [];
  if (!scenarios.length) return '<small>当前范围未关联场景</small>';
  return `<div class="sm-related"><small>关联场景</small>${scenarios.map(item=>{
    const href = [item.requirement,item.version].map(encodeURIComponent).join("/");
    return `<a data-map-scenario href="#requirements/${esc(href)}">
      <b>${esc(item.id)}</b> ${esc(item.title)} v${esc(item.version)} · ${esc(item.repo)}</a>`;
  }).join("")}</div>`;
}

function reviewRecord(record,{esc,time}) {
  const label = record.status==="pending" ? "已撤回" : states[record.status];
  return `<div class="sm-record"><small>${esc(label)} · ${esc(record.reviewer)} · ${esc(time(record.at))}</small>
    <p>${esc(record.note)}</p></div>`;
}

function reviewForm(view,row,esc) {
  if (view.can_review!==true || !row.proof || !row.id || !Object.hasOwn(states,row.status)) return "";
  const payload=esc(JSON.stringify({project:view.project,id:row.id,proof:row.proof}));
  const resolved=row.status==="confirmed" || row.status==="dismissed";
  const actions=resolved ? ["pending"] : row.status==="stale" ? ["confirmed","dismissed","pending"] : ["confirmed","dismissed"];
  const undo=row.status==="confirmed" ? "撤回确认" : row.status==="dismissed" ? "撤回排除" : "撤回决定";
  return `<details data-map-review>
    <summary>${resolved ? undo : row.status==="stale" ? "重新核实" : "核实依赖"}</summary>
    <form class="form" data-form="service-map-review" data-payload="${payload}">
      <label>${resolved ? "撤回理由" : "核实依据"}
        <textarea class="compact" name="note" required maxlength="200" placeholder="请填写具体依据，最多 200 字"></textarea>
      </label>
      <small>依据将保存在核实记录中，对能查看此依赖的成员可见。</small>
      <div>${actions.map(status=>`<button type="submit" name="status" value="${status}"
        class="btn${status==="confirmed" ? " primary" : ""}">${status==="pending" ? undo : labels[status]}</button>`).join("")}</div>
    </form></details>`;
}

function relationship(view,row,ui) {
  const {esc} = ui;
  const [left,right]=row.kind==="event" ? ["发布方","订阅方"] : ["提供方","调用方"];
  const direction=row.provider.project===view.project ? "provider" : "consumer";
  const history=row.status==="stale" && row.decision ? [row.decision,...(row.history ?? [])] : row.history ?? [];
  const state=Object.hasOwn(states,row.status) ? row.status : "pending";
  const revision=Number.isSafeInteger(row.revision) && row.revision>0 ? ` · 第 ${row.revision} 版` : "";
  return `<article data-map-row="${esc(row.id)}" data-status="${state}" data-direction="${direction}">
    <header><span class="sm-kind${row.kind==="event"?" sm-event":""}">${row.kind==="event"?"事件":"HTTP"}</span>
      <h3>${esc(row.value)}</h3><span class="sm-state">${states[state]}</span></header>
    ${row.status==="stale" ? '<p class="sm-alert">基线或核对证据有变化，上次决定已失效。</p>' : ""}
    ${row.ambiguous ? '<p class="sm-alert">匹配到多个提供方，请核对实际来源。</p>' : ""}
    <div class="sm-path">${endpoint(row.provider,left,view.project,esc)}
      <span aria-hidden="true">→</span>${endpoint(row.consumer,right,view.project,esc)}</div>
    ${related(row,esc)}
    ${row.decision && state!=="stale" ? reviewRecord(row.decision,ui) : ""}
    <footer>
      <details data-map-evidence><summary>两端证据</summary>
        ${revision ? `<small>依赖核实${revision}</small>` : ""}
        <div class="sm-sources">${source(row.provider,left,esc)}${source(row.consumer,right,esc)}</div>
      </details>
      ${history.length ? `<details data-map-history><summary>以往记录 · ${history.length}</summary>
        ${history.map(record=>reviewRecord(record,ui)).join("")}</details>` : ""}
      ${reviewForm(view,row,esc)}
    </footer>
  </article>`;
}

function pagination(view,ui) {
  const page=view.page ?? 1;
  if (!view.has_more && page===1) return "";
  const go=(name,next)=>ui.btn(name,"preview_service_map",{project:view.project,page:next},"small");
  return `<nav aria-label="依赖分页" class="sm-pages">
    ${page>1 ? go("上一页",page-1) : ""}
    <small>第 ${ui.esc(page)} 页</small>
    ${view.has_more ? go("下一页",page+1) : ""}
  </nav>`;
}

export function serviceMapPanel(view,ui) {
  const {esc,empty}=ui;
  const rows=view.rows ?? [];
  const choices=Object.entries(states).map(([state,label])=>
    `<option value="${state}">${label} · ${rows.filter(row=>row.status===state).length}</option>`).join("");
  return `<div data-service-map>
    <div class="sm-intro"><strong>${esc(view.name)}</strong>
      <button type="button" class="btn small" data-action="preview_service_map"
        data-payload="${esc(JSON.stringify({project:view.project,page:view.page ?? 1}))}">刷新目录</button></div>
    <p class="sm-policy">仅展示当前授权范围内的服务目录。核实结果不改变历史交付。场景供复验参考，实际结果以联调回执为准。${view.can_review===true ? "" : "当前仅可查看。"}</p>
    ${view.message ? `<p data-map-message role="status">${esc(view.message)}</p>` : ""}
    ${view.limited ? '<p class="sm-alert">本次仅展示部分关联场景，请前往需求中心核对其余场景。</p>' : ""}
    ${pagination(view,ui)}
    ${rows.length ? `<div class="sm-tools">
      <input id="service-map-query" type="search" value="${esc(view.query)}"
        aria-label="搜索跨项目依赖" placeholder="搜索本页项目、仓库、接口或场景" autocomplete="off">
      <select id="service-map-status" aria-label="按核实状态筛选"><option value="all">全部状态</option>${choices}</select>
      <select id="service-map-direction" aria-label="按依赖方向筛选">
        <option value="all">全部方向</option><option value="provider">我方提供</option><option value="consumer">我方使用</option>
      </select>
      <small role="status" data-map-count>本页 ${rows.length} 项</small>
      <button class="btn small subtle" type="button" data-map-reset>清空筛选</button>
    </div>
    <p class="empty" hidden data-map-no-match>本页没有匹配的依赖，请尝试其他关键词或清空筛选。</p>
    ${rows.map(row=>relationship(view,row,ui)).join("")}` :
    empty(view.page>1 ? "此页暂无依赖，请返回上一页。" : "当前范围内没有匹配的跨项目依赖。请先在两个项目的「服务核对」中核实接口与调用，或事件的发布与订阅。")}
  </div>`;
}

export function bindServiceMap(root) {
  const panel=root.matches?.("[data-service-map]") ? root : root.querySelector("[data-service-map]");
  const query=panel?.querySelector("#service-map-query");
  if (!query || panel.dataset.bound) return;
  panel.dataset.bound="true";
  const status=panel.querySelector("#service-map-status");
  const direction=panel.querySelector("#service-map-direction");
  const rows=[...panel.querySelectorAll("[data-map-row]")].map(node=>[node,node.textContent.toLowerCase()]);
  const filter=()=>{
    const terms=query.value.toLowerCase().trim().split(/\s+/);
    let count=0;
    for (const [node,value] of rows) {
      node.hidden=(status.value!=="all" && node.dataset.status!==status.value)
        || (direction.value!=="all" && node.dataset.direction!==direction.value)
        || !terms.every(term=>value.includes(term));
      if (!node.hidden) count++;
    }
    panel.querySelector("[data-map-count]").textContent=`本页 ${count} / ${rows.length} 项`;
    panel.querySelector("[data-map-no-match]").hidden=count>0;
  };
  query.addEventListener("input",filter);
  for (const select of [status,direction]) select.addEventListener("change",filter);
  panel.querySelector("[data-map-reset]").addEventListener("click",()=>{
    query.value="";
    status.value=direction.value="all";
    filter();
    query.focus();
  });
  panel.addEventListener("input",({target})=>{
    if (target.name==="note") target.setCustomValidity(target.value.trim() ? "" : "请填写具体依据");
  });
  filter();
}
