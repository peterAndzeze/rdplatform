import {deliveryGroup} from "./decision-graph.js";

// Two independently authorised deliveries. This panel cannot start either workflow,
// add grants or attest an individual scenario. Commands use only the current view.
const states={
  available:"待发起",invited:"待目标确认",active:"协同中",waiting:"等待复验",
  ready:"可组合核验",failed:"组合未通过",passed:"组合通过",stale:"依据已失效",limited:"仅本项目"
};
const progress={
  prepare:"待准备",review:"待复核",ready:"可启动",running:"执行中",blocked:"已阻塞",retest:"待复验",verified:"已复验"
};
const actions={
  invite_project_repair:"发起协同",accept_project_repair:"确认目标项目参与",
  verify_project_repair:"核验组合回执",cancel_project_repair:"撤销申请"
};
const list=x=>Array.isArray(x)?x:[];
const digest=x=>typeof x==="string" && /^[a-f0-9]{64}$/.test(x);
const sha=x=>typeof x==="string" && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(x);
const route=(...parts)=>"#"+parts.map(encodeURIComponent).join("/");
const peerIcon='<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 6.5v6M15 6.5v6m-10-4c4 0 4 4 10 4"/><circle cx="5" cy="4" r="2.5"/><circle cx="5" cy="15" r="2.5"/><circle cx="15" cy="4" r="2.5"/><circle cx="15" cy="15" r="2.5"/></svg>';

function projectEnd(row,ctx){
  if(!row)return;
  const project=ctx.projects.find(p=>p.id===row.project && p.delivery_repositories_accessible!==false);
  const req=project && ctx.requirements.find(r=>r.project===project.id && r.id===row.requirement);
  if(!req?.revisions.some(v=>v.number===row.version))return;
  const run=list(ctx.runs).find(r=>r.key===row.run && r.requirement===req.id && r.version===row.version);
  if(row.run && (!run || run.status==="scope_limited"))return;
  return {row,project,req,run};
}

function currentGroup({row,run}){
  const group=deliveryGroup(run,row.group), expected=list(group?.commits), rows=list(row.commits);
  return row.status==="verified" && /^CG-[a-f0-9]{64}$/.test(row.group) && group?.id===row.group && rows.length>0 &&
    rows.length===expected.length && new Set(rows.map(r=>r.repo)).size===rows.length &&
    rows.every(c=>sha(c.commit) && sha(c.base) && expected.some(i=>
      i.repo===c.repo && i.base===c.base && i.commit===c.commit));
}

function resultValid(r,source,target){
  return r && r.id && list(source.row.criteria).includes(r.source_ac) && list(target.row.criteria).includes(r.target_ac) &&
    [r.inputs,r.expected,r.actual].every(a=>list(a).length && a.every(Number.isSafeInteger)) && r.expected.length===r.actual.length;
}

function passed(record,source,target){
  const results=list(record?.results);
  return record?.passed===true && digest(record.digest) && results.length>0 &&
    new Set(results.map(r=>r?.id)).size===results.length && results.every(r=>
      resultValid(r,source,target) && r.passed===true && JSON.stringify(r.expected)===JSON.stringify(r.actual)) &&
    [source,target].every((end,i)=>list(end.row.criteria).every(id=>results.some(r=>id===(i?r.target_ac:r.source_ac))));
}

function projection(view,ctx,index){
  const row=list(view?.repairs)[index];
  if(!row || !view.latest || !["source","target"].includes(row.side) || view.product!==ctx.team.id ||
    view.project!==ctx.project?.id || view.requirement!==ctx.requirement?.id || view.version!==ctx.revision?.number ||
    view.stages.some(s=>s.status==="restricted"))return;
  const source=projectEnd(row.source,ctx),target=projectEnd(row.target,ctx);
  const here=row[row.side];
  const restricted=!source || !target;
  if(!(row.side==="source"?source:target) || (row.source && !source) || (row.target && !target) ||
    source?.project.id===target?.project.id)return;
  if(here.project!==view.project || here.requirement!==view.requirement || here.version!==view.version)return;
  const current=!restricted && [source,target].every(currentGroup) && source.row.group!==target.row.group;
  const receipts=restricted?[]:list(row.receipts);
  let status=Object.hasOwn(states,row.status)?row.status:"stale";
  if(!restricted && (["ready","failed","passed"].includes(status) && !current ||
    status==="passed" && !passed(receipts.at(-1),source,target)))status="stale";
  if(restricted && ["ready","passed","failed"].includes(status))status="limited";
  const can=verb=>{
    if(!view.editable || !row.id || !row.token || !list(row.actions).includes(verb))return false;
    switch(verb){
      case "invite_project_repair":return !restricted && status==="available" && row.side==="source";
      case "accept_project_repair":return status==="invited" && row.side==="target";
      case "verify_project_repair":return current && ["ready","failed"].includes(status);
      case "cancel_project_repair":return ["invited","active","stale"].includes(status) &&
        !source?.run?.workflow && !target?.run?.workflow;
      default:return false;
    }
  };
  return {row,source,target,status,can,receipts,restricted};
}

