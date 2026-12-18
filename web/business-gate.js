import {discoveryPanel,learningMetrics,needsAssistance} from "./assistance.js";
import {caseFacts,reviewAudit,springPlan,transactionSpec,transactionPlan,completeMatrix} from "./acceptance-review.js";

// A business verdict always belongs to one plan, one script and one commit group.
// Shared projections keep navigation, the workbench and the release form consistent.
const labels={pending:"待验收",failed:"验收失败",repairing:"自动返修",blocked:"已阻塞",passed:"业务通过",stale:"回执待核对"};
const roles={intake:"需求核对",product:"产品验收",engineering:"开发与联调",qa:"测试复验"};
const iconPaths={
  pending:"M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  passed:"M5 12l4 4L19 6",
  failed:"M7 7l10 10M17 7 7 17",
  repairing:"M3 11a9 9 0 1 1 3 8M3 4v7h7",
  blocked:"M12 7v6m0 4h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z"
};
const glyph=key=>`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true"
  stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2"><path d="${iconPaths[key]||iconPaths.blocked}"/></svg>`;
const list=items=>Array.isArray(items)?items:[];
const digest=value=>typeof value==="string" && /^[0-9a-f]{64}$/.test(value);

function boundTo(run,gate,last){
  const group=run.commit_group;
  if(gate.profile && gate.profile!==gate.plan?.profile)return false;
  if(!last || !group?.id || !group.commits?.length || gate.group!==group.id || last.group!==group.id ||
    last.stage!=="test" || typeof last.passed!=="boolean")return false;
  if(!["plan_sha256","script_sha256"].every(k=>digest(gate[k]) && gate[k]===last[k]) ||
    (gate.plan?.script_sha256 && gate.plan.script_sha256!==gate.script_sha256))return false;
  const commits=list(last.commits);
  if(commits.length!==group.commits.length || new Set(commits.map(c=>c?.repo)).size!==commits.length ||
    !commits.every((c,i)=>["repo","commit","base"].every(key=>c?.[key] && c[key]===group.commits[i]?.[key])))return false;
  const cases=list(gate.plan?.cases), results=list(last.results);
  return !!cases.length && results.length===cases.length && new Set(cases.map(c=>c.id)).size===cases.length &&
    cases.every((c,i)=>c.id && c.repo && results[i]?.id===c.id && results[i].repo===c.repo &&
      typeof results[i].passed==="boolean" && typeof results[i].detail==="string" && results[i].detail.trim());
}
function transactionResults(plan,last){
  if(!transactionPlan(plan))return true;
  const groups=[...new Set(plan.cases.map(c=>c.criterion))].map(id=>({id}));
  const requestByFault=new Map();
  const spring=springPlan(plan);
  const repos=new Set(last.commits.map(c=>c.repo));
  return completeMatrix(plan.cases,groups,plan) && groups.length===repos.size && plan.cases.every((c,i)=>{
    if(!repos.has(c.repo))return false;
    const e=last.results[i].evidence,timeout=c.fault.startsWith("timeout");
    const id=e?.operation_id;
    if(typeof id!=="string" || !/^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/.test(id))return false;
    if(requestByFault.has(c.fault) && requestByFault.get(c.fault)!==id)return false;
    requestByFault.set(c.fault,id);
    const restart=c.fault==="restart",requests=timeout||restart?1:spring && c.fault==="duplicate"?4:2;
    if(spring && (e.runtime!=="Spring Boot" || e.database!=="MySQL" || e.sandbox!=="MockWebServer" ||
      e.restarts!==(restart?1:0) || e.pending!==0 || e.intermediate_pending!==(timeout||restart?1:0)))return false;
    return e.requests===requests && e.acknowledged===1 &&
      e.local_count===1 && e.external_count===1 && e.control_passed===true &&
      e.local_total===c.expected && e.external_total===c.expected &&
      e.attempts===(timeout?2:1) && e.timed_out===timeout && e.rolled_back===(c.fault==="rollback") &&
      e.intermediate_local===(timeout||restart?1:0) && e.intermediate_external===(c.fault==="timeout_after"?1:0);
  }) && new Set(requestByFault.values()).size===Object.keys(transactionSpec(plan).boundaries).length;
}

