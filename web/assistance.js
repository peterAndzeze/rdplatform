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

const sources={document:"需求原文",knowledge:"团队知识",decision:"历史决策",code:"代码实现",memory:"求助记忆"};
const findings={ask:"需确认",conflict:"依据冲突",resolved:"已明确"};
const known=item=>item && Object.hasOwn(findings,item.status);
const inferred=(row,item)=>row.origin==="inferred" && row.criterion===item.criterion &&
  row.question===item.question && item.status!=="resolved";

// The server owns the policy and its scope. Never infer a missing field from a question,
// an earlier answer, or a number embedded in the example.
function policyOf(item){
  const p=item?.policy;
  if(!known(item) || typeof item.key!=="string" || !item.key.startsWith("policy-") || !p ||
    ![p.subject,p.attribute,p.relation].every(v=>typeof v==="string" && v.trim()) ||
    ![p.unit,p.condition].every(v=>v==null || typeof v==="string"))return null;
  return p;
}
const needsRevision=item=>item?.status==="conflict" && !!policyOf(item);
const topicTitle=item=>{
  const p=policyOf(item);
  return p?p.subject+" · "+p.attribute:item.topic;
};
function policyDetails(item,esc){
  const p=policyOf(item);
  if(!p)return "";
  const fields=[["关系",p.relation],["单位",p.unit],["条件",p.condition]];
  return `<span class="ask-policy">${fields.filter(([,v])=>v).map(([label,value])=>
    `<span>${label}<b>${esc(value)}</b></span>`).join("")}</span>`;
}
function policySources(item,esc){
  if(!policyOf(item) || !Array.isArray(item.evidence))return "";
  const refs=item.evidence.filter(e=>e?.kind==="memory" && e.label);
  return refs.map(e=>`<span class="ask-policy-source">${item.status==="conflict"?"待核对":"来源"} · ${esc(e.label)}</span>`).join("");
}

// Read only the permission-filtered snapshot of this revision. Evidence is display text,
// never a link to a repository or another workspace.
const fromDelivery=ref=>ref?.kind==="memory" && typeof ref.group==="string" && !!ref.group;
function evidence(item,esc){
  const refs=Array.isArray(item.evidence)?item.evidence:[];
  const quote=item.excerpt?`<blockquote><b>原文${item.line?`第 ${esc(item.line)} 行`:""}</b>${esc(item.excerpt)}</blockquote>`:"";
  const rows=refs.filter(ref=>ref && Object.hasOwn(sources,ref.kind) &&
    !(ref.kind==="document" && ref.line===item.line && ref.text===item.excerpt)).map(ref=>{
    const path=[ref.repo,ref.path].filter(Boolean).join("/");
    const commit=ref.commit?` · <span title="${esc(ref.commit)}">${esc(String(ref.commit).slice(0,12))}</span>`:"";
    const code=ref.kind==="code" && path
      ? `<code>${esc(path)}${ref.line?` · 第 ${esc(ref.line)} 行`:""}${commit}</code>`:"";
    const label=ref.kind==="document" && ref.line?`第 ${ref.line} 行`:ref.label;
    return `<li><b>${fromDelivery(ref)?"执行反馈":sources[ref.kind]}</b>${esc(label)}${code}${ref.text?`<p>${esc(ref.text)}</p>`:""}</li>`;
  }).join("");
  return `<div class="ask-basis">${quote}${rows?`<ul>${rows}</ul>`:""}</div>`;
}

const citation=item=>item.status!=="resolved" || !Array.isArray(item.evidence) ? "" :
  item.evidence.some(fromDelivery)?"交付复验":item.evidence.some(ref=>ref?.kind==="memory")?"历史答复":"";
function expirationNotice(item){
  const n=item.expired_count;
  return Number.isSafeInteger(n) && n>0?`<span class="ask-excluded">已排除 ${n} 条过期答复</span>`:"";
}

function finding(item,esc,key,route,archive){
  const resolved=item.status==="resolved",source=citation(item);
  return `<details class="ask-finding" data-finding="${item.status}" data-release-evidence="${esc(key)}">
    <summary><span class="ask-caption"><b>${findings[item.status]}</b>${esc(item.criterion)} · ${esc(topicTitle(item))}
      ${!resolved?`<span>${pauseTitle(route??item)}</span>`:source?`<span class="ask-cited">引用${source}</span>`:""}</span>
      ${policyDetails(item,esc)}${policySources(item,esc)}${expirationNotice(item)}
      ${!resolved && item.question?`<strong>${esc(item.question)}</strong>`:""}
      ${!archive && item.reason?`<span class="ask-why">${esc(item.reason)}</span>`:""}
    </summary>
    ${archive && item.reason?`<p class="ask-why">${esc(item.reason)}</p>`:""}${evidence(item,esc)}
  </details>`;
}

