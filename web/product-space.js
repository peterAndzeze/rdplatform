import {environmentPermission} from "./access.js";
import {assistanceSummary,needsAssistance} from "./assistance.js";
import {gateSummary} from "./business-gate.js";
import {journeyState} from "./journey.js";
import {navIcon, searchable} from "./navigation.js";
import {availableProjects, memoryResults, reviewNotices, teamRoute} from "./teams.js";

const sections={
  overview:["概览","home"],documents:["文档","documents"],requirements:["需求","requirements"],
  knowledge:["知识库","knowledge"],development:["研发任务","code"],tests:["测试","test"],delivery:["交付","delivery"]
};
const enc=encodeURIComponent;
export const spaceLink=(team,project,section,requirement,version)=>
  project ? teamRoute(team,"space",project,section,requirement,version) : teamRoute(team);
const rowKey=(r,v)=>JSON.stringify([r,v]);
const invalid=()=>({invalid:true});
const own=(obj,key)=>Object.hasOwn(obj,key) && obj[key]?.id===key;

// The URL is the whole selection. A stale bookmark never borrows the first
// visible project, the latest revision or a different delivery.
export function spaceContext(data,parts){
  const [,id,mode,raw,tab="overview",rid,version]=parts;
  if(parts.length>7 || (parts.length>2 && (mode!=="space" || !raw)) ||
      !Object.hasOwn(sections,tab) || (parts.length>5 && (!rid || !version)))return invalid();
  const team=id ? data.product_teams.find(t=>t.id===id) : data.product_teams[0];
  if(!team)return id ? invalid() : {};
  const projects=team.projects.filter(k=>own(data.projects,k)).map(k=>data.projects[k]);
  let project=projects[0];
  if(raw){
    try {const key=decodeURIComponent(raw); project=projects.find(p=>p.id===key);}
    catch{return invalid();}
    if(!project)return invalid();
  }
  const list=project ? Object.values(data.requirements).filter(r=>r.project===project.id && own(data.requirements,r.id)) : [];
  const req=rid ? list.find(r=>r.id===rid) : null;
  const rev=req?.revisions.find(r=>String(r.number)===version);
  if(rid && !rev)return invalid();
  const index=new Map();
  for(const run of Object.values(data.runs??{})){
    if(data.runs[run.key]===run)index.set(rowKey(run.requirement,run.version),run);
  }
  const rows=[];
  for(const r of req?[req]:list){
    for(const v of rev?[rev]:[...r.revisions].reverse()){
      const run=index.get(rowKey(r.id,v.number));
      const state=journeyState(data,{page:"space",requirement:r.id,version:v.number,run:run?.key});
      if(!state)continue;
      const steps=Object.fromEntries(state.steps.map(s=>[s.name,s]));
      const paused=state.read && !state.history && needsAssistance(run)
        ? {status:assistanceSummary(run),tone:"attention"} : null;
      rows.push({...state,steps,run,paused,latest:r.revisions.at(-1)===v});
    }
  }
  rows.sort((a,b)=>Number(b.latest)-Number(a.latest)||String(b.rev.created??"").localeCompare(String(a.rev.created??"")));
  const docs=project ? (data.documents??[]).filter(d=>d.project===project.id && !d.trashed_at).map(doc=>{
    const origins=rows.filter(({req:r,rev:v})=>data.document_links?.[r.id+"/"+v.number]?.document===doc.id ||
      doc.source?.requirement===r.id && doc.source?.version===v.number);
    return {doc,origins};
  }).filter(d=>!req || d.origins.length) : [];
  const reviews=(team.reviews??[]).filter(r=>rows.some(a=>a.req.id===r.requirement && a.rev.number===r.version));
  const href=(target,row)=>"#"+spaceLink(team.id,project?.id,target,row?.req.id??req?.id,row?.rev.number??rev?.number);
  const testAccess=!!project && environmentPermission(data,project.id,"test","read");
  return {team,projects,project,tab,req,rev,list,rows,docs,reviews,href,testAccess,roles:data.team_roles};
}

