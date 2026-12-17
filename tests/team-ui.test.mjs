import test from "node:test";
import assert from "node:assert/strict";
import {teamContext, teamOutput, teamPage, availableProjects, teamRoute, teamEditBody, teamPayload} from "../web/teams.js";

const esc = x => String(x ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, time: x=>x, btn:(text,key)=>key, link:()=>"", heading:()=>"", isOwner:()=>true, canEdit:()=>true};
const roles = ["intake", "product", "engineering", "qa"].map(id=>({
  id, name:id, output:id + " 规范", duty:"职责", roles:["岗位"], fields:[{id:"body",label:"内容",hint:"提示"}],
}));
const workspace = {team_roles:roles,product_teams:[
  {id:"A",name:"订单",projects:["X"],positions:roles.map(r=>({...r,ready:[],employees:[]}))},
  {id:"B",name:"出行",projects:["Y"],positions:[]}],
  projects:{X:{id:"X",name:"订单"},Y:{id:"Y",name:"出行"},Z:{id:"Z",name:"采购"}},
  requirements:{R:{id:"R",project:"X",title:"退款",revisions:[{number:1},{number:2}]},
    T:{id:"T",project:"Y",title:"出行记录",revisions:[{number:1}]}}};
const context = teamContext(workspace, ["teams","A","R","2","product"]);
const entry = {revision:1,status:"shared",author:{name:"<王>"},at:"今天",fields:{body:"沿用旧结论 <script>"},upstream:[]};
const view = {product:"A",project:"X",requirement:"R",version:2,latest:true,editable:true,stages:roles.map((r,i)=>({
  role:r.id,revision:1,token:"x",status:i?"stale":"shared",can_edit:true,can_share:true,suggestions:{body:"建议"},sources:["来源"],
  history:i?[{...entry,upstream:[{role:"intake",revision:1}]}]:[entry,{...entry,revision:2,fields:{body:"新结论"}}]
}))};

test("业务线关联只列出尚未归属的项目，地址越界时不能退回第一条需求",()=>{
  assert.deepEqual(availableProjects(workspace).map(r=>r.id),["Z"]);
  assert.equal(teamRoute("A","R",2,"qa"),"teams/A/R/2/qa");
  assert.equal(teamContext(workspace,["teams","A"]).revision.number,2);
  for (const path of ["teams/other","teams/A/T/1","teams/A/R/9","teams/A/R/2/toString"]) {
    assert.ok(teamContext(workspace,path.split("/")).invalid);
  }
  assert.doesNotMatch(teamPage(workspace,context,ui),/出行记录/);
});

test("过期版本同时展示原引用、最新上游和值，文本转义且重新核对",()=>{
  const page=teamOutput(view,context,ui);
  assert.match(page,/data-team-stale/);
  assert.match(page,/data-team-inputs/);
  assert.match(page,/新结论/);
  assert.match(page,/沿用旧结论/);
  assert.doesNotMatch(page,/<script>|<王>/);
  assert.match(page,/ui:team_edit/);
});

test("只读或受限时不提供编辑入口，受限字段和来源不可见",()=>{
  const deny={...view,stages:view.stages.map(s=>({...s,can_edit:false,status:"restricted"}))};
  assert.doesNotMatch(teamOutput(deny,context,ui),/ui:team_edit|沿用旧结论|新结论|建议|来源/);
  const historical={...view,latest:false,editable:false};
  assert.doesNotMatch(teamOutput(historical,context,ui),/ui:team_edit/);
});

test("沿用原字段而不自动填充，提交完整表单及服务端修订，交接条件未满足仅可保存草稿",()=>{
  const stage={...view.stages[1], can_share:false};
  const form=teamEditBody(view,context,stage,ui);
  assert.match(form,/data-team-save/);
  assert.doesNotMatch(form,/data-team-share/);
  assert.match(form,/沿用旧结论/);
  assert.deepEqual(teamPayload(view,context.role,stage,new Map([["body","填入文本"],["id","伪造"]]),"draft"),
    {requirement:"R",version:2,role:"product",fields:{body:"填入文本"},token:"x",status:"draft",expected_revision:1});
});

test("只有允许起草的岗位显示本机模型，未授权时标明原因",()=>{
  const stage=view.stages[1];
  const form=teamEditBody(view,context,{...stage,can_draft:true},ui);
  assert.match(form,/data-team-draft/);
  assert.match(form,/本机 Qwen 使用产品定位、本版需求原文/);
  const denied=teamEditBody(view,context,{...stage,can_draft:false,draft_blocked:"<请先授权>"},ui);
  assert.doesNotMatch(denied,/data-team-draft/);
  assert.match(denied,/&lt;请先授权>/);
  assert.match(denied,/data-team-fill/);
});

test("空空间可从业务线开始，直接展示四岗及输出和授权边界",()=>{
  const data={...workspace,product_teams:[]};
  const html=teamPage(data,teamContext(data,["teams"]),ui);
  assert.match(html,/自动建立下方四个岗位/);
  assert.match(html,/执行权限另行配置/);
  assert.equal((html.match(/class="tm-role /g) || []).length,4);
});