const checkLabel=plan=>springPlan(plan)?"接口契约":"模板";
function sameTemplate(last){
  const {review,test}=last?.template??{};
  return [review,test].every(r=>r?.group===last.group && r.passed===true && digest(r.script_sha256)) &&
    review.script_sha256===test.script_sha256;
}

export function gateState(run){
  const gate=run?.business_gate;
  if(!gate || run.status==="scope_limited")return null;
  const history=list(gate.history);
  const last=history.at(-1);
  const bound=boundTo(run,gate,last);
  let status=Object.hasOwn(labels,gate.status)?gate.status:"blocked";
  if(gate.plan?.blocked)status="blocked";
  if(status==="passed" && (run.status!=="tracked_verified" || !bound || !last.passed || !last.results.every(r=>r.passed) || !sameTemplate(last) || !transactionResults(gate.plan,last)))
    status="stale";
  const current=bound && (status==="passed" || ["failed","repairing"].includes(status) && !last.passed)?last:null;
  const failures=list(current?.results).filter(r=>!r.passed).map(r=>r.id);
  return {status,label:labels[status],passed:status==="passed",plan:gate.plan,history,current,failures,
    reason:status==="stale"?"最新回执与当前提交、脚本或验收条款不一致，请按当前组重新验证。":gate.plan?.blocked||gate.reason};
}

export function holdsCompletion(run){
  return needsAssistance(run) || gateState(run)?.passed===false;
}

export function gateBadge(run){
  const state=gateState(run);
  if(!state || state.passed)return "";
  const level=state.status==="pending"?"info":"warning";
  return `<span class="badge ${level}">业务验收 · ${state.label}</span>`;
}

const testsLink=run=>"#delivery/"+encodeURIComponent(run.key)+"/section/tests";
const statusTag=s=>`<span class="bg-state">${glyph(s.status)}${s.label}</span>`;
export function gateSummary(run,{esc}){
  const state=gateState(run);
  if(!state)return "";
  const failed=state.failures.length?esc(state.failures.join("、"))+" 未通过":"";
  const progress=state.passed ? "已核对 "+state.current.results.length+" 项" : failed||"查看回执";
  return `<a class="bg-summary" href="${esc(testsLink(run))}" data-bg-status="${state.status}">
    ${statusTag(state)}<span>${progress} →</span></a>`;
}

function transactionEvidence(item,e,esc,plan){
  if(!e)return '<p class="bg-empty">收到对应提交组的事务回执后，将在此显示两侧记录。</p>';
  const n=value=>Number.isSafeInteger(value)?esc(value):"—";
  const mark=value=>value===true?"通过":value===false?"失败":"待核对";
  const account=(title,count,total)=>`<div><dt>${title}</dt><dd><b>${n(count)} 笔</b>合计 ${n(total)}</dd></div>`;
  const spring=springPlan(plan);
  const middle=item.fault==="restart"?"重启前":item.fault==="rollback"?"回滚后、重试前":
    item.fault==="duplicate"?"":"超时后、重试前";
  const timing=middle?`<p>${middle}　数据库 ${n(e.intermediate_local)} 笔 · 接口沙箱 ${n(e.intermediate_external)} 笔${spring?` · 待补发 ${n(e.intermediate_pending)} 笔`:""}</p>`:"";
  const restarted=item.fault==="restart"?`${esc(e.runtime||"服务")} 重启 ${n(e.restarts)} 次 · `:"";
  const replay=spring?`<p class="bg-recovery">${restarted}最终待补发 ${n(e.pending)} 笔</p>`:"";
  const trace=e.operation_id?`<p class="bg-request">请求编号 <code>${esc(e.operation_id)}</code></p>`:"";
  return `<dl class="bg-accounts">${account(spring?esc(e.database||"数据库"):"数据库",e.local_count,e.local_total)}
    ${account("接口沙箱",e.external_count,e.external_total)}</dl>
    ${timing}${replay}
    <p>服务请求 ${n(e.requests)} 次 · ${spring?esc(e.sandbox||"沙箱")+" ":"沙箱"}调用 ${n(e.attempts)} 次 · 已确认 ${n(e.acknowledged)} 笔 · 异键对照${mark(e.control_passed)}</p>${trace}`;
}