const arrow='<span class="ps-arrow" aria-hidden="true">→</span>';
const chip=(text,tone="idle")=>`<span class="ps-tag ps-${tone}">${text}</span>`;
const anchor=(esc,url,text,cls="")=>`<a class="${cls}" href="${esc(url)}">${text}</a>`;
const option=(key,name,current,esc)=>`<option value="${esc(key)}"${key===current?" selected":""}>${esc(name)}</option>`;
const panel=(title,body,extra="")=>`<section class="ps-panel"><header><h2>${title}</h2>${extra}</header>${body}</section>`;
const note=(text,action="")=>`<div class="ps-note"><p>${text}</p>${action}</div>`;
const docsPath=p=>"#documents/project/"+enc(p.id);
const suffix=({req,rev},esc)=>`${esc(req.id)} · v${rev.number}`;
const current=ctx=>ctx.rows.filter(r=>ctx.req||r.latest);
function selector(data,ctx,ui){
  const {team,projects,project,tab,href,rows,docs,testAccess,req}=ctx;
  const runs=rows.filter(r=>r.run);
  const counts={
    documents:docs.length,requirements:rows.length,knowledge:req?null:team.memory_counts?.[project?.id],
    development:runs.reduce((n,r)=>n+(r.run.tasks?.length??0),0),
    tests:testAccess?runs.filter(r=>r.read).length:null,delivery:runs.length
  };
  const {esc,isOwner,btn}=ui;
  const add=btn("登记业务线产品","ui:team_register",{},"small",isOwner());
  const pick=`<label class="ps-pick">${navIcon("teams")}<select id="team-product" aria-label="业务线产品">
    ${data.product_teams.map(t=>option(t.id,t.name,team.id,esc)).join("")}</select></label>`;
  const projectPicker=project?`<label class="ps-pick">${navIcon("projects")}<select data-ps-project aria-label="切换项目">
    ${projects.map(p=>option(p.id,p.name,project.id,esc)).join("")}</select></label>`:"";
  const actions=`${btn("从模板创建","ui:project",{product:team.id,mode:"new"},"small primary",isOwner())}
    ${btn("接入已有业务","ui:project",{product:team.id,mode:"existing"},"small",isOwner())}
    ${btn("关联已有项目","ui:team_link",{product:team.id},"small",isOwner()&&!!availableProjects(data).length)}`;
  return `<header class="ps-header"><div class="ps-brand">${navIcon("teams")}</div>
    <div class="ps-title"><h1>${esc(team.name)}</h1><p>${esc(team.purpose || "随项目建立的产品团队")}</p></div>
    <div class="ps-tools">${pick}${projectPicker}${add}</div></header>
    ${!project?`<section class="ps-intake"><h2>团队已组建，接入第一个项目</h2>
      <p>可从模板创建代码仓库，也可以关联已有项目。仓库和测试环境权限按项目单独配置。</p>
      <div class="actions">${actions}</div></section>`:
      `<nav class="ps-nav" aria-label="产品工作空间">${Object.entries(sections).map(([key,[name,icon]])=>
        `<a data-ps-tab="${key}" href="${esc(href(key))}"${key===tab?' aria-current="page"':""}>${navIcon(icon)}${name}${counts[key]==null?"":"<span>"+esc(counts[key])+"</span>"}</a>`).join("")}</nav>`}`;
}

function teamPanel(ctx,ui){
  const {team,project,roles}=ctx;
  const {btn,isOwner,esc}=ui;
  const choices=current(ctx);
  const row=choices[0];
  const members=roles.map((role,i)=>{
    const position=team.positions.find(p=>p.id===role.id);
    const scope=project && position?.projects?.[project.id];
    const employees=(project?scope?.employees:position?.employees)??[];
    const ready=scope?.execution_ready && scope?.draft_ready;
    const state=!project?"已组建":ready?"授权就绪":scope?.draft_ready?"可起草":"待核对";
    const name=employees.map(e=>e.name+(e.available===false?"（停用）":"")).join("、");
    const path=row && "#"+teamRoute(team.id,row.req.id,row.rev.number,role.id);
    const tag=path?"a":"article";
    return `<${tag} class="ps-person ps-person-${i}" data-ps-role="${esc(role.id)}"${path?' href="'+esc(path)+'"':""}>
      <div><span class="ps-avatar">${navIcon(["requirements","knowledge","code","test"][i])}</span>
      <strong>${esc(role.name)}</strong>${chip(state,ready?"done":"idle")}</div>
      <p>${esc(name || (project?"暂无可见员工":"等待配置"))}</p>
      <div class="ps-output">${esc(role.output)}${path?arrow:""}</div>
      ${scope?.blocked?`<small>${esc(scope.blocked)}</small>`:""}</${tag}>`;
  }).join("");
  const action=project?btn("岗位授权","ui:manage_project_access",{project:project.id},"small",isOwner()):"";
  const scope=choices.length>1?`<select data-ps-role-target aria-label="选择岗位产出对应的需求">
    ${choices.map(r=>option(ctx.href("overview",r),r.req.title+" · v"+r.rev.number,ctx.href("overview",row),esc)).join("")}</select>`:
    row?`<span>${esc(row.req.title)} · v${row.rev.number}</span>`:"";
  return panel("AI 研发团队",`<div class="ps-roster">${members}</div>`,
    `<div class="ps-caption">${scope}${action}</div>`);
}

