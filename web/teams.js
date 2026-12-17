// Keep all selections scoped to an access-filtered product and a concrete requirement revision.
export function teamRoute(...parts) {
  return ["teams", ...parts.filter(v=>v!=null).map(encodeURIComponent)].join("/");
}

export function availableProjects(data) {
  const linked = new Set(data.product_teams.flatMap(t=>t.projects));
  return Object.values(data.projects).filter(p=>!linked.has(p.id));
}

export function teamContext(data, [,product,req,v,position]) {
  const teams=data.product_teams;
  const team=product ? teams.find(t=>t.id===product) : teams[0];
  if (!team) return {invalid:!!product};
  const projects=team.projects.map(id=>data.projects[id]).filter(Boolean);
  const requirements=Object.values(data.requirements).filter(r=>team.projects.includes(r.project));
  const requirement=req ? requirements.find(r=>r.id===req) : requirements[0];
  const revision=v ? requirement?.revisions.find(row=>String(row.number)===v) : requirement?.revisions.at(-1);
  const roles=data.team_roles;
  const role=position ? roles.find(r=>r.id===position) : roles[0];
  if ((req && !requirement) || (v && !revision) || !role) return {invalid:true};
  const project=projects.find(p=>p.id===requirement?.project) ?? projects[0];
  return {team,projects,project,requirements,requirement,revision,role,roles};
}

const option=(id,label,active,esc)=>`<option value="${esc(id)}"${id===active?" selected":""}>${esc(label)}</option>`;
const teamSelect=(teams,active,esc)=>teams.map(t=>option(t.id,t.name,active,esc)).join("");

export function productField(data,active,esc) {
  return `<label>业务线产品<select name="product"><option value="">随项目新建同名产品团队</option>
    ${teamSelect(data.product_teams,active,esc)}</select></label>`;
}

export function teamDialog(name,data,payload,{esc,dialog}) {
  const projects=availableProjects(data);
  if (name==="ui:team_register") {
    dialog("登记业务线产品","register_product",
      `<label>产品名称<input name="name" maxlength="100" required placeholder="例如，门店履约"></label>
       <label>产品定位<textarea name="purpose" maxlength="1000" required placeholder="服务谁，解决什么问题，如何判断业务目标达成"></textarea></label>
       ${projects.length?`<fieldset class="tm-checks"><legend>关联已有项目（可选）</legend>
         ${projects.map(p=>`<label><input type="checkbox" name="projects" value="${esc(p.id)}"${p.id===payload.project?" checked":""}>${esc(p.name)}</label>`).join("")}</fieldset>`:""}
       <p class="micro">登记后建立需求、产品、研发、测试四个岗位和交付模板。代码与测试环境权限仍按项目授予。</p>`,
      {},"登记并组建团队");
  } else {
    const team=data.product_teams.find(t=>t.id===payload.product);
    if (!team || !projects.length) return;
    dialog("关联已有项目","link_product_project",
      `<p>项目将归入「${esc(team.name)}」，保留现有授权。</p>
      <label>项目<select name="project">${projects.map(p=>option(p.id,p.name,null,esc)).join("")}</select></label>`,
      {product:team.id,expected_revision:team.revision},"确认关联");
  }
}

const states={empty:"待编写",draft:"草稿",shared:"已共享",stale:"待复核",restricted:"受限"};
const icons={
  intake:"M5 4h14v16H5zM9 9h6M9 13h4M9 17h2",
  product:"m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  engineering:"m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  qa:"m12 2 8 4v6c0 5-5 8-8 10-3-2-8-5-8-10V6zM8 12l3 3 5-6"
};
const icon=r=>`<svg width="20" height="20" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
  stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[r.id]}"/></svg>`;
const stamp=stage=>`<span class="tm-state tm-${stage.status}">${states[stage.status]}</span>`;

function positions(ctx,esc,view) {
  const {team,roles,role,requirement,revision}=ctx;
  return `<div class="tm-roles">${roles.map(r=>{
    const stage=view?.stages.find(s=>s.role===r.id);
    const active=stage && role===r;
    const tag=stage?"a":"article";
    return `<${tag} class="tm-role tm-${r.id}" ${stage?`data-team-role="${esc(r.id)}" href="#${teamRoute(team.id,requirement.id,revision.number,r.id)}"`:""}
      ${active?'aria-current="step"':""}>
      <div><span>${icon(r)}${esc(r.name)}</span>${stage?stamp(stage):""}</div>
      <strong>${esc(r.output)}</strong>
      ${stage?"":`<p>${esc(r.duty)}</p>`}
    </${tag}>`;
  }).join("")}</div>`;
}