function scenarioFilter(plan,gate,key){
  if(!springPlan(plan))return "";
  const {boundaries}=transactionSpec(plan);
  const failed=gate?.failures.length;
  return `<label class="bg-filter">跨仓核对
    <select data-bg-filter="${key}">
      <option value="">全部场景</option>
      ${failed?`<option value="failed">仅看失败 · ${failed}</option>`:""}
      ${Object.entries(boundaries).map(([key,[title]])=>`<option value="${key}">${title}</option>`).join("")}
    </select></label>`;
}

export function filterScenarios(select){
  const mode=select.value;
  for(const group of select.closest(".bg-cases").querySelectorAll(".bg-group")){
    let count=0;
    for(const item of group.querySelectorAll(".bg-scenario")){
      item.hidden=mode==="failed"?item.dataset.result!=="failed":!!mode && item.dataset.fault!==mode;
      item.open=!item.hidden && !!mode;
      if(!item.hidden)count++;
    }
    group.hidden=count===0;
  }
}

function scenarioGroup(items,rev,receipt,esc,prefix,plan){
  const {boundaries,path}=transactionSpec(plan);
  const first=items[0];
  const rows=items.map(c=>{
    const result=receipt?.results.find(r=>r.id===c.id && r.repo===c.repo);
    const status=result?(result.passed?"passed":"failed"):"pending";
    const [title,tip]=Object.hasOwn(boundaries,c.fault)?boundaries[c.fault]:["待核对",""];
    return `<details class="bg-scenario" data-bg-case="${esc(c.id)}" data-result="${status}" data-fault="${esc(c.fault)}"
        data-release-evidence="${esc(prefix+"-"+c.id)}">
      <summary><span>${title}</span><span class="bg-result">${glyph(status)}${result?result.passed?"通过":"未通过":"待验证"}</span></summary>
      <div><p><b>${esc(c.id)}</b> · ${tip}</p>
        ${result?.detail?`<p class="bg-verdict">${esc(result.detail)}</p>`:""}
        ${transactionEvidence(c,result?.evidence,esc,plan)}</div></details>`;
  }).join("");
  const line=rev.source?.split(/\r?\n/)[first.line-1] || first.label;
  return `<article class="bg-group">
    <div><b>${esc(first.criterion)} · ${esc(first.effect)}</b><span>预期 1 笔 · 数值 ${esc(first.expected)}</span></div>
    <p>原文第 ${esc(first.line)} 行 · ${esc(line)}</p>
    ${springPlan(plan)?`<div class="bg-service"><strong>${esc(first.repo)} · ${esc(first.function)}()</strong><code>${path}</code></div>`:
      `<code>${esc(first.repo)}/${path} · ${esc(first.function)}</code>`}
    <div class="bg-scenarios${springPlan(plan)?" bg-spring":""}">${rows}</div></article>`;
}

function gateCase(item,revision,receipt,esc,id){
  const result=receipt?.results.find(r=>r.id===item.id && r.repo===item.repo);
  const status=result?(result.passed?"passed":"failed"):"pending";
  const line=Number.isSafeInteger(item.line)&&item.line>0?item.line:null;
  const source=line && revision.source?.split(/\r?\n/)[line-1];
  const note=result?.detail;
  const text=`<span class="bg-code">${esc(item.id)}</span><span class="bg-title">${esc(item.label)}</span>
    <span class="bg-repo">${esc(item.repo)}</span><span class="bg-result">${glyph(status)}${status==="pending"?"待验证":status==="passed"?"通过":"未通过"}</span>
    ${status==="failed" && note?`<span class="bg-diagnostic">${esc(note)}</span>`:""}`;
  const body=`${status!=="failed" && note?`<p>${esc(note)}</p>`:""}
    ${caseFacts(item,esc)}
    ${source?`<blockquote><b>原文 · 第 ${line} 行</b>${esc(source)}</blockquote>`:""}`;
  return `<details class="bg-case" data-release-evidence="${esc(id)}" data-bg-case="${esc(item.id)}" data-result="${status}">
    <summary>${text}</summary><div>${body.trim() || (result?"当前版本缺少原文定位。":"尚无本组验证记录")}</div></details>`;
}