function projectList(data,ctx,ui){
  const {team,projects,project}=ctx;
  const {btn,esc,isOwner}=ui;
  const actions=btn("从模板创建","ui:project",{product:team.id,mode:"new"},"small",isOwner())+
    btn("接入已有业务","ui:project",{product:team.id,mode:"existing"},"small",isOwner())+
    btn("关联已有项目","ui:team_link",{product:team.id},"small",isOwner()&&!!availableProjects(data).length);
  return panel("关联项目",projects.map(p=>`<div class="ps-project">
    ${anchor(esc,"#"+spaceLink(team.id,p.id),`<b>${esc(p.name)}</b>${p.id===project.id?chip("当前","now"):""}
        <small>${esc(p.repos?.map(r=>r.name).join(" · ") || "未接入仓库")}</small>`)}
    ${anchor(esc,"#projects/project/"+enc(p.id),"项目管理")}</div>`).join("")+
    (actions?`<div class="actions ps-add">${actions}</div>`:""),`<span>${projects.length} 个项目</span>`);
}

function rowTitle(row,esc){
  return anchor(esc,row.steps.requirement.path,`<strong>${esc(row.req.title)}</strong>
    <small>${suffix(row,esc)}${row.latest?"":" · 历史版本"}</small>`,"ps-name");
}
function stageBadge(step,esc){
  return step ? chip(esc(step.status),step.tone) : chip("受限");
}

function requirementList(ctx,ui,brief=false){
  const {project,href,rows}=ctx;
  const {esc,btn,canEdit}=ui;
  const visible=brief?current(ctx).slice(0,5):rows;
  const head=brief?anchor(esc,href("requirements"),"查看全部 "+arrow):"";
  const add=btn("新建需求","ui:create",{project:project.id},"small",canEdit());
  const items=visible.map(row=>{
    const {steps:s,next,run,rev}=row;
    const status=rev.status==="draft"||!run?s.requirement:[s.development,s.test,s.online].find(t=>t?.tone==="attention") ??
      [s.online,s.test,s.development].find(t=>["done","now"].includes(t?.tone))??s.development;
    const jump=next?.path?anchor(esc,next.path,esc(next.title)+arrow):anchor(esc,s.requirement.path,"查看需求"+arrow);
    const filter=anchor(esc,href("overview",row),"按版本查看","ps-trace");
    return `<article class="ps-row"${row.paused?" data-paused":""} data-list-row>${rowTitle(row,esc)}
      ${stageBadge(row.paused||status,esc)}<div class="ps-actions">${brief?filter:
        (s.team?anchor(esc,s.team.path,"岗位产出"):"")+filter}${jump}</div></article>`;
  }).join("");
  return panel(brief?"当前需求":"需求与版本",items?(brief?items:searchable("ps-req-query","搜索需求、编号或版本",items)):
    note("还没有需求。可从评审通过的文档转入，或直接录入。",add),head);
}