function projectLinks({team,projects},ui) {
  const {esc,btn,canEdit,isOwner}=ui;
  if (!projects.length) return "";
  return `<details class="card tm-projects"><summary>关联项目 · ${projects.length}</summary>
    ${projects.map(p=>`<div><strong>${esc(p.name)}</strong>
      <span>${esc(p.repos?.map(r=>r.name).join(" · "))}</span>
      <div class="actions">${btn("新建需求","ui:create",{project:p.id},"small",canEdit())}
      ${btn("岗位授权","ui:manage_project_access",{project:p.id},"small",isOwner())}</div></div>`).join("")}</details>`;
}

export function teamPage(data,ctx,ui) {
  const {esc,btn,link,heading,isOwner,canEdit}=ui;
  const {team,project,requirements,requirement:req,revision:v,role}=ctx;
  const register=btn("登记业务线产品","ui:team_register",{},team?"":"primary",isOwner());
  if (ctx.invalid) return heading("产品团队","产品、需求或版本不存在，或超出当前授权。",link("返回产品团队","teams"));
  if (!team) return `<div class="tm">${heading("产品团队","每个业务线产品拥有一支持续协作的研发团队。",register)}
    <div class="tm-welcome"><h2>${isOwner()?"从第一条业务线开始":"暂无可见的业务线产品"}</h2>
    <p>${isOwner()?"登记产品后，自动建立下方四个岗位与标准模板。项目和仓库可稍后关联，执行权限另行配置。":"请联系空间管理员核对项目授权。"}</p></div>
    ${positions({roles:data.team_roles},esc)}</div>`;
  const add=`${btn("关联已有项目","ui:team_link",{product:team.id},"small",isOwner() && !!availableProjects(data).length)}
    ${btn("从模板创建","ui:project",{product:team.id,mode:"new"},"small",isOwner())}
    ${btn("接入已有业务","ui:project",{product:team.id,mode:"existing"},"small",isOwner())}`;
  const selector=`<label class="tm-select">业务线产品<select id="team-product">
    ${teamSelect(data.product_teams,team.id,esc)}</select></label>`;
  return `<div class="tm">
    ${heading("产品团队","四岗按标准模板共享版本化交付物。执行权限按项目单独授予。",selector+register)}
    <section class="tm-profile">
      <div class="tm-intro"><div><h2>${esc(team.name)}</h2><span>负责人 · ${esc(team.owner?.name || "暂未指定")}</span></div>
        <p>${esc(team.purpose || "随项目登记的产品团队")}</p></div>
      <div class="actions">${add}</div>
    </section>
    ${req?`<div class="tm-filter">
      <label>需求<select id="team-requirement">${requirements.map(r=>option(r.id,`${data.projects[r.project].name} · ${r.title}（${r.id}）`,req.id,esc)).join("")}</select></label>
      <label>版本<select id="team-version">${req.revisions.map(row=>option(row.number,`v${row.number} · ${row.status==="confirmed"?"已确认":"草稿"}`,v.number,esc)).join("")}</select></label>
      <div class="actions">${link("需求详情",`requirements/${encodeURIComponent(req.id)}/${v.number}`,"small")}
        ${btn("新建需求","ui:create",{project:req.project},"primary small",canEdit())}</div></div>
      <div data-team-board><p role="status">正在读取岗位交付物…</p></div>`:
      `<div class="tm-welcome"><h2>${project?"开始编写第一份需求":"项目接入后即可协作"}</h2>
      <p>${project?`${esc(project.name)} 暂无可见需求。`:"每个项目单独授权，登记产品不会授予仓库操作权限。"}</p>
      ${project?btn("新建需求","ui:create",{project:project.id},"primary",canEdit()):""}</div>
      ${positions(ctx,esc)}`}
    ${projectLinks(ctx,ui)}</div>`;
}

function values(role,fields,esc) {
  return `<dl class="tm-values">${role.fields.map(({id,label})=>
    `<dt>${esc(label)}</dt><dd>${esc(fields?.[id] || "待补充")}</dd>`).join("")}</dl>`;
}