export function discoveryPanel(plan,esc,archive=false){
  const rows=Array.isArray(plan?.discovery)?plan.discovery.filter(known):[];
  if(!rows.length)return "";
  const pending=rows.filter(r=>r.status!=="resolved");
  const resolved=rows.filter(r=>r.status==="resolved");
  const body=[...pending,...resolved].map((item,i)=>finding(item,esc,
    `scan-${plan.requirement}-${plan.version}-${i}`,plan.clarifications?.find(r=>inferred(r,item)),archive)).join("");
  const reused=resolved.filter(item=>citation(item)==="历史答复").length;
  const verified=resolved.filter(item=>citation(item)==="交付复验").length;
  const citations=[reused && `${reused} 项引用答复`,verified && `${verified} 项引用交付复验`].filter(Boolean).join("、");
  const counts=[pending.length && `${pending.length} 项求助`,
    resolved.length && `${resolved.length} 项已明确${citations?`（${citations}）`:""}`]
    .filter(Boolean).join(" · ");
  if(archive)return `<details class="ask-discovery ask-archive" data-release-evidence="scan-${esc(plan.requirement)}-${esc(plan.version)}">
    <summary>复核时的歧义检查 · ${counts}</summary>${body}</details>`;
  const delivery=pending.some(needsRevision)?"有冲突的规则不能直接续跑，请退回修订。":
    pending.length?"批准后，员工会在对应步骤求助。":"已有依据的条目不发起求助。";
  const scope=(reused?"请核对引用答复的场景和有效期。":"")+(verified?"请核对来源需求和复验提交组。":"");
  const help=plan.status==="pending" ? `<p>${scope}${delivery}${plan.can_review?"若判断有误，请填写原因并退回。":""}</p>`:"";
  return `<aside class="ask-discovery"><div class="ask-strip"><strong>本机 Qwen · 歧义检查</strong><span>${counts}</span></div>${body}${help}</aside>`;
}

export function reviewQuestions(plan,esc){
  if(plan?.status==="blocked")return "";
  const discovery=discoveryPanel(plan,esc);
  const questions=Array.isArray(plan?.clarifications)?plan.clarifications.filter(
    row=>!(discovery && plan.discovery.some(item=>known(item) && inferred(row,item)))):[];
  if(!questions.length)return discovery;
  return discovery+`<aside class="ask-questions"><h4>${discovery?"其他求助":"需要负责人答复"} · ${questions.length} 项</h4>
    ${questions.map(item=>`<p><b>${pauseTitle(item)} · ${esc(item.criterion)}${item.line?` · 原文第 ${esc(item.line)} 行`:""}</b> ${esc(item.question)}</p>
      ${item.label?`<small>对应规则 · ${esc(item.label)}</small>`:""}`).join("")}
    <p>请核对每个问题的发起岗位和暂停时点。${discovery?"":"批准后，员工会在对应步骤求助。"}</p></aside>`;
}

function explanation(row,esc){
  const item=row.discovery;
  if(!known(item))return "";
  return `<div class="ask-reason" data-finding="${item.status}">
    <span class="ask-caption"><b>${item.status==="conflict"?"依据冲突":"主动识别"}</b>${esc(topicTitle(item))}</span>
    ${policyDetails(item,esc)}
    ${expirationNotice(item)}${item.reason?`<p>${esc(item.reason)}</p>`:""}
    <details data-release-evidence="basis-${esc(row.id)}"><summary>查看原文与依据</summary>${evidence(item,esc)}</details>
  </div>`;
}

// Counts are checkpoint/repair receipts, never inferred from clicks, drafts or case failures.
export function learningMetrics(run){
  if(!run || run.status==="scope_limited")return "";
  const {answers,revisions,repairs,reused}=run.learning??{};
  if(![answers,revisions,repairs,reused].every(n=>Number.isSafeInteger(n) && n>=0) || revisions>answers)return "";
  return `<div class="ask-metrics" role="group" aria-label="本次交付统计">
    <b>本次交付</b><span>复用 ${reused} 项</span>
    <span>答复 ${answers} 次${revisions?`（含要求修订 ${revisions} 次）`:""}</span><span title="只统计已有新提交组的返工">代码返工 ${repairs} 轮</span></div>`;
}

