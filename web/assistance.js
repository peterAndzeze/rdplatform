// Use only the run's permission-filtered projection. Never infer authority from a role name.
const states={
  waiting:"待负责人答复",answered:"已答复 · 待续跑",resumed:"已续跑",
  revision_required:"需修订需求",stale:"求助已失效"
};
const hints={
  intake:"核对原文是否覆盖这个边界，补充条件需走需求修订。",
  product:"判断已有规则能否解答，规则变化时请发起新版本。",
  engineering:"对照变更范围和仓库依赖，先核对已提交的改动。",
  qa:"保留已通过的检查，答复后核对待验证项和原提交组。"
};
// Only the reviewed role and pause point determine the label. Do not infer them
// from the employee name: intake and product may share the same assignee.
const phases={
  需求:["需求核对","requirement"],产品:["产品确认","team"],开发:["开发执行","development"],
  研发:["研发联调","development"],测试:["测试执行前","test"]
};
const phase=item=>phases[Object.hasOwn(phases,item.role)?item.role:"测试"];
export const pauseTitle=item=>item.timing==="during"?"测试执行中":phase(item)[0];
export const pauseStep=item=>phase(item)[1];
const symbol=`<svg aria-hidden="true" viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
  <path d="M21 14a4 4 0 0 1-4 4H9l-5 3v-4a4 4 0 0 1-1-3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4zM9.8 8a2.3 2.3 0 1 1 3.8 2.2c-.9.7-1.6 1-1.6 1.7M12 14.7v.05"/>
</svg>`;
const who=value=>typeof value==="string"?value:value?.name;
const stamp=(value,{esc,time})=>value && Number.isFinite(Date.parse(value)) ? `<time datetime="${esc(value)}">${esc(time(value))}</time>`:"";
export const requestPath=run=>"#delivery/"+encodeURIComponent(run.key)+"/section/workflow";
export function requestState(run){
  const item=run?.assistance;
  if(!item || run.status==="scope_limited" || !Object.hasOwn(states,item.status))return null;
  return run.status==="superseded" || (item.group && item.group!==run.commit_group?.id)?"stale":item.status;
}
export function needsAssistance(run){
  const state=requestState(run);
  return !!state && state!=="resumed" && run.status!=="superseded";
}
export function assistanceSummary(run){
  const status=requestState(run);
  return status?pauseTitle(run.assistance)+" · "+states[status]:"";
}
export const canAnswer=(run,ui)=>requestState(run)==="waiting" && run.workflow?.status==="waiting_assistance" &&
  !!run.assistance.id && run.assistance.can_answer===true && ui.isOwner();

// Snapshot at the pause only. Never infer completion from these counts.
function progressAtPause(item,esc,compact=false){
  const {checked,total,repos}=item.progress??{};
  if(!Number.isSafeInteger(checked) || !Number.isSafeInteger(total) || checked<0 || checked>total || total<=0 ||
    !Array.isArray(repos) || repos.some(repo=>typeof repo!=="string" || !repo.trim()))return "";
  if(compact)return `<small>暂停时已对账 ${checked} / ${total} 项 · 剩余 ${total-checked} 项</small>`;
  return `<div class="ask-audit">
    <div><b>暂停时已对账 ${checked} / ${total} 项</b><span>剩余 ${total-checked} 项</span></div>
    <progress max="${total}" value="${checked}" aria-label="暂停时已对账的用例"></progress>
    ${repos.length?`<small>已核对仓库 ${repos.map(repo=>`<code>${esc(repo)}</code>`).join(" ")}</small>`:""}
  </div>`;
}

export function reviewQuestions(plan,esc){
  if(!Array.isArray(plan?.clarifications) || !plan.clarifications.length)return "";
  return `<aside class="ask-questions"><h4>需要负责人答复 · ${plan.clarifications.length} 项</h4>
    ${plan.clarifications.map(item=>`<p><b>${pauseTitle(item)} · ${esc(item.criterion)}${item.line?` · 原文第 ${esc(item.line)} 行`:""}</b> ${esc(item.question)}</p>
      ${item.label?`<small>对应规则 · ${esc(item.label)}</small>`:""}`).join("")}
    <p>请核对每个问题的发起岗位和暂停时点。批准后，员工会在对应步骤求助。</p></aside>`;
}