function signature(row,{esc,time}) {
  return `第 ${esc(row.revision)} 版 · ${row.status==="shared"?"已共享":"草稿"} · ${esc(row.author.name)} · ${esc(time(row.at))}`;
}

function referenceNames(row,roles,esc) {
  return (row?.upstream??[]).filter(r=>r.revision>0).map(r=>`${esc(roles.find(s=>s.id===r.role)?.output)} 第 ${esc(r.revision)} 版`).join("、");
}

function inputs(view,{role,roles},stage,ui) {
  const {esc}=ui;
  const previous=roles.slice(0,roles.indexOf(role)).reverse();
  if (!previous.length || stage.status==="restricted") return "";
  const sources=previous.map((item,index)=>{
    const source=view.stages.find(s=>s.role===item.id);
    if (!source || source.status==="restricted") return "";
    const ref=stage.history.at(-1)?.upstream?.find(r=>r.role===item.id);
    const current=source.status==="shared"?source.history.at(-1):null;
    const frozen=ref && source.history.find(r=>r.revision===ref.revision);
    const former=frozen && frozen.revision!==current?.revision && frozen.status==="shared";
    return `<details ${index===0?"open":""}>
      <summary>${esc(item.output)} · ${current?`第 ${esc(current.revision)} 版`:"待上游共享"}</summary>
      ${current?`<p class="micro">${signature(current,ui)}</p>${values(item,current.fields,esc)}`:""}
      ${former?`<details><summary>上次引用 · 第 ${esc(frozen.revision)} 版</summary>${values(item,frozen.fields,esc)}</details>`:""}
      </details>`;
  }).join("");
  return sources?`<section data-team-inputs><h3>上游共享</h3>${sources}</section>`:"";
}

function positionSummary(ctx,{esc,btn,isOwner}) {
  const {role,team,project}=ctx;
  const position=team.positions.find(r=>r.id===role.id);
  const ready=position?.ready.includes(project.id);
  const employees=position?.employees.map(e=>e.name).join("、");
  return `<section><h3>${esc(role.name)} · ${esc(project.name)}</h3><p>${esc(role.duty)}</p>
    <p class="tm-owner">AI 员工 · ${esc(employees || role.roles.join("、"))}</p>
    <p class="micro">${ready?"本项目执行授权已就绪":"执行授权待核对"}</p>
    ${btn("核对岗位授权","ui:manage_project_access",{project:project.id},"small subtle",isOwner())}</section>`;
}

const memoryUrl=(team,row)=>"#"+teamRoute(team.id,row.requirement,row.version,row.role);
const memoryTitle=row=>`${row.title} · v${row.version}`;
const memoryVersion=row=>row.label+(row.revision ? ` · 第 ${row.revision} 版`:"");

export function reviewNotices(teams,roles,esc) {
  const links=teams.flatMap(team=>(team.reviews||[]).map(row=>{
    const name=roles.find(r=>r.id===row.role)?.name;
    if (!name) return "";
    return `<a data-memory="notice" href="${esc(memoryUrl(team,row))}">
      <strong>${esc(name)}</strong><span>${teams.length>1?esc(team.name)+" · ":""}${esc(memoryTitle(row))}
      <small>${esc(row.reason)}</small></span><span aria-hidden="true">›</span></a>`;
  })).filter(Boolean);
  return links.length ? `<section class="tm-reviews" aria-label="岗位待复核">
    <h3>岗位待复核 · ${links.length} 项</h3><div tabindex="0" aria-label="待复核事项">${links.join("")}</div></section>` : "";
}

function memoryExcerpt(lines,terms) {
  for (const [key,value] of lines) {
    const text=value.toLocaleLowerCase();
    for (const term of terms) {
      const index=text.indexOf(term);
      if (index!==-1) return key+" · "+(index>18?"…":"")+value.slice(Math.max(0,index-18),index+110);
    }
  }
  return lines[0]?.[1].slice(0,120);
}