function memoryNote(row,esc){
  if(row.decision!=="confirm")return "";
  if(row.memory==="recorded"){
    const scope=row.share_decision===true?"本项目同场景":"本项目同名需求、同验收条款";
    const end=row.valid_until?` · 有效至 ${esc(row.valid_until)}（北京时间，含当日）`:"";
    return `<small class="ask-saved">已记录 · 范围为${scope}${end}。引用前仍需核对权限与依据。</small>`;
  }
  if(row.memory==="expired")return `<small class="ask-private">答复已过期${row.valid_until?`（${esc(row.valid_until)}）`:""}，后续需求不再引用</small>`;
  if(row.memory==="review")return `<small class="ask-private">适用依据仍需核对，未纳入项目记忆</small>`;
  if(row.memory==="private")return `<small class="ask-private">包含敏感信息，未共享到项目记忆</small>`;
  return "";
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
    <span>${esc(item.criterion)} · ${esc(item.question)}
      ${known(item.discovery)?`<small>${item.discovery.status==="conflict"?"依据冲突":"主动识别"} · ${esc(topicTitle(item.discovery))}</small>`:""}
      ${progressAtPause(item,esc,true)}${tip?`<small>${tip}</small>`:""}</span>
    <strong>${canAnswer(run,ui)?"答复求助":"查看求助"} →</strong></a>`;
}

function answerRecord(row,ui){
  if(!row.answer)return "";
  const {esc}=ui;
  const title=row.decision==="confirm"?"确认已有规则":"要求修订";
  return `<div class="ask-record">
    <div class="ask-line"><b>${esc(who(row.answered_by)||"负责人")} · ${title}</b>${stamp(row.answered_at,ui)}</div>
    <p>${esc(row.answer)}</p>${memoryNote(row,esc)}${row.resumed_at?`<small>续跑时间　${stamp(row.resumed_at,ui)}</small>`:""}</div>`;
}
const context=(item,esc)=>`<h3>${esc(item.question)}</h3>
  <p class="ask-rule"><b>${esc(item.criterion)} · 已审规则</b><span>${esc(item.rule)}</span></p>${explanation(item,esc)}`;

export function assistanceCard(run,ui){
  const status=requestState(run);
  if(!status)return "";
  const {esc,btn}=ui;
  const item=run.assistance;
  const history=Array.isArray(item.history)?item.history:[];
  const detail={
    waiting:needsRevision(item.discovery)?"已释放执行资源。规则有冲突，需退回修订。":
      "已释放执行资源。请负责人核对原规则，确认后继续或退回修订。",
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
    ${answerRecord(item,ui)}${learningMetrics(run)}
    <footer><p>${esc(item.reason||detail[status])}${status==="waiting" && !controls?" 当前仅可查看。":""}</p>${controls}</footer>
    ${history.length?`<details data-release-evidence="ask-${esc(run.key)}"><summary>此前的求助与答复 · ${history.length} 项</summary>
      <ol class="ask-history">${history.map(row=>`<li><b>${pauseTitle(row)} · ${esc(row.criterion)}</b>
        <h4>${esc(row.question)}</h4>${explanation(row,esc)}${progressAtPause(row,esc)}${answerRecord(row,ui)}</li>`).join("")}</ol></details>`:""}
  </section>`;
}

// Same inclusive civil day as the server, including browsers in a different time zone.
const chinaDay=()=>new Date(Date.now()+8*3600000).toISOString().slice(0,10);
function validDay(day){
  if(typeof day!=="string" || !/^\d{4}-\d{2}-\d{2}$/.test(day) || day<chinaDay())return false;
  const time=Date.parse(day);
  return Number.isFinite(time) && new Date(time).toISOString().slice(0,10)===day;
}

const answerHints={
  shipping:"写明配送方式和门槛，如「普通快递实付满 N 元包邮」。",
  overtime:"写明日期类型和时限，如「工作日加班结束后 N 小时内申报」。",
  support:"写明对象、起算点与时限，如「普通工单在进入队列后 N 分钟内首次响应」。"
};

