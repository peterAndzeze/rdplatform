import test from "node:test";
import assert from "node:assert/strict";
import {teamContext,teamOutput,teamEditBody,teamPayload} from "../web/teams.js";

const ui={esc:x=>String(x??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;"),
  btn:(_,id)=>id,time:x=>x,isOwner:()=>true};
const roles=["intake","product","engineering","qa"].map(id=>({id,name:id,output:id,roles:[],fields:[{id:"result",label:"结果"}]}));
const req={id:"P",project:"x",title:"部分取消",active:2,revisions:[{number:1},{number:2}]};
const workspace={team_roles:roles,product_teams:[{id:"T",projects:["x","z"],positions:roles.map(r=>({...r,ready:["x"]}))}],
  projects:{x:{id:"x",name:"门店订单"},z:{id:"z",name:"其他"}},
  requirements:{P:req,Q:{id:"Q",project:"x",title:"自助受理",revisions:[{number:1}]},
    R:{id:"R",project:"z",title:"其他项目",revisions:[{number:1}]}},
  runs:{run:{key:"run",version:2,requirement:"P",status:"testing"}}};
const context=role=>teamContext(workspace,["teams","T","P","2",role]);
const change={subject:"门店部分取消",topic:"受理时限",condition:"活动期",line:7,previous_line:5,
  before:"24小时",value:"36小时",criteria:["AC-01"],related:[{requirement:"Q",title:"自助受理",line:2,version:1}],
  code:[{repo:"orders",path:"service.py",line:82,method:"accept",commit:"1".repeat(40)}],
  cases:[{id:"AC-01",repo:"orders",method:"accept",status:"failed"}]};
const impact={status:"repair",changes:[change],run:"run",
  roles:roles.map(r=>({role:r.id,reason:r.id+"判定依据",action:r.id+"复核任务",status:"pending"})),
  feedback:{group:"",reusable:false,passed:0,total:1,failed:["AC-01"],repairs:1}};
const stages=roles.map(r=>({role:r.id,can_edit:true,can_share:true,status:"empty",review_reason:"规则已变化",
  token:"abc",history:[],sources:[],revision:0,suggestions:{}}));
const view={latest:true,requirement:"P",project:"x",version:2,product:"T",editable:true,impact,stages};
const page=(role,changes={})=>teamOutput({...view,impact:{...impact,...changes}},context(role),ui);

test("各岗可定位本岗复核原因、交接任务、关联需求与提交证据",()=>{
  for(const role of roles){
    const html=page(role.id);
    for(const value of [role.id+"判定依据",role.id+"复核任务","24小时","36小时","活动期",
      "service.py:82","accept","1".repeat(40),'data-dg-case="AC-01"',"自助受理","返工 1 次",
      "#requirements/P/1","#requirements/P/2","#requirements/Q/1","#delivery/run/section/workflow","#delivery/run/section/tests"])
      assert.ok(html.includes(value),value);
    assert.doesNotMatch(html,/可复用/);
  }
});

test("岗位编辑保留规则差异，只有勾选并共享才提交复核确认",()=>{
  const ctx=context("product"),stage=stages[1];
  const form=teamEditBody(view,ctx,stage,ui);
  assert.match(form,/24小时/);
  assert.match(form,/36小时/);
  assert.match(form,/product复核任务/);
  assert.equal((form.match(/data-team-share/g)||[]).length,1);
  const fields=new Map([["reviewed","on"]]);
  assert.equal(teamPayload(view,ctx.role,stage,fields,"shared").reviewed,true);
  assert.equal(teamPayload(view,ctx.role,stage,fields,"draft").reviewed,undefined);
});

test("历史和受限投影不展示图谱，跨项目或版本不符的链接不可见",()=>{
  for(const extra of [{latest:false},{impact:null},{requirement:"Q"},{version:9},
    {stages:stages.map(r=>({...r,status:"restricted"}))}])
    assert.doesNotMatch(teamOutput({...view,...extra},context("product"),ui),/36小时|自助受理|service.py/);
  const html=page("intake",{run:"unknown",changes:[{...change,
    related:["Q","R"].map((requirement,i)=>({requirement,title:"越界",version:i===0?8:1}))}]});
  assert.doesNotMatch(html,/越界|#delivery\/unknown|#requirements\/R/);
});

test("原文、仓库位置、冲突和用例文本均需转义，未知状态不能提示复用",()=>{
  const html=page("qa",{status:"toString",roles:impact.roles.map(r=>({...r,action:"<img>"})),
    changes:[{...change,before:"<script>",topic:"<em>",code:[{...change.code[0],repo:"<div>"}],
      cases:[{...change.cases[0],id:"<i>"}]}]});
  assert.doesNotMatch(html,/<img>|<script>|<em>|<i>|可复用/);
  assert.match(html,/&lt;script>/);
});

test("批准复核和执行反馈是两个状态，过时的提交组与未通过用例不能展示复用成功",()=>{
  const roles=impact.roles.map(r=>({...r,status:"reviewed"}));
  const feedback={...impact.feedback,group:"other-group",reusable:true,failed:[],passed:1};
  assert.doesNotMatch(page("qa",{status:"learned",feedback,roles}),/可复用/);
  assert.doesNotMatch(page("qa",{status:"blocked",feedback,roles}),/可复用/);
});

test("交付复验与求助答复分开统计，引用来源文本不可执行",async()=>{
  const {discoveryPanel}=await import("../web/assistance.js");
  const entry={key:"policy-test",policy:{subject:"门店部分取消",attribute:"受理时限",relation:"时限"},
    status:"resolved",criterion:"AC-02",evidence:[{kind:"memory",label:"交付复验 · <script>",group:"CG-"+"1".repeat(64)}]};
  const attempt=discoveryPanel({status:"pending",discovery:[entry]},ui.esc);
  assert.match(attempt,/1 项引用交付复验/);
  assert.match(attempt,/&lt;script>/);
  assert.doesNotMatch(attempt,/引用历史答复|求助记忆|<script>/);
  const both=discoveryPanel({discovery:[entry,{...entry,evidence:[{kind:"memory",label:"人工答复"}]}]},ui.esc);
  assert.match(both,/1 项引用答复/);
  assert.match(both,/1 项引用交付复验/);
});

test("只有完整四岗复核与同组通过证据能展示复用，来源变更后提示重新核对",()=>{
  const result={id:"AC-01",repo:"orders",passed:true,detail:"边界通过"};
  const sig={script_sha256:"a".repeat(64),plan_sha256:"b".repeat(64),group:"g1"};
  const commits=[{repo:"orders",base:change.code[0].commit,commit:"2".repeat(40)}];
  const template={...sig,passed:true};
  const run={...workspace.runs.run,status:"tracked_verified",commit_group:{id:sig.group,commits},
    business_gate:{...sig,status:"passed",plan:{cases:[result]},history:[{...template,commits,stage:"test",
      template:{review:template,test:template},results:[result]}]}};
  const ready={...impact,status:"learned",roles:impact.roles.map(r=>({...r,status:"reviewed"})),
    changes:[{...change,cases:[{...change.cases[0],status:"passed"}]}],
    feedback:{...impact.feedback,reusable:true,group:sig.group,failed:[],passed:1}};
  const render=g=>teamOutput({...view,impact:g},{...context("qa"),run},ui);
  assert.match(render(ready),/已验证 · 可复用/);
  assert.doesNotMatch(render({...ready,roles:impact.roles}),/可复用/);
  assert.doesNotMatch(render({...ready,feedback:{...ready.feedback,group:"stale"}}),/可复用/);
  const wrongBase={...change.code[0],commit:"8".repeat(40)};
  assert.doesNotMatch(render({...ready,changes:[{...ready.changes[0],code:[wrongBase]}]}),/可复用/);
  const regression={...change.cases[0],group:sig.group,failed_group:"before"};
  ready.feedback.regressions=[regression];
  run.business_gate.history.unshift({group:"before",passed:false,results:[{...result,passed:false}]});
  assert.match(render(ready),/AC-01 已从失败转为通过/);
  assert.match(render(ready),/后续需求/);
  const checking=render({...ready,status:"review",roles:impact.roles});
  assert.match(checking,/已从失败转为通过/);
  assert.doesNotMatch(checking,/后续需求|可复用/);
  regression.failed_group="wrong";
  assert.doesNotMatch(render(ready),/已从失败转为通过/);
  run.business_gate.history.at(-1).script_sha256="c".repeat(64);
  assert.doesNotMatch(render(ready),/可复用/);
});