// The original delivery is the single action surface. Other pages link to that same checkpoint.
export function assistanceLink(run,role,ui){
  const status=requestState(run);
  if(!status)return "";
  const {esc}=ui;
  const item=run.assistance;
  const tip=status==="waiting" && Object.hasOwn(hints,role)?hints[role]:"";
  return `<a class="ask-link" href="${esc(requestPath(run))}" data-ask="${status}">
    <span>${symbol}<b>${pauseTitle(item)}</b>${states[status]}</span>
    <span>${esc(item.criterion)} · ${esc(item.question)}${progressAtPause(item,esc,true)}${tip?`<small>${tip}</small>`:""}</span>
    <strong>${canAnswer(run,ui)?"答复求助":"查看求助"} →</strong></a>`;
}

function answerRecord(row,ui){
  if(!row.answer)return "";
  const {esc}=ui;
  const title=row.decision==="confirm"?"确认已有规则":"要求修订";
  return `<div class="ask-record">
    <div class="ask-line"><b>${esc(who(row.answered_by)||"负责人")} · ${title}</b>${stamp(row.answered_at,ui)}</div>
    <p>${esc(row.answer)}</p>${row.resumed_at?`<small>续跑时间　${stamp(row.resumed_at,ui)}</small>`:""}</div>`;
}
const context=(item,esc)=>`<h3>${esc(item.question)}</h3>
  <p class="ask-rule"><b>${esc(item.criterion)} · 已审规则</b><span>${esc(item.rule)}</span></p>`;

export function assistanceCard(run,ui){
  const status=requestState(run);
  if(!status)return "";
  const {esc,btn}=ui;
  const item=run.assistance;
  const history=Array.isArray(item.history)?item.history:[];
  const detail={
    waiting:"已释放执行资源。请负责人核对原规则，确认后继续或退回修订。",
    answered:"已保存答复。系统将核对输入和权限，符合条件后从原任务继续。",
    resumed:"已从原任务继续。验收结果请查看本次交付的测试回执。",
    revision_required:"本轮不再继续。请在需求中创建新版本，重新确认并复核。",
    stale:"原求助不再接受答复。请核对当前版本与权限。"
  };
  const order=item.total>1?` · 第 ${esc(item.index)} / ${esc(item.total)} 项`:"";
  const controls=canAnswer(run,ui)?btn("答复求助","ui:answer_assistance",{run:run.key,assistance:item.id},"primary"):
    status==="revision_required"?`<a class="btn" href="#requirements/${encodeURIComponent(run.requirement)}/${run.version}">查看需求</a>`:"";
  return `<section class="ask-card" aria-label="数字员工求助" data-ask="${status}" tabindex="-1">
    <header><span class="ask-tag">${symbol}${states[status]}</span>
      <div class="ask-line"><b>${pauseTitle(item)}${order}</b><span>${esc(who(item.employee)||item.role)} 发起</span>${stamp(item.opened_at,ui)}</div></header>
    ${context(item,esc)}
    ${progressAtPause(item,esc)}
    ${item.group?`<small class="ask-origin">${esc(item.role||"测试")}检查点 · ${item.round?`第 ${esc(item.round)} 轮 · `:""}提交组 <code title="${esc(item.group)}">${esc(item.group.slice(0,14))}</code></small>`:""}
    ${answerRecord(item,ui)}
    <footer><p>${esc(item.reason||detail[status])}${status==="waiting" && !controls?" 当前仅可查看。":""}</p>${controls}</footer>
    ${history.length?`<details data-release-evidence="ask-${esc(run.key)}"><summary>此前的求助与答复 · ${history.length} 项</summary>
      <ol class="ask-history">${history.map(row=>`<li><b>${pauseTitle(row)} · ${esc(row.criterion)}</b>
        <h4>${esc(row.question)}</h4>${progressAtPause(row,esc)}${answerRecord(row,ui)}</li>`).join("")}</ol></details>`:""}
  </section>`;
}

