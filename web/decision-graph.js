import {gateState} from "./business-gate.js";

// The graph is a projection for one visible requirement revision. It cannot
// authorize a repair, attest a test or create a second route for role approval.
const states={review:"待岗位复核",repair:"待修复",verify:"待复验",learned:"已验证 · 可复用",blocked:"需核对"};
const checks={pending:"待验证",passed:"通过",failed:"未通过"};
const handoff={pending:"待复核",reviewed:"已复核",blocked:"待处理"};
const label=(labels,id,fallback)=>Object.hasOwn(labels,id)?labels[id]:fallback;
const list=xs=>Array.isArray(xs)?xs:[];
const count=x=>Number.isSafeInteger(x)&&x>=0?x:"—";
const route=(...parts)=>"#"+parts.map(encodeURIComponent).join("/");
const arrow='<svg width="18" height="16" viewBox="0 0 18 16" aria-hidden="true"><path d="M2 8h13M10 3l5 5-5 5"/></svg>';
const graphIcon='<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 7v6m2-8h2c4 0 0 10 5 10"/><circle cx="5" cy="5" r="2.5"/><circle cx="5" cy="15" r="2.5"/><circle cx="15" cy="15" r="2.5"/></svg>';

function selection(view,ctx){
  const g=view.impact;
  if(!view.latest || !list(g?.changes).length || view.project!==ctx.project?.id ||
    view.product!==ctx.team.id || view.requirement!==ctx.requirement?.id || view.version!==ctx.revision?.number ||
    view.stages.some(s=>s.status==="restricted"))return;
  const role=list(g.roles).find(r=>r.role===ctx.role.id);
  if(!role)return;
  const run=ctx.run?.key===g.run && ctx.run?.status!=="scope_limited"?ctx.run:null;
  return {g,role,run};
}

function diff(row,esc){
  return `<span class="dg-diff"><del>${esc(row.before)}</del>${arrow}<strong>${esc(row.value)}</strong></span>`;
}

function related(rows,ctx,esc){
  return list(rows).flatMap(row=>{
    const req=ctx.requirements.find(r=>r.id===row.requirement && r.project===ctx.project.id);
    if(!req?.revisions.some(r=>r.number===row.version))return [];
    return [`<a href="${route("requirements",req.id,row.version)}">
      ${esc(req.title)}<small>${esc(req.id)} · v${esc(row.version)} · 第 ${esc(row.line)} 行 ↗</small></a>`];
  });
}

function nodes(title,items,empty){
  return `<section><h4>${title}<small>${items.length}</small></h4>
    ${items.length?items.join(""):`<p>${empty}</p>`}</section>`;
}

function rule(row,index,ctx,run,esc){
  const {requirement,revision}=ctx;
  const previous=`<a href="${route("requirements",requirement.id,revision.number-1)}">v${revision.number-1} · 第 ${esc(row.previous_line)} 行</a>`;
  const current=`<a href="${route("requirements",requirement.id,revision.number)}">v${revision.number} · 第 ${esc(row.line)} 行</a>`;
  const code=list(row.code).map(c=>`<details>
    <summary><code>${esc(c.repo)} / ${esc(c.method)}</code><small>${esc(c.path)}:${esc(c.line)}</small></summary>
    <code class="dg-hash">${esc(c.commit)}</code></details>`);
  const href=run?route("delivery",run.key,"section","tests"):route("requirements",requirement.id,revision.number);
  const cases=list(row.cases).map(c=>`<a class="dg-case" href="${href}" data-dg-case="${esc(c.id)}">
    <b>${esc(c.id)}</b><span class="dg-check" data-check="${esc(c.status)}">${label(checks,c.status,"待核对")}</span>
    <small>${esc(c.repo)} / ${esc(c.method)}</small></a>`);
  return `<details class="dg-rule"${index===0?" open":""}>
    <summary><b>${esc(row.subject)} · ${esc(row.topic)}</b>${diff(row,esc)}</summary>
    <div class="dg-source">${row.condition?`<span>${esc(row.condition)}</span>`:""}
      <span>原文　${previous} → ${current}</span>
      <b>${esc(list(row.criteria).join("、"))}</b></div>
    <div class="dg-branches">
      ${nodes("关联需求",related(row.related,ctx,esc),"暂无其他关联需求")}
      ${nodes("基线代码",code,"尚未定位实现")}
      ${nodes("受影响用例",cases,"待核对用例")}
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
    <p>${role.role==="product"?"请在业务规则中单独一行写明本版口径。":""}四岗复核并通过同组复验后，符合条件的规则才可供本项目后续需求引用。</p></section>`;
  const f=g.feedback||{};
  const status=g.status==="learned"&&!learned(g,run,ctx.roles)?"blocked":g.status;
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
    ${g.changes.map((r,i)=>rule(r,i,ctx,run,esc)).join("")}
    <nav aria-label="查看各岗复核依据">${path}</nav>${focus}
    ${regressions(g,run,status==="learned",esc)}
    <footer><b>执行反馈</b>${f.total?`<span>复验通过 ${count(f.passed)} / ${count(f.total)}</span>`:"<span>待验收</span>"}
      ${failures}<span>返工 ${count(f.repairs)} 次</span>${group}
      ${run?`<div><a href="${route("delivery",run.key,"section","workflow")}">修复任务 ↗</a>
        <a href="${route("delivery",run.key,"section","tests")}">复验回执 ↗</a></div>`:""}
    </footer></section>`;
}
