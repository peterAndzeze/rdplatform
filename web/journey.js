import {repositoryWritePermission,runPermission} from "./access.js";
import {reviewStep} from "./acceptance-review.js";
import {canAnswer,needsAssistance,pauseStep,requestState} from "./assistance.js";
import {gateState} from "./business-gate.js";
import {teamRoute} from "./teams.js";

// Resolve the selection against the current actor's projection on every render.
// Never fall back to a different revision, product or visible run.
function selection(data, {requirement, version, run:key}) {
  if (!Number.isSafeInteger(version) || version < 1 || !Object.hasOwn(data.requirements, requirement)) return;
  const req = data.requirements[requirement];
  const rev = req.revisions.find(v=>v.number === version);
  if (req.id !== requirement || !rev || !Object.hasOwn(data.projects, req.project)) return;
  const project = data.projects[req.project];
  if (project.id !== req.project) return;
  const runs = data.runs ?? {};
  const matches = r=>r.requirement === req.id && r.version === version;
  const run = key == null ? Object.values(runs).find(matches) : runs[key];
  if (key != null && (!Object.hasOwn(runs,key) || run.key !== key || !matches(run))) return;
  if (run && (runs[run.key] !== run || (run.kind === "tracked") === !!req.sample)) return;
  const full = project.delivery_repositories_accessible === true;
  const team = full && data.product_teams?.find(t=>t.projects.includes(project.id));
  const review = team && team.reviews?.find(r=>matches(r) && ["intake","product","engineering","qa"].includes(r.role));
  const source = data.document_links?.[req.id+"/"+version];
  const history = run?.status === "superseded" || (rev.status === "confirmed" && req.active !== version);
  const read = run && run.status !== "scope_limited" && runPermission(data,run,"test","read");
  const edit = full && !history && ["owner","editor"].includes(data.actor.role);
  return {req,rev,full,run,team,review,source,history,read,edit,owner:data.actor.role==="owner"};
}

const encode = encodeURIComponent;
const step = (name,label,status,path,tone="idle")=>({name,label,status,path,tone});
const jump = (title,path)=>({title,path});
const focus = (title,control)=>({title,control});

function beforeRun(data, context, selected, steps) {
  const {req,rev,source,edit,history,review,full} = selected;
  const first = steps[0];
  const here = context.page === "requirements";
  const back = title=>!here && jump(title,first.path);
  if (history || !full) return back("查看原文");
  if (rev.status === "draft") {
    if (source?.requires_review && source.document) {
      first.status = "重新评审";
      first.tone = "attention";
      return jump("查看原稿","#documents/"+encode(source.document));
    }
    const check = !req.sample && Array.isArray(source?.facts) && (!source.check || source.check_stale);
    if (check) first.status = "待核对";
    if (!edit) return back("查看需求");
    if (!here) return back(check ? "去核对" : "查看草稿");
    return check ? focus("核对规则","review") : focus("查看确认项","confirm");
  }
  const acceptance=reviewStep(req,rev);
  if(acceptance){
    const test=steps.find(s=>s.name==="test");
    test.status=acceptance.label;
    test.tone="attention";
    test.path=first.path;
    return here ? focus(acceptance.action,"acceptance") : back("查看用例");
  }
  if (review && context.page !== "teams") return jump("查看复核",steps[1].path);
  if (!here) return back("回到需求");
  if (!req.sample) {
    const approval = data.workbench?.items?.some(item=>item.project === req.project &&
      item.id === "design-approval:"+req.id+":"+rev.number);
    return focus(approval ? "查看待审设计" : "核对设计","design");
  }
  if (edit && (rev.number === 1 || rev.number === 2 && data.case_catalog) &&
      repositoryWritePermission(data,req.project,["store-order","stock-service"])) return focus("准备交付","start");
}

