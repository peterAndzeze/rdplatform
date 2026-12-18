import {reviewQuestions} from "./assistance.js";

// The workspace supplies the current user's capabilities. A proposal can only
// be reviewed against the revision and token that the editor was opened with.
const states={
  ready:"待生成",generating:"生成中",failed:"生成失败",blocked:"需补充",
  pending:"待复核",rejected:"已退回",approved:"已批准"
};
const actions={ready:"生成验收用例",generating:"查看进度",pending:"复核用例",
  blocked:"核对条款",rejected:"重新生成",failed:"重试生成"};
const tips={
  intake:"对照原文核对覆盖范围和遗漏的边界。",
  product:"核对各项输入与预期业务结果，尤其是临界值。",
  engineering:"按用例中的仓库和函数签名实现接口。",
  qa:"复核输入类型、预期结果和条件边界。"
};
const discoveryTips={
  intake:"展开条目对照原文，检查是否漏问或重复提问。",
  product:"核对引用来源、适用条件和有效期，确认冲突项交给谁处理。",
  engineering:"对照确认的规则和单位，检查各仓实现是否一致。",
  qa:"核对适用条件，检查临界值和例外场景是否有用例覆盖。"
};
const json=v=>JSON.stringify(v);
const txTips={
  intake:"核对每条标准的原文、业务动作及目标仓库。",
  product:"对照原文检查金额单位和数量，重点核对退款与券的边界。",
  engineering:"实现各仓的 Effect.java，核对重复请求和重试的业务键。",
  qa:"逐项比对数据库与接口沙箱，检查失败中间态和重试结果。"
};
export const boundaries={
  timeout_before:["入账前超时","接口未入账，重试补齐执行"],
  timeout_after:["入账后超时","接口已入账，重试不得重复执行"],
  duplicate:["重复请求","同一业务键并发提交，仅执行一次"],
  rollback:["事务回滚","回滚后两侧均为零，重试仅执行一次"]
};
const javaSpec={title:"Java 事务验收",service:"Java 服务",path:"Effect.java",tips:txTips,boundaries};
const springSpec={
  title:"Spring Boot 事务验收",service:"Spring Boot 服务",path:"src/main/java/rd/EffectService.java",
  tips:{
    intake:"逐条核对原文、数量单位和所属微服务。",
    product:"核对同一业务重试后应生效的金额和数量。",
    engineering:"检查并发去重和重启后待发记录的恢复逻辑。",
    qa:"核对 MySQL 与沙箱回执，确认重启补发后没有积压。"
  },
  boundaries:{
    ...boundaries,
    duplicate:["并发重试","同一业务号 4 路并发请求，最终只生效一次"],
    restart:["服务重启","本地提交后强制停止服务，重启后自动补发"]
  }
};
export const springPlan=plan=>plan?.profile==="spring-mysql/v1";
export const transactionSpec=plan=>springPlan(plan)?springSpec:plan?.profile==="java-transaction/v1"?javaSpec:null;
export const transactionPlan=plan=>!!transactionSpec(plan);
export function transactionPaths(run){
  const spec=transactionSpec(run?.business_gate?.plan);
  if(!spec)return null;
  return run.tasks.map(t=>run.tasks.length===1?spec.path:t.repo+":"+spec.path).join("\n");
}

