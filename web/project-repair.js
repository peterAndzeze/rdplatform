import {deliveryGroup} from "./decision-graph.js";

// A project can approve its own plan. The server owns dispatch and verification.
const states={
  available:"待发起",invited:"待目标确认",active:"协同中",waiting:"等待复验",
  ready:"可组合核验",failed:"组合未通过",passed:"组合通过",stale:"依据已失效",limited:"仅本项目"
};
const progress={
  prepare:"待准备",review:"待复核",ready:"可启动",running:"执行中",blocked:"已阻塞",retest:"待复验",verified:"已复验"
};
const actions={
  invite_project_repair:"发起协同",accept_project_repair:"确认目标项目参与",
  verify_project_repair:"核验组合回执",cancel_project_repair:"撤销申请",automate_project_repair:"授权本项目自动执行"
};
const phases={
  available:"待授权",authorizing:"等待另一方授权",running:"代码修复中",probing:"跨服务预验中",
  repairing:"返修中",review:"待双方复核",verifying:"正式核验中",passed:"组合通过",blocked:"自动执行暂停"
};
const sides=["source","target"];
const list=x=>Array.isArray(x)?x:[];
const digest=x=>typeof x==="string" && /^[a-f0-9]{64}$/.test(x);
const sha=x=>typeof x==="string" && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(x);
const route=(...parts)=>"#"+parts.map(encodeURIComponent).join("/");
const peerIcon='<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><path d="M5 6.5v6M15 6.5v6m-10-4c4 0 4 4 10 4"/><circle cx="5" cy="4" r="2.5"/><circle cx="5" cy="15" r="2.5"/><circle cx="15" cy="4" r="2.5"/><circle cx="15" cy="15" r="2.5"/></svg>';

function projectEnd(row,ctx){
  if(!row)return;
  const project=ctx.projects.find(p=>p.id===row.project && p.delivery_repositories_accessible!==false);
  const req=project && ctx.requirements.find(r=>r.project===project.id && r.id===row.requirement);
  if(req?.active!==row.version || !req?.revisions.some(v=>v.number===row.version))return;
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

function matches(r){
  return r.passed===true && JSON.stringify(r.expected)===JSON.stringify(r.actual);
}

function passed(record,source,target){
  const results=list(record?.results);
  return record?.passed===true && digest(record.digest) && results.length>0 &&
    new Set(results.map(r=>r?.id)).size===results.length && results.every(r=>
      resultValid(r,source,target) && matches(r)) &&
    [source,target].every((end,i)=>list(end.row.criteria).every(id=>results.some(r=>id===(i?r.target_ac:r.source_ac))));
}

function validPlan(tasks,run){
  const repos=list(run?.tasks).map(t=>t.repo);
  return list(tasks).length>0 && tasks.length===repos.length && new Set(tasks.map(t=>t?.repo)).size===repos.length &&
    tasks.every(t=>repos.includes(t?.repo) && list(t.paths).length>0 && t.paths.every(p=>typeof p==="string" &&
      !p.includes("\\") && p.split("/").every(s=>s && s!=="." && s!=="..")) &&
      Array.isArray(t.requires) && t.requires.every(dep=>dep!==t.repo && repos.includes(dep)));
}

function verifiedAutomatically(auto,official,source,target){
  const trials=list(auto.trials), last=trials.at(-1);
  const ids=[...trials,...official].map(r=>r?.digest);
  if(!sides.every(side=>auto.approved?.[side]===true) || auto.phase!=="passed" ||
    new Set(ids).size!==ids.length || !passed(last,source,target))return false;
  const final=official.at(-1);
  // A fresh formal run must cover the same inputs on exactly the pre-tested commits.
  return [last,final].every(r=>r.groups?.source===source.row.group && r.groups?.target===target.row.group) &&
    final.results.length===last.results.length && final.results.every((r,i)=>
      ["id","inputs","expected","source_ac","target_ac"].every(k=>JSON.stringify(r[k])===JSON.stringify(last.results[i][k])));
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
    status==="passed" && (!passed(receipts.at(-1),source,target) ||
      new Set(receipts.map(r=>r?.digest)).size!==receipts.length)))status="stale";
  if(restricted && ["ready","passed","failed"].includes(status))status="limited";
  const candidate=row.automation;
  if(!restricted && candidate && (status==="passed" && !verifiedAutomatically(candidate,receipts,source,target) ||
    candidate.phase==="passed" && status!=="passed" || !Object.hasOwn(phases,candidate.phase)))status="stale";
  const auto=!restricted && status!=="stale" && candidate;
  const can=verb=>{
    if(!view.editable || !row.id || !row.token || !list(row.actions).includes(verb))return false;
    switch(verb){
      case "invite_project_repair":return !restricted && status==="available" && row.side==="source";
      case "accept_project_repair":return status==="invited" && row.side==="target";
      case "verify_project_repair":return !candidate && current && ["ready","failed"].includes(status);
      case "automate_project_repair":return !!auto && ctx.owner && status==="active" &&
        ["available","authorizing"].includes(auto.phase) && auto.approved?.[row.side]===false &&
        !source.run?.workflow && !target.run?.workflow && validPlan(auto.plans?.source,source.run) && validPlan(auto.plans?.target,target.run);
      case "cancel_project_repair":return ["invited","active","stale"].includes(status) &&
        !source?.run?.workflow && !target?.run?.workflow;
      default:return false;
    }
  };
  return {row,source,target,status,can,receipts,restricted,auto};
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

function plan(auto,part,side,esc){
  const tasks=auto?.plans?.[side];
  if(!tasks)return "";
  if(!validPlan(tasks,part.run))return '<p role="alert">文件范围与当前项目不一致，需重新核对。</p>';
  const open=["available","authorizing"].includes(auto.phase);
  const approved=auto.approved?.[side]===true;
  return `<details class="pr-plan"${open?" open":""}>
    <summary>执行范围 · ${tasks.length} 仓<b data-approved="${approved}">${approved?"已授权":"待授权"}</b></summary>
    <ul>${tasks.map(t=>`<li><b>${esc(t.repo)}</b>
      ${t.requires.length?`<small>先完成 ${esc(t.requires.join("、"))}</small>`:""}
      <span>${esc(t.paths.join("、"))}</span></li>`).join("")}</ul>
  </details>`;
}

function projectBox(part,name,ctx,item,esc){
  const {status,auto}=item;
  if(!part)return '<div class="pr-private"><b>另一项目受限</b><span>仅展示本项目授权范围</span></div>';
  const {row,project,req,run}=part;
  const local=project.id===ctx.project.id;
  const title=route("requirements",req.id,row.version);
  const role=route("teams",ctx.team.id,req.id,row.version,ctx.role.id);
  const prepared=row.status==="ready" && ["available","invited"].includes(status);
  const authorized=auto?.phase==="authorizing" && row.status==="ready";
  const state=authorized?(auto.approved[name]?"等待派发":"待授权"):prepared?"已复核":Object.hasOwn(progress,row.status)?progress[row.status]:"待核对";
  const commits=list(row.commits);
  const group=currentGroup(part)?
    `<details><summary>${commits.length} 仓 · ${esc(row.group.slice(0,12))}</summary>
      <code>${esc(row.group)}</code>${commits.map(c=>`<div class="pr-commit">
        <b>${esc(c.repo)}</b><span>基线</span><code>${esc(c.base)}</code>
        <span>提交</span><code>${esc(c.commit)}</code></div>`).join("")}</details>`:"";
  const ac=list(row.criteria).map(id=>criterionLink(req,row,run,id,esc));
  const launch=!["available","invited","stale"].includes(status) && (!item.row.automation ||
    auto?.phase==="available" || run?.workflow);
  const workflow=run && launch && (run.workflow || row.status==="ready" || row.status==="blocked");
  const label=row.status==="ready"&&!run?.workflow?"前往启动交付":row.status==="blocked"?"排查与重试":"查看执行与联调";
  return `<div class="pr-project" data-pr-side="${name}">
    <div><span class="pr-side">${name==="source"?"来源":"目标"}</span><strong>${esc(project.name)}</strong>
      <span class="pr-state">${state}</span></div>
    <a class="pr-title" href="${title}">${esc(req.title)} · v${esc(row.version)} ↗</a>
    <div class="pr-meta"><span>${esc(req.id)}</span>${ac.join("")}</div>
    ${group}${plan(auto,part,name,esc)}
    <div class="pr-links">${local?"":`<a href="${role}">进入${esc(ctx.role.name)}复核 →</a>`}
      ${workflow?`<a href="${route("delivery",run.key,"section","workflow")}">${label} →</a>`:""}</div>
  </div>`;
}