function caseSteps(data, selected, scenario, steps) {
  const {run,read,history} = selected;
  const path = encode(run.key);
  const delivery = "#delivery/"+path+scenario;
  const plan = run.version === 2 && data.case_catalog?.tasks?.find(task=>!task.repo);
  const tested = read && run.tests?.length && run.tests.every(test=>test.passed);
  const failed = read && run.tests?.some(test=>test.passed === false);
  const done = run.tasks.length && run.tasks.every(task=>task.change);
  const paused = run.status === "paused";
  steps.push(step("development","研发执行",paused ? "等待接棒" : done ? "已提交" : "仓库任务",
    delivery,paused ? "attention" : done ? "done" : "now"));
  if (!read) return;
  const tests = plan ? "#task/"+path+"/"+encode(plan.id)+scenario : delivery;
  const release = "#release/"+path+scenario;
  const released = run.status === "released";
  const partial = run.status === "partial";
  steps.push(step("test","联调测试",tested ? "联调通过" : failed ? "未通过" : "待验证",
    tests,tested ? "done" : failed ? "attention" : done && !paused ? "now" : "idle"));
  steps.push(step("online","发布演练",released ? "已验证" : partial ? "待恢复" : "待验证",
    release,released ? "done" : partial ? "attention" : tested ? "now" : "idle"));
  if (history) return;
  if (paused) return jump("查看接棒",delivery);
  if (tested) return jump(released ? "演练结果" : "查看演练",release);
  return done ? jump("联调详情",tests) : jump("跨仓任务",delivery);
}

const progress = {
  developing:"AI 开发中", publishing:"登记候选", waiting_employee:"待接单",
  waiting_executor:"等待执行", waiting_evidence:"待提交", waiting_ci:"等待 CI",
  integrating:"联调中", testing:"测试中", waiting_retry:"等待重试",
};

// A matching group label alone does not bind a receipt to the current inputs.
function detachedReceipt(run) {
  const group=run.commit_group;
  if(!group)return false;
  const script=(run.workflow?.development?.integration ?? run.integration)?.sha256;
  return [run.integration_review,run.integration_validation].some(receipt=>{
    if(!receipt)return false;
    const expected=group.commits, actual=receipt.commits;
    return !script || receipt.script_sha256!==script || receipt.group!==group.id ||
      !Array.isArray(expected) || !expected.length || !Array.isArray(actual) || actual.length!==expected.length ||
      expected.some((r,i)=>!r.repo || !r.commit || !r.base ||
        ["repo","base","commit"].some(k=>r[k]!==actual[i]?.[k]));
  });
}