export function completeMatrix(cases,criteria,plan={profile:"java-transaction/v1"}){
  const spec=transactionSpec(plan);
  if(!spec || !cases?.length || !criteria?.length)return false;
  const faults=Object.keys(spec.boundaries);
  if(cases.length!==criteria.length*faults.length || new Set(cases.map(c=>c.repo)).size!==criteria.length)return false;
  return new Set(cases.map(c=>c.id)).size===cases.length && criteria.every(({id})=>{
    const rows=cases.filter(c=>c.criterion===id);
    return rows.length===faults.length && faults.every(fault=>rows.some(c=>c.fault===fault &&
      c.repo===rows[0].repo && c.effect===rows[0].effect && c.expected===rows[0].expected &&
      Number.isSafeInteger(c.expected) && c.expected>0 && c.args?.[0]===fault && c.args[1]===c.expected));
  });
}
function boundaryList(items,esc,{boundaries}){
  return `<ul class="ar-risks">${items.map(c=>`<li><b>${Object.hasOwn(boundaries,c.fault)?boundaries[c.fault][0]:"未知场景"}</b><span>${esc(boundaries[c.fault]?.[1])}</span>
    <code>${esc(c.id)}</code></li>`).join("")}</ul>`;
}
function txFacts(item,esc,spec){
  const service=spec===springSpec
    ? `<dt>${spec.service} · ${esc(item.repo)} · ${esc(item.function)}()</dt><dd><code>${spec.path}</code></dd>`
    : `<dt>${spec.service}</dt><dd><code>${esc(item.repo)}/${spec.path} · ${esc(item.function)}</code></dd>`;
  return `<dl class="ar-facts ar-tx-facts">
    <div>${service}</div>
    <div><dt>业务动作</dt><dd>${esc(item.effect)}</dd></div>
    <div><dt>预期数值 · 原文单位</dt><dd>${esc(item.expected)}</dd></div>
  </dl>`;
}
const proposal=(req,rev)=>{
  const info=rev?.acceptance_review;
  return info && info.requirement===req?.id && info.version===rev.number ? info : null;
};
export function requiresCases(req,rev){
  const info=proposal(req,rev);
  return !!info?.required && info.status!=="approved";
}
export function reviewStep(req,rev){
  const info=proposal(req,rev);
  if(!info || !requiresCases(req,rev))return null;
  return {label:states[info.status]||"待核对",action:actions[info.status]||"查看用例"};
}
function mayReview(req,rev,info,ui){
  return info.status==="pending" && !!info.token && !!info.cases?.length && info.can_review===true &&
    ui.isOwner() && rev.status==="confirmed" && req.active===rev.number;
}
const icon=`<svg width="19" height="19" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8"
  stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="M7 4H5a1 1 0 0 0-1 1v15a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V5a1 1 0 0 0-1-1h-2M8 2h8v5H8zM8 13l3 3 5-6"/></svg>`;

export function caseFacts(item,esc,spec=javaSpec){
  if(spec && item?.fault && item.criterion)return txFacts(item,esc,spec);
  if(!item?.function || !Array.isArray(item.args) || !Object.hasOwn(item,"expected"))return "";
  return `<dl class="ar-facts">
    <div><dt>调用函数</dt><dd><code>${esc(item.repo)}/service.py · ${esc(item.function)}</code></dd></div>
    <div><dt>输入参数</dt><dd><code>${esc(json(item.args))}</code></dd></div>
    <div><dt>预期返回值</dt><dd><code>${esc(json(item.expected))}</code></dd></div>
  </dl>`;
}

export function reviewAudit(review,{esc,time}){
  if(!review?.reviewer)return "";
  const date=review.reviewed_at ? " · "+esc(time(review.reviewed_at)):"";
  return `<p class="ar-audit">${esc(review.reviewer)} 复核${date}${review.note?" · "+esc(review.note):""}</p>`;
}