export function replyDialog(run,ui){
  if(!canAnswer(run,ui))return "";
  const {esc}=ui;
  return `<form class="ask-form" data-form="assistance" data-run="${esc(run.key)}">
    <header><div><h2 id="dialog-title">答复数字员工</h2><small>${esc(run.requirement)} · v${esc(run.version)} · ${pauseTitle(run.assistance)}</small></div>
      <button type="button" class="btn light" data-ask-close>取消</button></header>
    <div class="ask-scroll">${context(run.assistance,esc)}
      ${progressAtPause(run.assistance,esc)}
      <fieldset><legend>处理方式</legend>
        <label><input type="radio" name="decision" value="confirm" required>
          <span><b>按已审规则续跑</b><small>${run.assistance.timing==="during"?"重新核对权限与回执，只继续未执行的用例。":"保留原任务和已完成步骤，重新校验权限后继续。"}</small></span></label>
        <label><input type="radio" name="decision" value="revise" required>
          <span><b>要求修订需求</b><small>停止本轮，另建需求版本并重新复核。</small></span></label>
      </fieldset>
      <label class="ask-note">答复依据或修订说明
        <textarea name="answer" required maxlength="500" rows="3" placeholder="请注明已有规则的依据，或需进一步澄清的边界。"></textarea></label>
      <p class="ask-hint">答复不改变已审规则、执行权限或上线状态。</p>
    </div>
    <footer><p role="alert" hidden></p><button type="submit" class="btn primary">提交答复</button></footer>
  </form>`;
}

// Scope retries to this open dialog, request and unchanged answer. No notes in browser storage.
export function replyBuilder(run){
  const key=run.key,assistance=run.assistance.id;
  let prior;
  return (decision,value)=>{
    if(!["confirm","revise"].includes(decision))throw new Error("请选择处理方式。");
    const answer=value.trim();
    if(!answer || answer.length>500)throw new Error("请填写 1 至 500 字答复。");
    if(!prior || prior.decision!==decision || prior.answer!==answer){
      const message=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
      prior={run:key,assistance,message,decision,answer};
    }
    return {...prior};
  };
}

export function openAnswer(panel,run,ui,onSubmit){
  const html=replyDialog(run,ui);
  if(!html || panel.open)return;
  const build=replyBuilder(run);
  panel.classList.remove("impact-panel");
  panel.innerHTML=html;
  const form=panel.querySelector("form");
  const alert=form.querySelector("[role=alert]");
  const cancel=event=>{
    if(form.inert || form.elements.answer.value.trim() && !window.confirm("放弃尚未提交的答复？"))event.preventDefault();
  };
  panel.addEventListener("cancel",cancel);
  panel.addEventListener("close",()=>{panel.removeEventListener("cancel",cancel);form.remove()},{once:true});
  form.querySelector("[data-ask-close]").onclick=()=>{
    if(panel.dispatchEvent(new Event("cancel",{cancelable:true})))panel.close();
  };
  form.oninput=()=>{alert.hidden=true};
  form.onsubmit=async event=>{
    event.preventDefault();
    event.stopPropagation();
    if(form.inert)return;
    try{
      const values=build(form.elements.decision.value,form.elements.answer.value);
      alert.hidden=true;
      form.inert=true;
      await onSubmit(values);
    }catch(error){
      form.inert=false;
      alert.textContent=error instanceof TypeError?"尚未收到完整回执。请检查网络后重试相同答复，避免重复派发。":error.message;
      alert.hidden=false;
      if(!form.elements.answer.value.trim())form.elements.answer.focus();
    }
  };
  panel.showModal();
  panel.scrollTop=0;
}
