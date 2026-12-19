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

const peer={project:"z",condition:"节假日",cross_project:true,requirement:"R",version:1,line:8,criteria:["AC-14"],
  code:[{repo:"peer",path:"Billing.java",method:"check",line:13,commit:"d".repeat(40)}]};

test("跨项目显示项目与适用条件，可直达目标版本原文和同岗复核，撤权或版本失配时隐藏",()=>{
  const ctx=context("qa");
  const render=(other,current=ctx)=>teamOutput({...view,impact:{...impact,changes:[{...change,related:[other]}]}},current,ui);
  const full={...ctx,projects:ctx.projects.map(p=>({...p,delivery_repositories_accessible:true}))};
  const html=render(peer,full);
  for(const text of ["其他项目","跨项目 · 其他","节假日","AC-14","#requirements/R/1/source/8","#teams/T/R/1/qa","Billing.java:13"])
    assert.ok(html.includes(text),text);
  for(const row of [{...peer,project:"x"},{...peer,project:"denied"},{...peer,version:2},{...peer,cross_project:false}])
    assert.doesNotMatch(render(row,full),/其他项目|节假日|Billing.java|AC-14|#requirements\/R/);
  for(const projects of [[ctx.project],[ctx.project,{...ctx.projects[1],delivery_repositories_accessible:false}]])
    assert.doesNotMatch(render(peer,{...full,projects}),/其他项目|节假日|Billing.java|AC-14|#requirements\/R/);
  assert.equal(teamContext({...workspace,projects:{x:workspace.projects.x}},["teams","T","R","1","qa"]).invalid,true);
  assert.doesNotMatch(render({...peer,condition:"<img>"},full),/<img>/);
});

async function javaFixture(){
  const {fixture}=await import("./rule-runtime-browser.cjs");
  const {verified:impl}=fixture();
  const extract=({repo,path,line,method,commit,chain})=>({repo,path,line,method,commit,chain:structuredClone(chain),mode:"runtime"});
  const tasks=impl.locations[0].chain.map(({repo,commit})=>({repo,base:commit}));
  impl.commits=impl.commits.map((c,i)=>({...tasks[i],...c}));
  impl.run="run";
  const receipt={group:impl.group,script_sha256:"e".repeat(64),passed:true,returncode:0,commits:impl.commits};
  const run={...workspace.runs.run,status:"tracked_verified",tasks,commit_group:{id:impl.group,commits:impl.commits},
    integration_review:receipt,integration_validation:structuredClone(receipt)};
  const row={...change,code:impl.locations.map(extract),corrections:impl.corrections.map(extract),
    cases:[{id:"AC-01",repo:"stock",method:"release",line:3,status:"passed"}]};
  const graph={...impact,java:true,status:"verified",changes:[row],
    feedback:{verified:true,scenario_receipts:false,group:impl.group,total:1,passed:1,failed:[],repairs:1},
    roles:impact.roles.map(r=>({...r,status:"reviewed"}))};
  const render=()=>teamOutput({...view,implementation:impl,impact:graph},{...context("engineering"),run},ui);
  return {run,impl,graph,row,render};
}

test("Java 同组联调与逐项执行分开，入口到动态方法可追溯至两版提交",async()=>{
  const {render}=await javaFixture();
  const html=render();
  for(const text of ["规则复验通过","同组联调通过","已关联","尚未核实本组逐项执行回执","基线 · 实际执行","候选 · 实际执行",
    "RPC · inventory-production","demo.Store.cancel","src/Order.java:17","src/Order.java:18","c".repeat(40),"f".repeat(40),
    'data-dg-trace="stock"',"#requirements/P/2/source/3","#requirements/P/2/source/7","#requirements/P/1/source/5"])
    assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/data-check="passed"|复验通过 1 \/ 1|可复用/);
});

test("旧组、未审岗位、过期联调或任一 Java 跳点错配不能认定闭环",async()=>{
  for(const invalidate of [
    ({run})=>run.integration_validation.group="old",
    ({run})=>run.integration_validation.commits[0].commit="5".repeat(40),
    ({run})=>run.integration_validation.script_sha256="9".repeat(64),
    ({impl})=>impl.group="old",
    ({impl})=>impl.corrections[0].chain[1].commit="4".repeat(40),
    ({row})=>row.code[0].chain[1].service="other",
    ({row})=>row.corrections[0].chain[0].method="other",
    ({graph})=>graph.feedback.verified=false,
    ({graph})=>graph.feedback.group="old",
    ({graph})=>graph.roles[0].status="pending"
  ]){
    const data=await javaFixture();
    invalidate(data);
    assert.doesNotMatch(data.render(),/data-impact="verified"|规则复验通过/,String(invalidate));
  }
});

test("启动前与待决路径不显示候选通过，受限投影不包含 Java 位置",async()=>{
  const unstarted=page("qa",{java:true,run:"",status:"review",changes:[{...change,code:[],corrections:[]}]});
  assert.match(unstarted,/真实交付待启动/);
  assert.doesNotMatch(unstarted,/候选 ·|同组联调通过|规则复验通过/);
  const {render,impl,run}=await javaFixture();
  impl.status="disputed";
  assert.match(render(),/执行路径待裁决/);
  assert.doesNotMatch(render(),/候选 ·|规则复验通过/);
  run.status="scope_limited";
  assert.doesNotMatch(render(),/data-impact|Store.java|inventory-production/);
});

test("同一 Java 规则的静态路线和实际路线分别绑定基线与候选，不可互换",async()=>{
  const {row,impl,render}=await javaFixture();
  const staticEdge=({repo,path,line,method,commit,chain})=>({repo,path,line,method,commit,mode:"static",chain});
  row.code.push(staticEdge(impl.runtime.static[0]));
  row.corrections.push(staticEdge(impl.runtime.candidate_static[0]));
  const html=render();
  for(const text of ["data-impact=\"verified\"","基线 · 静态分析","候选 · 静态分析","候选 · 实际执行",
    "demo.Order.release","demo.PartialCancelInventoryService.release"])assert.ok(html.includes(text),text);
  row.corrections[1]={...row.corrections[0]};
  assert.doesNotMatch(render(),/data-impact="verified"|规则复验通过/);
});

test("无运行采集的 Java 仅展示静态路径，当前角色撤权后不留实现",async()=>{
  const {impl,graph,render,row,run}=await javaFixture();
  impl.runtime=null;
  row.corrections[0].mode=row.code[0].mode="static";
  const html=render();
  assert.match(html,/候选 · 静态分析/);
  assert.doesNotMatch(html,/候选 · 实际执行/);
  const ctx={...context("engineering"),run};
  const restricted={...view,implementation:impl,impact:graph,stages:stages.map(s=>({...s,status:"restricted"}))};
  assert.doesNotMatch(teamOutput(restricted,ctx,ui),/Store.java|inventory-production|data-impact|PartialCancelInventoryService/);
});

test("授权原文行号高亮且正文转义",async()=>{
  const {requirementSource}=await import("../web/case-requirement.js");
  const html=requirementSource(req,{number:2,source:"原文\nAC-04 <img>\n尾行"},{...ui,card:(_,body)=>body},2);
  assert.match(html,/source-highlight"><code>AC-04 &lt;img>/);
  assert.doesNotMatch(html,/<img>/);
});

test("关联项目反查只展示同产品授权来源，原文与同岗跳转不会替代本项目规则",()=>{
  const incoming=[{...peer,before:"14天",value:"7天",topic:"退款时限",target_line:3,target_criteria:["AC-01"]}];
  const render=(ctx,extra={})=>teamOutput({...view,impact:null,incoming,...extra},ctx,ui);
  const ctx=context("qa");
  const html=render(ctx);
  for(const text of ["只读关联","不会替代本项目规则","退款时限","14天","7天","#teams/T/R/1/qa",
    "#requirements/R/1/source/8","#requirements/P/2/source/3","AC-01","AC-14"])assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/data-impact|data-dg-trace/);
  for(const hidden of [{...ctx,projects:[ctx.project]},{...ctx,requirements:[req]},
    {...ctx,projects:[ctx.project,{...ctx.projects[1],delivery_repositories_accessible:false}]}])
    assert.doesNotMatch(render(hidden),/只读关联|退款时限|14天|AC-14/);
  for(const mismatch of [{version:1},{product:"other"},{latest:false}])assert.doesNotMatch(render(ctx,mismatch),/只读关联|退款时限/);
});

test("撤权后旧复验不能继续显示在实现核对区，关联 AC 只认可同组双岗回执",async()=>{
  const {graph,render,run}=await javaFixture();
  graph.feedback.scenario_receipts=true;
  const scenario={id:"AC-01",review:true,test:true};
  run.release_evidence={group:graph.feedback.group,scenarios:[scenario]};
  assert.match(render(),/#delivery\/run\/section\/acceptance\/AC-01/);
  scenario.test=false;
  assert.doesNotMatch(render(),/双岗回执|data-check="passed"/);
  scenario.test=true;
  run.release_evidence.group="old";
  assert.doesNotMatch(render(),/双岗回执|data-check="passed"/);
  graph.feedback.verified=false;
  assert.doesNotMatch(render(),/复验通过|复验实现|候选 · 实际执行|已完成同组复验/);
  assert.match(render(),/授权发生变化/);
});
