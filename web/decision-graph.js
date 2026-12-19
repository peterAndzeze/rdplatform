import {gateState} from "./business-gate.js";

// The graph is a projection for one visible requirement revision. It cannot
// authorize a repair, attest a test or create a second route for role approval.
const states={review:"待岗位复核",repair:"待修复",verify:"待复验",verified:"规则复验通过",learned:"已验证 · 可复用",blocked:"需核对"};
const checks={linked:"已关联",pending:"待验证",passed:"通过",failed:"未通过"};
const handoff={pending:"待复核",reviewed:"已复核",blocked:"待处理"};
const label=(labels,id,fallback)=>Object.hasOwn(labels,id)?labels[id]:fallback;
const list=xs=>Array.isArray(xs)?xs:[];
const count=x=>Number.isSafeInteger(x)&&x>=0?x:"—";
const route=(...parts)=>"#"+parts.map(encodeURIComponent).join("/");
const arrow='<svg width="18" height="16" viewBox="0 0 18 16" aria-hidden="true"><path d="M2 8h13M10 3l5 5-5 5"/></svg>';
const graphIcon='<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 7v6m2-8h2c4 0 0 10 5 10"/><circle cx="5" cy="5" r="2.5"/><circle cx="5" cy="15" r="2.5"/><circle cx="15" cy="15" r="2.5"/></svg>';

function visible(view,ctx){
  return view.latest && view.project===ctx.project?.id && view.product===ctx.team.id &&
    ctx.project?.delivery_repositories_accessible!==false && ctx.run?.status!=="scope_limited" &&
    view.requirement===ctx.requirement?.id && view.version===ctx.revision?.number &&
    !view.stages.some(s=>s.status==="restricted");
}

function selection(view,ctx){
  const g=view.impact;
  if(!list(g?.changes).length || !visible(view,ctx))return;
  const role=list(g.roles).find(r=>r.role===ctx.role.id);
  if(!role)return;
  const run=ctx.run?.key===g.run && ctx.run?.status!=="scope_limited"?ctx.run:null;
  if(g.java && g.run && !run)return;
  return {g,role,run};
}

function diff(row,esc){
  return `<span class="dg-diff"><del>${esc(row.before)}</del>${arrow}<strong>${esc(row.value)}</strong></span>`;
}

function sourceLink(id,version,line){
  return Number.isSafeInteger(line)&&line>0 ? route("requirements",id,version,"source",line):route("requirements",id,version);
}

// A related project must be explicitly present on the edge, in this product
// and in the viewer's current workspace. Never use the linked item's title or
// version to silently substitute a different accessible requirement.
function neighbor(row,ctx){
  const project=ctx.projects.find(p=>p.id===(row.project??ctx.project.id));
  if(!project)return {};
  const cross=project.id!==ctx.project.id;
  if(((cross || row.cross_project!=null) && row.cross_project!==cross) ||
    (cross && project.delivery_repositories_accessible===false))return {};
  const req=ctx.requirements.find(r=>r.id===row.requirement && r.project===project.id);
  if(!req?.revisions.some(r=>r.number===row.version))return {};
  return {project,cross,req};
}

function related(rows,ctx,esc){
  return list(rows).flatMap(row=>{
    const {project,cross,req}=neighbor(row,ctx);
    if(!req)return [];
    const url=route("requirements",req.id,row.version);
    const title=`${esc(req.title)}<small>${esc(req.id)} · v${esc(row.version)} · 第 ${esc(row.line)} 行 ↗</small>`;
    if(!cross)return [`<a href="${url}">${title}</a>`];
    const role=route("teams",ctx.team.id,req.id,row.version,ctx.role.id);
    const code=project.delivery_repositories_accessible===true?list(row.code):[];
    return [`<div class="dg-other">
      <strong>跨项目 · ${esc(project.name)}<small>${esc(project.id)}</small></strong>
      <a href="${sourceLink(req.id,row.version,row.line)}">${title}</a>
      ${row.condition?`<small>适用条件 · ${esc(row.condition)}</small>`:""}
      ${list(row.criteria).length?`<small>关联 · ${esc(row.criteria.join("、"))}</small>`:""}
      ${code.length?`<details><summary>该项目基线 · ${code.length} 处</summary>
        ${code.map(c=>list(c.chain).length?chainDetails(c,"base",esc):locationDetails(c,esc)).join("")}</details>`:""}
      <a class="dg-peer" href="${role}">进入${esc(ctx.role.name)}复核 →</a>
    </div>`];
  });
}