function memoryItem(row,ctx,ui,{reference=false,editor=false,terms=[]}={}) {
  const {esc,time}=ui;
  const project=ctx.projects.find(p=>p.id===row.project);
  const lines=Object.entries(row.fields).filter(([,value])=>value);
  const details=lines.map(([key,value])=>`<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("");
  const source=`${project?.name || ""} · ${row.requirement}`+(row.at?" · "+time(row.at):"");
  return `<details class="tm-memory-item" data-memory="${reference?"reference":"item"}">
    <summary>
      <span class="tm-memory-label">${esc(memoryVersion(row))}</span>
      ${row.current?"":'<span class="tm-state">历史，供核对</span>'}
      <strong>${esc(memoryTitle(row))}</strong>
      <small>${esc(reference?row.reason:source)}</small>
      ${!reference && lines.length?`<span class="tm-memory-excerpt">${esc(memoryExcerpt(lines,terms))}</span>`:""}
    </summary>
    ${reference?`<p class="micro">${esc(source)}</p>`:""}
    <dl class="tm-values">${details}</dl>
    ${editor?"":`<div class="actions">
      <a data-memory="source" href="${esc(memoryUrl(ctx.team,row))}">查看来源岗位 →</a>
      ${row.kind==="decision"?`<a href="#requirements/${encodeURIComponent(row.requirement)}/${esc(row.version)}">查看需求原文 →</a>`:""}
    </div>`}
  </details>`;
}

export function memoryResults(items,ctx,ui,{query="",kind="",current=false}={}) {
  const terms=query.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  const found=items.filter(row=>{
    if ((current && !row.current) || (kind && row.kind!==kind)) return false;
    const project=ctx.projects.find(p=>p.id===row.project);
    const text=[project?.name,row.requirement,memoryTitle(row),memoryVersion(row),
      ...Object.keys(row.fields),...Object.values(row.fields)].join(" ").toLocaleLowerCase();
    return terms.every(term=>text.includes(term));
  });
  return `<p class="micro" role="status">${found.length} 条记录</p>` +
    (found.length ? found.map(row=>memoryItem(row,ctx,ui,{terms})).join("") :
    `<p class="empty">${items.length?"没有匹配的记录，请调整关键词或筛选条件。":"尚无可见记录。共享岗位产出或取得交付回执后自动记录。"}</p>`);
}

function openMemory(items,ctx,ui) {
  ui.evidenceDialog("团队知识库",`<section class="tm-library">
    <p>${ui.esc(ctx.team.name)} · 仅显示有权查看的项目。历史结论与回执仅供核对。</p>
    <div class="tm-memory-filter">
      <input data-memory="search" type="search" aria-label="搜索团队知识" autocomplete="off"
        maxlength="120" placeholder="搜索规则、决策、项目或提交组">
      <select aria-label="记录类型"><option value="">全部类型</option><option value="output">岗位产出</option><option value="decision">产品知识</option><option value="receipt">交付回执</option></select>
      <label><input type="checkbox">仅有效来源</label>
    </div><div data-memory="results"></div></section>`);
  const panel=document.getElementById("dialog");
  const library=panel.querySelector(".tm-library");
  const search=library.querySelector("[data-memory=search]");
  const results=library.querySelector("[data-memory=results]");
  function refresh() {
    results.innerHTML=memoryResults(items,ctx,ui,{query:search.value,
      kind:library.querySelector("select").value,current:library.querySelector("[type=checkbox]").checked});
    results.scrollTop=0;
  }
  library.addEventListener("input",refresh);
  library.addEventListener("click",e=>{
    if (e.target.closest("a")) panel.close();
  });
  panel.addEventListener("close",()=>library.remove(),{once:true});
  refresh();
  search.focus({preventScroll:true});
}

function memories(view,ctx,ui) {
  if (!view.memory) return "";
  const {items,reviews}=view.memory;
  return `<div class="tm-memory-bar">
    <button data-memory="open" type="button" class="btn small light">
      <svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
        <path d="M12 6C8 3 5 4 2 4v15c4-.5 7 0 10 2 3-2 6-2.5 10-2V4c-3 0-6-1-10 2v15"/></svg>
      团队知识库 <span>${items.length}</span></button>
    <span class="micro">已核对条款、共享产出与交付回执自动归档 · 后续需求按岗位引用</span>
  </div>${reviewNotices([{...ctx.team,reviews}],ctx.roles,ui.esc)}`;
}

function pinned(row,ui,items=[]) {
  if (!row?.references?.length) return "";
  const {esc}=ui;
  const previous=row.references.map(ref=>{
    const label=esc(memoryTitle(ref)+" · "+memoryVersion(ref)+" · "+ref.requirement);
    const source=items.find(entry=>entry.id===ref.id && entry.digest===ref.digest);
    if (!source) return `<p>${label}</p>`;
    const text=Object.entries(source.fields).map(([key,value])=>`<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("");
    return `<details><summary>${label}</summary><dl class="tm-values">${text}</dl></details>`;
  });
  return `<div class="tm-pinned"><strong>保存时引用</strong>${previous.join("")}</div>`;
}