export function repairCommand(view,ctx,index,verb){
  const item=projection(view,ctx,index);
  if(!item?.can(verb))return;
  return {requirement:view.requirement,version:view.version,id:item.row.id,token:item.row.token};
}

// Copy a fresh, scoped challenge. No arbitrary server fields, credentials or
// action tokens are serialised or placed in markup.
export function collectionSheet(view,ctx,index){
  const item=projection(view,ctx,index);
  if(!item?.can("verify_project_repair"))return;
  const c=item.row.challenge;
  if(!c || !ctx.workspace || c.workspace!==ctx.workspace || typeof c.collector!=="string" || !/^[a-f0-9]{32}$/.test(c.collector) ||
    !digest(c.scope) || !digest(c.nonce) || c.attempt!==item.receipts.length+1)return;
  const {workspace,collector,scope,attempt,nonce}=c;
  const ticket={workspace,collector,scope,attempt,nonce};
  for(const side of ["source","target"]){
    const part=c[side],expected=item[side].row;
    if(!part || part.project!==expected.project || part.run!==expected.run || part.group!==expected.group ||
      !list(expected.criteria).length || !expected.criteria.every(id=>/^AC-L?\d{1,8}$/.test(id)) ||
      JSON.stringify(part.criteria)!==JSON.stringify(expected.criteria) ||
      !expected.commits.every(v=>part.commits?.[v.repo]===v.commit))return;
    ticket[side]={project:part.project,run:part.run,group:part.group,criteria:part.criteria,
      commits:Object.fromEntries(expected.commits.map(v=>[v.repo,v.commit]))};
  }
  return JSON.stringify(ticket);
}

function criterionLink(req,row,run,id,esc){
  if(run?.release_evidence?.scenarios?.some(r=>r.id===id))
    return `<a href="${route("delivery",run.key,"section","acceptance",id)}">${esc(id)} ↗</a>`;
  const source=req.revisions.find(v=>v.number===row.version)?.source;
  const line=source?.split("\n").findIndex(text=>/^\s*(?:[-*+]\s+)?(AC-\d+)\b/i.exec(text)?.[1].toUpperCase()===id);
  return line>=0?`<a href="${route("requirements",req.id,row.version,"source",line+1)}">${esc(id)} ↗</a>`:
    `<span>${esc(id)}</span>`;
}

function projectBox(part,name,ctx,status,esc){
  if(!part)return '<div class="pr-private"><b>另一项目受限</b><span>仅展示本项目授权范围</span></div>';
  const {row,project,req,run}=part;
  const local=project.id===ctx.project.id;
  const title=route("requirements",req.id,row.version);
  const role=route("teams",ctx.team.id,req.id,row.version,ctx.role.id);
  const prepared=row.status==="ready" && ["available","invited"].includes(status);
  const state=prepared?"已复核":Object.hasOwn(progress,row.status)?progress[row.status]:"待核对";
  const commits=list(row.commits);
  const group=currentGroup(part)?
    `<details><summary>${commits.length} 仓 · ${esc(row.group.slice(0,12))}</summary>
      <code>${esc(row.group)}</code>${commits.map(c=>`<div class="pr-commit">
        <b>${esc(c.repo)}</b><span>基线</span><code>${esc(c.base)}</code>
        <span>提交</span><code>${esc(c.commit)}</code></div>`).join("")}</details>`:"";
  const ac=list(row.criteria).map(id=>criterionLink(req,row,run,id,esc));
  const launch=!["available","invited","stale"].includes(status);
  const workflow=run && launch && (run.workflow || row.status==="ready" || row.status==="blocked");
  const label=row.status==="ready"&&!run?.workflow?"前往启动交付":row.status==="blocked"?"排查与重试":"查看执行与联调";
  return `<div class="pr-project" data-pr-side="${name}">
    <div><span class="pr-side">${name==="source"?"来源":"目标"}</span><strong>${esc(project.name)}</strong>
      <span class="pr-state">${state}</span></div>
    <a class="pr-title" href="${title}">${esc(req.title)} · v${esc(row.version)} ↗</a>
    <div class="pr-meta"><span>${esc(req.id)}</span>${ac.join("")}</div>
    ${group}
    <div class="pr-links">${local?"":`<a href="${role}">进入${esc(ctx.role.name)}复核 →</a>`}
      ${workflow?`<a href="${route("delivery",run.key,"section","workflow")}">${label} →</a>`:""}</div>
  </div>`;
}