export function incomingPanel(view,ctx,{esc}){
  if(!list(view.incoming).length || !visible(view,ctx))return "";
  const rows=view.incoming.flatMap(row=>{
    const {project,req,cross}=neighbor({...row,cross_project:true},ctx);
    if(!req || !cross)return [];
    const role=route("teams",ctx.team.id,req.id,row.version,ctx.role.id);
    const source=sourceLink(req.id,row.version,row.line);
    const target=sourceLink(view.requirement,view.version,row.target_line);
    return [`<div class="dg-peer-row">
      <p>${esc(project.name)} · ${esc(project.id)} / ${esc(req.title)} · v${esc(row.version)}</p>
      <div><b>${esc(row.topic)}</b> ${diff(row,esc)}</div>
      <a href="${source}">来源第 ${esc(row.line)} 行 ${esc(list(row.criteria).join("、"))} ↗</a>
      <a href="${target}">本项目第 ${esc(row.target_line)} 行 ${esc(list(row.target_criteria).join("、"))} ↗</a>
      ${view.editable?`<a href="${route("requirements",view.requirement,view.version)}">前往本项目修订 →</a>`:""}
      <a class="dg-peer" href="${role}">进入来源项目 · ${esc(ctx.role.name)}复核 →</a>
    </div>`];
  });
  return rows.length?`<section class="card dg dg-incoming" aria-label="跨项目规则关联">
    <header>${graphIcon}<h3>关联项目有变更</h3><span>只读关联，不会替代本项目规则。</span></header>
    ${rows.join("")}</section>`:"";
}

function locationDetails(c,esc){
  return `<details>
    <summary><code>${esc(c.repo)} / ${esc(c.method)}</code><small>${esc(c.path)}:${esc(c.line)}</small></summary>
    <code class="dg-hash">${esc(c.commit)}</code></details>`;
}

const sameHop=(a,b)=>["repo","path","method","line","commit"].every(k=>a?.[k]===b?.[k]);
function policyFor(row,impl,current=false){
  const rows=current?impl.corrections:impl.locations;
  const inferred=current?impl.runtime?.candidate_static:impl.runtime?.static;
  if(row.mode!=="static" && !(row.mode==="runtime" && impl.runtime))return;
  const sources=row.mode==="static" && impl.runtime?inferred:rows;
  return list(sources).find(src=>sameHop(row,src) && list(row.chain).length &&
    src.chain?.length===row.chain.length && row.chain.every((h,i)=>sameHop(h,src.chain[i]) &&
      h.service===src.chain[i].service && h.transport===src.chain[i].transport));
}
function bound(rows,impl,commits,current){
  const key=current?"commit":"base";
  return list(rows).length && rows.every(row=>policyFor(row,impl,current) &&
    [row,...row.chain].every(h=>h.commit && commits.some(c=>c.repo===h.repo && c[key]===h.commit)));
}

// Single-repository delivery may have a signed group only on the review.
// Match it to the registered task, checked commit and any completion receipt.
export function deliveryGroup(run,id){
  if(run?.commit_group)return run.commit_group;
  if(!id || list(run?.tasks).length!==1 || list(run.validation).length!==1)return;
  const [task]=run.tasks,[check]=run.validation;
  const {repo,base,change}=task,commit=change?.commit;
  const closed=run.completion?.current?.group?.id;
  if(!repo || !base || !commit || (closed && closed!==id) || (change.repo && change.repo!==repo) ||
    (change.base && change.base!==base) || check.repo!==repo || check.commit!==commit ||
    check.passed!==true || check.returncode!==0)return;
  return {id,commits:[{repo,base,commit}]};
}