function resultRow(r,esc){
  const ok=matches(r);
  return `<div class="pr-row" data-pr-result="${ok?"pass":"fail"}">
    <div><strong>${esc(r.id)}</strong><b>${ok?"通过":"未通过"}</b></div>
    <span>${esc(r.source_ac)} → ${esc(r.target_ac)}</span>
    <span>输入 ${esc(r.inputs.join("、"))}</span><span>预期 ${esc(r.expected.join("、"))}</span>
    <span>实际 ${esc(r.actual.join("、"))}</span>
  </div>`;
}

function groupDelta(record,previous){
  if(!record.groups)return "";
  return `<div class="pr-delta">${sides.map(side=>{
    const group=record.groups[side], prior=previous?.groups?.[side];
    if(typeof group!=="string" || !/^CG-[a-f0-9]{64}$/.test(group))return "";
    const changed=prior && prior!==group;
    return `<span>${side==="source"?"来源":"目标"} ${prior?(changed?"重新提交":"沿用"):""}
      <code>${group.slice(0,12)}</code></span>`;
  }).join("")}</div>`;
}

function history(item,{esc,time},trial=false){
  const {source,target,status,auto}=item;
  const receipts=trial?list(auto?.trials):item.receipts;
  if(!receipts.length || status==="stale")return "";
  const latest=receipts.at(-1);
  const title=trial?"预验记录":auto?"正式核验":"组合回执";
  const open=trial?!latest.passed:status==="failed";
  const results=list(latest.results),count=results.filter(r=>resultValid(r,source,target) && matches(r)).length;
  return `<details class="pr-history" data-pr-history="${trial?"trial":"official"}"${open?" open":""}>
    <summary>${title} · ${receipts.length} 次<span>最近 ${count}/${results.length} 通过</span></summary>
    ${receipts.slice().reverse().map((record,i)=>{
      const title=passed(record,source,target)?"通过":record.passed===false?"未通过":"待核对";
      const when=Number.isFinite(record.collected)?time(record.collected*1000):"";
      const rows=list(record.results).filter(r=>resultValid(r,source,target));
      const failed=rows.filter(r=>!matches(r)),ok=rows.filter(matches);
      const checked=ok.map(r=>resultRow(r,esc)).join("");
      return `<section><div class="pr-attempt"><b>第 ${receipts.length-i} 次 · ${title}</b>
          <span>${ok.length}/${list(record.results).length} 通过${failed.length?` · <b>${failed.length} 项异常</b>`:""}</span>
          <span>${esc(when)}</span></div>
        ${groupDelta(record,receipts[receipts.length-i-2] ?? (!trial && list(auto?.trials).at(-1)))}
        ${failed.map(r=>resultRow(r,esc)).join("")}
        ${failed.length && ok.length?`<details class="pr-checked"><summary>查看 ${ok.length} 项通过记录</summary>${checked}</details>`:checked}
        ${digest(record.digest)?`<details><summary>回执摘要 · ${esc(record.digest.slice(0,12))}</summary><code>${esc(record.digest)}</code></details>`:""}
      </section>`;
    }).join("")}
  </details>`;
}