export function reviewPanel(req,rev,role,ui){
  const info=proposal(req,rev);
  if(!info)return "";
  const {esc,btn}=ui;
  const current=rev.number===req.active || rev.status==="draft" && rev.number===req.revisions.at(-1)?.number;
  const {status,criteria=[],cases=[]}=info;
  const pending=status==="pending",approved=status==="approved",tx=transactionSpec(info);
  const payload={requirement:req.id,version:rev.number};
  const canGenerate=current && info.can_generate===true && ui.canEdit() && !approved && status!=="generating";
  const generate=btn(cases.length?"重新生成":actions[status]||"生成验收用例","generate_acceptance_cases",
    payload,pending?"small":"primary small",canGenerate);
  const review=btn("复核用例","ui:review_acceptance_cases",payload,"primary small",mayReview(req,rev,info,ui));
  const next=!current ? "历史版本仅供查阅。" : info.reason || (approved ?
    "已固定验收用例。交付后可在测试页核对同一组提交的结果。" :
    pending ? "人工批准后才能按这些用例执行验收。" :
    status==="generating" ? "本机 Qwen 正在提取验收标准并生成用例，完成后会自动更新。" :
    tx ? `本机 Qwen 将为每项标准补齐 ${Object.keys(tx.boundaries).length} 类故障用例。需负责人批准后才能执行。` :
    "本机 Qwen 将根据需求原文生成输入和预期结果，复核后用于交付验收。");
  const rows=criteria.map(criterion=>{
    const related=tx ? cases.filter(c=>c.criterion===criterion.id):[];
    const item=tx ? related[0]:cases.find(r=>r.id===criterion.id);
    const call=related.length ? `<code>${esc(item.repo)} · ${esc(item.effect)} · ${related.length} 条</code>` : item ? `<code>${esc(item.repo)} · ${esc(item.function)}(…) → ${esc(json(item.expected))}</code>`:"";
    const line=`<span class="ar-id">${esc(criterion.id)}</span><span>${esc(criterion.text)}</span>`;
    const source=rev.source?.split(/\r?\n/)[criterion.line-1];
    const details=`<blockquote>第 ${esc(criterion.line)} 行 · ${esc(source||criterion.text)}</blockquote>`;
    return `<details data-release-evidence="plan-${esc(req.id)}-${rev.number}-${esc(criterion.id)}">
      <summary>${line}${call}</summary>${details}${caseFacts(item,esc,tx)}${related.length?boundaryList(related,esc,tx):""}</details>`;
  }).join("");
  const statusText=Object.hasOwn(states,status)?states[status]:"待核对";
  const roleTips=pending && info.discovery?.length ? discoveryTips : tx?.tips??tips;
  const hint=current && roleTips[role] ? roleTips[role]+" " : "";
  return `<section class="ar-plan" data-acceptance-plan="${esc(status)}" aria-label="业务验收用例" tabindex="-1">
    <header><div class="ar-heading">${icon}<h3>业务验收用例</h3><span class="ar-chip">${statusText}</span></div>
      <div class="ar-tools">${generate}${review}</div></header>
    <p class="ar-tip" aria-live="polite">${esc(hint+next)}</p>
    <div class="ar-meta"><span>需求 v${rev.number}</span><span>${criteria.length} 项标准</span><span>${cases.length} 条用例</span>
      ${info.generated_at?`<span>本机 Qwen · ${esc(ui.time(info.generated_at))}</span>`:""}</div>
    ${tx?`<div class="ar-scenario"><b>${tx.title}</b>${Object.values(tx.boundaries).map(([title])=>`<span>${title}</span>`).join("")}</div>`:""}
    ${reviewQuestions(info,esc)}
    ${reviewAudit(info,ui)}
    ${rows?`<div class="ar-list">${rows}</div>`:""}
  </section>`;
}

function parsed(value,label){
  try{
    return JSON.parse(value,(_,v)=>{
      if(typeof v==="number" && (!Number.isFinite(v) || Number.isInteger(v) && !Number.isSafeInteger(v)))throw new Error();
      return v;
    });
  }catch{
    throw new Error(label+"需要有效的 JSON。文本请加英文双引号，数字请检查精度。");
  }
}
export function reviewPayload(info,decision,comment,rows){
  const {requirement,version,token}=info;
  if(info.status!=="pending" || !info.can_review || !token || !["reject","approve"].includes(decision))
    throw new Error("复核状态已变化，请刷新后重新核对。");
  const note=comment.trim();
  if(!note && decision==="reject")throw new Error("请填写退回原因。");
  if(note.length>500)throw new Error("复核意见不能超过 500 字。");
  if(transactionPlan(info)){
    if(decision==="approve" && !completeMatrix(info.cases,info.criteria,info))
      throw new Error("边界用例缺失或重复，请退回重新生成。");
    return {requirement,version,token,decision,note,cases:info.cases};
  }
  if(decision==="approve" && (!rows.length || rows.length!==info.cases.length))throw new Error("请逐条核对全部用例。");
  const cases=decision==="reject"?info.cases:info.cases.map((original,i)=>{
    const row=rows[i],name=row.function.trim(),label=original.id+" · ";
    if(!info.repos.includes(row.repo))throw new Error(label+"请选择项目内的仓库。");
    if(!/^[A-Za-z][A-Za-z0-9_]*$/.test(name))throw new Error(label+"仅填写公开函数名，无需括号和参数。");
    const args=parsed(row.args,label+"输入参数");
    if(!Array.isArray(args))throw new Error(label+"输入参数应为数组，如 [12, 3]。");
    return {...original,repo:row.repo,function:name,args,expected:parsed(row.expected,label+"预期返回值")};
  });
  return {requirement,version,token,decision,note,cases};
}