// Java review and a scenario-by-scenario business gate have different receipts.
export function javaEvidence(g,run,impl){
  const group=deliveryGroup(run,g.feedback?.group), commits=list(group?.commits);
  const f=g.feedback;
  const sameSet=rows=>list(rows).length===commits.length && commits.every((c,i)=>
    ["repo","commit","base"].every(k=>c[k] && rows[i]?.[k]===c[k]));
  const sameGroup=!!group?.id && commits.length>0 && (!f?.group || group.id===f.group) &&
    new Set(commits.map(c=>c.repo)).size===commits.length &&
    commits.every(c=>list(run.tasks).some(t=>t.repo===c.repo && t.base===c.base));
  const review=run?.integration_review,test=run?.integration_validation;
  const joined=sameGroup && (commits.length===1?
    run.validation?.some(r=>r.repo===commits[0].repo && r.commit===commits[0].commit && r.passed && r.returncode===0):
    review?.script_sha256 && review.script_sha256===test?.script_sha256 &&
    [review,test].every(r=>r.group===group.id && r.passed===true && r.returncode===0 && sameSet(r.commits)));
  const verified=joined && f?.verified===true && f.group===group.id && g.run===run.key && impl?.run===run.key && impl.status==="verified" && !impl.limited &&
    impl.group===group.id && sameSet(impl.commits) && g.changes.every(c=>
      bound(c.code,impl,commits,false) && bound(c.corrections,impl,commits,true) &&
      c.code.length===c.corrections.length && c.code.every(base=>candidate(c,base,impl)));
  const evidence=run?.release_evidence;
  const ids=new Set(g.changes.flatMap(c=>list(c.criteria)));
  const scenarios=verified && f.scenario_receipts===true && f.passed===f.total && ids.size===f.total &&
    evidence?.group===group.id && [...ids].every(id=>list(evidence.scenarios).some(
      item=>item.id===id && item.review===true && item.test===true));
  return {impl,joined,verified,single:commits.length===1,scenarios,affected:ids.size};
}

function chainDetails(c,phase,esc){
  const transport={entry:"入口",local:"本地",rpc:"RPC",consume:"消息消费",dynamic:"动态"};
  const hops=list(c.chain);
  return `<details class="dg-path" data-dg-path="${phase}">
    <summary>${phase==="base"?"基线":"候选"} · ${c.mode==="runtime"?"实际执行":"静态分析"} · ${hops.length} 个方法
      <small>${esc(c.repo)} / ${esc(c.method)}</small><small>${esc(c.path)}:${esc(c.line)}</small></summary>
    <ol>${hops.map(h=>`<li>${h.service?`<small>${esc([label(transport,h.transport,h.transport),h.service].filter(Boolean).join(" · "))}</small>`:""}
      ${locationDetails(h,esc)}</li>`).join("")}</ol>
  </details>`;
}

function candidate(row,base,impl){
  const src=policyFor(base,impl);
  return src && list(row.corrections).find(c=>c.mode===base.mode && policyFor(c,impl,true)?.kind===src.kind);
}

function javaNodes(row,java,run,esc){
  const {impl,verified}=java;
  if(!run || !impl || impl.run!==run.key || impl.limited)return [];
  return list(row.code).flatMap((c,i)=>{
    const src=policyFor(c,impl);
    if(!src || !bound([c],impl,list(run.tasks),false))return [];
    const next=verified && candidate(row,c,impl);
    return [`<div class="dg-compare">${chainDetails(c,"base",esc)}${next?chainDetails(next,"candidate",esc):""}
      ${i===row.code.length-1?`<button class="dg-jump" type="button" data-dg-trace="${esc(src.kind)}">查看实现依据 ↓</button>`:""}</div>`];
  });
}