function references(stage,ctx,ui,editor=false) {
  if (stage.status==="restricted" || !stage.references?.length) return "";
  return `<section data-memory="references">
    <h3>本岗自动引用 · ${stage.references.length}</h3>
    <p class="micro">对照本版需求核实适用范围。历史回执不能证明本版通过。</p>
    ${stage.references.map(row=>memoryItem(row,ctx,ui,{reference:true,editor})).join("")}</section>`;
}

function outputHistory(stage,ctx,ui) {
  const {role,roles}=ctx;
  if (stage.history.length<2) return "";
  return `<details class="tm-history"><summary>历史记录 · ${stage.history.length-1}</summary>
    ${stage.history.slice(0,-1).reverse().map(row=>`<details><summary>${signature(row,ui)}</summary>
      <p class="micro">${referenceNames(row,roles,ui.esc)}</p>${pinned(row,ui)}${values(role,row.fields,ui.esc)}</details>`).join("")}</details>`;
}

export function teamOutput(view,ctx,ui) {
  const {esc,btn}=ui;
  const {role,roles}=ctx;
  const stage=view.stages.find(s=>s.role===role.id);
  const restricted=stage.status==="restricted";
  const current=restricted?null:stage.history.at(-1);
  const editable=view.latest && view.editable && stage.can_edit && !restricted;
  const label=({empty:"编写交付物",draft:"继续编写",shared:"修订交付物",stale:"重新核对"})[stage.status];
  const refs=referenceNames(current,roles,esc);
  const notice=!restricted && (stage.review_reason || stage.status==="stale") ?
    `<p data-team-stale>${esc(stage.review_reason || "上游依据已变更，请对照最新共享内容核对后重新共享。")}</p>` : "";
  const active=`<div class="tm-work">
    <article class="card tm-document">
      <header><div><h2>${esc(role.output)} ${stamp(stage)}</h2>
        <p class="micro">${current?signature(current,ui):esc(role.duty)}</p></div>
        <div class="actions"><button class="btn small subtle" type="button" data-team-refresh>刷新</button>
          ${editable?btn(label,"ui:team_edit",{},"primary"):""}</div></header>
      ${notice}
      <p class="micro tm-note">草稿对有权成员可见。共享仅供团队引用，正式审批、仓库检查与测试仍须单独完成。</p>
      ${stage.blocked?`<p class="tm-tip">${esc(stage.blocked)}</p>`:""}
      ${refs?`<p class="tm-refs">已引用 · ${refs}</p>`:""}
      ${restricted?"":current?values(role,current.fields,esc):
        `<dl class="tm-values tm-template">${role.fields.map(f=>`<dt>${esc(f.label)}</dt><dd>${esc(f.hint)}</dd>`).join("")}</dl>`}
      ${pinned(current,ui,stage.review_reason?view.memory?.items:[])}
      ${restricted?"":outputHistory(stage,ctx,ui)}
    </article>
    <aside class="card tm-context">${references(stage,ctx,ui)}${inputs(view,ctx,stage,ui)}
      ${!restricted && stage.sources.length?`<section><h3>本版依据</h3>${stage.sources.map(s=>`<p>${esc(s)}</p>`).join("")}</section>`:""}
      ${positionSummary(ctx,ui)}</aside>
    </div>`;
  return memories(view,ctx,ui)+positions(ctx,esc,view)+active;
}