function noteFor(state,role,run){
  if(!state)return "确认前逐条核对原文和仓库，交付时将按提交组执行验证。";
  if(state.passed && run.completion?.current)return "当前需求已有人工上线记录，可展开历次验证核对提交。";
  if(state.status==="repairing"){
    if(role==="engineering")return "本机 Qwen 正在按失败回执修复，提交后重新联调和测试。";
    if(role==="qa")return "已退回开发岗。修复后须对新提交组逐项复验。";
    return state.reason||"已退回开发岗。修复后须重跑仓库检查、联调和业务验收。";
  }
  if(state.reason && (state.status!=="pending" || !role))return state.reason;
  if(!state.passed && state.status!=="pending")return "验收未通过，暂停上线确认。请先处理阻塞项。";
  if(springPlan(state.plan)){
    if(role==="intake")return "对照原文检查每个微服务的业务动作和故障覆盖。";
    if(role==="product")return "按原文单位核对每项金额或数量，确认重试后没有重复或遗漏。";
    if(role==="engineering")return "检查并发请求的业务键和重启后的待发记录，改动后须重新联调。";
    if(role==="qa")return "核对重启前后和事务回滚时的两侧记录，复验后检查是否仍有待补发项。";
  }
  if(role==="intake")return "展开每项对照需求原文，重点检查数量、时间与重复请求的边界。";
  if(role==="product")return "核对判定标准与业务决策，变更规则后请创建新版本。";
  if(role==="engineering")return "按仓库查看执行结果，改动提交后需要联调和测试重新验证。";
  if(role==="qa")return "对照提交组逐项复验。仅模板检查成功不能确认上线。";
  return state.passed?"当前提交组满足业务验收标准。上线仍需人工确认。":checkLabel(state.plan)+"联调与业务验收均须通过。";
}

function historyPanel(gate,run,{esc,time}){
  if(!gate?.history.length)return "";
  const rounds=[...gate.history].reverse().map((r,i)=>{
    const title=r===gate.current?"当前组":"历史记录";
    const failures=list(r.results).filter(x=>x.passed===false);
    const template=checkLabel(gate.plan)+(sameTemplate(r)?"联调通过":"回执待核对");
    const commits=list(r.commits).map(c=>`<div><b>${esc(c.repo)}</b> <code>${esc(c.commit)}</code></div>`).join("");
    return `<li><div class="bg-prev"><strong>第 ${gate.history.length-i} 次 · ${title}</strong>
        <span>${esc(r.at?time(r.at):"")}</span></div><p>${template} · ${r===gate.current && r.passed?"业务通过":
          failures.length?"失败 "+esc(failures.map(x=>x.id).join("、")):r.passed?"历史验收记录":"未通过"}</p>
      ${failures.map(x=>{
        const item=gate.plan?.cases.find(c=>c.id===x.id && c.repo===x.repo);
        const diff=transactionPlan(gate.plan) && item ? transactionEvidence(item,x.evidence,esc,gate.plan):"";
        const text=`${esc(x.id)} · ${x.detail?.startsWith(x.repo+"/")?"":esc(x.repo)+" · "}${esc(x.detail)}`;
        return diff?`<details data-release-evidence="${esc(run.key+"-"+(r.digest||i)+"-"+x.id)}">
          <summary>${text}</summary>${diff}</details>`:`<p>${text}</p>`;
      }).join("")}
      <details data-release-evidence="${esc(run.key)}-receipt-${esc(r.digest||i)}"><summary>核对提交与脚本 · ${esc(String(r.group??"").slice(0,14))}</summary>
        <div>提交组 <code>${esc(r.group)}</code></div>${commits}
        ${sameTemplate(r)?`<div>${checkLabel(gate.plan)}脚本 <code>${esc(r.template.test.script_sha256)}</code></div>`:""}
        <div>验收计划 <code>${esc(r.plan_sha256)}</code></div><div>业务脚本 <code>${esc(r.script_sha256)}</code></div>
        ${r.digest?`<div>回执指纹 <code>${esc(r.digest)}</code></div>`:""}
      </details></li>`;
  }).join("");
  return `<details class="bg-history" data-release-evidence="${esc(run.key)}-business-history">
    <summary>历次验证 · ${gate.history.length} 次</summary><ol>${rounds}</ol></details>`;
}