function documentList(ctx,ui,brief=false){
  const {docs,project,href}=ctx;
  const {esc}=ui;
  const items=(brief?docs.slice(0,4):docs).map(({doc,origins})=>{
    const meta=`v${esc(doc.version)}${doc.updated_at?" · "+esc(ui.time(doc.updated_at)):""}`;
    return `<article class="ps-row ps-doc" data-list-row>${navIcon("documents")}
      ${anchor(esc,"#documents/"+enc(doc.id),`<strong>${esc(doc.title)}</strong><small>${meta}</small>`,"ps-name")}
      <div class="ps-actions">${origins.map(r=>anchor(esc,r.steps.requirement.path,suffix(r,esc))).join("")}</div></article>`;
  }).join("");
  const action=anchor(esc,docsPath(project),"项目文档"+arrow);
  return panel(brief?"最近文档":"项目文档",items?(brief?items:searchable("ps-doc-query","搜索文档或关联需求",items)):
    note(ctx.req?"本版本没有关联的文档。":"在项目文档里编写、评审，再转为需求。",action),
    items?(brief?anchor(esc,href("documents"),"查看全部 "+arrow):action):"");
}

function deliveryList(ctx,ui,brief=false){
  const {tab,rows,href,testAccess}=ctx;
  const stage=brief?"delivery":tab;
  const {esc}=ui;
  const title=brief?"交付动态":sections[stage][0];
  if(stage==="tests"&&!testAccess)return panel(title,note("需当前项目的测试环境读取权限才能查看回执。"));
  const runs=rows.filter(r=>r.run);
  const label={development:"查看任务",tests:"测试证据",delivery:"交付详情"}[stage];
  const items=(brief?runs.slice(0,3):runs).map(row=>{
    const {steps:s,run,read}=row;
    const dev=s.development;
    const status=stage==="development"?dev:stage==="tests"?s.test:s.online;
    const path=stage==="tests"?s.test?.path:stage==="development"?dev?.path:"#delivery/"+enc(run.key);
    const tasks=stage==="development"?(run.tasks??[]).map(t=>
      `<div class="ps-task">${navIcon("code")}<span>${esc(t.repo)}</span>${t.change?.commit?
        `<code>${esc(t.change.commit.slice(0,10))}</code>`:chip("待提交")}</div>`).join(""):"";
    const group=read && run.commit_group?.id;
    const joint=stage==="tests" && group && s.test?.status!=="回执待核对" ?
      [["研发联调",run.integration_review],["测试联调",run.integration_validation]].map(([label,r])=>{
        if(!r)return chip(label+"待执行");
        const ok=r.passed===true && r.returncode===0;
        return chip(label+(ok?"通过":"未通过"),ok?"done":"attention");
      }).join(""):"";
    const details=stage!=="development"&&read?`<div class="ps-evidence">
      ${stage==="delivery"?stageBadge(s.test,esc):joint}
      ${group?`<code title="${esc(group)}">提交组 ${esc(group.slice(0,12))}</code>`:""}
      ${run.quality_gate?.status==="failed"?anchor(esc,"#delivery/"+enc(run.key)+"/section/approval","核对门禁"):""}
      ${!group&&!row.req.sample&&!run.validation?.length?"等待同组提交":""}</div>`:"";
    return `<article class="ps-run" data-list-row><div class="ps-row"${row.paused?" data-paused":""}>${rowTitle(row,esc)}
      ${stageBadge(row.paused||status,esc)}
      <div class="ps-actions">${row.paused && row.next?.path?anchor(esc,row.next.path,esc(row.next.title)+arrow):""}
        ${path && (!row.paused || path!==row.next?.path)?anchor(esc,path,label+arrow):""}</div></div>
      ${tasks}${details}${read?gateSummary(run,ui):""}</article>`;
  }).join("");
  const empty=note("当前范围还没有交付，先从已确认的需求发起。",anchor(esc,href("requirements"),"查看需求"+arrow));
  return panel(title,items?(brief?items:searchable("ps-run-query","搜索需求、仓库或提交",items)):empty,
    brief?anchor(esc,href("delivery"),"查看全部 "+arrow):"");
}

