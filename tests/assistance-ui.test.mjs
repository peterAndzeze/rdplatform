import test from "node:test";
import assert from "node:assert/strict";
import {assistanceCard, assistanceLink, replyBuilder, replyDialog} from "../web/assistance.js";
import {reviewBody,reviewPanel} from "../web/acceptance-review.js";
import {renderWorkbench} from "../web/workbench.js";
import {journeyState} from "../web/journey.js";
import {completionCard} from "../web/manual-completion.js";

const ui={
  esc:v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;"),
  btn:(title,action,payload,style,show=true)=>show?title+" "+action:"",
  heading:()=>"",time:v=>v,isOwner:()=>true,canEdit:()=>true,
};
function fixture(){
  const req={id:"R",title:"门店部分取消",active:2,project:"P",revisions:[{number:2,status:"confirmed"}]};
  const ask={id:"ASK-1",status:"waiting",criterion:"AC-03",question:"补发时券已过期，按哪个时间？",
    employee:"小测",role:"测试",stage:"test",rule:"以取消时间核对 <tag>",can_answer:true,
    opened_at:"2026-12-18T00:00:00Z",index:1,total:2,history:[]};
  const run={key:"K",kind:"tracked",requirement:"R",version:2,status:"tracked_ready",assistance:ask,
    tasks:[{repo:"coupon",change:{commit:"a"}}],workflow:{status:"waiting_assistance",stages:[{id:"test",status:"waiting_assistance"}]}};
  const data={actor:{role:"owner"},requirements:{R:req},projects:{P:{id:"P",delivery_repositories_accessible:true}},
    workbench:{projects:[{id:"P",name:"门店"}],items:[{id:"assistance:K",title:req.title,project:"P",kind:"attention",path:"delivery/K"}]},
    runs:{K:run}};
  return {data,req,run,ask};
}
test("原交付展示问题、负责人、依据与释放状态，权限不足不显示答复入口",()=>{
  const {run,ask}=fixture();
  const card=assistanceCard(run,ui);
  for(const part of ["AC-03","小测","补发时券已过期","&lt;tag>","释放","ui:answer_assistance"])assert.ok(card.includes(part),part);
  assert.doesNotMatch(card,/<tag>|undefined/);
  assert.doesNotMatch(assistanceCard(run,{...ui,isOwner:()=>false}),/ui:answer_assistance/);
  ask.can_answer=false;
  assert.doesNotMatch(assistanceCard(run,ui),/ui:answer_assistance/);
  assert.equal(replyDialog(run,ui),"");
  run.status="scope_limited";
  assert.equal(assistanceCard(run,ui),"");
  assert.equal(assistanceLink(run,"qa",ui),"");
});
test("每次答复只绑定原阻塞，网络重试复用标识，修订与确认分开",()=>{
  const {run,ask}=fixture();
  const body=replyDialog(run,ui);
  assert.match(body,/value="confirm"/);
  assert.match(body,/value="revise"/);
  assert.doesNotMatch(body,/ checked|<tag>/);
  const build=replyBuilder(run);
  const result=build("confirm","  已核对  ");
  assert.match(result.message,/^[A-Za-z0-9_-]{8,96}$/);
  assert.deepEqual(result,{run:"K",assistance:"ASK-1",decision:"confirm",answer:"已核对",message:result.message});
  ask.id="ASK-2";
  assert.deepEqual(build("confirm","已核对"),result);
  assert.notEqual(build("revise","已核对").message,result.message);
  for(const values of [["confirm","  "],["revise","a".repeat(501)],["force","x"]])assert.throws(()=>build(...values));
});
test("四岗按职责回到同一求助，工作台仅一项，交付导航优先处理",()=>{
  const {run,data}=fixture();
  const hints=new Set();
  for(const role of ["intake","product","engineering","qa"]){
    const fragment=assistanceLink(run,role,ui);
    assert.match(fragment,/href="#delivery\/K\/section\/workflow"/);
    hints.add(fragment);
  }
  assert.equal(hints.size,4);
  const home=renderWorkbench(data,{},ui);
  assert.equal(home.match(/#delivery\/K\/section\/workflow/g).length,1);
  assert.match(home,/答复求助/);
  assert.doesNotMatch(home,/补发时券已过期/);
  const state=journeyState(data,{page:"requirements",requirement:"R",version:2});
  assert.equal(state.next.path,"#delivery/K/section/workflow");
  assert.equal(state.steps.find(s=>s.name==="test").tone,"attention");
  data.actor.role="viewer";
  assert.doesNotMatch(renderWorkbench(data,{},ui),/答复求助/);
});
test("撤权、版本变动或要求修订时不允许按旧卡片答复或误标完成，记录保留",()=>{
  const {run,ask}=fixture();
  run.completion={confirmation:{run:"K"},history:[]};
  ask.history=[{criterion:"AC-01",question:"旧问题",answered_by:"前任",answer:"旧依据<script>",decision:"confirm"}];
  for(const status of ["answered","revision_required","stale","resumed"]){
    Object.assign(ask,{status,answer:"答复<img>",answered_by:"负责人",decision:"confirm"});
    const html=assistanceCard(run,ui);
    assert.match(html,/旧问题/);
    assert.match(html,/答复&lt;img>/);
    assert.doesNotMatch(html,/<img>|<script>|ui:answer_assistance/);
    if(status!=="resumed")assert.doesNotMatch(completionCard(run,ui),/ui:complete_delivery/);
  }
  run.status="superseded";ask.status="waiting";
  assert.doesNotMatch(assistanceCard(run,ui),/ui:answer_assistance/);
});
test("复核前可检查批准范围内的求助点，拒绝把说明当作 HTML 执行",()=>{
  const {req,ask}=fixture();
  const rev=req.revisions[0];rev.source="是否补发";
  rev.acceptance_review={requirement:"R",version:2,status:"pending",can_review:true,repos:["coupon"],token:"opaque",
    criteria:[{id:"AC-03",line:1,text:"返券"}],cases:[{criterion:"AC-03",id:"AC-03",repo:"coupon",expected:1,args:[],line:1}],
    clarifications:[{question:ask.question,criterion:ask.criterion,label:"返券<iframe>"}]};
  for(const html of [reviewPanel(req,rev,"product",ui),reviewBody(rev,rev.acceptance_review,ui)]){
    assert.match(html,/补发时券已过期/);
    assert.doesNotMatch(html,/<iframe>|opaque/);
  }
});