export function gatePanel({req,rev,run,read=false,role,page},ui){
  const {esc}=ui;
  const visible=read && run && run.requirement===req.id && run.version===rev.number && run.status!=="scope_limited";
  const gate=visible?gateState(run):null;
  const plan=gate?.plan??rev.business_plan;
  if(!plan || transactionPlan(plan) && run && !visible)return "";
  const cases=list(plan.cases);
  const review=rev.acceptance_review;
  const showDiscovery=visible && review?.status==="approved" && review.requirement===req.id &&
    review.version===rev.number && review.token && review.token===gate?.plan?.review_sha256;
  const status=gate?.status??(plan.blocked?"blocked":"pending");
  const tag=gate??{status,label:plan.blocked?"需补充":run?"计划":"待执行"};
  const reason=plan.blocked;
  const count=list(gate?.current?.results).filter(r=>r.passed).length;
  const detail=gate?.current?`${count} / ${cases.length} 项通过`:`${cases.length} ${transactionPlan(plan)?"条用例":"项标准"}`;
  const old=run?.status==="superseded" || rev.status==="confirmed" && req.active!==rev.number;
  const note=old?"当前为历史版本，仅供追溯。":reason||noteFor(gate,role,run);
  const nav=gate?`<div class="bg-links">
    ${page==="delivery"?"":`<a href="${esc(testsLink(run))}">交付验证 →</a>`}
    ${!old&&gate.status==="repairing"?`<a href="#delivery/${encodeURIComponent(run.key)}/section/workflow">跟进返修 →</a>`:""}
    ${!old&&gate.passed&&run.completion?.confirmation?`<a href="#delivery/${encodeURIComponent(run.key)}/section/overview">核对上线 →</a>`:""}
    </div>`:"";
  const scope=roles[role]??"业务验收";
  const hint=gate?.current && sameTemplate(gate.current)?checkLabel(plan)+"联调通过":"";
  const tx=transactionPlan(plan);
  const guide=springPlan(plan)?"Spring Boot 事务验收 · 每仓独立运行。展开场景核对 MySQL 与接口沙箱记录，数值单位同原文。各仓同一故障共用请求编号。":
    "Java 事务验收 · 展开场景，核对数据库与接口沙箱的笔数和合计值。各仓的同类故障共用请求编号，数值单位同原文。";
  const body=tx?`<div class="bg-lead"><p class="bg-guide">${guide}</p>${scenarioFilter(plan,gate,esc(req.id+"-"+rev.number))}</div>`+
    [...new Set(cases.map(c=>c.criterion))].map(id=>scenarioGroup(cases.filter(c=>c.criterion===id),rev,gate?.current,esc,
      `ac-${req.id}-${rev.number}`,plan)).join(""):
    cases.map(c=>gateCase(c,rev,gate?.current,esc,`ac-${req.id}-${rev.number}-${c.id}`)).join("");
  return `<section class="bg-panel" data-bg-status="${status}" aria-label="业务验收门禁">
    <header><div><h3>${scope}${role?" · 业务验收":""}</h3>${statusTag(tag)}</div>${nav}</header>
    <div class="bg-info"><span>需求 v${rev.number}</span>${hint?`<span>${hint}</span>`:""}<b>${detail}</b>
    ${gate?.current?`<code>${esc(gate.current.group.slice(0,14))}</code>`:""}</div>
    <p class="bg-note">${esc(note)}</p>
    ${showDiscovery?learningMetrics(run)+discoveryPanel(review,esc,true):""}
    ${cases.length?`<div class="bg-cases">${body}</div>`:""}
    ${visible && (tx || plan.profile==="reviewed-examples/v1")?reviewAudit(rev.acceptance_review,ui):""}
    ${historyPanel(gate,run,ui)}
  </section>`;
}

export function businessFailure(run,failure,{esc}){
  const row=gateState(run)?.history.find(r=>r.group===failure.group && r.passed===false &&
    digest(r.digest) && r.digest===failure.receipt_sha256 && r.script_sha256===failure.script_sha256);
  if(!row)return "<p>缺少匹配的业务回执，请在测试页重新核对。</p>";
  return `<p>已交回本机 Qwen · <a href="${esc(testsLink(run))}">查看验收标准与完整回执 →</a></p>
    <ul class="bg-repairs">${list(row.results).filter(item=>item.passed===false).map(item=>
      `<li><strong>${esc(item.id)} · ${esc(item.repo)}</strong>${esc(item.detail)}</li>`).join("")}</ul>`;
}