export function teamEditBody(view,ctx,stage,ui) {
  const {esc}=ui;
  const row=stage.history.at(-1);
  const {requirement,revision,role}=ctx;
  const suggest=role.fields.some(f=>stage.suggestions[f.id]);
  const fields=role.fields.map(f=>`<label>${esc(f.label)}<textarea data-team-field="${esc(f.id)}" name="${esc(f.id)}" maxlength="2000"
    rows="3" placeholder="${esc(f.hint)}">${esc(row?.fields[f.id])}</textarea></label>`).join("");
  return `<form class="form" data-form="team-output">
    <div class="tm-scroll">
      <strong>${esc(requirement.title)} · v${esc(revision.number)}</strong>
      <p class="micro">${esc(role.duty)}</p>
      ${references(stage,ctx,ui,true)}
      ${inputs(view,ctx,stage,ui)}
      ${stage.blocked?`<p class="tm-tip">${esc(stage.blocked)}</p>`:""}
      ${stage.review_reason?`<p data-team-stale>${esc(stage.review_reason)}</p>${pinned(row,ui,view.memory?.items)}`:
        stage.status==="stale"?'<p data-team-stale>原稿已保留。请按上游最新共享内容重新核对。</p>':""}
      <div class="tm-suggest"><span class="micro" role="status">${stage.can_draft ?
        "本机 Qwen 使用产品定位、本版需求原文、岗位依据和有权引用的团队知识，不发送到云端。仅填空白，请核对。" :
        esc(stage.draft_blocked || "仅填入有依据的空白字段，请逐项核对。")}</span>
        ${suggest?'<button type="button" class="btn small light" data-team-fill>填入建议</button>':""}
        ${stage.can_draft?'<button type="button" class="btn small light" data-team-draft>本机 Qwen 起草</button>':""}</div>
      ${fields}
      ${stage.review_reason && stage.can_share?`<label class="checkbox tm-review-check"><input type="checkbox" name="reviewed" data-memory="review">已核对变更、引用和本岗内容</label>`:""}
    </div>
    <footer><p role="alert" hidden></p>
      <div><span class="micro">${stage.can_share?"团队可见，共享后供下游引用":"可先保存草稿"}</span>
        <button class="btn" type="submit" data-team-save>保存草稿</button>
        ${stage.can_share?`<button class="btn primary" type="submit" data-team-share>确认共享</button>`:""}</div>
    </footer>
  </form>`;
}

export function teamPayload(view,role,stage,values,status) {
  return {requirement:view.requirement,version:view.version,role:role.id,status,expected_revision:stage.revision,
    ...(stage.review_reason && status==="shared" && values.get("reviewed")==="on" ? {reviewed:true} : {}),
    token:stage.token,fields:Object.fromEntries(role.fields.map(f=>[f.id,values.get(f.id)]))};
}

