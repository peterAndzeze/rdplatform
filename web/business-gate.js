import {caseFacts,reviewAudit} from "./acceptance-review.js";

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
  if(status==="passed" && (run.status!=="tracked_verified" || !bound || !last.passed || !last.results.every(r=>r.passed) || !sameTemplate(last)))
    status="stale";
  const current=bound && (status==="passed" || ["failed","repairing"].includes(status) && !last.passed)?last:null;
  const failures=list(current?.results).filter(r=>!r.passed).map(r=>r.id);
  return {status,label:labels[status],passed:status==="passed",plan:gate.plan,history,current,failures,
    reason:status==="stale"?"最新回执与当前提交、脚本或验收条款不一致，请按当前组重新验证。":gate.plan?.blocked||gate.reason};
}

export function holdsCompletion(run){
  return gateState(run)?.passed===false;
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
  if(role==="intake")return "展开每项对照需求原文，重点检查数量、时间与重复请求的边界。";
  if(role==="product")return "核对判定标准与业务决策，变更规则后请创建新版本。";
  if(role==="engineering")return "按仓库查看执行结果，改动提交后需要联调和测试重新验证。";
  if(role==="qa")return "对照提交组逐项复验。仅模板检查成功不能确认上线。";
  return state.passed?"当前提交组满足业务验收标准。上线仍需人工确认。":"模板联调与业务验收均须通过。";
}

function historyPanel(gate,run,{esc,time}){
  if(!gate?.history.length)return "";
  const rounds=[...gate.history].reverse().map((r,i)=>{
    const title=r===gate.current?"当前组":"历史记录";
    const failures=list(r.results).filter(x=>x.passed===false);
    const template=sameTemplate(r)?"模板联调通过":"模板回执待核对";
    const commits=list(r.commits).map(c=>`<div><b>${esc(c.repo)}</b> <code>${esc(c.commit)}</code></div>`).join("");
    return `<li><div class="bg-prev"><strong>第 ${gate.history.length-i} 次 · ${title}</strong>
        <span>${esc(r.at?time(r.at):"")}</span></div><p>${template} · ${r===gate.current && r.passed?"业务通过":
          failures.length?"失败 "+esc(failures.map(x=>x.id).join("、")):r.passed?"历史验收记录":"未通过"}</p>
      ${failures.map(x=>`<p>${esc(x.id)} · ${x.detail?.startsWith(x.repo+"/")?"":esc(x.repo)+" · "}${esc(x.detail)}</p>`).join("")}
      <details data-release-evidence="${esc(run.key)}-receipt-${esc(r.digest||i)}"><summary>核对提交与脚本 · ${esc(String(r.group??"").slice(0,14))}</summary>
        <div>提交组 <code>${esc(r.group)}</code></div>${commits}
        ${sameTemplate(r)?`<div>模板脚本 <code>${esc(r.template.test.script_sha256)}</code></div>`:""}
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
  if(!plan)return "";
  const cases=list(plan.cases);
  const status=gate?.status??(plan.blocked?"blocked":"pending");
  const tag=gate??{status,label:plan.blocked?"需补充":run?"计划":"待执行"};
  const reason=plan.blocked;
  const count=list(gate?.current?.results).filter(r=>r.passed).length;
  const detail=gate?.current?`${count} / ${cases.length} 项通过`:`${cases.length} 项标准`;
  const old=run?.status==="superseded" || rev.status==="confirmed" && req.active!==rev.number;
  const note=old?"当前为历史版本，仅供追溯。":reason||noteFor(gate,role,run);
  const nav=gate?`<div class="bg-links">
    ${page==="delivery"?"":`<a href="${esc(testsLink(run))}">交付验证 →</a>`}
    ${!old&&gate.status==="repairing"?`<a href="#delivery/${encodeURIComponent(run.key)}/section/workflow">跟进返修 →</a>`:""}
    ${!old&&gate.passed&&run.completion?.confirmation?`<a href="#delivery/${encodeURIComponent(run.key)}/section/overview">核对上线 →</a>`:""}
    </div>`:"";
  const scope=roles[role]??"业务验收";
  const hint=gate?.current && sameTemplate(gate.current)?"模板联调通过":"";
  return `<section class="bg-panel" data-bg-status="${status}" aria-label="业务验收门禁">
    <header><div><h3>${scope}${role?" · 业务验收":""}</h3>${statusTag(tag)}</div>${nav}</header>
    <div class="bg-info"><span>需求 v${rev.number}</span>${hint?`<span>${hint}</span>`:""}<b>${detail}</b>
    ${gate?.current?`<code>${esc(gate.current.group.slice(0,14))}</code>`:""}</div>
    <p class="bg-note">${esc(note)}</p>
    ${cases.length?`<div class="bg-cases">${cases.map(c=>gateCase(c,rev,gate?.current,esc,`ac-${req.id}-${rev.number}-${c.id}`)).join("")}</div>`:""}
    ${visible && plan.profile==="reviewed-examples/v1"?reviewAudit(rev.acceptance_review,ui):""}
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