function nextText({status,row,can,restricted,auto,source,target}){
  if(status==="stale")return "本次依据已失效，请刷新并核对两边的授权、版本和提交。";
  if(restricted)return can("accept_project_repair")?"请核对本项目需求、版本和验收标准，仅确认本项目参与。":"仅可查看本项目进展。";
  if(auto && !["available","invited"].includes(status)){
    if(auto.phase==="review"){
      if(status==="ready")return "双方已完成复核，等待自动核验当前两组提交。";
      const pending=sides.filter(s=>row[s].status!=="verified");
      if(pending.length===1)return `预验通过，等待${(pending[0]==="source"?source:target).project.name}复核。`;
      return "预验通过，等待双方分别复核当前提交后再正式核验。";
    }
    if(auto.phase==="available")return "两边都授权后，数字员工自动派发与联调。也可继续分项目手动启动。";
    if(auto.phase==="authorizing")return can("automate_project_repair")?"请核对执行范围。确认后自动派发。":"等待另一项目独立授权。";
    if(auto.phase==="passed")return "预验与正式核验均通过。上线状态仍由各项目确认。";
    if(auto.reason)return auto.reason;
    if(auto.phase==="blocked")return "请核对授权与失败记录，必要时用新版本重新发起协同。";
    return "由数字员工按授权推进。此页会自动更新。";
  }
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

function controls(item,copy,esc){
  const button=(verb,primary=true)=>`<button type="button" class="btn small${primary?" primary":""}" data-repair-action="${verb}">${actions[verb]}</button>`;
  return `<div class="pr-actions">
    ${copy?'<button type="button" class="btn small" data-repair-copy>复制采集单</button>':""}
    ${item.can("invite_project_repair")?button("invite_project_repair"):""}
    ${item.can("verify_project_repair")?button("verify_project_repair"):""}
    ${item.can("accept_project_repair")?`<details><summary class="btn small primary">核对并确认</summary>
      <p>仅确认本次协同。两个项目各自授权、分别启动。</p>${button("accept_project_repair")}</details>`:""}
    ${item.can("automate_project_repair")?`<details><summary class="btn small primary">核对并授权</summary>
      <p><strong>本项目 · ${esc(item[item.row.side].project.name)}</strong><br>仅授权列出的仓库和文件。双方确认后即开始执行，失败时最多自动返修 1 次。正式核验前保留双方复核。</p>
      ${button("automate_project_repair")}</details>`:""}
    ${item.can("cancel_project_repair")?`<details><summary class="btn small">取消协同</summary>
      <p>撤销当前申请，后续协同需重新确认。</p>${button("cancel_project_repair",false)}</details>`:""}
  </div>`;
}

function automation(item,ctx,esc){
  const {auto,status}=item;
  if(!auto || ["available","invited"].includes(status))return "";
  const {phase,repair_side:side}=auto;
  const step={available:0,authorizing:0,running:1,probing:2,repairing:2,review:status==="ready"?4:3,verifying:4,passed:5}[phase];
  const route=sides.includes(side)?item[side].project.name:"";
  const handoff=route?`${esc(route)} · ${phase==="repairing"?"开发岗返修中":"返修项目"}`:"";
  const guide={
    intake:"核对需求原文和关联的验收编号，确认两侧都采用新规则。",
    product:"核对生效条件及两个项目各自的授权范围。",
    engineering:"展开执行范围与提交组，核对依赖顺序和返修后的代码。",
    qa:"对照预验和正式核验，检查失败项在新提交上的实测值。"
  };
  return `<div class="pr-auto" data-pr-phase="${phase}">
    <div><b>数字员工协同</b><span>本机 Qwen · 最多返修 1 次</span>
    ${handoff?`<strong>${handoff}</strong>`:""}</div>
    ${step===undefined?"":`<ol aria-label="自动计划进度">${["授权","开发","预验","复核","核验"].map((label,i)=>
      `<li${i===step?' aria-current="step"':i<step?' class="pr-done"':""}><span aria-hidden="true">${i<step?"✓":i+1}</span>${label}</li>`).join("")}</ol>`}
    <p data-pr-guidance>${guide[ctx.role.id] || ""}</p>
  </div>`;
}

export function repairCards(view,ctx,ui){
  const {esc}=ui;
  const networks=list(view.networks).map((_,i)=>networkCard(view,ctx,i,esc)).join("");
  return networks+list(view.repairs).map((_,index)=>{
    const item=projection(view,ctx,index);
    if(!item)return "";
    const {row,status,auto}=item;
    const phase=auto && !["available","invited"].includes(status)?auto.phase:null;
    const mine=phase==="authorizing" && !auto.approved?.[row.side];
    const queued=phase==="review" && status==="ready";
    const label=queued?"待正式核验":mine?"待本项目授权":phase?phases[phase]:states[status];
    const copy=!!collectionSheet(view,ctx,index);
    return `<section class="card pr-pair" tabindex="-1" data-project-repair="${index}" data-pr-status="${status}" aria-label="跨项目协同修复">
      <header>${peerIcon}<h3>跨项目协同修复</h3><b role="status">${label}</b></header>
      ${item.restricted?"":`<p class="pr-change"><strong>${esc(row.topic)}</strong><del>${esc(row.before)}</del> → <b>${esc(row.value)}</b></p>`}
      ${automation(item,ctx,esc)}
      <div class="pr-projects">${projectBox(item.source,"source",ctx,item,esc)}${projectBox(item.target,"target",ctx,item,esc)}</div>
      ${history(item,ui,true)}${history(item,ui)}
      <footer><p role="status" aria-live="polite">${esc(nextText(item))}</p>${controls(item,copy,esc)}</footer>
    </section>`;
  }).join("");
}

function compactDiff(rows){
  if(rows.length<=3)return rows.join("");
  return rows.slice(0,2).join("")+
    `<details class="pn-more"><summary>其余 ${rows.length-2} 项差异</summary>
      ${rows.slice(2).join("")}</details>`;
}

// The delivery view receives observations for its own component only.
// Do not display the raw transport response or the other project's values.
export function projectFailure(run,attempt,{esc}){
  const {failure:f,prior_group:g}=attempt;
  const task=list(run.tasks)[0],first=list(g?.commits)[0],claim=list(f?.commits)[0];
  const rows=list(f?.examples),bad=rows.filter(r=>!same(r?.expected,r?.actual));
  if(f?.failure_kind==="network_rpc"){
    const files=list(run.workflow?.development?.paths);
    if(f.suite!=="project-network/v1" || !digest(f.digest) || !first || !claim || !task ||
      run.tasks.length!==1 || g.commits.length!==1 || f.commits.length!==1 ||
      !/^CG-[a-f0-9]{64}$/.test(g.id) || f.group!==g.id || !sha(first.commit) || !sha(first.base) ||
      !["repo","commit","base"].every(k=>first[k]===claim[k]) || first.repo!==f.repo ||
      first.repo!==task.repo || first.base!==task.base || !/^AC-L?\d{1,8}$/.test(f.criterion) ||
      !validPaths(f.paths) || f.paths.length<2 || !same([...files].sort(),[...f.paths].sort()) || !bad.length ||
      !rows.every(r=>integers(r?.inputs) && integers([].concat(r.expected)) && integers([].concat(r.actual)) &&
        [].concat(r.expected).length===[].concat(r.actual).length))return "<p>本项目返修依据需重新核对。</p>";
    const guidance=Number.isSafeInteger(f.skill?.version) && f.skill.version>0 ? `已引用 Skill v${f.skill.version}` : "未引用 Skill";
    return `<div data-pn-sample><p class="micro">多文件返修策略 · ${guidance}</p><p>${esc(f.criterion)} · ${esc(f.repo)} · ${f.paths.length} 个文件 · ${bad.length} 项差异</p>
      ${f.paths.map(p=>`<p class="mono">${esc(p)}</p>`).join("")}
      ${compactDiff(bad.map(r=>`<p>输入 ${r.inputs.join("、")} · 预期 ${[].concat(r.expected).join("、")} · <b>实际 ${[].concat(r.actual).join("、")}</b></p>`))}
      <p class="micro">本项目返修后，所有项目仍须复核与正式验收。</p></div>`;
  }
  if(!f || f.suite!=="project-rpc/v1" || f.failure_kind!=="project_rpc" || !digest(f.digest) ||
    !first || !claim || !task || run.tasks.length!==1 || g.commits.length!==1 || f.commits.length!==1 ||
    !/^CG-[a-f0-9]{64}$/.test(g.id) || f.group!==g.id || !sha(first.commit) || !sha(first.base) ||
    !["repo","commit","base"].every(k=>first[k]===claim[k]) || first.repo!==f.repo ||
    first.repo!==task.repo || first.base!==task.base || !/^AC-L?\d{1,8}$/.test(f.criterion) ||
    !list(run.workflow?.development?.paths).includes(f.path) || bad.length!==1 ||
    !rows.every(r=>list(r?.inputs).length===1 && Number.isSafeInteger(r.inputs[0]) &&
      [0,1].includes(r.actual) && [0,1].includes(r.expected)))return "<p>本项目返修依据需重新核对。</p>";
  const [sample]=bad;
  return `<div data-pr-sample><p>${esc(f.criterion)} · ${esc(f.repo)} / ${esc(f.path)}</p>
    <p>输入 ${sample.inputs[0]} · 预期 ${sample.expected} · <b>实际 ${sample.actual}</b></p>
    <p class="micro">本项目提交通过后，仍须在产品团队核对两边的组合回执。</p></div>`;
}

// Keep the server's project order for receipt columns. Levels only affect layout.
const networkPhases={...phases,available:"待授权",authorizing:"收集授权",running:"依赖调度中",review:"项目复核中",
  passed:"联合通过",stale:"依据已失效",limited:"仅本项目"};
const networkActions={
  authorize_project_network:["核对执行范围","授权本项目","各项目独立确认后，数字员工按依赖执行。仅允许修改本项目列出的文件。"],
  cancel_project_network:["撤销授权","确认撤销","撤销本项目本次授权，已开始的协同不能撤销。"],
  approve_network_skill:["审核 Skill","批准并启用","已核对失败样本、适用条件与修复结果。后续任务仍需按原权限执行和验收。"],
  rollback_network_skill:["回退 Skill","确认回退","停止在后续任务中使用本版 Skill，保留既有提交和核验记录。"]
};
const unique=items=>new Set(items).size===items.length;
const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const integers=v=>Array.isArray(v) && v.length>0 && v.every(Number.isSafeInteger);
const javaFile=p=>typeof p==="string" && p.endsWith(".java") && !p.includes("\\") &&
  !p.endsWith("IT.java") && !/Tests?\.java$|(?:^|\/)(?:tests?|fixtures?)\//i.test(p) &&
  p.split("/").every(s=>s && s!=="." && s!=="..");
const validPaths=files=>list(files).length>0 && unique(files) && files.every(javaFile);
function validNetwork(nodes,parts){
  if(nodes.length<3 || !unique(nodes.map(n=>n.project)))return false;
  const levels=new Map(nodes.map(n=>[n.project,n.level]));
  return nodes.every((n,i)=>{
    const repos=list(parts[i].run.tasks).map(t=>t.repo);
    return /^AC-L?\d{1,8}$/.test(n.criterion) && repos.length>0 && n.paths && Object.keys(n.paths).length===repos.length &&
      unique(repos) && repos.every(k=>validPaths(n.paths[k])) &&
      Array.isArray(n.requires) && unique(n.requires) && n.level===1+Math.max(0,...n.requires.map(k=>levels.get(k)));
  });
}
function validRound(round,nodes){
  const rows=list(round?.results);
  return digest(round?.digest) && rows.length && unique(rows.map(r=>r?.id)) &&
    Object.keys(round.groups??{}).length===nodes.length && nodes.every(n=>/^CG-[a-f0-9]{64}$/.test(round.groups?.[n.project])) &&
    rows.every(r=>r?.id && integers(r.inputs) && list(r.expected).length===nodes.length && list(r.actual).length===nodes.length &&
      r.expected.every((v,i)=>integers(v) && integers(r.actual[i]) && v.length===r.actual[i].length) &&
      r.passed===same(r.expected,r.actual)) && round.passed===rows.every(r=>r.passed);
}

const sourceModes={source:"源码返修",diagnostic:"逐文件诊断",spring:"Spring Boot 跨方法返修",
  guided:"逐文件反馈纠错",beans:"Spring Boot 跨 Bean 返修",
  adaptive:"逐文件纠错与截断恢复",proxy:"Spring Boot 跨包调用与代理返修"};
const supportsRecovery=mode=>mode==="adaptive" || mode==="proxy";
const beanMode=mode=>mode==="beans" || mode==="proxy";
const feedbackMode=mode=>supportsRecovery(mode) || mode==="guided" || mode==="beans";
const diagnosticMode=mode=>feedbackMode(mode) || mode==="diagnostic" || mode==="spring";
const repairSteps={queued:"等待返修",running:"正在返修",submitted:"已提交",passed:"复验通过",blocked:"返修暂停"};
const repairIds=row=>Array.isArray(row.repair_projects)?row.repair_projects:row.repair_project?[row.repair_project]:[];
const hasRepair=n=>["prior_group","failed_cases","repair_status"].some(k=>Object.hasOwn(n,k));
const sameCases=(first,other)=>other.results.length===first.results.length && other.results.every((r,i)=>
  ["id","inputs","expected"].every(k=>same(r[k],first.results[i][k])));
const misses=(first,i)=>first.results.flatMap((r,k)=>same(r.expected[i],r.actual[i])?[]:[k]);

// A fresh final receipt must cover exactly the failed inputs and the *entire*
// repair set. An extra changed repo is as significant as a missing repair.
function consistentRepair(row,first,last){
  const ids=repairIds(row);
  const assigned=row.nodes.filter(n=>ids.includes(n.project));
  const legacy=!Object.hasOwn(row,"repair_projects") && !row.nodes.some(hasRepair);
  if(!ids.length || !unique(ids) || assigned.length!==ids.length ||
    !unique(assigned.map(n=>Object.keys(n.paths)[0])) ||
    row.repair_project && !same(ids,[row.repair_project]))return false;
  return row.nodes.every((n,i)=>{
    const old=first.groups[n.project],count=misses(first,i).length;
    if(ids.includes(n.project)){
      return count>0 && old!==last.groups[n.project] && Object.keys(n.paths).length===1 &&
        (legacy || Array.isArray(row.repair_projects) &&
          n.repair_status==="passed" && n.prior_group===old && n.failed_cases===count);
    }
    return count===0 && old===last.groups[n.project] && !hasRepair(n);
  });
}
function verifiedNetwork(row,parts){
  const trials=list(row.trials),official=list(row.receipts),last=trials.at(-1),final=official.at(-1);
  const log=[...trials,...official];
  return last?.passed && final?.passed && (!Object.hasOwn(row,"repair_projects") || Array.isArray(row.repair_projects)) &&
    unique(log.map(r=>r?.digest)) && log.every(r=>validRound(r,row.nodes)) &&
    parts.every(p=>p.row.approved && currentGroup(p) && [last,final].every(r=>r.groups[p.row.project]===p.row.group)) &&
    official.length===1 && sameCases(last,final) && (trials.length===1 ?
      !repairIds(row).length && !row.repair_project && !row.nodes.some(hasRepair) :
      trials.length===2 && !trials[0].passed && sameCases(trials[0],last) && consistentRepair(row,trials[0],last));
}
// Method locations refer to the original Git snapshot. Refuse detached paths,
// partial lists and coordinates attached to an unchanged group.
function validSourceEdits(h,n){
  if(!Object.hasOwn(h,"source_edits"))return true;
  const edits=h.source_edits;
  if(!Array.isArray(edits))return false;
  if(!edits.length)return true;
  const paths=Object.values(n.paths);
  return paths.length===1 && paths[0].length===edits.length && edits.length>=2 &&
    unique(edits.map(e=>e?.path)) && /^CG-[a-f0-9]{64}$/.test(n.group) && n.group!==n.prior_group &&
    edits.every(e=>paths[0].includes(e?.path) && typeof e.method==="string" &&
      /^[a-zA-Z_][a-zA-Z_0-9]*$/.test(e.method) &&
      Number.isSafeInteger(e.start_line) && Number.isSafeInteger(e.end_line) &&
      e.start_line>0 && e.end_line>=e.start_line);
}

const fileReasons={
  ok:"回放通过",syntax:"语法错误",method:"目标方法不符",unchanged:"方法体未变更",scope:"超出授权范围",
  mismatch:"回放值不符",overflow:"数值溢出",regression:"原通过用例退化",missing_return:"缺少返回值",
  call:"方法调用不符合限制",literal:"使用了未授权的常量",truncated:"输出截断"
};
const maxRounds=3;
const methodName=x=>typeof x==="string" && /^[A-Za-z_][A-Za-z_0-9]{0,63}$/.test(x);

const className=path=>path.split("/").at(-1).slice(0,-5);
function beanScope(node){
  const repos=Object.values(node.paths),readers=node.bean_paths;
  if(repos.length!==1 || repos[0].length>10 || !validPaths(readers) ||
    readers.length>10 || !same(readers,[...readers].sort()))return false;
  const files=[...readers,...repos[0]];
  return unique(files.map(className)) && files.every(p=>{
    const name=className(p);
    return p.length<=240 && methodName(name) && !/tests?$|spec$/i.test(name) && !/^[Tt][Ee][Ss][Tt][A-Z_]/.test(name) &&
      p.split("/").slice(0,-1).every(d=>/^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$/.test(d) && d!=="IT" &&
        !/^(?:__tests__|(?:integration|unit|android|functional|system)?tests?|(?:test)?fixtures?)$/i.test(d));
  });
}
function beanChain(edit,node){
  const calls=list(edit.chain);
  if(calls.length<2 || calls.length>8 || !unique(calls) || !calls.every(c=>typeof c==="string" &&
      c.split(".").length===2 && c.split(".").every(methodName)))return false;
  const readers=node.bean_paths.map(className),target=className(edit.path);
  const owners=calls.map(c=>c.split(".")[0]);
  const firstWrite=owners.indexOf(target);
  const callers=owners.slice(0,firstWrite);
  return firstWrite>0 && calls.at(-1)===target+"."+edit.method && unique(callers) &&
    callers.every(name=>readers.includes(name)) && owners.slice(firstWrite).every(name=>name===target);
}

const proxyKinds={jdk:"JDK 动态代理","spring-cglib":"Spring CGLIB 代理",direct:"直接调用"};
const qualified=name=>typeof name==="string" && name.includes(".") && name.split(".").every(methodName);
const routeFields=["alternatives","caller","interface","method","proxy","target"];
function sameRoute(a,b){
  return a && b && same(Object.keys(a).sort(),routeFields) && same(Object.keys(b).sort(),routeFields) &&
    routeFields.every(k=>same(a[k],b[k]));
}

// Resolve an exact file for each fully qualified name. Two packages may not
// claim the same simple class name, and all paths must share one source root.
function proxyScope(node){
  if(!beanScope(node))return false;
  const files=[...node.bean_paths,...Object.values(node.paths)[0]];
  return unique(files.map(p=>className(p).toLowerCase()));
}
function validRoutes(row){
  const records=[...list(row.trials),...list(row.receipts)];
  if(!records.length)return true;
  const nodes=row.nodes;
  if(!row.trials?.length || records.some(r=>!r?.routes || Object.keys(r.routes).length!==nodes.length))return false;
  return nodes.every(n=>{
    const paths=Object.values(n.paths)[0],project=n.project;
    const routes=records.map(r=>r.routes[project]);
    if(routes.some(v=>!v || Object.keys(v).length!==paths.length))return false;
    const readers=new Map(n.bean_paths.map(p=>[className(p),p]));
    const roots=new Set(),claimed=new Set();
    const bind=(type,path)=>{
      if(!qualified(type) || claimed.has(type))return false;
      const suffix=type.replaceAll(".","/")+".java";
      const file=path || readers.get(type.split(".").at(-1));
      if(!file || (file!==suffix && !file.endsWith("/"+suffix)))return false;
      roots.add(file.slice(0,-suffix.length));
      claimed.add(type);
      return roots.size===1;
    };
    return paths.every(path=>{
      const route=routes[0][path];
      return routes.every(m=>sameRoute(route,m[path])) && methodName(route.method) &&
        typeof route.proxy==="string" && Object.hasOwn(proxyKinds,route.proxy) &&
        bind(route.target,path) && bind(route.caller) && bind(route.interface) &&
        list(route.alternatives).length>0 && route.alternatives.every(type=>bind(type));
    });
  });
}

// Only the committed leaf can be writable. Each read-only class has a single
// purpose in this repository: caller, declared interface, or unused alternative.
function proxyChains(edits,n,bindings){
  const readers=new Set(n.bean_paths);
  for(const e of edits){
    const {route:r}=e,calls=list(e.chain);
    if(!sameRoute(r,bindings[e.path]) || calls.length<2 || calls.length>8 ||
       !unique(calls) || !calls.every(qualified))return false;
    const first=calls.findIndex(c=>c.startsWith(r.target+"."));
    const owners=calls.map(c=>c.slice(0,c.lastIndexOf(".")));
    if(first<1 || owners[first-1]!==r.caller || calls[first]!==r.target+"."+r.method ||
       !owners.slice(first).every(type=>type===r.target) || calls.at(-1)!==r.target+"."+e.method)return false;
    const root=e.path.slice(0,-(r.target.length+5));
    for(const type of [r.interface,...r.alternatives,...owners.slice(0,first)]){
      if(!qualified(type) || !readers.delete(root+type.replaceAll(".","/")+".java"))return false;
    }
  }
  return readers.size===0;
}

// A retry covers exactly the preceding round's blocked targets. A proposal can
// fail before there is a commit, so the first round also binds the method name.
function validDiagnostics(row,h,n,total){
  const {repair_rounds:rounds,source_edits:edits}=h;
  const paths=Object.values(n.paths);
  if(!Array.isArray(rounds) || rounds.length>maxRounds || !Array.isArray(edits) || paths.length!==1 || n.approved!==true)return false;
  const targets=new Map(edits.map(e=>[e.path,e.method])),baseline=new Map();
  if(row.repair_mode==="proxy" && edits.length && !proxyChains(edits,n,row.trials[0].routes[n.project]))return false;
  for(const edit of edits){
    if(row.repair_mode==="proxy")continue;
    if(Object.hasOwn(edit,"route"))return false;
    if(row.repair_mode==="beans"){
      if(!beanChain(edit,n))return false;
      continue;
    }
    if(!Object.hasOwn(edit,"chain"))continue;
    const names=list(edit.chain);
    if(row.repair_mode!=="spring" || names.length<2 || names.length>8 || !unique(names) ||
      !names.every(methodName) || names.at(-1)!==edit.method)return false;
  }
  let pending=new Set(paths[0]);
  for(const [index,r] of rounds.entries()){
    const files=list(r?.files);
    if(r?.round!==index+1 || !pending.size || files.length!==pending.size)return false;
    if(files.some(f=>f?.reason==="truncated") &&
       (!supportsRecovery(row.repair_mode) || files.some(f=>f?.reason!=="truncated")))return false;
    const blocked=new Set();
    for(const f of files){
      if(!pending.delete(f?.path) || !methodName(f.method) || targets.has(f.path) && targets.get(f.path)!==f.method ||
        typeof f.reason!=="string" || !Object.hasOwn(fileReasons,f.reason) ||
        ![f.failed,f.preserved,f.regressions].every(v=>Number.isSafeInteger(v) && v>=0) ||
        f.regressions>f.failed || f.failed+f.preserved>total)return false;
      targets.set(f.path,f.method);
      if(f.status==="passed"){
        if(f.reason!=="ok" || f.failed)return false;
      }else{
        if(f.status!=="blocked" || f.reason==="ok" ||
          ["method","scope"].includes(f.reason) && index+1<rounds.length ||
          (f.reason==="regression")!==(f.regressions>0))return false;
        blocked.add(f.path);
      }
      if(["ok","mismatch","regression","unchanged"].includes(f.reason)){
        const count=f.preserved+f.regressions;
        if(f.reason==="mismatch" && !f.failed || baseline.has(f.path) && baseline.get(f.path)!==count)return false;
        baseline.set(f.path,count);
      }else if(f.failed || f.preserved)return false;
    }
    pending=blocked;
  }
  if(edits.length)return !pending.size;
  return !["verified","review","recheck"].includes(h.stage);
}

// Bind the team handoff to the same projection as the diff. Older projections
// without handoffs still have their own receipt and authorization checks.
function validHandoffs(row){
  if(!Object.hasOwn(row,"handoffs"))return !diagnosticMode(row.repair_mode) || !repairIds(row).length;
  const {handoffs}=row;
  if(!Array.isArray(handoffs))return false;
  if(!handoffs.length)return !repairIds(row).length;
  const ids=repairIds(row),first=list(row.trials)[0];
  if(!validRound(first,row.nodes) || first.passed || ids.length!==handoffs.length ||
    !unique(handoffs.map(h=>h?.project)))return false;
  return handoffs.every(h=>{
    const i=row.nodes.findIndex(n=>n.project===h?.project),n=row.nodes[i];
    if(!n || !ids.includes(n.project) || !n.approved || !validSourceEdits(h,n) ||
      diagnosticMode(row.repair_mode) && !validDiagnostics(row,h,n,first.results.length))return false;
    const failed=misses(first,i);
    const recipients={repair:["engineering"],recheck:["qa"],review:["qa",""],
      verified:["product",""],blocked:[""],stale:[""]};
    return h.run===n.run && h.criterion===n.criterion && h.receipt===first.digest &&
      h.prior_group===first.groups[n.project] && h.current_group===n.group &&
      h.from_role==="qa" && h.to_role==="engineering" &&
      typeof h.stage==="string" && Object.hasOwn(recipients,h.stage) && recipients[h.stage].includes(h.next_role) &&
      (row.phase==="passed")===(h.stage==="verified") && (row.phase==="blocked")===(h.stage==="blocked") &&
      (row.phase==="stale")===(h.stage==="stale") &&
      (h.skill_version===null || Number.isSafeInteger(h.skill_version) && h.skill_version>0) &&
      failed.length>0 && same(h.failed_cases,failed.map(k=>first.results[k].id)) &&
      same(h.preserved_cases,first.results.filter((r,k)=>!failed.includes(k)).map(r=>r.id));
  });
}

function networkProjection(view,ctx,index){
  const row=list(view?.networks)[index];
  if(!row || view.latest!==true || view.product!==ctx.team?.id || row.side!==ctx.project?.id ||
    view.project!==row.side || view.requirement!==ctx.requirement?.id || view.version!==ctx.revision?.number ||
    view.stages.some(s=>s.status==="restricted"))return;
  const nodes=list(row.nodes).filter(n=>!row.limited || n?.project===row.side);
  const parts=nodes.map(n=>projectEnd(n,ctx));
  const local=parts.find(p=>p?.project.id===row.side);
  if(!local || local.req.id!==view.requirement || parts.some(p=>!p?.run))return;
  let phase=row.limited?"limited":row.phase;
  if(!row.limited && (![undefined,"candidate",...Object.keys(sourceModes)].includes(row.repair_mode) ||
      !Object.hasOwn(networkPhases,phase) || !validNetwork(nodes,parts) ||
      row.repair_mode==="beans" && !nodes.every(beanScope) ||
      row.repair_mode==="proxy" && (!nodes.every(proxyScope) || !validRoutes(row)) || !validHandoffs(row) ||
      phase==="passed" && !verifiedNetwork(row,parts)))phase="stale";
  const can=verb=>{
    if(row.limited || !view.editable || !ctx.owner || !row.token || !row.id || !list(row.actions).includes(verb))return false;
    if(["available","authorizing"].includes(phase) && parts.every(p=>!p.run.workflow)){
      return verb==="authorize_project_network" && local.row.approved===false ||
        verb==="cancel_project_network" && local.row.approved===true;
    }
    if(verb==="rollback_network_skill")return row.skill?.status==="active" && validNetwork(nodes,parts);
    return phase==="passed" && verb==="approve_network_skill" && row.skill?.status==="review" &&
      row.skill.successes>0 && !!row.skill.guidance;
  };
  return {row,parts,local,phase,can};
}

export function networkCommand(view,ctx,index,verb){
  const item=networkProjection(view,ctx,index);
  if(item?.can(verb))return {requirement:view.requirement,version:view.version,id:item.row.id,token:item.row.token};
}

function fileScope(node,esc){
  const files=(label,paths)=>`<div><b>${label} · ${paths.length}</b>${paths.map(p=>`<code>${esc(p)}</code>`).join("")}</div>`;
  return `<div class="pn-access">${files("可写文件",Object.values(node.paths).flat())}${files("只读调用方",node.bean_paths)}</div>`;
}

function networkNode(part,item,ctx,esc){
  const {row:n,project,req,run}=part;
  const {local,phase,parts}=item;
  const repair=phase!=="limited" && repairIds(item.row).includes(project.id);
  const early=["available","authorizing"].includes(phase);
  const status=early?n.approved?"已授权":"待授权":n.status==="pending"?"待调度":progress[n.status] || "待核对";
  const tone=repair && phase==="repairing" || n.status==="blocked"?"warning":
    early && n.approved || n.status==="verified"?"ok":"neutral";
  const deps=phase==="limited"?[]:n.requires.map(id=>parts.find(p=>p.project.id===id).project.name);
  const scope=Object.entries(n.paths??{}).filter(([,files])=>validPaths(files));
  const group=currentGroup(part);
  const beans=phase!=="limited" && beanMode(item.row.repair_mode);
  const details=scope.map(([repo,paths])=>`<li><b>${esc(repo)}</b>${paths.map(p=>`<span>${esc(p)}</span>`).join("")}</li>`).join("");
  const role=route("teams",ctx.team.id,req.id,n.version,ctx.role.id);
  return `<article class="pn-node" data-pn-tone="${tone}"${local===part?' data-pn-own':""}>
    <div><b>${esc(project.name)}</b><span>${status}</span></div>
    ${deps.length?`<p>依赖 ${esc(deps.join("、"))}</p>`:""}
    <a class="pr-title" href="${route("requirements",req.id,n.version)}">${esc(req.title)} · v${esc(n.version)} ↗</a>
    <div class="pn-links">${criterionLink(req,n,run,n.criterion,esc)}${repair?"<strong>返修项目</strong>":""}
    ${local===part?"<span>当前项目</span>":`<a href="${role}">${esc(ctx.role.name)}复核 →</a>`}</div>
    ${details?`<details class="pr-plan">
      <summary>执行范围 · ${scope.reduce((n,[,files])=>n+files.length,0)} ${beans?`可写 · ${n.bean_paths.length} 只读`:"个文件"}</summary>
      ${beans?fileScope(n,esc):`<ul>${details}</ul>`}</details>`:""}
    ${group?`<details><summary>提交组 · ${esc(n.group.slice(0,12))}</summary>
      <code>${esc(n.group)}</code>${n.commits.map(c=>`<div class="pr-commit"><b>${esc(c.repo)}</b>
      <span>基线</span><code>${esc(c.base)}</code><span>提交</span><code>${esc(c.commit)}</code></div>`).join("")}</details>`:""}
    ${run.workflow?`<a class="pn-run" href="${route("delivery",run.key,"section","workflow")}">${repair?"查看返修与联调":"查看交付"} →</a>`:""}
  </article>`;
}

function networkGraph(item,ctx,esc){
  const {parts,phase}=item;
  if(phase==="limited")return networkNode(item.local,item,ctx,esc);
  const levels=[...new Set(parts.map(p=>p.row.level))].sort((a,b)=>a-b);
  const fork=levels.length===3 && parts.length===4 && parts.filter(p=>p.row.level===2).length===2;
  return `<ol class="pn-layers${fork?" pn-fork":""}" aria-label="项目执行顺序">${levels.map(level=>{
    const group=parts.filter(p=>p.row.level===level);
    return `<li data-pn-level="${level}"><div class="pn-level">第 ${level} 层${group.length>1?` · ${group.length} 项目可并行`:""}</div>
      ${group.map(p=>networkNode(p,item,ctx,esc)).join("")}</li>`;
  }).join("")}</ol>`;
}

function handoffLabel(h){
  const next={engineering:"研发返修",qa:"测试复验",product:"产品复盘"};
  if(h.stage==="blocked")return "暂停交接";
  if(h.stage==="review")return h.next_role?"测试复核":"等待联合核验";
  if(h.stage==="verified" && !h.next_role)return "交接完成";
  return next[h.next_role] || "等待核验";
}

// File replay, sample retest, and formal acceptance have independent verdicts.
function reviewFocus(role,subject,rounds,first,record,i,failed,esc){
  const details=role==="engineering" || role==="qa";
  const files=new Map(rounds.flatMap(r=>r.files.map(f=>[f.path,f])));
  const blocked=[...files.values()].filter(f=>f.status==="blocked");
  const issues=(blocked.length?blocked:rounds.flatMap(r=>r.files.filter(f=>f.status==="blocked")))
    .filter(f=>f.reason!=="truncated");
  const reasons=[...new Set(issues.map(f=>fileReasons[f.reason]))];
  const before=first.results.length-failed.length;
  const mismatched=record?misses(record,i):[];
  const remaining=mismatched.filter(k=>failed.includes(k)).length,regressed=mismatched.length-remaining;
  const count=files.size;
  const corrected=record?`${failed.length-remaining}/${failed.length} 已修复`:"待复验";
  const preserved=record?`${before-regressed}/${before} 保留`:"待复验";
  const correctedFiles=count?`${count-blocked.length}/${count} 文件通过`:"等待诊断";
  const titles={intake:"验收条款",product:"业务影响",engineering:"文件回放",qa:"样本复验"};
  const metric=(label,value,warning=false)=>`<div><span>${label}</span><b${warning?' class="pn-warning"':""}>${value}</b></div>`;
  const stats={
    engineering:metric("当前结果",correctedFiles,!!blocked.length)+metric("待纠正",count?blocked.length+" 个文件":"待检查",!!blocked.length),
    qa:metric("原失败用例",corrected,!!remaining)+metric("原通过用例",before?preserved:"无",!!regressed),
    intake:metric("首轮差异",failed.length+" 项")+metric("原通过用例",before+" 项"),
    product:metric("受影响样本",failed.length+" / "+first.results.length)+metric("复验仍有差异",record?mismatched.length+" 项":"待复验",!!mismatched.length)
  };
  const cause=reasons.length && details?`<p class="pn-causes" data-open-issues="${blocked.length>0}">
    <b>${blocked.length?"文件未通过":"文件已纠正"}</b>${reasons.join("、")}</p>`:"";
  return `<section class="pn-focus" aria-label="${titles[role]}">
    <h4>${titles[role]}</h4>
    ${subject && !details?`<p>${esc(subject)}</p>`:""}
    <div class="pn-metrics">${stats[role]}</div>${cause}
  </section>`;
}

function fileDiagnostics(rounds,engineering,esc){
  if(!rounds.length)return "";
  return `<section class="pn-diagnostics" aria-label="文件诊断">
    <h4>文件诊断 <span>${rounds.length} 轮</span></h4>
    ${rounds.map(({round,files})=>{
      const blocked=files.filter(f=>f.status==="blocked");
      const passed=files.filter(f=>f.status==="passed");
      const verdict=files[0].reason==="truncated"?"整轮丢弃，未回放":passed.length+"/"+files.length+" 通过";
      return `<div class="pn-round">
        <div><b>第 ${round} 轮</b><span>${round===1?"首轮检查":"纠正复查"} · ${verdict}</span></div>
        <ul>${[...blocked,...passed].map(f=>{
          const replayed=f.status==="passed" || f.failed || f.preserved;
          return `<li data-pn-file="${f.status}">
            <div><code>${esc(f.path)}</code>${engineering?`<span>${esc(f.method)}()</span>`:""}</div>
            <strong>${fileReasons[f.reason]}</strong>
            <div class="pn-counts">${replayed?`<span>失败 ${f.failed}</span><span>保留 ${f.preserved}</span><span>退化 ${f.regressions}</span>`:"无回放结果"}</div>
          </li>`;
        }).join("")}</ul></div>`;
    }).join("")}
  </section>`;
}

function recoveryNotice(rounds){
  const last=rounds.findLast(r=>r.files.some(f=>f.reason==="truncated"));
  if(!last)return "";
  const fixed=rounds.at(-1).files.every(f=>f.status==="passed");
  return `<p class="pn-recovery" data-recovered="${fixed}"><b>第 ${last.round} 轮输出截断</b>
    ${fixed?"已重新生成并通过文件检查":"该轮回答已丢弃，未通过文件仍需纠正"}</p>`;
}

function proxyLocations(edits,esc){
  return `<section class="pn-bindings" aria-label="运行时调用路径">
    ${edits.map(e=>{
      const r=e.route;
      return `<details data-pn-source="${esc(e.path)}">
        <summary><b>${esc(className(e.path))}.${esc(e.method)}()</b><span>${proxyKinds[r.proxy]}</span>
          <small>${esc(r.interface)}.${esc(r.method)}()</small></summary>
        <div class="pn-binding">
          <b>实际执行 · 第 ${e.start_line===e.end_line?e.start_line:e.start_line+"–"+e.end_line} 行</b>
          <code>${esc(e.path)}</code>
          <ol>${e.chain.map(method=>`<li>${esc(method)}()</li>`).join("")}</ol>
          <b>未选实现 · 只读</b>
          ${r.alternatives.map(type=>`<code>${esc(type)}</code>`).join("")}
        </div>
      </details>`;
    }).join("")}
  </section>`;
}

function methodLocations(edits,esc,mode){
  if(mode==="proxy")return proxyLocations(edits,esc);
  return `<div class="pn-locations">
    <b>${mode==="beans"?"调用路径 · 只读调用方 → 可写目标":"方法定位 · 原文件"}</b><ul>${edits.map(e=>`<li data-pn-source="${esc(e.path)}">
      <code>${esc(e.path)}</code><span>${["spring","beans"].includes(mode) && e.chain?esc(e.chain.map(m=>m+"()").join(" → ")):esc(e.method)+"()"}</span>
      <small>第 ${e.start_line===e.end_line?e.start_line:e.start_line+"–"+e.end_line} 行</small>
    </li>`).join("")}</ul></div>`;
}

function preservedChecks(first,retry,final,i,esc){
  const cases=first.results.flatMap((r,k)=>{
    if(!same(r.expected[i],r.actual[i]))return [];
    const record=final || retry;
    const match=record && same(record.results[k].actual[i],r.expected[i]);
    const verdict=!record?"待复验":!match?"存在差异":final?"正式核验一致":"预验一致";
    return [`<li><span>${esc(r.id)} · 预期 ${esc(r.expected[i].join("、"))}</span>
      <b data-pn-match="${match===true}">${verdict}</b></li>`];
  });
  if(!cases.length)return "";
  return `<details class="pn-controls"><summary>复核原通过用例 · ${cases.length} 项</summary>
    <ul>${cases.join("")}</ul></details>`;
}

function repairBreakdown(item,ctx,esc){
  const {row,parts,phase}=item;
  const ids=repairIds(row),[first,retry]=list(row.trials),[final]=list(row.receipts);
  if(!ids.length || !first)return "";
  const log=[...list(row.trials),...list(row.receipts)];
  if(first.passed || !log.every(r=>validRound(r,row.nodes) && sameCases(first,r)))return "";
  const repairs=parts.flatMap(({row:n,project,req,run},i)=>{
    if(!ids.includes(project.id))return [];
    const failed=misses(first,i),repos=Object.keys(n.paths);
    if(!failed.length || repos.length!==1)return [];
    const prior=first.groups[project.id];
    const changed=/^CG-[a-f0-9]{64}$/.test(n.group) && n.group!==prior;
    const stage=n.repair_status ?? (phase==="passed"?"passed":phase==="blocked"?"blocked":changed?"submitted":"running");
    if(!Object.hasOwn(repairSteps,stage))return [];
    return [{n,project,req,run,i,failed,repo:repos[0],prior,changed,stage}];
  });
  if(!unique(ids) || repairs.length!==ids.length)return "";
  const next={
    intake:"核对验收条款",product:"查看业务影响",engineering:"核对提交与文件",qa:"对照失败样本"
  }[ctx.role.id];
  const result=(r,k,i)=>r?esc(r.results[k].actual[i].join("、")):"待验";
  const panel=repairs.map(({n,project,req,run,i,failed,repo,prior,changed,stage})=>{
    const revision=req.revisions.find(v=>v.number===n.version);
    const clause=revision?.source?.split("\n").find(l=>/^\s*(?:[-*+]\s+)?(AC-L?\d+)\b/i.exec(l)?.[1]?.toUpperCase()===n.criterion);
    const h=list(row.handoffs).find(h=>h.project===n.project);
    const edits=list(h?.source_edits);
    const subject={
      intake:clause || req.title,
      product:[req.title+" · v"+n.version,clause].filter(Boolean).join(" · "),
      engineering:edits.length?"":"授权文件 · "+n.paths[repo].join("、")
    }[ctx.role.id];
    const feedback=feedbackMode(row.repair_mode),beans=beanMode(row.repair_mode);
    const engineering=ctx.role.id==="engineering";
    const locations=engineering && edits.length?methodLocations(edits,esc,row.repair_mode):"";
    const rounds=diagnosticMode(row.repair_mode)?list(h?.repair_rounds):[];
    const diagnostics=["qa","engineering"].includes(ctx.role.id)?fileDiagnostics(rounds,engineering,esc):"";
    const focus=feedback?reviewFocus(ctx.role.id,subject,rounds,first,final || retry,i,failed,esc):"";
    const baseline=h?`<span class="pn-groups">提交组 ${esc(prior.slice(0,12))} → ${changed?esc(n.group.slice(0,12)):"待提交"}</span>`:"";
    const controls=ctx.role.id==="qa"?preservedChecks(first,retry,final,i,esc):"";
    const handoff=h?`<span class="pn-handoff" data-pn-handoff="${h.stage}">
      测试 → 研发 <strong>${handoffLabel(h)}</strong></span>`:"";
    const evidence=h?`<div class="pn-basis">
      <span>首轮回执 ${esc(h.receipt.slice(0,12))}</span>
      ${h.skill_version?`<span>返修使用 Skill v${esc(h.skill_version)}</span>`:""}
      ${!controls && h.preserved_cases.length?`<span>保留原通过用例 · ${esc(h.preserved_cases.join("、"))}</span>`:""}
    </div>`:"";
    const samples=failed.map(k=>{
      const r=first.results[k];
      const inputs=ctx.role.id==="qa" && list(row.parameters).length===r.inputs.length?
        row.parameters.map((p,m)=>p+" = "+r.inputs[m]).join(" · "):r.inputs.join("、");
      return `<div class="pn-diff">
        <b>${esc(r.id)} · 输入 ${esc(inputs)}</b>
        <span>预期<strong>${esc(r.expected[i].join("、"))}</strong></span>
        <span>原实测<strong>${result(first,k,i)}</strong></span>
        <span>返修后<strong>${result(retry,k,i)}</strong></span>
        <span>正式核验<strong>${result(final,k,i)}</strong></span>
      </div>`;
    });
    const drill=(label,body)=>body?`<details class="pn-drill"><summary>${label}</summary>${body}</details>`:"";
    const scope=engineering && beans?drill(`授权范围 · ${n.paths[repo].length} 可写 · ${n.bean_paths.length} 只读`,fileScope(n,esc)):"";
    const brief=subject?`<p class="pn-brief">${esc(subject)}</p>`:"";
    const recovery=feedback && (engineering || ctx.role.id==="qa")?recoveryNotice(rounds):"";
    const bindings=row.repair_mode==="proxy" && ctx.role.id==="qa"?
      `<p class="pn-attested">接口绑定 · ${n.paths[repo].length} 个方法 · ${final?"正式核验一致":retry?"预验一致":"待复验"}</p>`:"";
    const review=feedback?focus+bindings+recovery+locations+scope+(engineering && !beans?brief:"")+
      drill(`逐文件诊断 · ${rounds.length} 轮`,diagnostics)+compactDiff(samples)+controls+
      drill("提交组与首轮回执",baseline+evidence):
      baseline+brief+diagnostics+locations+evidence+compactDiff(samples)+controls;
    return `<details class="pn-repair" data-pn-repair="${stage}">
      <summary><span class="pn-identity"><b>${esc(project.name)}</b>${esc(repo)} · ${esc(n.criterion)}
          ${edits.length?`<span class="pn-edit-count">改写 ${edits.length} 个方法</span>`:""}
          ${rounds.length?`<span>${rounds.length} 轮诊断</span>`:""}</span>
        <span class="pn-issue">${failed.length} 项差异</span><span class="pn-step">${repairSteps[stage]}</span>
        ${handoff || `<span class="pn-groups">${esc(prior.slice(0,12))} → ${changed?esc(n.group.slice(0,12)):"待提交"}</span>`}
      </summary>
      <div class="pn-proof">
        <div>${criterionLink(req,n,run,n.criterion,esc)}
          <a href="${route("delivery",run.key,"section","workflow")}">${esc(project.name)}返修记录 ↗</a></div>
        ${review}
      </div></details>`;
  }).join("");
  return `<div class="pn-impact">
    <div class="pn-progress"><b>${ids.length} 个责任仓</b>
      <span>${repairs.filter(r=>r.changed).length}/${ids.length} 已重新提交</span>
      <span data-pn-next>${next}</span>
    </div>${panel}
  </div>`;
}

function networkLog(item,esc,trial){
  const {row,parts}=item;
  const history=list(trial?row.trials:row.receipts);
  if(!history.length)return "";
  if(!history.every(r=>validRound(r,row.nodes)))return '<p role="alert">回执与项目范围不一致，请刷新核对。</p>';
  const latest=history.at(-1);
  const label=trial?"预验":"正式核验";
  return `<details class="pr-history" data-pn-log="${trial?"trial":"official"}"${latest.passed?"":" open"}>
    <summary>${label} · ${history.length} 次<span>最近 ${latest.results.filter(r=>r.passed).length}/${latest.results.length} 通过</span></summary>
    ${history.map((record,i)=>{
      const prior=history[i-1] || (!trial && list(row.trials).at(-1));
      const groups=parts.map(({project:p})=>{
        const id=record.groups[p.id],old=prior?.groups?.[p.id];
        return `<span>${esc(p.name)} ${old?old===id?"沿用":"重新提交":""}<code>${esc(id.slice(0,12))}</code></span>`;
      }).join("");
      // Open just the first failed example in long receipts. Each case remains reachable.
      const focus=record.results.find(r=>!r.passed);
      const rows=record.results.map(r=>`<details class="pn-case"${!r.passed && (record.results.length<=3 || r===focus)?" open":""}>
        <summary>${esc(r.id)} · ${r.passed?"通过":"未通过"} · 输入 ${esc(r.inputs.join("、"))}</summary>
        ${list(row.parameters).length===r.inputs.length?`<p>${esc(row.parameters.map((v,k)=>v+" = "+r.inputs[k]).join(" · "))}</p>`:""}
        ${parts.map(({project,row:n},j)=>`<div class="pn-result" data-matched="${same(r.expected[j],r.actual[j])}">
          <b>${esc(project.name)} · ${esc(n.criterion)}</b><span>预期 ${esc(r.expected[j].join("、"))}</span>
          <span>实际 ${esc(r.actual[j].join("、"))}</span></div>`).join("")}
        ${/^[a-f0-9]{32}$/.test(r.trace)?`<code>链路 ${esc(r.trace)}</code>`:""}
        </details>`).join("");
      return `<section><div class="pr-attempt"><b>第 ${i+1} 次 · ${record.passed?"通过":"未通过"}</b></div>
        <div class="pr-delta">${groups}</div>${rows}
        <details><summary>回执摘要 · ${esc(record.digest.slice(0,12))}</summary><code>${esc(record.digest)}</code></details>
      </section>`;
    }).reverse().join("")}</details>`;
}
function networkButton(verb,local,esc,mode){
  const [title,label,guide]=networkActions[verb];
  const beans=beanMode(mode) && verb==="authorize_project_network";
  const scope=beans?`<p>${esc(Object.keys(local.row.paths).join("、"))}</p>${fileScope(local.row,esc)}`:
    verb==="authorize_project_network"?Object.entries(local.row.paths)
    .map(([name,paths])=>`<code>${esc(name)} / ${esc(paths.join("、"))}</code>`).join(""):"";
  const terms=scope && diagnosticMode(mode)?
    `${mode==="proxy"?"仅改动实测命中的实现。调用方、接口和未选实现只读，复验须核对绑定。":beans?"调用方仅用于追溯，禁止修改。":""}仅可改写授权文件内实测定位到的方法体。按文件诊断，最多 ${maxRounds} 轮，仅重试未通过的文件。保留原通过用例，提交后须重新复验。`:
    mode==="source" && scope?"仅可改写授权文件内实测定位到的方法体。保留原通过用例，提交后须重新复验。":guide;
  return `<details><summary class="btn small${["authorize_project_network","approve_network_skill"].includes(verb)?" primary":""}">${title}</summary>
    <div class="pn-confirm"><div><b>${esc(local.project.name)} · v${esc(local.row.version)}</b>${scope}</div>
    <p>${esc(terms)}</p><button type="button" class="btn small primary" data-network-action="${verb}">${label}</button></div></details>`;
}
function networkCard(view,ctx,index,esc){
  const item=networkProjection(view,ctx,index);
  if(!item)return "";
  const {row,parts,phase,can}=item;
  const active=!["stale","limited"].includes(phase);
  const guide={
    intake:"从验收编号查看原文，核对每个项目的生效条件。",
    product:"核对各项目授权范围与用户影响，评审可复用的经验。",
    engineering:"按依赖查看提交与文件，核对返修只涉及责任项目。",
    qa:"比较失败输入与各项目实测结果，预验通过后仍须正式核验。"
  };
  if(active && list(row.handoffs).length){
    const passed=phase==="passed";
    guide.intake="展开责任仓，从验收原文核对失败条件与例外。";
    guide.product=passed?"对照修复结果和业务边界，判断经验能否复用。":"核对受影响需求，确认原通过用例仍在验收范围内。";
    guide.engineering=passed?"查看返修记录，核对变更文件和提交组。":"按失败输入定位问题，只改授权文件，保留原通过用例。";
    guide.qa=passed?"核对返修后与正式核验结果，检查原通过用例。":"按原输入复验各责任仓，确认修复未影响其他用例。";
  }
  if(active && diagnosticMode(row.repair_mode) && list(row.handoffs).some(h=>h.repair_rounds.length)){
    guide.engineering="展开责任仓，对照每轮诊断与原文件，核对纠正范围。";
    guide.qa="按文件核对失败与退化数量，再对照原通过用例和正式核验结果。";
  }
  if(active && feedbackMode(row.repair_mode) && list(row.handoffs).length){
    guide.intake="打开验收条款，核对原文与首轮差异。";
    guide.product="查看受影响的样本及复验后仍有的差异。";
    guide.engineering=row.repair_mode==="beans"?"从只读调用方追溯到可写方法，核对失败原因。":"核对未解决的问题，再按轮查看每个文件的诊断。";
    guide.qa="分别检查原失败和原通过用例，核对复验与正式结果。";
    if(row.repair_mode==="proxy"){
      guide.engineering="展开目标方法，核对实际执行路径、代理方式和未选实现。";
      guide.qa="核对复验与原失败运行的接口绑定，再检查修复与保留用例。";
    }
  }
  const actions=Object.keys(networkActions).filter(can);
  const skills={review:"待审批",active:"已启用",rolled_back:"已回退"};
  const s=(active || can("rollback_network_skill")) && row.skill;
  const skill=s && Object.hasOwn(skills,s.status)?`<div class="pn-skill">
    <div><b>返修 Skill · v${esc(s.version)}</b><strong>${skills[s.status]}</strong></div>
    <p>${esc(s.guidance)}</p>
    <span>失败 ${esc(s.failures)} · 成功 ${esc(s.successes)} · 复用 ${esc(s.uses)} 次</span></div>`:"";
  const signing=can("authorize_project_network");
  const mode=Object.hasOwn(sourceModes,row.repair_mode)?sourceModes[row.repair_mode]:"";
  const ready=phase==="review" && parts.every(currentGroup);
  const headline=signing?"待本项目授权":ready?"待正式核验":networkPhases[phase];
  const note=signing?item.local.project.name+"待授权。请先核对本项目可修改的文件。":
    ready?"各项目已完成复核，等待自动核验当前提交。":
    phase==="stale"?"授权、版本或回执已变化，请刷新核对。":phase==="limited"?"仅展示本项目。":
    row.reason || ({available:"各项目分别确认执行范围，全部授权后开始。",authorizing:"等待其余项目授权后开始。",
      review:"预验通过。等待各项目完成研发和测试复核。",blocked:"自动执行暂停，需人工复核。",
      passed:"正式核验已通过，上线仍需各项目确认。"}[phase] ?? "数字员工按授权执行，进度会自动更新。");
  return `<section class="card pr-pair pn-card" data-project-network="${index}" data-pn-phase="${phase}" tabindex="-1" aria-label="多项目协同">
    <header>${peerIcon}<h3>多项目协同</h3><b role="status">${headline}</b></header>
    ${active?`<div class="pn-guide"><b>${parts.length} 个项目 · ${parts.filter(p=>p.row.approved).length} 已授权 · 本机 Qwen${mode?` <span class="pn-edit-count">${mode}</span>`:""}</b>
      <p data-pn-guide>${guide[ctx.role.id] || ""}</p></div>`:""}
    ${active?repairBreakdown(item,ctx,esc):""}
    ${skill}
    <footer><p role="status" aria-live="polite">${esc(note)}</p><div class="pr-actions">
    ${actions.map(a=>networkButton(a,item.local,esc,row.repair_mode)).join("")}</div></footer>
    ${phase==="stale"?"":networkGraph(item,ctx,esc)}
    ${active?networkLog(item,esc,true)+networkLog(item,esc,false):""}
  </section>`;
}