function trackedSteps(selected, steps) {
  const {run,read,history} = selected;
  const path = "#delivery/"+encode(run.key)+"/section/";
  const overview = path+"overview";
  const workflow = path+"workflow";
  const submitted = run.tasks.filter(t=>t.change?.commit).length;
  const done = submitted > 0 && submitted === run.tasks.length;
  const count = submitted+"/"+run.tasks.length+" 仓";
  const dev = step("development","研发执行",done ? "已提交" : count,read ? workflow : overview,done ? "done" : "now");
  steps.push(dev);
  if (!read) return jump("仓库提交",overview);

  const flow = run.workflow;
  const stage = flow?.stages.find(s=>s.status !== "completed");
  const blocked = flow?.status === "blocked";
  const evidence = run.release_evidence;
  const gate=gateState(run);
  const receipt = path+(evidence && !gate ? "acceptance" : "tests");
  const test = step("test","联调测试","待验证",receipt,done ? "now" : "idle");
  const online = step("online","上线确认","待上线",overview);
  steps.push(test,online);
  const {current,confirmation,cross_retest_blocked,history:receipts} = run.completion ?? {};
  const sameGroup = id=>id && (!run.commit_group || run.commit_group.id === id);
  const released = current?.version === run.version && current.revision === (run.code_revision ?? 0)
    && sameGroup(current.group?.id);
  const canConfirm = confirmation?.run === run.key && confirmation.version === run.version && sameGroup(confirmation.group);
  const checked = run.status === "tracked_verified" && (!evidence ||
    (evidence.passed === true && evidence.group && evidence.group === run.commit_group?.id));
  if (released && (!gate || gate.passed)) {
    online.status = "已上线";
    online.tone = "done";
  }
  if (history) {
    online.status = receipts?.length ? "上线记录" : "历史版本";
    return;
  }
  if (needsAssistance(run)) {
    const status=requestState(run);
    const paused=steps.find(s=>s.name===pauseStep(run.assistance))??dev;
    paused.status={waiting:"待答复",answered:"待续跑",revision_required:"需修订",stale:"求助已失效"}[status];
    paused.tone=status==="answered"?"now":"attention";
    if(paused===test || paused===dev)paused.path=workflow;
    for(const step of [dev,test])if(step!==paused && step.tone==="now")step.tone="idle";
    online.status="未放行";
    online.tone="idle";
    return jump(canAnswer(run,{isOwner:()=>selected.owner})?"答复求助":"查看求助",workflow);
  }
  if (detachedReceipt(run) || evidence?.group && evidence.group!==run.commit_group?.id) {
    test.tone="attention";
    test.status="回执待核对";
    return jump("核对回执",receipt);
  }
  if (["failed","reviewed"].includes(run.quality_gate?.status)) {
    test.tone = "attention";
    test.status = "门禁未过";
    return jump("查看门禁",path+"approval");
  }
  if (gate && !gate.passed) {
    test.status=gate.label;
    online.status="未放行";
    if(gate.status!=="pending"){
      test.tone="attention";
      if(gate.status==="repairing"){
        dev.status="自动返修";
        dev.tone="now";
      }
      return jump(gate.status==="repairing"?"查看返修":"核对业务验收",receipt);
    }
    if(checked || canConfirm || released)return jump("核对业务验收",receipt);
  }
  if (cross_retest_blocked || evidence?.passed === false || run.status === "tracked_failed") {
    test.tone = "attention";
    test.status = cross_retest_blocked ? "复验失败" : "未通过";
  }
  if (blocked || flow?.status === "active") {
    const running = ["review","test"].includes(stage?.id) ? test : dev;
    running.status = blocked ? "已阻塞" : progress[stage?.status] ?? "执行中";
    running.tone = blocked || stage?.recovery?.state === "attention" ? "attention" : "now";
    if (stage?.status === "waiting_evidence") return jump("查看提交",overview);
    return jump(blocked ? "查看阻塞" : "跟进执行",workflow);
  }
  if (test.tone === "attention") return jump("查看失败",receipt);
  if (checked) {
    test.status = evidence ? "联调通过" : "测试通过";
    test.tone = "done";
  }
  // Only the server's current manual receipt can establish an online version.
  if (released) return jump("上线记录",overview);
  if (canConfirm) {
    online.status = "待确认";
    online.hint = "待确认上线";
    online.tone = "now";
    return jump("核对上线",overview);
  }
  if (checked) return jump("查看验收",receipt);
  return done ? jump("核对测试",receipt) : jump("岗位接力",workflow);
}

function selectedStep(context, steps) {
  if (context.page === "requirements") return "requirement";
  if (context.page === "teams") return "team";
  if (context.page === "release") return "online";
  if (context.page === "task" && context.hash && steps.some(s=>s.name === "test" && s.path === context.hash)) return "test";
  if (["acceptance","tests","approval","release"].includes(context.section)) return "test";
  if (context.section === "overview" && steps.some(s=>s.name === "online" && s.tone !== "idle")) return "online";
  return "development";
}

const icons = {
  done:"m5 12 4 4 10-10",
  attention:"M12 6v7m0 4v1",
  arrow:"M5 12h14m-6-6 6 6-6 6",
};
const icon = name=>`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[name]}"/></svg>`;