// Build the exact plain-text answer sent to the existing checkpoint API.
// Keep numbers as strings to preserve the entered decimal precision.
export function policyAnswer(item,input,unitInput=""){
  const p=policyOf(item);
  if(!p)throw new Error("请重新核对规则。");
  let value=input.trim();
  if(p.relation==="取值"){
    if(!/^[一-鿿A-Za-z]{1,16}$/.test(value))throw new Error("请填写 1 至 16 个汉字或英文字母。");
  }else{
    value=value.replace(/[０-９．]/g,c=>String.fromCharCode(c.charCodeAt(0)-0xfee0));
    if(!/^(?:0|[1-9][0-9]{0,8})(?:\.\d{1,4})?$/.test(value))throw new Error("请填写非负数，整数最多 9 位，小数最多 4 位。");
    const unit=p.unit || unitInput.trim();
    if(!/^[一-鿿A-Za-z%]{1,6}$/.test(unit))throw new Error("请填写 1 至 6 个汉字、英文字母或 % 作为单位。");
    value+=unit;
  }
  return `${p.condition?p.condition+"，":""}${p.subject}的${p.attribute}为${value}。`;
}
function policyControls(p,esc){
  const phrase=p.relation==="取值";
  return `<div class="ask-value" hidden>
    <div><label>${esc(p.attribute)}
      <input type="text" name="policy_value" id="ask-value" required disabled autocomplete="off"
        ${phrase?'placeholder="填写明确的短语"':'inputmode="decimal" placeholder="填写数值"'}
        aria-describedby="ask-format"></label>
      ${phrase?"":p.unit?`<b>${esc(p.unit)}</b>`:`<label>单位
        <input type="text" id="ask-unit" name="policy_unit" required disabled autocomplete="off" placeholder="填写单位"></label>`}
    </div>
    <small id="ask-format">${phrase?"限 16 字以内的中英文短语，请写明确的取值。":"非负数，整数最多 9 位，小数最多 4 位。"}</small>
    <p>答复预览<output for="ask-value${!phrase && !p.unit?" ask-unit":""}" aria-live="polite"></output></p>
  </div>`;
}

function shareControls(){
  return `<div class="ask-sharing" hidden>
    <label><input type="checkbox" name="share_decision" disabled>
      <span>允许本项目同场景的其他需求引用
        <small>默认仅限同名需求和同一条款，引用仍需复核。</small></span></label>
    <label hidden><span>有效至 <small>选填 · 北京时间，含当日</small></span>
      <input type="date" name="valid_until" disabled min="${chinaDay()}" max="9999-12-31"></label>
  </div>`;
}
export function replyDialog(run,ui){
  if(!canAnswer(run,ui))return "";
  const {esc}=ui;
  const discovery=run.assistance.discovery;
  const policy=policyOf(discovery);
  const reviseOnly=needsRevision(discovery);
  const structured=policy && !reviseOnly;
  const topic=discovery?.key;
  const conflict=discovery?.status==="conflict";
  const hint=(run.assistance.can_share===true || conflict) && Object.hasOwn(answerHints,topic)?answerHints[topic]:"";
  const warning=reviseOnly?"冲突未解决，本轮不能续跑。请写明修订范围，另建需求版本并重新复核。":
    hint?"依据冲突时，请优先修订需求。仅可确认本版原文中已明确的数值，不能沿用冲突的旧答复。":
    "请核实冲突依据。只有已审规则确实适用时才能续跑，否则请选择修订。";
  return `<form class="ask-form" data-form="assistance" data-run="${esc(run.key)}">
    <header><div><h2 id="dialog-title">答复数字员工</h2><small>${esc(run.requirement)} · v${esc(run.version)} · ${pauseTitle(run.assistance)}</small></div>
      <button type="button" class="btn light" data-ask-close>取消</button></header>
    <div class="ask-scroll">${context(run.assistance,esc)}
      ${progressAtPause(run.assistance,esc)}
      ${conflict?`<p class="ask-conflict">${warning}</p>`:""}
      ${reviseOnly?'<input type="hidden" name="decision" value="revise">':`<fieldset><legend>处理方式</legend>
        <label><input type="radio" name="decision" value="confirm" required>
          <span><b>按已审规则续跑</b><small>${run.assistance.timing==="during"?"重新核对权限与回执，只继续未执行的用例。":"保留原任务和已完成步骤，重新校验权限后继续。"}</small></span></label>
        <label><input type="radio" name="decision" value="revise" required>
          <span><b>要求修订需求</b><small>停止本轮，另建需求版本并重新复核。</small></span></label>
      </fieldset>`}
      ${structured?policyControls(policy,esc):""}
      <label class="ask-note"${structured?" hidden":""}>${policy?"修订说明":"答复依据或修订说明"}
        ${hint?`<small>${hint}</small>`:""}
        <textarea name="answer" required maxlength="500" rows="3"${structured?" disabled":""} placeholder="${policy?"请说明需要修订的条件和范围。":"请写清适用条件和判断依据。需要改动规则时，请说明修订范围。"}"></textarea></label>
      ${!conflict && run.assistance.can_share===true?shareControls():""}
      <p class="ask-hint">答复不改变已审规则、执行权限或上线状态。</p>
    </div>
    <footer><p role="alert" hidden></p><button type="submit" class="btn primary">${reviseOnly?"要求修订需求":"提交答复"}</button></footer>
  </form>`;
}

