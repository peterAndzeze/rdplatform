
import test from "node:test";
import assert from "node:assert/strict";
import {teamContext} from "../web/teams.js";
import {deliveryGroup} from "../web/decision-graph.js";
import {repairCards,repairCommand,collectionSheet} from "../web/project-repair.js";

const ui={time:t=>String(t),esc:x=>String(x??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;")};
const invite="invite_project_repair",accept="accept_project_repair",verify="verify_project_repair",cancel="cancel_project_repair";
const roles=["intake","product","engineering","qa"].map(id=>({id,name:id}));
const sha=c=>c.repeat(40);
const group=c=>"CG-"+c.repeat(64);
const side=(project,version,criteria,commits,tag)=>({project,requirement:"R"+project,version,run:"run"+project,
  status:"verified",criteria,commits,group:group(tag)});
const receipt=(ok=true)=>({passed:ok,digest:(ok?"e":"d").repeat(64),collected:123456,
  results:[{id:"deadline",source_ac:"AC-04",target_ac:"AC-21",inputs:[8],actual:[0,ok?0:1],expected:[0,0],passed:ok}]});
function fixture(status="ready",which="source"){
  const source=side("A",3,["AC-04"],[{repo:"orders",base:sha("a"),commit:sha("c")},
    {repo:"stock",base:sha("b"),commit:sha("d")}],"1");
  const target=side("B",2,["AC-21"],[{repo:"reminders",base:sha("e"),commit:sha("f")}],"2");
  const request=row=>({id:row.requirement,title:row.project==="A"?"订单退款时限":"截止提醒",active:row.version,
    project:row.project,revisions:[{number:row.version}]});
  const job=row=>({key:row.run,requirement:row.requirement,version:row.version,status:"tracked_verified",
    tasks:row.commits.map(c=>({...c,change:{...c}})),
    commit_group:row===source?{id:row.group,commits:structuredClone(row.commits)}:null,
    validation:row.commits.map(c=>({...c,passed:true,returncode:0})),workflow:{status:"completed"}});
  const ws={workspace:"lab",team_roles:roles,product_teams:[{id:"line",projects:["A","B"]}],
    requirements:{RA:request(source),RB:request(target)},projects:{A:{id:"A",name:"订单"},B:{id:"B",name:"门店提醒"}},
    runs:{runA:job(source),runB:job(target)}};
  const material=({project,run,group,criteria,commits})=>({project,run,group,criteria,
    commits:Object.fromEntries(commits.map(c=>[c.repo,c.commit]))});
  const challenge={workspace:"lab",collector:"1".repeat(32),attempt:status==="failed"?2:1,nonce:"9".repeat(64),scope:"8".repeat(64),
    source:material(source),target:material(target)};
  const row={status,id:"private-row",token:"private-token",topic:"退款时限",before:"14天",value:"7天",source,target,
    actions:[invite,accept,verify,cancel],side:which,challenge,receipts:status==="failed"?[receipt(false)]:status==="passed"?[receipt()]:[]};
  if(["available","invited","active"].includes(status)){
    for(const item of [source,target]){
      item.group=""; item.commits=[]; item.status="ready"; ws.runs[item.run].workflow=null;
    }
  }
  const own=row[which];
  const view={product:"line",project:own.project,requirement:own.requirement,version:own.version,latest:true,editable:true,
    stages:roles.map(({id})=>({role:id,status:"shared"})),repairs:[row]};
  const ctx=()=>teamContext(ws,["teams","line",view.requirement,String(view.version),"qa"]);
  return {row,view,ws,ctx,render:()=>repairCards(view,ctx(),ui),command:verb=>repairCommand(view,ctx(),0,verb),
    copy:()=>collectionSheet(view,ctx(),0)};
}

test("发起、目标确认、取消和分项目执行严格按当前侧授权，不拼入其他项目身份",()=>{
  const start=fixture("available"),incoming=fixture("invited","target"),waiting=fixture("invited"),active=fixture("active");
  assert.deepEqual(start.command(invite),{id:"private-row",token:"private-token",requirement:"RA",version:3});
  assert.match(start.render(),/发起协同/);
  assert.equal(start.command(accept),undefined);
  assert.equal(waiting.command(accept),undefined);
  assert.ok(waiting.command(cancel));
  assert.deepEqual(incoming.command(accept),{id:"private-row",token:"private-token",requirement:"RB",version:2});
  assert.doesNotMatch(incoming.render(),/section\/workflow|private-token|private-row/);
  for(const path of ["runA","runB"])assert.ok(active.render().includes("#delivery/"+path+"/section/workflow"));
  assert.equal(active.command("start_workflow"),undefined);
  assert.equal(active.command("toString"),undefined);
  start.row.actions=[];
  assert.equal(start.command(invite),undefined);
  start.row.actions=[invite];
  start.view.editable=false;
  assert.equal(start.command(invite),undefined);
});

test("目标负责人无来源读取权限仍能独立授权，卡片不得透露来源名称、规则或提交",()=>{
  const f=fixture("invited","target");
  f.row.source=null;
  f.row.blocked="来源项目机密";
  delete f.ws.projects.A;
  assert.ok(f.command(accept));
  assert.match(f.render(),/确认目标项目参与/);
  assert.doesNotMatch(f.render(),/订单|来源项目机密|14天|AC-04|runA|private-/);
  assert.equal(f.copy(),undefined);
  f.row.target.requirement="unknown";
  assert.equal(f.render(),"");
});

test("旧视图、其他产品或撤权后的项目不能显示，失效协同不能采集、执行、确认",()=>{
  for(const change of [f=>delete f.ws.projects.A,f=>delete f.ws.requirements.RA,
    f=>f.ws.projects.A.delivery_repositories_accessible=false,f=>f.ws.runs.runA.status="scope_limited",
    f=>f.view.product="other",f=>f.view.latest=false,f=>f.view.stages[0].status="restricted"]){
    const f=fixture("ready","target");
    change(f);
    assert.equal(f.render(),"");
    assert.equal(f.command(verify),undefined);
    assert.equal(f.copy(),undefined);
  }
  const stale=fixture("stale");
  assert.doesNotMatch(stale.render(),/核验组合回执|复制采集单|section\/workflow/);
  for(const verb of [verify,accept,invite,cancel])assert.equal(stale.command(verb),undefined);
});

test("单仓组绑定已登记的任务与检查，旧提交、错误仓库或缺失检查均不能通过",()=>{
  for(const change of [r=>r.tasks[0].change.commit=sha("0"),r=>r.tasks[0].change.repo="orders",
    r=>r.validation[0].passed=false,r=>r.validation=[],r=>r.completion={current:{group:{id:group("8")}}}]){
    const {row,ws,render}=fixture("passed");
    assert.equal(deliveryGroup(ws.runs.runB,row.target.group).id,row.target.group);
    assert.match(render(),/组合通过/);
    change(ws.runs.runB);
    assert.doesNotMatch(render(),/组合通过/);
  }
});

test("采集单只复制核对过的字段，私钥、签名、令牌和未知字段均不入 DOM 或剪贴板",()=>{
  const f=fixture("failed");
  const expected=structuredClone(f.row.challenge);
  f.row.challenge.secret="sensitive";
  f.row.challenge.source.key="sensitive";
  f.row.challenge.target.commits.unrelated="sensitive";
  assert.deepEqual(JSON.parse(f.copy()),expected);
  const html=f.render();
  assert.match(html,/复制采集单/);
  assert.match(html,/AC-04 → AC-21/);
  assert.match(html,/实际 0、1/);
  assert.doesNotMatch(html,/sensitive|private-|9999999999/);
  for(const change of [r=>r.challenge=null,r=>r.actions=[],r=>r.challenge.workspace="other",
    r=>r.challenge.target.run="old",r=>r.challenge.source.group="invalid",
    r=>r.challenge.source.criteria=["AC-02"],r=>r.challenge.attempt=1,r=>r.challenge.collector="sensitive",
    r=>r.challenge.target.commits.reminders=sha("8")]){
    const other=fixture("failed");
    change(other.row);
    assert.equal(other.copy(),undefined);
  }
});

test("组合通过必须与两组 Git 提交、两边的 AC 及最近一份实测结果一致",()=>{
  for(const edit of [f=>f.row.receipts=[],f=>f.row.receipts.push(receipt(false)),f=>f.row.receipts[0].digest="",
    f=>f.row.receipts[0].results[0].actual=[0,1],f=>f.row.receipts[0].results[0].target_ac="AC-22",
    f=>f.row.target.commits[0].base=sha("4"),f=>f.row.source.commits[0].repo="foreign",
    f=>f.row.target.status="review",f=>f.row.source.criteria=[]]){
    const f=fixture("passed");
    edit(f);
    assert.doesNotMatch(f.render(),/组合通过/);
  }
  const f=fixture("passed");
  f.row.receipts.unshift(receipt(false));
  f.row.topic="<img>";
  f.row.receipts[0].results[0].id="<script>";
  const html=f.render();
  assert.match(html,/第 2 次 · 通过/);
  assert.match(html,/第 1 次 · 未通过/);
  assert.doesNotMatch(html,/<img>|<script>|核验组合回执/);
});

test("组合回执显示本次通过分母，异常项优先且可折叠通过项",()=>{
  const f=fixture("failed");
  f.row.receipts[0].results.unshift({...receipt().results[0],id:"before",inputs:[6]});
  const html=f.render();
  assert.match(html,/1\/2 通过/);
  assert.match(html,/1 项异常/);
  assert.ok(html.indexOf("deadline")<html.indexOf("before"));
  assert.match(html,/<details class="pr-checked"><summary>查看 1 项通过记录/);
  f.row.receipts[0].results[0].actual=[0,1];
  assert.match(f.render(),/0\/2 通过/);
});

test("两侧任一旧需求版本或最后回执重复都不得标记组合通过",()=>{
  for(const edit of [
    f=>f.ws.requirements.RB.active=3,
    f=>f.ws.requirements.RA.active=4,
    f=>f.row.receipts.push(receipt()),
    f=>f.row.receipts.push({...receipt(),results:[{...receipt().results[0],inputs:[Number.MAX_VALUE]}]})
  ]){
    const f=fixture("passed");
    edit(f);
    assert.doesNotMatch(f.render(),/组合通过/);
    assert.equal(f.command(verify),undefined);
  }
});

const automate="automate_project_repair";
function auto(phase,which="source"){
  const f=fixture(["available","authorizing"].includes(phase)?"active":
    phase==="passed"?"passed":phase==="stale"?"stale":phase==="verifying"?"ready":"waiting",which);
  f.ws.actor={role:"owner"};
  f.row.actions.push(automate);
  const groups={source:group("1"),target:group("2")};
  const trials=[];
  if(["repairing","review","verifying","passed","blocked","stale"].includes(phase)){
    trials.push({...receipt(false),groups:{...groups,target:group("0")}});
  }
  if(["review","verifying","passed","stale"].includes(phase))trials.push({...receipt(),digest:"a".repeat(64),groups:{...groups}});
  if(phase==="passed")f.row.receipts[0].groups={...groups};
  f.row.automation={
    phase,approved:{source:phase!=="available",target:!["available","authorizing"].includes(phase)},
    plans:{source:[{repo:"stock",paths:["Inventory.java"],requires:[]},{repo:"orders",paths:["Orders.java"],requires:["stock"]}],
      target:[{repo:"reminders",paths:["Reminders.java"],requires:[]}]},
    trials,repair_side:trials.length?"target":"",reason:phase==="blocked"?"返修次数已用完":""
  };
  return f;
}

test("独立授权需要两侧可见、当前项目管理员和服务端动作，授权前可核对依赖、路径和返修上限",()=>{
  const f=auto("available");
  const html=f.render();
  assert.match(html,/本机 Qwen/);
  assert.match(html,/最多.*1 次/);
  assert.match(html,/Orders\.java/);
  assert.match(html,/先完成 stock/);
  assert.match(html,/授权本项目/);
  assert.deepEqual(f.command(automate),{id:"private-row",token:"private-token",requirement:"RA",version:3});
  const t=auto("authorizing","target");
  assert.equal(t.command(automate).requirement,"RB");
  assert.equal(auto("authorizing").command(automate),undefined);
  assert.doesNotMatch(auto("authorizing").render(),/前往启动交付/);
  for(const revoke of [
    g=>g.row.actions=[],g=>g.view.editable=false,g=>g.ws.actor.role="editor",g=>g.row.target=null,
    g=>g.row.automation.plans.source[0].paths=[],g=>g.row.automation.plans.source[0].repo="private-repo",
    g=>g.row.automation.plans.source[1].requires=["private-repo"],g=>g.ws.runs.runB.workflow={status:"active"},
    g=>g.row.automation.phase="unknown",g=>g.row.automation.plans.target[0].paths=["../private-repo"]
  ]){
    const g=auto("available");
    revoke(g);
    assert.equal(g.command(automate),undefined);
    assert.doesNotMatch(g.render(),/data-repair-action="automate_project_repair"|private-repo/);
  }
});

test("预验失败显示定向返修，预验通过仍要求两边复核，自动执行禁止手动替换回执",()=>{
  const r=auto("repairing");
  assert.match(r.render(),/门店提醒.*返修/);
  assert.match(r.render(),/预验记录/);
  assert.match(r.render(),/1 项异常/);
  const v=auto("review");
  assert.match(v.render(),/目标.*重新提交/);
  assert.match(v.render(),/来源.*沿用/);
  for(const phase of ["running","probing","review","repairing","verifying","blocked","stale"]){
    const f=auto(phase);
    assert.doesNotMatch(f.render(),/组合通过|复制采集单|核验组合回执/);
    assert.equal(f.copy(),undefined);
    assert.equal(f.command(verify),undefined);
    assert.equal(f.command(automate),undefined);
  }
  const blocked=auto("blocked");
  assert.match(blocked.render(),/返修次数已用完/);
  assert.match(auto("review").render(),/待.*复核/);
  const stale=auto("stale");
  assert.doesNotMatch(stale.render(),/预验记录|自动授权|Inventory\.java|\bdeadline\b/);
});

test("自动协同须预验和正式回执分别匹配当前两组，禁止沿用首轮通过结论",()=>{
  const g=auto("passed");
  assert.match(g.render(),/组合通过/);
  assert.match(g.render(),/预验记录/);
  assert.match(g.render(),/正式核验/);
  for(const edit of [
    f=>f.row.receipts[0].groups.target=group("0"),f=>f.row.receipts[0].groups=null,
    f=>f.row.automation.trials.pop(),f=>f.row.automation.trials.at(-1).groups.source=group("3"),
    f=>f.row.automation.trials[1].digest=f.row.receipts[0].digest,
    f=>f.row.automation.trials[1].results[0].inputs=[7],
    f=>f.row.automation.approved.target=false,f=>f.row.automation.phase="verifying"
  ]){
    const f=auto("passed");
    edit(f);
    assert.doesNotMatch(f.render(),/组合通过/);
  }
});

test("单项目用户看不到另一端计划、预验、返修归因或失败值，岗位提示按角色分开",()=>{
  const f=auto("passed","target");
  f.row.source=null;
  f.row.automation.reason="不应公开";
  assert.doesNotMatch(f.render(),/Inventory\.java|Orders\.java|订单|不应公开|预验记录|AC-04|deadline|组合通过|确认自动/);
  const r=auto("review");
  const hints=roles.map(({id})=>{
    const ctx=teamContext(r.ws,["teams","line","RA","3",id]);
    return /data-pr-guidance[^>]*>([^<]+)/.exec(repairCards(r.view,ctx,ui))?.[1];
  });
  assert.ok(hints.every(Boolean));
  assert.equal(new Set(hints).size,4);
});

test("自动授权明确本次项目，旧授权时不误报通过，也不显示错误项目的文件",()=>{
  const request=auto("authorizing","target");
  assert.match(request.render(),/本项目 · 门店提醒/);
  const mismatch=auto("passed");
  mismatch.row.status="waiting";
  assert.doesNotMatch(mismatch.render(),/组合通过/);
  const links=auto("available");
  links.row.automation.plans.source[0].paths=["<script>"];
  assert.doesNotMatch(links.render(),/<script>/);
});

test("执行页仅显示本项目自身条款、返修前的失败输入和差异，拒绝错配的回执",async()=>{
  const {projectFailure}=await import("../web/project-repair.js");
  assert.ok(projectFailure);
  const run={tasks:[{repo:"reminders",base:sha("b")}],workflow:{development:{paths:["Reminders.java"]}}};
  const commits=[{repo:"reminders",base:sha("b"),commit:sha("3")}];
  const attempt={prior_group:{id:group("3"),commits},failure:{group:group("3"),commits,
      suite:"project-rpc/v1",failure_kind:"project_rpc",criterion:"AC-21",digest:"a".repeat(64),
      repo:"reminders",path:"Reminders.java",output:"隐私信息",peer:"orders",
      examples:[{inputs:[6],expected:1,actual:1},{inputs:[7],expected:1,actual:0},{inputs:[8],expected:0,actual:0}]}};
  const html=projectFailure(run,attempt,ui);
  assert.match(html,/输入 7.*预期 1.*实际 0/s);
  assert.match(html,/AC-21/);
  assert.doesNotMatch(html,/隐私信息|orders|输入 8|输入 6/);
  for(const invalid of [{group:group("7")},{commits:[]},{repo:"orders"},{path:"orders.java"},{examples:[{inputs:[7],expected:"1",actual:0}]}]){
    assert.doesNotMatch(projectFailure(run,{...attempt,failure:{...attempt.failure,...invalid}},ui),/AC-21|输入 7|隐私信息|orders/);
  }
});

test("预验完成后区分等待单侧复核、已完成双方复核和正式实测",()=>{
  const f=auto("review");
  f.row.target.status="retest";
  assert.match(f.render(),/等待门店提醒复核/);
  f.row.target.status="verified";
  f.row.status="ready";
  assert.match(f.render(),/待正式核验/);
  assert.doesNotMatch(f.render(),/待双方复核|组合通过/);
  f.row.automation.phase="verifying";
  assert.match(f.render(),/正式核验中/);
});