function javaFeedback(java,run){
  const {impl,joined,verified,single,scenarios,affected}=java;
  if(!run)return "<span>真实交付待启动</span>";
  const state={ready:"待核对基线",disputed:"执行路径待裁决",repair:"待修复",matched:"待复验",stale:"依据已变化"};
  const step=verified?"实现已复验":impl?.can_retest?"待复验":label(state,impl?.status,"规则待核对");
  return `<span>${joined?(single?"仓库检查通过":"同组联调通过"):"待核对提交与联调"}</span><span>${step}</span>
    ${scenarios?`<span>关联验收 ${affected} / ${affected} 通过</span>`:""}
    ${impl?'<button type="button" class="dg-jump" data-dg-trace="">前往代码核对 ↓</button>':""}`;
}

function nodes(title,items,empty){
  return `<section><h4>${title}<small>${items.length}</small></h4>
    ${items.length?items.join(""):`<p>${empty}</p>`}</section>`;
}

function rule(row,index,ctx,run,java,esc){
  const {requirement,revision}=ctx;
  const url=(version,line)=>sourceLink(requirement.id,version,java?line:null);
  const previous=`<a href="${url(revision.number-1,row.previous_line)}">v${revision.number-1} · 第 ${esc(row.previous_line)} 行</a>`;
  const current=`<a href="${url(revision.number,row.line)}">v${revision.number} · 第 ${esc(row.line)} 行</a>`;
  const code=java?javaNodes(row,java,run,esc):list(row.code).map(c=>locationDetails(c,esc));
  const href=run?route("delivery",run.key,"section","tests"):url(revision.number);
  const cases=list(row.cases).map(c=>{
    const status=java&&(!java.scenarios || !list(row.criteria).includes(c.id))?"linked":c.status;
    const target=java?url(revision.number,c.line):href;
    const address=[c.repo,c.method].filter(Boolean).join(" / ");
    return `<a class="dg-case" href="${target}" data-dg-case="${esc(c.id)}">
      <b>${esc(c.id)}</b><span class="dg-check" data-check="${esc(status)}">${label(checks,status,"待核对")}</span>
      ${address?`<small>${esc(address)}</small>`:""}
      ${java&&c.line?`<small>第 ${esc(c.line)} 行 ↗</small>`:""}</a>
      ${java?.scenarios && status==="passed"?`<a class="dg-receipt" href="${route("delivery",run.key,"section","acceptance",c.id)}">核对 ${esc(c.id)} 双岗回执 →</a>`:""}`;
  });
  return `<details class="dg-rule"${index===0?" open":""}>
    <summary><b>${esc(row.subject)} · ${esc(row.topic)}</b>${diff(row,esc)}</summary>
    <div class="dg-source">${row.condition?`<span>${esc(row.condition)}</span>`:""}
      <span>原文　${previous} → ${current}</span>
      <b>${esc(list(row.criteria).join("、"))}</b></div>
    <div class="dg-branches${java?" dg-java":""}">
      ${nodes("关联需求",related(row.related,ctx,esc),"暂无其他关联需求")}
      ${nodes(java?"Java 调用链":"基线代码",code,java&&!run?"交付启动后核对基线":"尚未定位实现")}
      ${nodes(java&&!java.scenarios?"关联验收标准":"受影响用例",cases,"待核对用例")}
    </div>
  </details>`;
}

function learned(g,run,roles){
  const f=g.feedback;
  if(!run || !f?.reusable || !f.group || f.group!==run.commit_group?.id ||
    !Number.isSafeInteger(f.total) || f.total<1 || f.passed!==f.total || list(f.failed).length ||
    !roles.every(r=>g.roles.some(item=>item.role===r.id && item.status==="reviewed")))return false;
  const gate=gateState(run);
  return gate?.passed && gate.current.results.length===f.total && g.changes.every(row=>
    list(row.code).length && row.code.every(node=>run.commit_group.commits.some(item=>
      item.repo===node.repo && item.base===node.commit)) &&
    list(row.cases).length && row.cases.every(c=>
      c.status==="passed" && gate.current.results.some(r=>r.id===c.id && r.repo===c.repo && r.passed)));
}