function libraryPanel(){
  return panel("团队知识库",`<div class="ps-library">
    <div class="ps-filters"><input type="search" maxlength="120" data-ps-search aria-label="搜索团队知识" placeholder="搜索规则、决策、需求或提交组">
      <select aria-label="记录类型"><option value="">全部类型</option><option value="output">岗位产出</option>
      <option value="decision">产品知识</option><option value="ruling">规则裁决</option>
      <option value="promotion">跨项目规则</option><option value="receipt">交付回执</option></select>
      <label><input type="checkbox">仅有效来源</label></div>
    <div data-ps-results role="region" aria-label="团队知识记录"><p role="status">正在读取项目知识…</p></div></div>`);
}
export function libraryRows(ctx,result){
  if(result.product!==ctx.team.id || result.project!==ctx.project.id || !Array.isArray(result.items))throw Error("知识范围已变化");
  return result.items.filter(item=>item.project===ctx.project.id && (item.kind==="promotion"?!ctx.req:
    ctx.rows.some(r=>r.req.id===item.requirement && r.rev.number===item.version)));
}
export async function mountSpace(root,ctx,ui,read){
  const pick=root.querySelector("[data-ps-project]");
  pick?.addEventListener("change",()=>{location.hash=spaceLink(ctx.team.id,pick.value,ctx.tab);});
  const target=root.querySelector("[data-ps-role-target]");
  target?.addEventListener("change",()=>{location.hash=target.value;});
  const library=root.querySelector(".ps-library");
  if(!library)return;
  const results=library.querySelector("[data-ps-results]");
  const search=library.querySelector("[data-ps-search]");
  const hash=location.hash;
  try{
    const answer=await read({product:ctx.team.id,project:ctx.project.id});
    if(!root.isConnected||location.hash!==hash)return;
    const items=libraryRows(ctx,answer);
    const render=()=>{
      results.innerHTML=memoryResults(items,ctx,ui,{query:search.value,kind:library.querySelector("select").value,
        current:library.querySelector("[type=checkbox]").checked});
    };
    library.addEventListener("input",render);
    render();
  }catch(error){
    if(!root.isConnected||location.hash!==hash)return;
    if(error.status===401)return ui.expire();
    results.textContent="暂时无法读取项目知识，请核对项目授权并刷新。";
  }
}

export function spacePage(data,ctx,ui){
  const {team,project,req,rev,tab,href,reviews}=ctx;
  const {esc}=ui;
  if(ctx.invalid)return note("产品、项目或需求版本不可用，请核对当前权限。",anchor(esc,"#teams","返回产品团队"));
  const head=selector(data,ctx,ui);
  if(!project)return `<div class="ps-space">${head}${teamPanel(ctx,ui)}</div>`;
  const pinned=req?`<div class="ps-pin"><span>${navIcon("requirements")}${esc(req.title)} · v${rev.number}</span>
    ${anchor(esc,"#"+spaceLink(team.id,project.id,tab),"查看整个项目 ×")}</div>`:"";
  const notices=reviewNotices([{...team,reviews}],ctx.roles,esc);
  const newDoc=data.document_projects?.includes(project.id)?
    anchor(esc,docsPath(project)+"/new","新建文档","btn small primary"):"";
  const actions=`<div class="ps-bar"><strong>${esc(project.name)}</strong>
    <div class="ps-actions">${anchor(esc,"#home/project/"+enc(project.id),"项目待办")}
    ${newDoc}</div></div>`;
  let body;
  if(tab==="overview"){
    body=notices+teamPanel(ctx,ui)+
      `<div class="ps-columns"><div>${requirementList(ctx,ui,true)}${deliveryList(ctx,ui,true)}</div>
        <div>${documentList(ctx,ui,true)}${projectList(data,ctx,ui)}</div></div>`;
  }else if(tab==="knowledge")body=libraryPanel();
  else if(tab==="documents")body=documentList(ctx,ui);
  else if(tab==="requirements")body=requirementList(ctx,ui);
  else body=deliveryList(ctx,ui);
  return `<div class="ps-space" data-ps-view="${tab}">${head}${pinned||actions}${body}</div>`;
}

export function productTrail(data,req,number,esc){
  const team=data.product_teams?.find(t=>t.projects.includes(req.project));
  if(!team||!own(data.projects,req.project)||!req.revisions.some(v=>v.number===number))return "";
  const jump=tab=>"#"+spaceLink(team.id,req.project,tab,req.id,number);
  return `<div class="ps-trail" aria-label="当前产品与需求版本">
    ${anchor(esc,jump("overview"),navIcon("teams")+`<strong>${esc(team.name)}</strong> <small>· v${number}</small>`)}
    ${anchor(esc,jump("documents"),"关联文档")}${anchor(esc,jump("knowledge"),"团队知识")}</div>`;
}