export async function mountTeam(root,ctx,ui) {
  const {requirement,revision,team,role}=ctx;
  const key={requirement:requirement.id,version:revision.number};
  let view;
  let pending=0;
  async function read(library=false) {
    const request=++pending;
    try {
      const response=await ui.request("preview_team_outputs",key);
      if (!root.isConnected || request!==pending) return;
      if (response.product!==team.id || response.requirement!==key.requirement || response.version!==key.version)
        throw new Error("归属已变化，请刷新产品团队。");
      view=response;
      root.innerHTML=teamOutput(view,ctx,ui);
      if (library && !document.querySelector("dialog[open]")) openMemory(view.memory.items,ctx,ui);
    } catch (error) {
      if (!root.isConnected || request!==pending) return;
      if (error.status===401) return ui.expire();
      if ([403,404].includes(error.status)) return ui.denied();
      root.innerHTML=`<p class="tm-tip" role="alert">${ui.esc(error.message)}</p>`;
    }
  }
  root.addEventListener("click",event=>{
    if (event.target.closest("[data-memory=open]")) return read(true);
    if (event.target.closest("[data-team-refresh]")) {
      root.innerHTML='<p role="status">正在读取最新交付物…</p>';
      return read();
    }
    if (!event.target.closest('[data-action="ui:team_edit"]') || !view) return;
    const stage=view.stages.find(s=>s.role===role.id);
    const snapshot=view;
    ui.evidenceDialog(role.output,teamEditBody(snapshot,ctx,stage,ui));
    const panel=document.getElementById("dialog");
    const form=panel.querySelector("[data-form=team-output]");
    const error=form.querySelector("[role=alert]");
    const fields=[...form.querySelectorAll("[data-team-field]")];
    const firstMissing=()=>fields.find(t=>!t.value.trim());
    let dirty=false, stale=false, closed=false;
    const beforeLeave=e=>{if (dirty && root.isConnected && panel.open) {e.preventDefault(); e.returnValue=true;}};
    const cancel=e=>{
      if (form.inert || (dirty && !window.confirm("放弃尚未保存的交付物内容？"))) e.preventDefault();
    };
    panel.addEventListener("cancel",cancel);
    window.addEventListener("beforeunload",beforeLeave);
    const cleanup=()=>{
      if (root.isConnected && panel.open) return;
      closed=true;
      window.removeEventListener("beforeunload",beforeLeave);
      window.removeEventListener("hashchange",cleanup);
      panel.removeEventListener("cancel",cancel);
    };
    window.addEventListener("hashchange",cleanup);
    panel.addEventListener("close",()=>{cleanup();if (stale && root.isConnected) void read();},{once:true});
    const fill=form.querySelector("[data-team-fill]");
    const draft=form.querySelector("[data-team-draft]");
    let generating=false;
    function update() {
      if (draft) draft.disabled=generating || stale || !firstMissing();
      dirty=true;
      if (fill) fill.disabled=stale || !fields.some(t=>!t.value.trim() && stage.suggestions[t.name]);
      if (!stale) error.hidden=true;
    }
    form.addEventListener("input",update);
    if (fill) {
      fill.disabled=!fields.some(t=>!t.value.trim() && stage.suggestions[t.name]);
      fill.addEventListener("click",()=>{
        for (const input of fields) {
          if (!input.value.trim() && stage.suggestions[input.name]) input.value=stage.suggestions[input.name];
        }
        update();
        (firstMissing() || fields[0]).focus();
      });
    }
    const warn=message=>{error.hidden=false;error.textContent=message;};
    async function failure(e) {
      if (closed || !root.isConnected || !panel.open) return;
      if (e.status===401) return ui.expire();
      if ([403,404].includes(e.status)) {
        panel.close();
        panel.replaceChildren();
        return ui.denied();
      }
      stale=e.status===409;
      if (stale) {
        form.querySelectorAll("button").forEach(b=>b.disabled=true);
        warn(e.message+" 请复制未保存的内容，关闭后核对最新版。");
      } else warn(e.message);
    }
    if (draft) {
      draft.disabled=!firstMissing();
      draft.addEventListener("click",async()=>{
        const empty=fields.filter(t=>!t.value.trim());
        const pending=form.querySelectorAll("button[type=submit]");
        const hint=form.querySelector("[role=status]");
        generating=true;
        draft.disabled=true;
        pending.forEach(b=>b.disabled=true);
        error.hidden=true;
        hint.textContent="本机 Qwen 正在整理依据，已填写的内容不会被替换。";
        try {
          const result=await ui.request("draft_team_output",{...key,role:role.id,token:stage.token});
          if (closed || !panel.open || !root.isConnected) return;
          if (result.token!==stage.token || result.role!==role.id || result.model!=="local-qwen")
            throw new Error("起草结果与当前岗位不符，请刷新后核对。");
          let count=0;
          for (const input of empty) {
            const value=result.fields?.[input.name];
            if (!input.value.trim() && typeof value==="string" && value.trim() && value.length<=2000) {
              input.value=value;
              count++;
            }
          }
          if (count) update();
          hint.textContent=count ? "本机已填入 "+count+" 项草稿，请核对后保存。" : "暂无可以填入的内容，请手动补充。";
        } catch (e) {
          hint.textContent="本机起草未完成，没有切换到外部模型。";
          await failure(e);
        } finally {
          generating=false;
          draft.disabled=stale || !firstMissing();
          pending.forEach(b=>b.disabled=stale);
        }
      });
    }
    form.addEventListener("submit",async ev=>{
      ev.preventDefault();
      ev.stopPropagation();
      if (stale || form.inert || generating) return;
      const status=ev.submitter?.hasAttribute("data-team-share")?"shared":"draft";
      if (status==="shared" && firstMissing()) {
        firstMissing().focus();
        return warn("共享前请补齐所有标准字段。");
      }
      const review=form.querySelector("[data-memory=review]");
      if (status==="shared" && review && !review.checked) {
        review.focus();
        return warn("请先核对变更并勾选复核确认。");
      }
      if (!fields.some(x=>x.value.trim())) return warn("请至少填写一项内容。");
      form.inert=true;
      try {
        const payload=teamPayload(snapshot,role,stage,new FormData(form),status);
        const result=await ui.request("save_team_output",payload);
        if (!root.isConnected) return;
        dirty=false;
        panel.close();
        view=result;
        root.innerHTML=teamOutput(view,ctx,ui);
        ui.notify(status==="shared"?"交付物已共享":"草稿已保存");
      } catch (e) {
        await failure(e);
      } finally {form.inert=false;}
    });
    (firstMissing() || fields[0]).focus({preventScroll:true});
  });
  await read();
}