function history(item,{esc,time}){
  const {receipts,source,target,status}=item;
  if(!receipts.length || status==="stale")return "";
  const latest=receipts.at(-1);
  return `<details class="pr-history"${status==="failed"?" open":""}>
    <summary>组合回执 · ${receipts.length} 次<span>${list(latest.results).length} 项边界检查</span></summary>
    ${receipts.slice().reverse().map((record,i)=>{
      const title=passed(record,source,target)?"通过":record.passed===false?"未通过":"待核对";
      const when=Number.isFinite(record.collected)?time(record.collected*1000):"";
      const rows=list(record.results).filter(r=>resultValid(r,source,target));
      return `<section><div class="pr-attempt"><b>第 ${receipts.length-i} 次 · ${title}</b><span>${esc(when)}</span></div>
        ${rows.map(r=>{
          const ok=r.passed===true && JSON.stringify(r.expected)===JSON.stringify(r.actual);
          return `<div class="pr-row" data-pr-result="${ok?"pass":"fail"}">
            <div><strong>${esc(r.id)}</strong><b>${ok?"通过":"未通过"}</b></div>
            <span>${esc(r.source_ac)} → ${esc(r.target_ac)}</span>
            <span>输入 ${esc(r.inputs.join("、"))}</span><span>预期 ${esc(r.expected.join("、"))}</span>
            <span>实际 ${esc(r.actual.join("、"))}</span>
          </div>`;
        }).join("")}
        ${digest(record.digest)?`<details><summary>回执摘要 · ${esc(record.digest.slice(0,12))}</summary><code>${esc(record.digest)}</code></details>`:""}
      </section>`;
    }).join("")}
  </details>`;
}

function nextText({status,row,can,restricted}){
  if(status==="stale")return "本次依据已失效，请刷新并核对两边的授权、版本和提交。";
  if(restricted)return can("accept_project_repair")?"请核对本项目需求、版本和验收标准，仅确认本项目参与。":"仅可查看本项目进展。";
  if(row.blocked)return row.blocked;
  switch(status){
    case "available":return can("invite_project_repair")?"两边已分别复核。发起后，目标项目仍需独立确认。":"等待来源项目发起协同。";
    case "invited":return row.side==="target"?"核对两边的需求、版本与验收编号，再决定是否参与。":"等待目标项目确认，暂未启动交付。";
    case "active":return "协同已确认。两个项目分别启动交付，各自完成联调与复验。";
    case "waiting":return "两边的提交、联调与复核齐备后可核验组合回执。";
    case "ready":return "用本次采集单运行跨项目检查，再核验回执。";
    case "failed":return "展开回执核对差异，修复后用新采集单重试。";
    case "passed":return "已核对两边的提交和组合结果。上线状态仍由各项目确认。";
  }
}

function controls(item,copy){
  const button=(verb,primary=true)=>`<button type="button" class="btn small${primary?" primary":""}" data-repair-action="${verb}">${actions[verb]}</button>`;
  return `<div class="pr-actions">
    ${copy?'<button type="button" class="btn small" data-repair-copy>复制采集单</button>':""}
    ${item.can("invite_project_repair")?button("invite_project_repair"):""}
    ${item.can("verify_project_repair")?button("verify_project_repair"):""}
    ${item.can("accept_project_repair")?`<details><summary class="btn small primary">核对并确认</summary>
      <p>仅确认本次协同。两个项目各自授权、分别启动。</p>${button("accept_project_repair")}</details>`:""}
    ${item.can("cancel_project_repair")?`<details><summary class="btn small">取消协同</summary>
      <p>撤销当前申请，后续协同需重新确认。</p>${button("cancel_project_repair",false)}</details>`:""}
  </div>`;
}

export function repairCards(view,ctx,ui){
  const {esc}=ui;
  return list(view.repairs).map((_,index)=>{
    const item=projection(view,ctx,index);
    if(!item)return "";
    const {row,status}=item;
    const copy=!!collectionSheet(view,ctx,index);
    return `<section class="card pr-pair" tabindex="-1" data-project-repair="${index}" data-pr-status="${status}" aria-label="跨项目协同修复">
      <header>${peerIcon}<h3>跨项目协同修复</h3><b>${states[status]}</b></header>
      ${item.restricted?"":`<p class="pr-change"><strong>${esc(row.topic)}</strong><del>${esc(row.before)}</del> → <b>${esc(row.value)}</b></p>`}
      <div class="pr-projects">${projectBox(item.source,"source",ctx,status,esc)}${projectBox(item.target,"target",ctx,status,esc)}</div>
      ${history(item,ui)}
      <footer><p role="status" aria-live="polite">${esc(nextText(item))}</p>${controls(item,copy)}</footer>
    </section>`;
  }).join("");
}