export function reviewBody(rev,info,{esc}){
  const lines=rev.source.split(/\r?\n/);
  const tx=transactionSpec(info);
  const txReview=()=>`<p class="ar-help">逐条核对业务动作、仓库和原文单位。每项将执行 ${Object.keys(tx.boundaries).length} 类故障，重试后${springPlan(info)?" MySQL ":"数据库"}与接口沙箱应各生效一次。整组批准或填写原因退回。</p>
    ${info.criteria.map(c=>{
      const items=info.cases.filter(item=>item.criterion===c.id);
      return `<fieldset class="ar-editor" data-case="${esc(c.id)}">
        <legend>${esc(c.id)} <span>原文 · 第 ${esc(c.line)} 行</span></legend>
        <p>${esc(lines[c.line-1]||c.text)}</p>
        ${caseFacts(items[0],esc,tx)}${boundaryList(items,esc,tx)}
      </fieldset>`;
    }).join("")}`;
  return `<form data-form="acceptance-review" class="ar-form">
    <header><div><h2 id="dialog-title">复核验收用例</h2>
      <p>需求 v${rev.number} · 本机 Qwen 生成 · ${info.cases.length} 条用例</p></div>
      <button type="button" class="btn light small" data-ar-close>关闭</button></header>
    <div class="ar-body">
      ${reviewQuestions(info,esc)}
      ${tx?txReview():`<p class="ar-help">请对照原文核对每条用例。输入参数按函数顺序填入数组，文本用英文双引号包围，如 <code>[12, "普通"]</code>。</p>
      ${info.cases.map(item=>`<fieldset class="ar-editor" data-case="${esc(item.id)}">
        <legend>${esc(item.id)} <span>原文 · 第 ${esc(item.line)} 行</span></legend>
        <p>${esc(lines[item.line-1]||item.label)}</p>
        <div class="ar-fields">
          <label>仓库<select name="repo">${info.repos.map(name=>
            `<option value="${esc(name)}"${name===item.repo?" selected":""}>${esc(name)}</option>`).join("")}</select></label>
          <label>函数名<input name="function" value="${esc(item.function)}" autocomplete="off" spellcheck="false"></label>
          <label>输入参数<textarea name="args" rows="1" spellcheck="false">${esc(json(item.args))}</textarea></label>
          <label>预期返回值<textarea name="expected" rows="1" spellcheck="false">${esc(json(item.expected))}</textarea></label>
        </div>
      </fieldset>`).join("")}`}
      <label class="ar-comment">复核意见 <span>退回时必填</span>
        <textarea name="note" maxlength="500" rows="2" placeholder="记录修正的原因或待澄清的边界"></textarea></label>
    </div>
    <footer><p role="alert" hidden></p><div>
      <span>批准后将固定本版用例</span>
      <button type="button" class="btn" data-decision="reject">退回</button>
      <button type="button" class="btn primary" data-decision="approve">批准用例</button>
    </div></footer>
  </form>`;
}

export function openReview(panel,req,rev,ui,onSubmit){
  const info=proposal(req,rev);
  if(!info || !mayReview(req,rev,info,ui) || panel.open)return;
  panel.classList.remove("impact-panel");
  panel.innerHTML=reviewBody(rev,info,ui);
  const form=panel.querySelector("form");
  const alert=form.querySelector("[role=alert]");
  let dirty=false;
  const cancel=event=>{
    if(form.inert || dirty && !window.confirm("放弃尚未保存的复核修改？"))event.preventDefault();
  };
  panel.addEventListener("cancel",cancel);
  panel.addEventListener("close",()=>{
    panel.removeEventListener("cancel",cancel);
    form.remove();
  },{once:true});
  form.onsubmit=e=>e.preventDefault();
  form.oninput=()=>{dirty=true;alert.hidden=true};
  form.onclick=async event=>{
    if(event.target.closest("[data-ar-close]")){
      if(panel.dispatchEvent(new Event("cancel",{cancelable:true})))panel.close();
      return;
    }
    const decision=event.target.closest("[data-decision]")?.dataset.decision;
    if(!decision || form.inert)return;
    alert.hidden=true;
    try{
      const rows=[...form.querySelectorAll("fieldset")].map(group=>Object.fromEntries(
        [...group.querySelectorAll("[name]")].map(el=>[el.name,el.value])));
      const payload=reviewPayload(info,decision,form.elements.note.value,rows);
      form.inert=true;
      await onSubmit(payload);
    }catch(error){
      form.inert=false;
      alert.textContent=error.message;
      alert.hidden=false;
      if(decision==="reject")form.elements.note.focus();
      else {
        const field=[...form.querySelectorAll("fieldset")].find(f=>error.message.startsWith(f.dataset.case+" ·"));
        field?.scrollIntoView({block:"nearest"});
      }
    }
  };
  panel.showModal();
  panel.scrollTop=0;
}