// Scope retries to this open dialog, request and unchanged answer. No notes in browser storage.
export function replyBuilder(run){
  const key=run.key,assistance=run.assistance.id;
  let prior;
  return (decision,value,share=false,until="")=>{
    if(!["confirm","revise"].includes(decision))throw new Error("请选择处理方式。");
    if(decision==="confirm" && needsRevision(run.assistance.discovery))throw new Error("规则有冲突，请要求修订需求。");
    const answer=value.trim();
    if(!answer || answer.length>500)throw new Error("请填写 1 至 500 字答复。");
    if(typeof share!=="boolean" || (share && (decision!=="confirm" || run.assistance.can_share!==true || run.assistance.discovery?.status==="conflict")) ||
        (!share && until!==""))throw new Error("请重新核对答复的复用范围。");
    if(until!=="" && !validDay(until))throw new Error("请选择今天或更晚的日期，以北京时间为准。");
    if(!prior || prior.decision!==decision || prior.answer!==answer ||
        !!prior.share_decision!==share || (prior.valid_until??"")!==until){
      const message=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
      prior={run:key,assistance,message,decision,answer};
      if(share)prior.share_decision=true;
      if(until)prior.valid_until=until;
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
  const {decision,answer,policy_value:value,policy_unit:unit,share_decision:share,valid_until:until}=form.elements;
  const reply=()=>value && decision.value==="confirm"
    ?policyAnswer(run.assistance.discovery,value.value,unit?.value):answer.value;
  const cancel=event=>{
    const dirty=[answer,value,unit].some(input=>input?.value.trim());
    if(form.inert || dirty && !window.confirm("放弃尚未提交的答复？"))event.preventDefault();
  };
  panel.addEventListener("cancel",cancel);
  panel.addEventListener("close",()=>{panel.removeEventListener("cancel",cancel);form.remove()},{once:true});
  form.querySelector("[data-ask-close]").onclick=()=>{
    if(panel.dispatchEvent(new Event("cancel",{cancelable:true})))panel.close();
  };
  form.oninput=event=>{
    alert.hidden=true;
    if(value){
      const block=value.closest(".ask-value"),preview=block.querySelector("output");
      answer.closest("label").hidden=answer.disabled=decision.value!=="revise";
      block.hidden=value.disabled=decision.value!=="confirm";
      if(unit)unit.disabled=value.disabled;
      value.setCustomValidity("");
      preview.value="";
      if(!value.disabled && value.value && (!unit || unit.value)){
        try{preview.value=reply()}
        catch(error){
          value.setCustomValidity(error.message);
          preview.value=error.message;
        }
      }
      if(event.target.name==="decision")(value.disabled?answer:block).scrollIntoView({block:"nearest"});
    }
    if(!share)return;
    share.closest(".ask-sharing").hidden=share.disabled=decision.value!=="confirm";
    if(share.disabled)share.checked=false;
    until.closest("label").hidden=until.disabled=!share.checked;
    if(until.disabled)until.value="";
    else if(event.target===share)share.closest(".ask-sharing").scrollIntoView({block:"nearest"});
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    event.stopPropagation();
    if(form.inert)return;
    try{
      const values=build(decision.value,reply(),share?.checked,until?.value);
      alert.hidden=true;
      form.inert=true;
      await onSubmit(values);
    }catch(error){
      form.inert=false;
      alert.textContent=error instanceof TypeError?"尚未收到完整回执。请检查网络后重试相同答复，避免重复派发。":error.message;
      alert.hidden=false;
      if(value && !value.disabled)value.focus();
      else if(!answer.disabled && !answer.value.trim())answer.focus();
    }
  };
  panel.showModal();
  panel.scrollTop=0;
}
