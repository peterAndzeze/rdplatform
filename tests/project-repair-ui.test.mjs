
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
