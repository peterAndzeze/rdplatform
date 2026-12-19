import {repairCards,repairCommand,networkCommand,collectionSheet} from "./project-repair.js";
import {impactPanel,incomingPanel,javaEvidence} from "./decision-graph.js";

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
  const requirements=Object.values(data.requirements).filter(r=>projects.some(p=>p.id===r.project));
  const requirement=req ? requirements.find(r=>r.id===req) : requirements[0];
  const revision=v ? requirement?.revisions.find(row=>String(row.number)===v) : requirement?.revisions.at(-1);
  const roles=data.team_roles;
  const role=position ? roles.find(r=>r.id===position) : roles[0];
  if ((req && !requirement) || (v && !revision) || !role) return {invalid:true};
  const project=projects.find(p=>p.id===requirement?.project) ?? projects[0];
  const runs=Object.values(data.runs??{}).filter(r=>team.projects.includes(data.requirements[r.requirement]?.project));
  const run=runs.find(r=>r.requirement===requirement?.id && r.version===revision?.number);
  return {team,projects,project,requirements,requirement,revision,role,roles,run,runs,workspace:data.workspace,owner:data.actor?.role==="owner"};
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
  return `<div class="tm-roles" role="group" aria-label="选择团队岗位">${roles.map(r=>{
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
  // Team setup is available in the product overview. Keep role work focused on one revision.
  return `<div class="tm ps-outputs">
    ${heading("岗位产出",team.name+" · "+(project?.name||""),link("产品工作空间",teamRoute(team.id,"space",project?.id)))}
    ${req?`<div class="tm-filter">
      <label>需求<select id="team-requirement">${requirements.map(r=>option(r.id,`${data.projects[r.project].name} · ${r.title}（${r.id}）`,req.id,esc)).join("")}</select></label>
      <label>版本<select id="team-version">${req.revisions.map(row=>option(row.number,`v${row.number} · ${row.status==="confirmed"?"已确认":"草稿"}`,v.number,esc)).join("")}</select></label>
      <div class="actions">${link("需求详情",`requirements/${encodeURIComponent(req.id)}/${v.number}`,"small")}
        ${btn("新建需求","ui:create",{project:req.project},"primary small",canEdit())}</div></div>
      ${ui.journey?.(req,v.number)??""}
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
  const roster=position?.projects?.[project.id];
  const ready=roster?.execution_ready ?? position?.ready.includes(project.id);
  const employees=(roster?.employees ?? position?.employees ?? []).map(e=>e.name).join("、");
  return `<section><h3>${esc(role.name)} · ${esc(project.name)}</h3><p>${esc(role.duty)}</p>
    <p class="tm-owner">AI 员工 · ${esc(employees || role.roles.join("、"))}</p>
    <p class="micro">${ready?"本项目执行授权已就绪":esc(roster?.blocked || "执行授权待核对")}</p>
    ${btn("核对岗位授权","ui:manage_project_access",{project:project.id},"small subtle",isOwner())}</section>`;
}

const memoryUrl=(team,row)=>"#"+teamRoute(team.id,row.requirement,row.version,row.role);
const promoted=row=>row.kind==="promotion";
const memoryTitle=row=>promoted(row) ? row.title || row.label : `${row.title} · v${row.version}`;
const visibleFields=row=>Object.entries(row.fields).filter(([k,v])=>v &&
  (!promoted(row) || ["业务规则","适用范围","匹配关键词"].includes(k)));
const memoryVersion=row=>row.label+(!promoted(row) && row.revision ? ` · 第 ${row.revision} 版`:"");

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
  const lines=visibleFields(row);
  const details=lines.map(([key,value])=>`<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("");
  const source=promoted(row)?"经独立审批的跨项目规则":`${project?.name || ""} · ${row.requirement}`+(row.at?" · "+time(row.at):"");
  return `<details class="tm-memory-item" data-kind="${esc(row.kind)}" data-memory="${reference?"reference":"item"}">
    <summary>
      <span class="tm-memory-label">${esc(memoryVersion(row))}</span>
      ${row.current?"":'<span class="tm-state">历史，供核对</span>'}
      <strong>${esc(memoryTitle(row))}</strong>
      <small>${esc(reference && !promoted(row)?row.reason:source)}</small>
      ${!reference && lines.length?`<span class="tm-memory-excerpt">${esc(memoryExcerpt(lines,terms))}</span>`:""}
    </summary>
    ${reference && !promoted(row)?`<p class="micro">${esc(source)}</p>`:""}
    <dl class="tm-values">${details}</dl>
    ${editor || promoted(row) || !row.requirement || !row.version?"":`<div class="actions">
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
    const text=[...(promoted(row)?[]:[project?.name,row.requirement]),memoryTitle(row),memoryVersion(row),
      ...visibleFields(row).flat()].join(" ").toLocaleLowerCase();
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
      <select aria-label="记录类型"><option value="">全部类型</option><option value="output">岗位产出</option><option value="decision">产品知识</option><option value="ruling">规则裁决</option><option value="promotion">跨项目规则</option><option value="receipt">交付回执</option></select>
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

// A promotion is deliberately a small, target-only projection, never a route to the source.
const ruleActions={
  resolve:["resolve_team_rule","裁决业务规则","确认裁决"],
  promote:["propose_team_rule","申请跨项目晋升","提交申请"],
  approve:["review_team_rule","审批跨项目规则","批准晋升"],
  reject:["review_team_rule","驳回晋升申请","确认驳回"],
  withdraw:["review_team_rule","停用跨项目规则","确认停用"],
};
const promotionStates={pending:"待审批",active:"生效中",stale:"依据已失效",rejected:"已驳回",withdrawn:"已停用"};
const choiceName=choice=>choice==="old"?"沿用原规则":"采用本版规则";

function compareRules(row,esc,choose=false) {
  const choices=["old","new"].map(key=>{
    const chosen=row.decision?.choice===key;
    const tag=choose?"label":"div";
    return `<${tag} class="tm-rule-side${chosen?" is-selected":""}">
      <strong>${choose?`<input type="radio" name="choice" value="${key}" required>`:""}
        ${key==="old"?"历史规则":"本版规则"}
        ${chosen?'<span class="tm-state tm-shared">已选</span>':""}</strong>
      <span>${esc(row[key])}</span>
      ${key==="old" && row.origin?`<small>${esc(row.origin)}</small>`:""}
    </${tag}>`;
  });
  return `<div class="tm-compare">${choices.join("")}</div>`;
}

function proposalSource(row,esc) {
  const lines=row.lines || [], evidence=row.evidence || [];
  if (!lines.length || lines.length!==evidence.length ||
      !lines.every(i=>Number.isSafeInteger(i) && i>0)) return "";
  return `<details class="tm-rule-source">
    <summary>${esc(row.kind || "本版依据")} · 原文第 ${lines.join("、")} 行</summary>
    ${evidence.map((source,i)=>`<p><b>${lines[i]}</b><span>${esc(source)}</span></p>`).join("")}
  </details>`;
}

function rulingDetails(d,{esc,time}) {
  return `<p class="tm-ruling"><strong>${choiceName(d.choice)}</strong> · ${esc(d.reason)}<small>${esc(d.by)} · ${esc(time(d.at))} · 第 ${esc(d.revision)} 次裁决</small></p>`;
}

function promotionDetails(row,{esc,time}) {
  return `<p class="tm-rule-text">${esc(row.rule)}</p>
    <dl class="tm-rule-facts">
      <dt>接收项目</dt><dd>${esc(row.target_name)}</dd>
      <dt>匹配关键词</dt><dd>${esc(row.keyword)}</dd>
      <dt>适用范围</dt><dd>${esc(row.scope)}</dd>
      <dt>申请人</dt><dd>${esc(row.applicant)} · ${esc(time(row.at))}</dd>
      ${row.reviewer?`<dt>处理记录</dt><dd>${esc(row.reviewer)} · ${esc(row.note)}</dd>`:""}
    </dl>`;
}

function ruleTargets(view,ctx,row) {
  const {targets,promotions}=view.governance;
  return targets.filter(t=>t.id!==view.project && ctx.projects.some(p=>p.id===t.id) &&
    !promotions.some(p=>p.target===t.id && p.subject===row.subject && ["pending","active"].includes(p.status)));
}

function availableActions(row,view,ctx) {
  const actions=[];
  if (!view.latest || !view.editable) return actions;
  if (row.can_decide) actions.push("resolve");
  if (row.can_propose && row.decision && ruleTargets(view,ctx,row).length) actions.push("promote");
  if (row.status==="pending" && row.can_review) actions.push("reject","approve");
  if (row.status==="active" && row.can_withdraw) actions.push("withdraw");
  return actions;
}

function ruleButtons(row,idx,view,ctx) {
  const actions=availableActions(row,view,ctx);
  return actions.length ? `<div class="actions">${actions.map(key=>{
    const label=key==="resolve" && row.decision?"重新裁决":ruleActions[key][1];
    const primary=key==="approve" || key==="promote" || (key==="resolve" && !row.decision);
    return `<button type="button" class="btn small${primary?" primary":""}" data-rule="${key}" data-row="${idx}">${label}</button>`;
  }).join("")}</div>`:"";
}

function rulePanel(view,ctx,ui) {
  const g=view.governance;
  if (!g || !(g.issues?.length || g.conflicts.length || g.promotions.length || g.history.length)) return "";
  const {esc}=ui;
  const issues=(g.issues||[]).map(item=>`<article data-rule="issue">
    <header><strong>${esc(item.subject)}</strong><span class="tm-state tm-stale">待澄清</span></header>
    <p>${esc(item.reason)}</p>${proposalSource(item,esc)}</article>`);
  const pending=g.conflicts.filter(c=>!c.decision).length;
  const conflicts=g.conflicts.map((c,i)=>{
    const hint=g.issues?.some(it=>it.subject===c.subject)?"请先核对术语定义并修订需求。":c.ambiguous ? "本版同一主题有多条不同提案，请先修订需求，每个主题只保留一条规则。" : !c.decision ? (!view.latest?"历史版本只读":ctx.revision.status==="draft"?
      "请先确认需求，再由有权成员裁决。":"裁决前请先核对新旧条款，暂不共享产品规格。"):
      c.can_decide && !c.can_propose && view.stages.find(stage=>stage.role==="product")?.status!=="shared"?
        "请核对产品规格，将选定的规则单独成行后再共享。":"";
    return `<article data-rule="conflict">
      <header><strong>${esc(c.subject)}</strong> <span class="tm-state ${c.decision?"tm-shared":"tm-stale"}">${c.decision?"已裁决":"待裁决"}</span></header>
      ${compareRules(c,esc)}${proposalSource(c,esc)}
      ${c.decision?rulingDetails(c.decision,ui):""}
      ${hint?`<p class="micro">${hint}</p>`:""}
      ${ruleButtons(c,i,view,ctx)}
    </article>`;
  });
  const approvals=g.promotions.map((p,i)=>`<article data-rule="promotion" data-status="${esc(p.status)}">
    <header><strong>${esc(p.subject)} · ${esc(p.target_name)}</strong>
      <span class="tm-state ${p.status==="active"?"tm-shared":p.status==="pending"?"tm-stale":""}">${esc(promotionStates[p.status])}</span></header>
    ${promotionDetails(p,ui)}
    ${p.status==="pending" && !p.can_review?'<p class="micro">等待另一位有权管理员独立审批，批准前不对目标项目生效。</p>':""}
    ${ruleButtons(p,i,view,ctx)}
  </article>`);
  return `<section class="card tm-rules">
    ${issues.length?`<h3>业务术语 · 请先修订原文</h3>${issues.join("")}`:""}
    ${conflicts.length?`<h3>业务规则对照${pending?` · ${pending} 项冲突待裁决`:""}</h3>${conflicts.join("")}`:""}
    ${g.history.length?`<details data-rule="history"><summary>裁决记录 · ${g.history.length}</summary>
      ${g.history.map(d=>`<div><strong>${esc(d.subject)}</strong> · ${esc(d.rule)}${rulingDetails(d,ui)}</div>`).join("")}</details>`:""}
    ${approvals.length?`<h3>跨项目晋升</h3>${approvals.join("")}`:""}
  </section>`;
}

export function ruleForm(action,row,view,ctx,ui) {
  const {esc}=ui;
  const reason=(label,name,placeholder)=>`<label>${label}
    <textarea name="${name}" required class="compact" maxlength="500" placeholder="${placeholder}"></textarea></label>`;
  let contents;
  if (action==="resolve") {
    contents=`<fieldset><legend>选择本版采用的规则</legend>${compareRules(row,esc,true)}</fieldset>${proposalSource(row,esc)}
      ${reason("裁决理由","reason","说明适用条件、判断依据与例外情况")}
      <p class="micro">${row.decision?"重新裁决会使依赖原结论的岗位重新复核。":"裁决后，请在产品规格中核对并共享选定的规则。"}</p>`;
  } else if (action==="promote") {
    contents=`<p class="tm-rule-text">${esc(row.decision.rule)}</p>
      <label>接收项目<select name="target" required><option value="">请选择接收项目</option>
        ${ruleTargets(view,ctx,row).map(p=>option(p.id,p.name,null,esc)).join("")}</select></label>
      <label>匹配关键词<input name="keyword" type="text" minlength="2" maxlength="40" required placeholder="请使用目标需求中的业务术语"></label>
      ${reason("适用范围","scope","说明规则适用的业务、条件和例外")}
      <p class="micro">批准后，目标项目可见规则、适用范围和关键词。请勿填写来源项目的内部信息。</p>`;
  } else {
    const label={approve:"批准理由",reject:"驳回理由",withdraw:"停用原因"}[action];
    contents=`${promotionDetails(row,ui)}
      ${reason(label,"note","说明本次处理依据")}
      <p class="micro">${{approve:"批准后，匹配的目标需求可引用这条规则。",
        reject:"驳回后，目标项目不会获得此规则。",
        withdraw:"停用后，目标项目停止引用，已使用该规则的岗位需要复核。"}[action]}</p>`;
  }
  return `<form class="form tm-rule-form" data-form="team-rule">
    <div class="tm-scroll"><strong>${esc(row.subject)}</strong>${contents}</div>
    <footer><p role="alert" hidden></p><button type="submit" data-rule="submit" class="btn primary">${ruleActions[action][2]}</button></footer>
  </form>`;
}

export function rulePayload(action,row,view,values) {
  const base={requirement:view.requirement,version:view.version,token:view.governance.token};
  if (action==="resolve") return {...base,conflict:row.id,choice:values.get("choice"),reason:values.get("reason").trim()};
  if (action==="promote") return {...base,conflict:row.id,target:values.get("target"),
    keyword:values.get("keyword").trim(),scope:values.get("scope").trim()};
  return {...base,promotion:row.id,action,note:values.get("note").trim()};
}

export function insertRuling(text,row) {
  const selected=row.decision.rule;
  const previous=row.decision.choice==="old"?row.new:row.old;
  const lines=text.split("\n");
  const content=line=>line.trim().replace(/^[-*+]\s+/,"");
  const replaces=[previous,row.proposal].filter(v=>v && v!==selected);
  const hasRule=lines.some(line=>content(line)===selected);
  if (lines.some(line=>replaces.includes(content(line)))) {
    let written=hasRule;
    return lines.flatMap(line=>{
      const value=content(line);
      if (!replaces.includes(value)) return [line];
      if (written) return [];
      written=true;
      return [line.replace(value,()=>selected)];
    }).join("\n");
  }
  if (hasRule) return text;
  return (text.trim()?text.trimEnd()+"\n":"")+selected;
}

function insertControls(view,ctx,{esc}) {
  if (ctx.role.id!=="product") return "";
  const decisions=view.governance?.conflicts.flatMap((row,i)=>row.decision?
    [`<div><span>${esc(row.decision.rule)}</span><button type="button" class="btn small" data-rule="insert" data-row="${i}">填入规则</button></div>`]:[])||[];
  if (!decisions.length) return "";
  return `<section class="tm-rule-insert"><h3>本版裁决</h3>
    <p class="micro">逐条单独成行。填入时会替换原有的被否决规则行，请核对完整正文。</p>
    ${decisions.join("")}<span class="micro" aria-live="polite"></span></section>`;
}

function ruleDialog(root,action,row,view,ctx,ui,after,refresh) {
  if (!availableActions(row,view,ctx).includes(action)) return;
  const [verb,title]=ruleActions[action];
  ui.evidenceDialog(title,ruleForm(action,row,view,ctx,ui));
  const panel=document.getElementById("dialog");
  const form=panel.querySelector("[data-form=team-rule]");
  const alert=form.querySelector("[role=alert]");
  let dirty=false, stale=false;
  const cancel=e=>{
    if (form.inert || (dirty && !window.confirm("放弃尚未提交的内容？"))) e.preventDefault();
  };
  panel.addEventListener("cancel",cancel);
  panel.addEventListener("close",()=>{
    panel.removeEventListener("cancel",cancel);
    form.remove();
    if (stale && root.isConnected) void refresh();
  },{once:true});
  const warn=text=>{alert.textContent=text;alert.hidden=false;};
  form.addEventListener("input",()=>{
    dirty=true;
    if (!stale) alert.hidden=true;
  });
  form.addEventListener("submit",async event=>{
    event.preventDefault();
    event.stopPropagation();
    if (form.inert || stale) return;
    const blank=[...form.querySelectorAll("textarea,input[type=text]")].find(input=>!input.value.trim());
    if (blank) {
      blank.focus();
      return warn("请完整填写处理依据。");
    }
    const payload=rulePayload(action,row,view,new FormData(form));
    if (action==="promote" && payload.keyword.length<2) return warn("请填写至少两个字的关键词。");
    form.inert=true;
    try {
      const result=await ui.request(verb,payload);
      if (!root.isConnected || !panel.open || !form.isConnected) return;
      dirty=false;
      panel.close();
      after(result);
      ui.notify({resolve:"裁决已保存，请核对产品规格。",promote:"申请已提交，等待独立审批。",approve:"跨项目规则已生效。",
        reject:"已驳回申请。",withdraw:"跨项目规则已停用。"}[action]);
    } catch (e) {
      if (!root.isConnected || !panel.open || !form.isConnected) return;
      if (e.status===401) return ui.expire();
      if ([403,404].includes(e.status)) {
        panel.close();
        panel.replaceChildren();
        return ui.denied();
      }
      stale=e.status===409;
      if (stale) form.querySelector("[data-rule=submit]").disabled=true;
      warn(e.message+(stale?" 请关闭后核对最新规则。":""));
    } finally {form.inert=false;}
  });
  form.querySelector("input,select,textarea")?.focus({preventScroll:true});
}

function roleTools(view,ctx,ui,edit) {
  const {role}=ctx;
  const {items,reviews}=view.memory??{};
  const shared=view.stages.filter(row=>row.status==="shared").length;
  const memory=items?`<button data-memory="open" type="button" class="btn small light">
      <svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round">
        <path d="M12 6C8 3 5 4 2 4v15c4-.5 7 0 10 2 3-2 6-2.5 10-2V4c-3 0-6-1-10 2v15"/></svg>
      团队知识库 <span>${items.length}</span></button>`:"";
  const notices=reviews?reviewNotices([{...ctx.team,reviews}],ctx.roles,ui.esc):"";
  return `<div class="tm-memory-bar tm-tools tm-${role.id}">
    <div class="tm-current">
      <strong>${icon(role)}${ui.esc(role.output)}</strong>
      <span>岗位共享 ${shared} / ${view.stages.length}</span>
    </div>
    <div class="actions">${memory}
      <button type="button" class="btn small" data-team-output>查看内容</button>${edit}
    </div>
  </div>${notices}`;
}

function pinned(row,ui,items=[]) {
  if (!row?.references?.length) return "";
  const {esc}=ui;
  const previous=row.references.map(ref=>{
    const label=esc(memoryTitle(ref)+" · "+memoryVersion(ref)+(promoted(ref) || !ref.requirement?"":" · "+ref.requirement));
    const source=items.find(entry=>entry.id===ref.id && entry.digest===ref.digest);
    if (!source) return `<p>${label}</p>`;
    const text=visibleFields(source).map(([key,value])=>`<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("");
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

const codeStates={
  disputed:["待确认执行路径","stale"],
  ready:["待核对","draft"], repair:["待修复","stale"], matched:["实现匹配","draft"],
  verified:["复验通过","shared"], unknown:["需人工核对","stale"], stale:["依据已变更","stale"]
};
const codeActions={
  scan:["audit_rule_code","本机 Qwen 核对实现","正在核对规则与 Git 代码…"],
  resolve:["resolve_runtime_rule","以裁决规则修复实际执行路径","正在登记执行路径与确认理由…"],
  retest:["retest_rule_code","复验修复","正在核对修复提交和双岗回执…"]
};

export function implementationPayload(view,reason) {
  return {requirement:view.requirement,version:view.version,token:view.implementation.token,
    ...(reason===undefined?{}:{reason:reason.trim()})};
}

function canCheck(view,action) {
  const impl=view.implementation;
  if (action==="resolve" && (impl?.status!=="disputed" || !impl.runtime || impl.runtime.decision)) return false;
  return view.latest && view.editable && impl?.token && impl["can_"+action]===true;
}

const policyLabels={refund:"退款时限",stock:"库存释放",coupon:"返券时点"};
const policyText=(kind,value)=>kind==="refund"?value+" 天":
  ({orderQty:"整单数量",cancelledQty:"本次取消数量",paidAt:"支付回执时间",acceptedAt:"首次受理时间"})[value] || value;

function inGroup(row,commits) {
  return [row,...(row.chain||[])].every(h=>h.commit && commits?.some(c=>c.repo===h.repo && c.commit===h.commit));
}

function sameLocation(a,b) {
  return a && b && a.kind===b.kind && a.repo===b.repo && a.path===b.path &&
    a.method===b.method && a.anchor===b.anchor && a.service===b.service && a.transport===b.transport;
}

// Confirm that the two visible timelines describe a fresh replay of the same case.
// Delivery times may change. Neither service routes nor effect counts may drift.
function sameMessageCase(base,row) {
  const a=base.message,b=row.message;
  if (!a && !b) return !row.chain.some(h=>h.transport==="consume");
  if (!a?.channel || a.channel!==b?.channel || !row.chain.some(h=>h.transport==="consume") ||
      !a.deliveries?.length || a.deliveries.length!==b.deliveries?.length) return false;
  const previous=new Set(a.deliveries.map(d=>d.id));
  const seen=new Map();
  return b.deliveries.every(({id,seq,status,effects,sent},i)=>{
    const old=a.deliveries[i];
    if (!id || previous.has(id) || old.seq!==seq || old.status!==status || old.effects!==effects) return false;
    const first=seen.get(id);
    if (first) return status==="duplicate" && !effects && first.seq===seq && first.sent===sent;
    seen.set(id,{seq,sent});
    return (status==="applied" && effects===1) || (status==="stale" && effects===0);
  });
}

// A successful runtime recheck requires both paths on the exact same commit group.
function runtimeVerified(impl) {
  const {runtime,policies,commits}=impl;
  const sets=[impl.locations,runtime.static,impl.corrections,runtime.candidate_static];
  if (impl.limited || !impl.group || !commits?.length || !impl.locations?.length ||
      new Set(commits.map(r=>r.repo)).size!==commits.length ||
      (runtime.differences.length && !runtime.decision?.reason) ||
      sets.some(rows=>rows?.length!==Object.keys(policies).length)) return false;
  return Object.entries(policies).every(([kind,policy])=>{
    const valid=(base,row)=>sameLocation(base,row) && row.actual===policy.value && inGroup(row,commits)
      && row.chain?.length && row.chain.length===base.chain?.length
      && row.chain.every((hop,i)=>sameLocation(base.chain[i],hop));
    const [base,source,actual,inferred]=sets.map(rows=>rows.find(r=>r.kind===kind));
    return actual?.trace && !impl.locations.some(r=>r.trace===actual.trace) && valid(base,actual) && valid(source,inferred)
      && sameMessageCase(base,actual);
  });
}

// All policies share one business ledger. A missing, foreign or reused recovery
// receipt must never be rendered as a passing recheck or a resolvable decision.
const streamKey=(value,n=32)=>typeof value==="string" && value.length===n && /^[0-9a-f]+$/.test(value) && !/^0+$/.test(value);

function streamHistory(steps,nodes) {
  if (!Array.isArray(steps) || steps.length!==6) return false;
  const [first,commit,race,resume,retry,late]=steps;
  const entries=new Set(),messages=new Map();
  for (const [i,a] of steps.entries()) {
    if (!a || !nodes.includes(a.node) || !streamKey(a.boot) || !streamKey(a.id) ||
        typeof a.entry!=="string" || !/^[1-9]\d*-\d+$/.test(a.entry) || !Number.isSafeInteger(a.seq) || a.seq<1 ||
        a.ack!==(i>=2) || a.effects!==Number(i===1) || (messages.has(a.id) && messages.get(a.id)!==a.seq)) return false;
    messages.set(a.id,a.seq);
    entries.add(a.entry);
  }
  if (first.status!=="interrupted" || commit.status!=="applied" || race.status!=="duplicate" ||
      resume.status!=="recovered" || [commit,race,resume].some(a=>a.id!==first.id) ||
      first.entry!==commit.entry || first.entry!==resume.entry || entries.size!==steps.length-2 ||
      new Set([first.node,commit.node,race.node]).size!==3 || resume.node!==first.node ||
      new Set([first.boot,commit.boot,race.boot,resume.boot]).size!==4) return false;
  return retry.status==="duplicate" && retry.seq===first.seq && late.status==="stale" && late.seq<first.seq &&
    [retry,late].every(a=>a.node===resume.node && a.boot===resume.boot && a.id!==first.id);
}

// The collector checks keys and hashes. Display the recovery only when every
// policy carries the same complete attestation and its counters agree with the probe.
function recoveryRecord(b,config) {
  if (!Object.hasOwn(config,"recovery")) return !Object.hasOwn(b,"recovery");
  const r=b.recovery, binding=config.recovery;
  const exact=(obj,fields)=>obj && typeof obj==="object" && !Array.isArray(obj) &&
    Object.keys(obj).length===fields.length && fields.every(f=>Object.hasOwn(obj,f));
  const list=(rows,n)=>Array.isArray(rows) && rows.length===n;
  const alias=s=>typeof s==="string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}$/.test(s);
  if (!exact(binding,["cluster","provider","hosts"]) || !binding.hosts || typeof binding.hosts!=="object" ||
      !exact(r,["cluster","provider","workers","masters","entries","claimed","pending","faults",
                "queries","writes","replay_writes","retries","digest","rows","matched"]) ||
      !alias(r.cluster) || r.cluster!==binding.cluster || !alias(r.provider) || r.provider!==binding.provider ||
      ![r.masters,r.entries,r.workers].every(items=>list(items,2)) ||
      !r.masters.every(m=>streamKey(m)) || r.masters[0]===r.masters[1] ||
      !r.entries.every(e=>typeof e==="string" && /^[1-9]\d{0,19}-(0|[1-9]\d{0,19})$/.test(e)) ||
      r.claimed!==r.entries[0]) return false;
  const [[first,offset],[second,next]]=r.entries.map(e=>e.split("-").map(BigInt));
  if (first>second || (first===second && offset>=next)) return false;
  const hosts=Object.entries(binding.hosts);
  if (hosts.length<2 || hosts.some(([n,h])=>!config.nodes.includes(n) || !alias(n) || !alias(h)) ||
      new Set(Object.values(binding.hosts)).size!==hosts.length ||
      !r.workers.every(w=>exact(w,["node","host","boot"]) && alias(w.node) && alias(w.host) &&
        binding.hosts[w.node]===w.host && streamKey(w.boot)) ||
      ["node","host","boot"].some(k=>r.workers[0][k]===r.workers[1][k])) return false;
  if (JSON.stringify(r.pending)!=="[1,1,0]" ||
      JSON.stringify(r.faults)!=='["interrupted","timeout","disconnect","not_sent"]' ||
      !Number.isSafeInteger(r.retries) || r.retries<3 || !Number.isSafeInteger(r.queries) || r.queries<5 ||
      r.writes!==6 || r.replay_writes!==0 || !streamKey(r.digest,64) ||
      !exact(b.traces,["stock","refund","coupon"]) || ![5,10].includes(b.totals.units) ||
      !list(r.rows,5) || !list(r.matched,5)) return false;
  const kinds=["refund","release","refund","release","coupon"];
  const qty=b.totals.units===5?[3,3,2,2,b.totals.vouchers]:[3,5,2,5,b.totals.vouchers];
  return r.rows.every((row,i)=>exact(row,["kind","qty","key","receipt"]) &&
    row.kind===kinds[i] && row.qty===qty[i] && streamKey(row.key,64) && streamKey(row.receipt) &&
    row.receipt===r.matched[i]) && new Set(r.matched).size===5 && new Set(r.rows.map(row=>row.key)).size===5;
}

function streamRecord(rows,config) {
  const b=rows?.[0]?.message?.broker;
  if (!b || b.engine!=="redis-streams" || !config?.group || b.group!==config.group || b.channel!==config.channel ||
      !Array.isArray(config.nodes) || !b.totals || !b.traces || !streamKey(b.scope,64) ||
      !streamKey(b.operation) || !streamKey(b.ledger,64) || b.pending!==0 || b.restart!==true || b.overlap!==true ||
      !streamHistory(b.attempts,config.nodes)) return null;
  const serialized=JSON.stringify(b);
  if (rows.length!==Object.keys(b.traces).length || new Set(rows.map(r=>r.trace)).size!==rows.length ||
      rows.some(r=>!streamKey(r.trace) || r.trace!==b.traces[r.kind] || b.channel!==r.message?.channel ||
        serialized!==JSON.stringify(r.message.broker))) return null;
  const t=b.totals, stock=rows.find(r=>r.kind==="stock"), coupon=rows.find(r=>r.kind==="coupon");
  if (t.refunds!==2 || t.releases!==2 || t.decisions!==1 || !Number.isSafeInteger(t.units) || t.units<0 ||
      ![0,1].includes(t.vouchers) || (coupon && t.vouchers!==coupon.probe?.result) ||
      (stock && t.units!==stock.probe?.orderQty*(stock.actual==="orderQty"?t.releases:1))) return null;
  return recoveryRecord(b,config)?b:null;
}

function streamEvidence(impl) {
  const config=impl.runtime?.stream;
  if (!config && ![...(impl.locations||[]),...(impl.corrections||[])].some(r=>r.message?.broker)) return;
  if (!impl.locations?.length && ["ready","stale","unknown"].includes(impl.status)) return;
  const base=streamRecord(impl.locations,config);
  if (!base) return false;
  if (impl.status!=="verified") return {base};
  const current=streamRecord(impl.corrections,config);
  if (!current || ["scope","operation","ledger"].some(field=>current[field]===base[field]) ||
      current.attempts.some((a,i)=>a.seq!==base.attempts[i].seq || base.attempts.some(prev=>prev.id===a.id))) return false;
  if (current.recovery && (current.recovery.digest===base.recovery.digest ||
      current.recovery.rows.some(row=>base.recovery.rows.some(old=>row.receipt===old.receipt || row.key===old.key))))
    return false;
  return {base,current};
}

function recoveryPanel({base,current},esc) {
  const r=(current||base).recovery;
  if (!r) return "";
  const field=(title,value)=>`<dt>${title}</dt><dd><code>${esc(value)}</code></dd>`;
  const labels=["首次退款授权","首次释放库存","再次退款授权","再次释放库存","返券判定"];
  const stage=(record,label)=>`<details class="tm-recovery">
    <summary><strong>${label} · 外部对账</strong><span>${record.rows.length} 笔一致 · 重投新增 ${record.replay_writes} 笔</span></summary>
    <div class="tm-recovery-body">
      <p>测试接口 <code>${esc(record.provider)}</code>　集群 <code>${esc(record.cluster)}</code></p>
      <div class="tm-faults"><span>节点宕机</span><span>响应超时</span><span>连接中断</span><span>请求未送达</span></div>
      <p class="tm-retry-counts"><b>写请求 ${record.writes} 次</b><b>查单 ${record.queries} 次</b><b>重试 ${record.retries} 次</b></p>
      <details class="tm-failover">
        <summary>接管原消息 <code>${esc(record.claimed)}</code> · 待确认 ${record.pending.join(" → ")}</summary>
        <dl>${record.workers.map((w,i)=>`
          <dt>${i?"接管主机":"中断主机"}</dt><dd>${esc(w.host)} · ${esc(w.node)}</dd>
          ${field("启动标识",w.boot)}${field(i?"新主节点":"原主节点",record.masters[i])}`).join("")}
          ${field("重投条目",record.entries[1])}${field("计划摘要",record.digest)}</dl>
      </details>
      <ol class="tm-postings" aria-label="${label}业务明细">
        ${record.rows.map((item,i)=>`<li><details>
          <summary><span><strong>${labels[i]}</strong><b>${item.qty} ${i===4?"张":"件"}</b><em>一致</em></span></summary>
          <dl>${field("幂等键",item.key)}${field("接口回执",item.receipt)}</dl>
        </details></li>`).join("")}
      </ol>
    </div>
  </details>`;
  return `<section class="tm-recovery-overview" aria-label="跨主机恢复与外部对账">
    <div class="tm-recovery-summary">
      <div>跨主机接管<strong>${esc(r.workers[0].host)} → ${esc(r.workers[1].host)}</strong></div>
      <div>主从切换<strong>新主节点已接管</strong></div>
      <div>外部对账 · 测试接口<strong>${r.matched.length} / ${r.rows.length} 笔一致</strong></div>
    </div>
    ${current?stage(current.recovery,"复验"):""}${stage(base.recovery,"基线")}
  </section>`;
}

function streamPanel({base,current},esc) {
  const stats=[
    ["refunds","退款授权","次"],["releases","库存释放","次"],["units","累计释放","件"],
    ["decisions","返券判定","次"],["vouchers","实际返券","张"]
  ];
  const stepName=(a,i)=>["提交前中断","提交后中断","并发去重","重启接管"][i] || (a.status==="stale"?"旧消息拦截":"同业务去重");
  const attempts=(b,label)=>`<details class="tm-attempts">
    <summary><strong>${label} · 消费与恢复</strong> <span>${b.attempts.length} 次处理 · 1 次入账</span></summary>
    <p>业务操作 <code>${esc(b.operation)}</code></p>
    <p>账本摘要 <code>${esc(b.ledger)}</code></p>
    <ol aria-label="${label}消费记录">${b.attempts.map((a,i)=>`<li>
      <details>
        <summary><span class="tm-stream-step"><b>${i+1}</b>
          <strong>${stepName(a,i)}</strong><code>${esc(a.node)}</code>
          <span class="tm-state tm-${a.ack?"draft":"stale"}">${a.ack?"已确认":"当时未确认"}</span>
          <span>${a.effects?"入账 1 次":"无新增"}</span></span></summary>
        <dl><dt>流条目</dt><dd>${esc(a.entry)}</dd><dt>消息 ID</dt><dd>${esc(a.id)}</dd>
          <dt>业务序号</dt><dd>${a.seq}</dd><dt>启动标识</dt><dd>${esc(a.boot)}</dd></dl>
      </details></li>`).join("")}</ol>
  </details>`;
  return `<section class="tm-stream" aria-label="消费与恢复">
    <div class="tm-stream-top"><strong>Redis Streams · ${current?"复验":"基线"}</strong>
      <span>3 节点竞争</span><span>重启后接管</span><span>最终待确认 0 条</span></div>
    <p>消费组 <code>${esc(base.group)}</code>　通道 <code>${esc(base.channel)}</code></p>
    <dl class="tm-stream-counts">${stats.map(([key,title,unit])=>`<div><dt>${title}</dt>
      <dd>${current && current.totals[key]!==base.totals[key]?`<span>基线 ${base.totals[key]} ${unit} → </span>`:""}
        <b>${(current||base).totals[key]} ${unit}</b></dd></div>`).join("")}</dl>
    ${recoveryPanel({base,current},esc)}
    ${current?attempts(current,"复验"):""}${attempts(base,"基线")}
  </section>`;
}

function javaChain(row,esc,live=false) {
  const transport={entry:"入口",rpc:"RPC",consume:"消息消费",dynamic:"动态调用",local:"本地调用"};
  return `<ol class="tm-chain" aria-label="${live?"实际执行路径":"Java 调用链"}">${row.chain.map((step,i)=>`<li>
    <span>${esc(step.repo)}</span>
    <div>
      ${live?`<b class="tm-transport">${esc(transport[step.transport] || step.transport)} · ${esc(step.service)}</b>`:""}
      <strong>${esc(step.method)}</strong><code>${esc(step.path)}:${esc(step.line)}</code>
      <details><summary>${i===row.chain.length-1?"判定":"调用"} · ${esc(step.commit.slice(0,12))}</summary>
        <code>${esc(step.commit)}</code>
        ${live?`<code>Span ${esc(step.span)}${step.parent?" · 上级 "+esc(step.parent):""}</code>`:""}
      </details>
    </div></li>`).join("")}</ol>`;
}

function runtimeProbe({kind,probe},esc) {
  if (!probe || probe.result==null) return "";
  const inputs=kind==="stock"?`整单 ${probe.orderQty} 件 · 本次取消 ${probe.cancelledQty} 件`:
    kind==="coupon"?`相对刻度 · 首次受理 ${probe.acceptedAt} · 支付回执 ${probe.paidAt} · 过期 ${probe.expiresAt}`:"";
  const unit=kind==="refund"?" 天":kind==="stock"?" 件":"";
  return `<p class="tm-probe"><span>探针实测</span>${esc(inputs)}
    <b>返回值 ${esc(probe.result)}${unit}</b></p>`;
}

const deliveryLabels={applied:"已生效",duplicate:"重复拦截",stale:"乱序忽略"};

function messageTimeline({message,chain},esc) {
  if (!message?.deliveries?.length) return "";
  const {channel,deliveries}=message;
  const consumer=chain.findIndex(h=>h.transport==="consume");
  const route=consumer>0?`${esc(chain[consumer-1].service)} → ${esc(chain[consumer].service)}`:"";
  const start=deliveries[0].received;
  const effects=deliveries.reduce((total,d)=>total+d.effects,0);
  const longest=Math.max(...deliveries.map(d=>d.received-d.sent));
  return `<details class="tm-messages">
    <summary><b>消息时间线</b> <span>${deliveries.length} 次投递 · ${esc(effects)} 次生效</span>
      <span>最长延迟 ${esc(longest)} ms</span></summary>
    <p>通道 <code>${esc(channel)}</code> <span>${route}</span></p>
    <ol aria-label="按到达顺序排列的消息">${deliveries.map((d,i)=>`<li>
      <span class="tm-state ${d.status==="applied"?"tm-applied":"tm-draft"}">${esc(deliveryLabels[d.status] || d.status)}</span>
      <span>${i?"+"+esc(d.received-start)+" ms":"首次到达"}</span>
      <span>序号 ${esc(d.seq)}</span>
      <span>延迟 ${esc(d.received-d.sent)} ms</span>
      <span>生效 ${esc(d.effects)} 次</span>
      <details><summary>消息 ID · ${esc(d.id.slice(0,8))}</summary>
        <code>${esc(d.id)}</code>
        <small>发送 ${esc(d.sent)} ms · 收到 ${esc(d.received)} ms</small>
      </details>
    </li>`).join("")}</ol>
  </details>`;
}

function runtimePaths(actual,inferred,policy,esc) {
  const value=row=>esc(policyText(actual.kind,row.actual));
  return `<div class="tm-runtime-values">
    <div><span>静态分析</span><b>${inferred?value(inferred):"未定位"}</b></div>
    <div><span>实际执行</span><b>${value(actual)}</b></div>
    <div><span>裁决规则</span><b>${esc(policyText(actual.kind,policy.value))}</b></div>
  </div>
  ${runtimeProbe(actual,esc)}
  ${messageTimeline(actual,esc)}
  ${inferred?`<details class="tm-previous"><summary>静态调用链 · ${inferred.actual===policy.value?"符合规则":"存在差异"}</summary>
    ${javaChain(inferred,esc)}
    <code>${esc(inferred.original)}</code>
    ${inferred.actual!==policy.value && inferred.replacement?`<p class="tm-trace-line tm-code-after">
      <b>静态修复建议</b><code>${esc(inferred.replacement)}</code></p>`:""}</details>`:""}
  <p class="tm-trace-id">Trace <code>${esc(actual.trace)}</code></p>
  ${javaChain(actual,esc,true)}`;
}

function runtimeControls(view,{esc,time}) {
  const impl=view.implementation;
  const runtime=impl.runtime;
  if (!runtime) return "";
  const {challenge,decision}=runtime;
  const canExport=challenge && canCheck(view,challenge.phase==="candidate"?"retest":"scan");
  const labels=runtime.differences.map(k=>policyLabels[k]).join("、");
  return `${canExport?`<details class="tm-collector">
    <summary>本机采集单 · ${challenge.phase==="candidate"?"复验提交":"基线提交"}</summary>
    <p class="micro">将采集单交给本机采集器。收到同组回执后，再核对实现或复验修复。</p>
    ${challenge.channels?`<p class="micro">消息通道 · ${Object.keys(challenge.channels).map(name=>esc(name)).join("、")}。请一并采集延迟、重复及乱序投递。</p>`:""}
    ${challenge.stream?`<p class="micro">Redis Streams 消费组 · ${esc(challenge.stream.group)}。请保留重启接管、并发消费和业务账本记录。</p>`:""}
    ${challenge.stream?.recovery?`<p class="micro">请采集跨主机接管、消息集群主从切换及测试接口逐笔对账回执。</p>`:""}
    <textarea aria-label="采集单 JSON" readonly rows="5" spellcheck="false">${esc(JSON.stringify(challenge,null,2))}</textarea>
    <button type="button" class="btn small" data-runtime="copy">复制采集单</button>
    <span role="status"></span>
  </details>`:""}
  ${decision?`<div class="tm-runtime-decision"><strong>已确认按裁决修复 · ${esc(labels)}</strong>
    <p>${esc(decision.reason)}</p><small>${esc(decision.by)} · ${esc(time(decision.at))}</small></div>`:""}
  ${impl.status==="disputed"?`<div class="tm-runtime-decision">
    <strong>${esc(labels)}需核对执行路径</strong>
    <p>请对照原文${impl.locations?.some(r=>r.message)?"、消息时间线":""}与两条路径。确认后，研发按裁决修复所有差异点，测试用同组提交复验。</p>
    ${canCheck(view,"resolve")?`<form data-runtime="resolve" class="form">
      <label>确认理由<textarea name="reason" class="compact" maxlength="500" required
        placeholder="说明选择依据，请勿填写密钥等敏感信息"></textarea></label>
      <button class="btn primary" type="submit" data-code="resolve">${codeActions.resolve[1]}</button>
    </form>`:""}</div>`:""}`;
}

function javaTrace(impl,base,esc) {
  const kind=base.kind, policy=impl.policies?.[kind];
  if (!policy) return "";
  const verified=impl.status==="verified";
  const final=verified && impl.corrections?.find(r=>sameLocation(base,r) && r.actual===policy.value && inGroup(r,impl.commits));
  const row=final || base;
  const changed=base.actual!==policy.value;
  const runtime=impl.runtime;
  const disputed=runtime?.differences.includes(kind) && !final;
  const ok=!disputed && (!verified || final) && !impl.limited && row.actual===policy.value;
  const status=ok?(final?"复验通过":"一致"):(verified || impl.limited?"需核对":"有差异");
  const value=v=>esc(policyText(kind,v));
  const statics=runtime?.static.find(r=>r.kind===kind);
  const current=runtime?.candidate_static.find(r=>r.kind===kind);
  const paths=(r,s)=>runtime?runtimePaths(r,s,policy,esc):javaChain(r,esc);
  const original=`<p class="tm-trace-line tm-code-before"><b>基线实现</b><code>${esc(base.original)}</code></p>`;
  return `<details class="tm-trace" data-policy="${esc(kind)}">
    <summary>
      <span class="tm-trace-head"><strong>${esc(policyLabels[kind])}</strong>
        <span>${changed?value(base.actual)+" → ":""}${value(policy.value)}</span>
        <span class="tm-state tm-${ok?"shared":"stale"}">${status}</span></span>
      <span class="tm-trace-file">${esc(row.repo)} · ${esc(row.path)}:${esc(row.line)}</span>
    </summary>
    <div class="tm-trace-body">
      <h4>${esc(policy.subject)} · 本版原文第 ${esc(policy.lines.join("、"))} 行</h4>
      <div class="tm-trace-source">${policy.evidence.map((v,i)=>`<p><b>${esc(policy.lines[i])}</b>${esc(v)}</p>`).join("")}</div>
      <p class="tm-trace-value">${policy.proposed && policy.proposed!==policy.value?"原提案 "+value(policy.proposed)+"　·　":""}执行规则 <b>${value(policy.value)}</b></p>
      <h4>${final?"复验提交":"基线提交"} · 跨仓调用链</h4>
      ${paths(row,final?current:statics)}
      ${changed?original:""}
      <p class="tm-trace-line tm-code-after"><b>${final?"复验实现":changed?"修复建议":"当前实现"}</b>
        <code>${esc(final || !changed?row.original:row.replacement)}</code></p>
      ${final?`<details class="tm-previous"><summary>查看基线调用链</summary>${paths(base,statics)}</details>`:""}
    </div>
  </details>`;
}

// The impact graph and the detailed code review share one validated projection.
function checkedImplementation(impl,impact,run) {
  if(!impl)return {};
  let stream=streamEvidence(impl);
  const stale=impact?.java && impl.status==="verified" && !javaEvidence(impact,run,impl).verified;
  if (stale || stream===false || (impl.runtime && impl.status==="verified" && !runtimeVerified(impl))) {
    if (stream!==undefined) {
      impl={...impl,can_scan:false,can_retest:false,can_resolve:false,locations:[],findings:[],runtime:null};
      stream=undefined;
    }
    impl={...impl,status:"unknown",limited:true,group:"",tasks:[],corrections:[],
      reason:stale?"复验依据或授权发生变化，请刷新后重新核对。":"静态或运行回执与本组提交不符，请刷新核对结果。"};
  }
  return {impl,stream};
}

function implementationPanel(view,ui,stream) {
  const {esc}=ui, impl=view.implementation;
  if(!impl)return "";
  const [status,tone]=codeStates[impl.status] || codeStates.unknown;
  const actions=Object.keys(codeActions).filter(k=>k!=="resolve" && canCheck(view,k)).map(k=>
    `<button type="button" class="btn small primary" data-code="${k}">${codeActions[k][1]}</button>`);
  const traces=(impl.locations||[]).map(row=>javaTrace(impl,row,esc)).join("");
  const findings=traces || (impl.findings||[]).map(row=>`<article class="tm-code-finding">
    <div><strong>${esc(row.repo)}</strong><code>${esc(row.path)}:${esc(row.line)}</code>
      <span class="tm-code-change">${esc(row.actual)} → ${esc(row.expected)}</span></div>
    <p class="tm-code-before"><span>原实现</span><code>${esc(row.original)}</code></p>
    <p class="tm-code-after"><span>修复建议</span><code>${esc(row.replacement)}</code></p>
    <details><summary>基线提交 · ${esc(row.commit.slice(0,12))}</summary><code>${esc(row.commit)}</code></details>
  </article>`).join("");
  const tasks=(impl.tasks||[]).map(t=>`<div><b>${t.role==="engineering"?"研发":"测试"}</b>
    <span>${esc(t.label)}</span><strong>${esc(t.status)}</strong></div>`).join("");
  const group=impl.group?`<details class="tm-code-group"><summary>提交组 · ${esc(impl.group.slice(0,16))} · ${impl.commits.length} 仓</summary>
    <p><b>提交组</b><code>${esc(impl.group)}</code></p>
    ${impl.commits.map(c=>`<p><b>${esc(c.repo)}</b><code>${esc(c.commit)}</code></p>
      ${(impl.corrections||[]).filter(r=>!r.chain && r.repo===c.repo && r.commit===c.commit).map(r=>
        `<div class="tm-code-after">复验位置 · ${esc(r.path)}:${esc(r.line)}<code>${esc(r.original)}</code></div>`).join("")}`).join("")}
  </details>`:"";
  return `<section data-code="panel" class="card tm-code" aria-label="代码实现核对">
    <header><h3>代码实现核对</h3><span class="tm-state tm-${tone}">${status}</span>
      ${impl.status==="ready"?"":`<small>已检查 ${esc(impl.checked)} 个文件</small>`}
      ${impl.limited?'<span class="tm-state tm-stale">扫描范围受限</span>':""}
    </header>
    ${traces?`<p class="micro">展开规则，查看原文、${impl.locations.some(r=>r.message)?"消息时间线、":""}执行依据和每一跳的提交。</p>`:`<p>本版规则 · ${esc(impl.rule)}</p>`}
    ${impl.reason?`<p class="tm-tip">${esc(impl.reason)}</p>`:""}
    ${stream?streamPanel(stream,esc):""}
    ${findings}
    ${runtimeControls({...view,implementation:impl},ui)}
    ${tasks?`<div class="tm-code-tasks">${tasks}</div>`:""}
    ${group}
    ${impl.blocked?`<p class="micro">${esc(impl.blocked)}</p>`:""}
    <footer>
      <p class="micro" role="status">${impl.status==="verified"?(impl.commits.length>1?"已核对同组研发和测试回执。":"已核对该提交的仓库检查回执。"):
        impl.status==="ready"?"仅在本机分析授权仓库的固定提交。":findings?"修复建议不会直接修改仓库。":""}</p>
      <div class="actions">
        ${impl.run?`<a class="btn small" href="#delivery/${encodeURIComponent(impl.run)}">查看交付</a>`:""}
        <button type="button" class="btn small" data-team-refresh>刷新核对结果</button>
        ${actions.join("")}
      </div>
    </footer>
  </section>`;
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
    <article class="card tm-document" tabindex="-1">
      <header><div><h2>${esc(role.output)} ${stamp(stage)}</h2>
        <p class="micro">${current?signature(current,ui):esc(role.duty)}</p></div>
        <div class="actions"><button class="btn small subtle" type="button" data-team-refresh>刷新</button></div></header>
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
  const hideCode=restricted || ctx.run?.status==="scope_limited" || ctx.project?.delivery_repositories_accessible===false ||
    (view.impact?.java && view.implementation && view.implementation.run!==ctx.run?.key);
  const {impl,stream}=checkedImplementation(hideCode?null:view.implementation,view.impact,ctx.run);
  if(impl!==view.implementation)view={...view,implementation:impl};
  const gate=!restricted && ui.businessPanel?.(ctx.requirement,ctx.revision,role.id);
  const tools=roleTools(view,ctx,ui,editable?btn(label,"ui:team_edit",{},"primary small"):"");
  return positions(ctx,esc,view)+tools+repairCards(view,ctx,ui)+incomingPanel(view,ctx,ui)+impactPanel(view,ctx,ui)+(gate||"")+active+rulePanel(view,ctx,ui)+implementationPanel(view,ui,stream);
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
      ${impactPanel(view,ctx,ui,true)}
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
      ${insertControls(view,ctx,ui)}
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
  function clearDenied(status) {
    // Drop the old evidence before the workspace reload, including open collection tickets.
    view=null;
    root.replaceChildren();
    return status===401?ui.expire():ui.denied();
  }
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
      if ([401,403,404].includes(error.status)) return clearDenied(error.status);
      root.innerHTML=`<p class="tm-tip" role="alert">${ui.esc(error.message)}</p>`;
    }
  }
  const listIndex=(items,id)=>items?.findIndex(item=>item.id===id)??-1;
  async function coordinate(button){
    const network=button.hasAttribute("data-network-action");
    const attr=network?"data-project-network":"data-project-repair";
    const field=network?"networks":"repairs";
    const panel=button.closest(`[${attr}]`);
    const action=network?button.dataset.networkAction:button.dataset.repairAction;
    const copy=button.hasAttribute("data-repair-copy");
    const index=Number(panel.getAttribute(attr)), snapshot=view;
    const payload=network?networkCommand(snapshot,ctx,index,action):
      repairCommand(snapshot,ctx,index,copy?"verify_project_repair":action);
    if(!payload || !root.isConnected || root.querySelector('.pr-pair[aria-busy]'))return;
    const request=++pending;
    const valid=()=>root.isConnected && request===pending && view===snapshot;
    const note=panel.querySelector("footer p");
    const controls=[...root.querySelectorAll(".pr-pair button:enabled")];
    controls.forEach(b=>b.disabled=true);
    panel.setAttribute("aria-busy","true");
    note.textContent=copy?"正在复核采集权限…":"正在核对项目授权与提交…";
    try {
      const result=await ui.request(copy?"preview_team_outputs":action,copy?key:payload);
      if(!valid())return;
      if(result?.product!==team.id || result.requirement!==key.requirement || result.version!==key.version ||
        result.project!==ctx.project.id)return read();
      if(copy){
        const ticket=collectionSheet(result,ctx,index);
        if(ticket && result.repairs[index].id===payload.id && ticket===collectionSheet(snapshot,ctx,index)){
          try {
            await navigator.clipboard.writeText(ticket);
            if(valid())note.textContent="采集单已复制。请在授权环境执行，再核验回执。";
          } catch {
            if(valid())note.textContent="无法写入剪贴板，允许复制后可重试。";
          }
          return;
        }
      }
      view=result;
      root.innerHTML=teamOutput(view,ctx,ui);
      const pos=listIndex(result[field],payload.id);
      const current=root.querySelector(`[${attr}="${pos}"]`);
      current?.focus({preventScroll:true});
      current?.scrollIntoView({block:"nearest"});
      ui.notify(copy?"依据已变化，请重新核对采集范围。":"协同状态已更新。",copy);
    } catch(error){
      if(!valid())return;
      if([401,403,404].includes(error.status))return clearDenied(error.status);
      const conflict=error.status===409;
      root.replaceChildren();
      await read();
      if(!root.isConnected || pending!==request+1)return;
      const pos=listIndex(view?.[field],payload.id);
      const warning=root.querySelector(`[${attr}="${pos}"] footer p`);
      const message=conflict?"回执或授权已变化，请核对项目进展与采集状态。":"操作结果未确认，请核对最新状态后再试。";
      if(warning){
        warning.setAttribute("role","alert");
        warning.textContent=message;
      }
      ui.notify(message,true);
    } finally {
      controls.forEach(b=>b.disabled=false);
      panel.removeAttribute("aria-busy");
    }
  }
  async function checkImplementation(action,reason) {
    const snapshot=view;
    if (!canCheck(snapshot,action) || root.querySelector(".tm-code[aria-busy=true]")) return;
    const request=++pending;
    const panel=root.querySelector("[data-code=panel]");
    const note=panel.querySelector("footer p");
    note.setAttribute("role","status");
    const [verb,,progress]=codeActions[action];
    const buttons=[...root.querySelectorAll("button:enabled, [data-runtime=resolve] textarea:enabled")];
    buttons.forEach(el=>el.disabled=true);
    panel.setAttribute("aria-busy","true");
    note.textContent=progress;
    try {
      const result=await ui.request(verb,implementationPayload(snapshot,reason));
      if (!root.isConnected || request!==pending || snapshot!==view) return;
      if (result.product!==team.id || result.requirement!==key.requirement || result.version!==key.version)
        return read();
      view=result;
      root.innerHTML=teamOutput(view,ctx,ui);
      root.querySelector("[data-code=panel]")?.scrollIntoView({block:"nearest"});
      const verified=checkedImplementation(view.implementation,view.impact,ctx.run).impl?.status==="verified";
      ui.notify(verified?"已完成同组复验。":action==="resolve"?"已记录确认理由，请在交付页查看修复进度。":"代码核对结果已更新。");
    } catch (e) {
      if (!root.isConnected || request!==pending) return;
      if ([401,403,404].includes(e.status)) return clearDenied(e.status);
      if (e.status===409 && action!=="resolve" && snapshot.implementation.runtime?.challenge) {
        note.setAttribute("role","alert");
        note.textContent=e.message+" 补齐本轮回执后重试。若授权或版本已变化，请刷新核对结果。";
        return;
      }
      if (e.status===409) {
        ui.notify(e.message+" 请按最新证据核对。");
        root.innerHTML='<p role="status">正在刷新依据…</p>';
        return read();
      }
      note.setAttribute("role","alert");
      note.textContent=e.message;
    } finally {
      panel.removeAttribute("aria-busy");
      buttons.forEach(el=>el.disabled=false);
    }
  }
  root.addEventListener("submit",event=>{
    if (!event.target.matches("form[data-runtime=resolve]")) return;
    event.preventDefault();
    event.stopPropagation();
    const field=event.target.elements.reason;
    const reason=field.value.trim();
    if (!reason || reason.length>500) {
      field.setCustomValidity("请填写 1 至 500 字的确认理由");
      field.reportValidity();
      field.addEventListener("input",()=>field.setCustomValidity(""),{once:true});
      return;
    }
    if (view) void checkImplementation("resolve",reason);
  });
  root.addEventListener("click",event=>{
    const repair=event.target.closest("[data-repair-action],[data-repair-copy],[data-network-action]");
    if(view && repair)return coordinate(repair);
    if (event.target.closest("[data-runtime=copy]")) {
      const panel=event.target.closest(".tm-collector");
      const input=panel.querySelector("textarea"), note=panel.querySelector("[role=status]");
      input.select();
      if (!navigator.clipboard?.writeText) {
        note.textContent="已选中，请手动复制。";
        return;
      }
      return navigator.clipboard.writeText(input.value).then(()=>{note.textContent="已复制采集单。";},
        ()=>{note.textContent="已选中，请手动复制。";});
    }
    const check=event.target.closest("button[data-code]");
    if (view && check && check.dataset.code!=="resolve" && Object.hasOwn(codeActions,check.dataset.code))
      return checkImplementation(check.dataset.code);
    const jump=event.target.closest("[data-dg-trace]");
    if(jump) {
      const row=[...root.querySelectorAll(".tm-trace")].find(el=>el.dataset.policy===jump.dataset.dgTrace);
      if(row)row.open=true;
      const target=row?.querySelector("summary") || root.querySelector(".tm-code");
      if(target){
        if(!row)target.tabIndex=-1;
        target.focus({preventScroll:true});
        target.scrollIntoView({block:row?"center":"start"});
      }
      return;
    }
    const link=event.target.closest("[data-dg-case]:not([href*='/source/'])");
    if (link && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      const id=link.dataset.dgCase;
      const plan=`plan-${ctx.requirement.id}-${ctx.revision.number}-${id}`;
      const target=[...root.querySelectorAll("details[data-bg-case],.ar-plan details[data-release-evidence]")]
        .find(item=>item.dataset.bgCase===id || item.dataset.releaseEvidence===plan);
      if (target && !target.closest("[hidden]")) {
        event.preventDefault();
        for (let item=target; item; item=item.parentElement.closest("details")) item.open=true;
        target.querySelector("summary")?.focus({preventScroll:true});
        target.scrollIntoView({block:"center"});
      }
      return;
    }
    if (event.target.closest("[data-team-output]")) {
      const output=root.querySelector(".tm-document");
      output?.focus({preventScroll:true});
      output?.scrollIntoView({block:"start"});
      return;
    }
    if (event.target.closest("[data-memory=open]")) return read(true);
    const ruleButton=event.target.closest("button[data-rule][data-row]");
    if (ruleButton && view?.governance) {
      const {rule:action,row}=ruleButton.dataset;
      const items=["resolve","promote"].includes(action) ? view.governance.conflicts : view.governance.promotions;
      if (items[row]) ruleDialog(root,action,items[row],view,ctx,ui,result=>{
        view=result;
        root.innerHTML=teamOutput(view,ctx,ui);
      },read);
      return;
    }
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
    for (const button of form.querySelectorAll("[data-rule=insert]")) {
      button.addEventListener("click",()=>{
        const rules=form.querySelector("[data-team-field=rules]");
        const decision=snapshot.governance.conflicts[button.dataset.row];
        const value=insertRuling(rules.value,decision);
        if (value.length>rules.maxLength) return warn("填入后会超过长度限制，请先缩短业务规则。");
        const same=rules.value===value;
        if (!same) {
          rules.value=value;
          update();
        }
        form.querySelector(".tm-rule-insert [aria-live]").textContent=same?"本条规则已在正文中。":"已填入业务规则，请核对后再共享。";
        rules.focus();
      });
    }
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