function regressions(g,run,ready,esc){
  if(!list(g.feedback?.regressions).length)return "";
  const gate=gateState(run);
  if(!gate?.passed)return "";
  const ids=g.feedback.regressions.filter(entry=>entry.group===gate.current.group &&
    gate.current.results.some(r=>r.id===entry.id && r.repo===entry.repo && r.passed) &&
    gate.history.some(h=>h.group===entry.failed_group && h.passed===false &&
      list(h.results).some(r=>r.id===entry.id && r.repo===entry.repo && r.passed===false))).map(r=>r.id);
  if(!ids.length)return "";
  return `<p class="dg-regression">${esc([...new Set(ids)].join("、"))} 已从失败转为通过。${ready?"后续需求引用该规则时会提示复测这些用例。":"仍需完成岗位复核。"}</p>`;
}

export function impactPanel(view,ctx,{esc},editor=false){
  const selected=selection(view,ctx);
  if(!selected)return "";
  const {g,role,run}=selected;
  const focus=`<div class="dg-focus"><strong>${esc(ctx.role.name)} · ${esc(role.action)}</strong>
    <p>${esc(role.reason)}</p></div>`;
  if(editor)return `<section class="dg-note">${focus}${g.changes.map(r=>
    `<div><b>${esc(r.subject)} · ${esc(r.topic)}</b> ${diff(r,esc)}</div>`).join("")}
    <p>${role.role==="product"?"请在业务规则中单独一行写明本版口径。":""}${g.java?"核对关联项目与调用链，岗位复核和逐项验收需分别确认。":"四岗复核并通过同组复验后，符合条件的规则才可供本项目后续需求引用。"}</p></section>`;
  const f=g.feedback||{};
  const java=g.java?javaEvidence(g,run,view.implementation):null;
  let status=g.status;
  if(status==="learned" && (java || !learned(g,run,ctx.roles)))status="blocked";
  if(status==="verified" && (!java?.verified ||
    !["intake","product","engineering","qa"].every(role=>g.roles.some(r=>r.role===role && r.status==="reviewed"))))status="blocked";
  const summary=!run&&!g.run?"<span>真实交付待启动</span>":java?javaFeedback(java,run):f.total?`<span>复验通过 ${count(f.passed)} / ${count(f.total)}</span>`:"<span>待验收</span>";
  const path=ctx.roles.map(r=>{
    const step=g.roles.find(item=>item.role===r.id);
    const url=route("teams",view.product,view.requirement,view.version,r.id);
    return `<a href="${url}" data-dg-role="${esc(r.id)}" ${r.id===role.role?'aria-current="step"':""}>
      <b>${esc(r.name)}</b><small>${label(handoff,step?.status,"待核对")}</small></a>`;
  }).join("");
  const failures=list(f.failed).length?`<span>未通过 · ${esc(f.failed.join("、"))}</span>`:"";
  const group=f.group?`<details><summary>提交组 · ${esc(f.group.slice(0,12))}</summary>
    <code class="dg-hash">${esc(f.group)}</code></details>`:"";
  return `<section class="card dg tm-${esc(role.role)}" aria-label="业务规则变更图谱" data-impact="${esc(status)}">
    <header>${graphIcon}<h3>规则变更影响</h3><span class="dg-status">${label(states,status,"待核对")}</span></header>
    ${g.changes.map((r,i)=>rule(r,i,ctx,run,java,esc)).join("")}
    <nav aria-label="查看各岗复核依据">${path}</nav>${focus}
    ${java&&!java.scenarios?'<p class="dg-caution">验收编号仅用于追溯，尚未核实本组逐项执行回执。</p>':regressions(g,run,status==="learned",esc)}
    <footer><b>执行反馈</b>${summary}
      ${failures}<span>返工 ${count(f.repairs)} 次</span>${group}
      ${run?`<div><a href="${route("delivery",run.key,"section","workflow")}">修复任务 ↗</a>
        <a href="${route("delivery",run.key,"section","tests")}">复验回执 ↗</a></div>`:!g.run?`<div><a href="${route("requirements",view.requirement,view.version)}">前往需求核对与启动 →</a></div>`:""}
    </footer></section>`;
}