export function journeyState(data, context) {
  const selected = selection(data,context);
  if (!selected) return;
  const {req,rev,run,team,review,history} = selected;
  const draft = rev.status === "draft";
  const scenario = req.sample && rev.number === 2 && context.scenario &&
    data.case_catalog?.scenarios?.some(s=>s.id === context.scenario) ? "/"+encode(context.scenario) : "";
  const path = "#requirements/"+encode(req.id)+"/"+rev.number+(scenario ? "/scenarios"+scenario : "");
  const steps = [step("requirement","需求原文",history ? "历史版本" : draft ? "待确认" : "已确认",
    path,draft ? "now" : "done")];
  if (team) steps.push(step("team","岗位产出",review ? "待复核" : "团队协作",
    "#"+teamRoute(team.id,req.id,rev.number,review?.role),review ? "attention" : "idle"));
  let next;
  if (run) {
    next = req.sample ? caseSteps(data,selected,scenario,steps) : trackedSteps(selected,steps);
    if (review && !history && !needsAssistance(run) && context.page !== "teams" && !steps.slice(2).some(s=>s.tone === "attention"))
      next = jump("查看复核",steps[1].path);
  } else {
    steps.push(step("development","研发执行","未启动"),step("test","联调测试","待交付"),
      step("online",req.sample ? "发布演练" : "上线确认","待交付"));
    next = beforeRun(data,context,selected,steps);
  }
  return {req, rev, steps, next, history, read:selected.read};
}

export function renderJourney(data, context, {esc}) {
  const state=journeyState(data,context);
  if (!state) return "";
  const {req,rev,steps,next}=state;
  const active = selectedStep(context,steps);
  const button = next && (!next.path || next.path !== context.hash) ?
    `<${next.path ? 'a href="'+esc(next.path)+'"' : 'button type="button" data-journey-go="'+next.control+'"'} class="jr-next">${next.title}${icon("arrow")}</${next.path ? "a" : "button"}>` : "";
  return `<nav class="jr-flow" aria-label="${esc(req.id)} v${rev.number} 研发流程">
    <ol>${steps.map(({label,status,path,tone,name,hint},i)=>{
      const tag = path ? "a" : "span";
      const current = active === name ? ' aria-current="location"' : "";
      return `<li><${tag} class="jr-stage jr-${tone}"${path ? ' href="'+esc(path)+'"' : ''}${current}>
        <span class="jr-dot" aria-hidden="true">${icons[tone] ? icon(tone) : i+1}</span>
        <span class="jr-copy"><strong>${label}</strong><small${hint ? ' title="'+hint+'"' : ''}>${status}</small></span></${tag}></li>`;
    }).join("")}</ol>${button}</nav>`;
}

export function bindJourney(root) {
  const nav = root.querySelector(".jr-flow");
  if (!nav) return;
  // Reuse only links produced by the authorized revision. An unrelated page
  // gets a new shell with ordinary section links, with no retained identifiers.
  for (const id of ["requirements","delivery"]) {
    const side=root.querySelector('.sidebar a[data-view="'+id+'"]:not(.active)');
    const target=nav.querySelector('a.jr-stage[href^="#'+id+'/"]');
    if(side && target) side.hash=target.hash.split("/section/")[0];
  }
  nav.addEventListener("click", event=>{
    const button = event.target.closest("[data-journey-go]");
    const controls = {confirm:"confirm",start:"start_delivery",design:"preview_requirement_design",review:"ui:review_document_suggestions"};
    if (button) {
      const key = button.dataset.journeyGo;
      const target = key==="acceptance" ? root.querySelector("[data-acceptance-plan]") :
        root.querySelector('.content [data-action="'+controls[key]+'"]');
      if (!target) return;
      target.focus({preventScroll:true});
      if (key === "design" || key === "review") target.click();
      else target.scrollIntoView({block:"center"});
      return;
    }
    const link = event.target.closest("a");
    if (link && link.hash === window.location.hash && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      const section = document.getElementById(link.hash.slice(1));
      section?.focus({preventScroll:true});
      section?.scrollIntoView({block:"start"});
    }
  });
}
