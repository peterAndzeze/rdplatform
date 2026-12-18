import test from "node:test";
import assert from "node:assert/strict";
import {assistanceCard, assistanceLink, replyBuilder, replyDialog} from "../web/assistance.js";
import {reviewBody,reviewPanel} from "../web/acceptance-review.js";
import {gatePanel} from "../web/business-gate.js";
import {renderWorkbench} from "../web/workbench.js";
import {journeyState} from "../web/journey.js";
import {spaceContext,spacePage} from "../web/product-space.js";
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

test("澄清复核与员工卡片按岗位、停靠阶段区分，导航标记本次需要处理的步骤",()=>{
  for(const [role,stage,step,timing,title] of [
    ["需求","product","requirement","before","需求核对"],
    ["产品","product","team","before","产品确认"],
    ["开发","development","development","before","开发"],
    ["研发","review","development","before","研发联调"],
    ["测试","test","test","before","测试执行前"],
    ["测试","test","test","during","测试执行中"],
  ]){
    const {req,ask,run,data}=fixture();
    Object.assign(ask,{role,stage,timing,employee:"内测同事"});
    data.product_teams=[{id:"P1",projects:["P"],reviews:[{requirement:"R",version:2,role:"product"}]}];
    const rev=req.revisions[0];rev.source="返券";
    rev.acceptance_review={requirement:"R",version:2,status:"pending",can_review:true,repos:["coupon"],token:"opaque",
      criteria:[{id:"AC-03",line:1,text:"返券"}],cases:[{id:"AC-03",repo:"coupon",expected:1,args:[],line:1}],
      clarifications:[{question:ask.question,criterion:"AC-03",role,timing,label:"返券"}]};
    for(const html of [reviewPanel(req,rev,"product",ui),reviewBody(rev,rev.acceptance_review,ui),
      assistanceCard(run,ui),replyDialog(run,ui),assistanceLink(run,"qa",ui)]){
      assert.ok(html.includes(title),title);
      assert.doesNotMatch(html,/测试岗不会继续|测试岗会在原交付|undefined/);
    }
    const state=journeyState(data,{page:"requirements",requirement:"R",version:2});
    assert.equal(state.next.path,"#delivery/K/section/workflow");
    assert.equal(state.steps.find(s=>s.name===step).status,"待答复");
    assert.equal(state.steps.find(s=>s.name==="online").status,"未放行");
    data.actor.role="editor";data.access={effective:{P:{environments:{test:["read"]}}}};
    assert.notEqual(journeyState(data,{page:"requirements",requirement:"R",version:2}).next.title,"答复求助");
  }
});

test("答复前显示暂停时已对账仓库及剩余项，续跑不把暂停快照误作最终验收",()=>{
  const {run,ask,data}=fixture();
  Object.assign(ask,{timing:"during",progress:{checked:10,total:15,repos:["refund","stock<&"]}});
  for(const html of [assistanceCard(run,ui),replyDialog(run,ui)]){
    for(const part of ["已对账","10 / 15","剩余 5 项","refund","stock&lt;&amp;"])assert.ok(html.includes(part),part);
    assert.doesNotMatch(html,/stock<&|全部通过|自动重放/);
  }
  for(const role of ["intake","product","engineering","qa"]){
    const link=assistanceLink(run,role,ui);
    assert.match(link,/已对账 10 \/ 15/);
    assert.doesNotMatch(link,/refund|stock/);
  }
  const summary=renderWorkbench(data,{},ui);
  assert.match(summary,/测试执行中/);
  assert.doesNotMatch(summary,/refund|补发时券已过期/);
  Object.assign(ask,{status:"resumed",can_answer:false});
  assert.match(assistanceCard(run,ui),/暂停时/);
  assert.doesNotMatch(assistanceCard(run,ui),/ui:answer_assistance|全部通过/);
});

test("历史记录追明岗位与对账快照，旧问题、结果未知和失效任务不冒充可恢复凭据",()=>{
  const {run,ask}=fixture();
  ask.history=[{criterion:"AC-01",question:"退款前提",answer:"旧结论",decision:"confirm",answered_by:"甲",role:"需求"},
    {criterion:"AC-02",question:"库存时点",role:"测试",timing:"during",answer:"已确认",decision:"confirm",
      progress:{checked:5,total:15,repos:["refund"]}}];
  const html=assistanceCard(run,ui);
  for(const p of ["需求核对","测试执行中","5 / 15","旧结论","测试执行前"])assert.ok(html.includes(p),p);
  ask.history=[];
  Object.assign(ask,{timing:"during",status:"stale",reason:"业务结果未知，请核对账本。",progress:{checked:16,total:15,repos:["bad"]}});
  const stale=assistanceCard(run,ui);
  assert.match(stale,/核对账本/);
  assert.doesNotMatch(stale,/bad|已对账|ui:answer_assistance|剩余 -|按已审规则续跑/);
});

test("产品空间的需求和交付索引直接引导至同一岗位求助，索引不泄露答复与原问题",()=>{
  const {data,ask}=fixture();
  Object.assign(ask,{role:"需求",stage:"product",employee:"云溪"});
  data.team_roles=[];
  data.product_teams=[{id:"B",name:"履约",projects:["P"],positions:[],memory_counts:{P:0}}];
  const render=tab=>spacePage(data,spaceContext(data,["teams","B","space","P",tab]),ui);
  for(const tab of ["requirements","development","tests","delivery"]){
    const html=render(tab);
    assert.match(html,/需求核对/);
    assert.match(html,/待负责人答复/);
    assert.match(html,/答复求助/);
    assert.match(html,/#delivery\/K\/section\/workflow/);
    assert.doesNotMatch(html,/补发时券已过期/);
  }
  data.actor.role="viewer";
  assert.doesNotMatch(render("development"),/需求核对|答复求助|补发时券已过期/);
});

function inferred(status="ask"){
  const {req,run,ask}=fixture(),rev=req.revisions[0];
  rev.source="补发时优惠券已过期";
  const item={status,criterion:ask.criterion,role:"产品",topic:"返券资格时点",question:ask.question,
    reason:"时点未定义 <script>",line:1,excerpt:rev.source+"<b>",
    evidence:[
      {kind:"knowledge",label:"营销规则",text:"同一券仅返一次"},
      {kind:"decision",label:"运营 <iframe>",text:"核对有效期"},
      {kind:"code",label:"检查状态",text:"isValid()",repo:"coupon",path:'Coupon.java"<img>',line:42,commit:"abcd567890abcdef"}
    ]};
  const resolved={criterion:"AC-02",topic:"库存释放次数",reason:"已知重试只记一次",line:2,excerpt:"库存重试",status:"resolved",
    evidence:[{kind:"memory",label:"历史求助",text:"按业务号去重"}]};
  const review={requirement:req.id,version:rev.number,status:"pending",can_review:true,repos:["coupon"],token:"private-token",
    criteria:[{id:ask.criterion,line:1,text:"返券"}],cases:[{id:ask.criterion,repo:"coupon",expected:1,args:[],line:1}],
    discovery:[resolved,item],clarifications:[{...item,origin:"inferred"}]};
  rev.acceptance_review=review;
  Object.assign(ask,{role:"产品",discovery:item});
  return {req,rev,review,run,ask,item,resolved};
}

test("四岗和复核窗口只显示一次自动求助，已有依据和人工问题分列，原文、推断、代码可查",()=>{
  const {req,rev,review,item}=inferred();
  item.evidence.push({kind:"document",line:item.line,label:"重复引用",text:item.excerpt});
  review.clarifications.push({role:"开发",criterion:"AC-02",question:"库位是否改变？"});
  for(const html of [reviewBody(rev,review,ui),...["intake","product","engineering","qa"].map(role=>reviewPanel(req,rev,role,ui))]){
    assert.equal(html.split(item.question).length,2);
    assert.doesNotMatch(html,/重复引用/);
    for(const fragment of ["库位是否改变","原文第 1 行","时点未定义","已明确","已知重试只记一次","产品确认","团队知识",
      "历史决策","代码实现","coupon","Coupon.java&quot;&lt;img>","42","abcd5678","按业务号去重","&lt;script>"])
      assert.ok(html.includes(fragment),fragment);
    assert.doesNotMatch(html,/<img>|<script>|<iframe>|private-token|undefined/);
  }
});

test("全部明确时也可查看核对依据，没有求助按钮或重复答复；缺少推断详情时保留原问题",()=>{
  const {req,rev,review,resolved,item}=inferred();
  review.discovery=[resolved];
  review.clarifications=[];
  const html=reviewPanel(req,rev,"intake",ui);
  assert.match(html,/已明确/);
  assert.match(html,/按业务号去重/);
  assert.doesNotMatch(html,/需要负责人答复|ui:answer_assistance/);
  review.clarifications=[{...item,origin:"inferred"}];
  assert.ok(reviewBody(rev,review,ui).includes(item.question));
  review.status="blocked";
  assert.doesNotMatch(reviewPanel(req,rev,"qa",ui),/按业务号去重|哪个时间/);
});

test("冲突在求助卡、岗位和答复弹窗明确提示，依据仅在授权详情展示，答复区分可见性",()=>{
  const {run,ask,item}=inferred("conflict");
  for(const html of [assistanceCard(run,ui),replyDialog(run,ui)]){
    assert.match(html,/冲突/);
    assert.match(html,/时点未定义/);
    assert.match(html,/代码实现/);
    assert.doesNotMatch(html,/<script>|<img>|<iframe>/);
  }
  assert.match(replyDialog(run,ui),/不改变已审规则/);
  for(const role of ["intake","product","engineering","qa"]){
    const link=assistanceLink(run,role,ui);
    assert.match(link,/冲突/);
    assert.doesNotMatch(link,/营销规则|isValid|Coupon.java/);
  }
  Object.assign(ask,{status:"resumed",can_answer:false,decision:"confirm",answer:"核对时点",memory:"recorded"});
  assert.match(assistanceCard(run,ui),/已记录/);
  ask.memory="private";
  assert.match(assistanceCard(run,ui),/未共享/);
  ask.history=[{...ask,discovery:{...item,topic:"历史冲突"}}];
  assert.match(assistanceCard(run,ui),/历史冲突/);
  run.status="scope_limited";
  assert.equal(assistanceCard(run,ui),"");
  assert.equal(assistanceLink(run,"intake",ui),"");
});

test("交付后可回查复核时的依据，只在有权且同一审核的交付上显示",()=>{
  const {req,rev,review,run}=inferred();
  review.status="approved";
  run.business_gate={status:"pending",plan:{profile:"reviewed-examples/v1",cases:review.cases,review_sha256:review.token}};
  const render=read=>gatePanel({req,rev,run,read,role:"qa"},ui);
  assert.match(render(true),/返券资格时点/);
  assert.doesNotMatch(render(false),/返券资格时点/);
  review.token="new-token";
  assert.doesNotMatch(render(true),/返券资格时点/);
});

test("负责人确认时自选同场景复用，范围和期限都属于同一答复的重放条件",()=>{
  const {run,ask}=inferred();
  assert.doesNotMatch(replyDialog(run,ui),/name="share_decision"/);
  assert.throws(()=>replyBuilder(run)("confirm","确认",true));
  ask.can_share=true;
  ask.discovery.key="shipping";
  const html=replyDialog(run,ui);
  assert.match(html,/name="share_decision" disabled/);
  assert.match(html,/name="valid_until" disabled/);
  assert.match(html,/北京时间/);
  assert.match(html,/配送方式/);
  assert.match(html,/实付满 N 元包邮/);
  ask.can_share=false;
  ask.discovery.status="conflict";
  assert.match(replyDialog(run,ui),/原文中已明确的数值/);
  assert.doesNotMatch(replyDialog(run,ui),/name="share_decision"/);
  ask.can_share=true;
  ask.discovery.status="ask";
  assert.doesNotMatch(html,/ checked/);
  const build=replyBuilder(run);
  const normal=build("confirm","  已核对 ");
  assert.equal(normal.share_decision,undefined);
  const same=build("confirm","已核对",true);
  assert.ok(same.share_decision);
  assert.equal(same.valid_until,undefined);
  assert.notEqual(normal.message,same.message);
  const limited=build("confirm","已核对",true,"2099-10-05");
  assert.equal(limited.valid_until,"2099-10-05");
  assert.notEqual(limited.message,same.message);
  assert.deepEqual(build("confirm","已核对 ",true,"2099-10-05"),limited);
  assert.notEqual(build("confirm","已核对",true,"2099-10-06").message,limited.message);
  for(const date of ["2024-03-01","2099-02-29","2099-13-06","2099-03-6","2099-05-01T00:00:00"]){
    assert.throws(()=>build("confirm","已核对",true,date));
  }
  assert.throws(()=>build("revise","改时间",true));
  assert.throws(()=>build("confirm","已核对",false,"2099-10-05"));
  ask.can_answer=false;
  assert.equal(replyDialog(run,ui),"");
});

test("四岗明确区分求助记忆复用、冲突和过期，草稿统计未混入人工答复",()=>{
  const {req,rev,review,item,resolved}=inferred("conflict");
  item.expired_count=2;
  item.evidence.push({kind:"memory",label:"口径冲突",text:"按其他时间判断"});
  resolved.evidence.push({kind:"memory",label:"复用依据",text:"重试仅记一次"});
  for(const html of [reviewBody(rev,review,ui),...["intake","product","engineering","qa"].map(role=>reviewPanel(req,rev,role,ui))]){
    assert.match(html,/1 项引用答复/);
    assert.match(html,/已排除 2 条过期答复/);
    assert.match(html,/依据冲突/);
    assert.match(html,/复用依据/);
    assert.doesNotMatch(html,/2 项引用答复|答复次数|返工轮次/);
  }
  item.expired_count='<img>';
  assert.doesNotMatch(reviewPanel(req,rev,"product",ui),/<img>|已排除/);
});

test("答复记录区分生效范围、过期和待核对，答复及返工统计只读本次授权回执",()=>{
  const {run,ask,req,rev,review}=inferred();
  Object.assign(ask,{status:"resumed",can_answer:false,decision:"confirm",answer:"时点已核对",memory:"recorded"});
  assert.match(assistanceCard(run,ui),/同名需求/);
  Object.assign(ask,{share_decision:true,valid_until:"2099-05-21"});
  const html=assistanceCard(run,ui);
  assert.match(html,/本项目同场景/);
  assert.match(html,/2099-05-21/);
  Object.assign(ask,{memory:"expired",valid_until:'<img>'});
  assert.match(assistanceCard(run,ui),/已过期/);
  assert.doesNotMatch(assistanceCard(run,ui),/<img>|本项目同场景/);
  ask.memory="review";
  assert.match(assistanceCard(run,ui),/未纳入/);
  review.status="approved";
  run.business_gate={status:"pending",plan:{profile:"reviewed-examples/v1",cases:review.cases,review_sha256:review.token}};
  const render=(read=true)=>gatePanel({req,rev,run,read,role:"qa"},ui);
  assert.doesNotMatch(render(),/ask-metrics/);
  run.learning={answers:2,revisions:1,repairs:0,reused:3};
  for(const panel of [render(),assistanceCard(run,ui)]){
    assert.match(panel,/只统计已有新提交组的返工/);
    for(const piece of ["答复 2 次","要求修订 1 次","代码返工 0 轮","复用 3 项"])assert.ok(panel.includes(piece),piece);
  }
  assert.doesNotMatch(render(false),/ask-metrics/);
  delete run.assistance;
  assert.match(render(),/ask-metrics/);
  run.learning.answers=-1;
  assert.doesNotMatch(render(),/ask-metrics/);
  run.learning={answers:1,revisions:0,repairs:0,reused:3};
  run.status="scope_limited";
  assert.doesNotMatch(render(),/ask-metrics/);
});

function learnedPolicy(status="ask"){
  const example=inferred(status);
  const {ask,item,review}=example;
  ask.question=item.question="请核对允许的借用次数。";
  Object.assign(item,{key:"policy-4ac598d83a4d",topic:"借用次数上限",
    policy:{subject:"共享设备",attribute:"借用次数上限",condition:"日间开放",relation:"上限",unit:"次"},
    reason:"需确认上限",excerpt:"日间开放时按原规定借用。",evidence:[]});
  review.discovery=[item];
  review.clarifications=status==="resolved"?[]:[{...item,origin:"inferred"}];
  return example;
}
test("通用决策在四岗与复核页展示对象、条件、属性和单位，可展开查来源并区分冲突",()=>{
  const {req,rev,review,item,run}=learnedPolicy("conflict");
  item.evidence.push({kind:"memory",label:"求助决策 · R-2 v3 · 有效至 2099-04-05",text:"旧答复 <img>"});
  item.policy.condition+='<svg>';
  item.policy.extra="内部字段";
  const pages=new Set();
  for(const role of ["intake","product","engineering","qa"]){
    const link=assistanceLink(run,role,ui);
    assert.match(link,/共享设备/);
    assert.doesNotMatch(link,/旧答复|2099-04-05|R-2/);
    pages.add(reviewPanel(req,rev,role,ui));
  }
  assert.equal(pages.size,4);
  for(const html of [...pages,reviewBody(rev,review,ui),replyDialog(run,ui),assistanceCard(run,ui)]){
    for(const piece of ["共享设备","日间开放&lt;svg>","借用次数上限","上限","单位","次","依据冲突",
      "R-2 v3","有效至 2099-04-05","旧答复 &lt;img>"])assert.ok(html.includes(piece),piece);
    assert.doesNotMatch(html,/内部字段|policy-4ac|<svg>|<img>|引用历史答复|name="share_decision"/);
  }
  const body=reviewBody(rev,review,ui);
  assert.ok(body.indexOf("共享设备")<body.indexOf("</summary>"));
  assert.doesNotMatch(reviewPanel(req,{...rev,acceptance_review:{...review,status:"blocked"}},"product",ui),/共享设备/);
  run.status="scope_limited";
  assert.equal(replyDialog(run,ui),"");
});
test("通用规则答复不预填数字，答复草稿与退回修订说明分离，未知和旧格式回退原答复",()=>{
  const {run,ask,item}=learnedPolicy();
  ask.can_share=true;
  const form=replyDialog(run,ui);
  assert.match(form,/name="policy_value"/);
  assert.match(form,/<output/);
  assert.match(form,/name="answer"/);
  assert.doesNotMatch(form,/name="policy_value"[^>]* value=| checked|policy-4ac/);
  assert.match(form,/name="share_decision" disabled/);
  assert.match(form,/name="valid_until" disabled/);
  for(const patch of [{policy:null},{policy:{...item.policy,attribute:null}},{key:"legacy"}]){
    ask.discovery={...item,...patch};
    const body=replyDialog(run,ui);
    assert.doesNotMatch(body,/name="policy_value"|undefined/);
    assert.match(body,/name="answer"/);
  }
});
test("答复只使用当前规则的对象、属性和单位，预览与实际提交一致，不接受范围、公式或多值", async()=>{
  const {policyAnswer}=await import("../web/assistance.js");
  const {run,item}=learnedPolicy();
  const expected="日间开放，共享设备的借用次数上限为4次。";
  const answer=policyAnswer(item," ４ ");
  assert.equal(answer,expected);
  assert.equal(replyBuilder(run)("confirm",answer).answer,expected);
  for(const value of [""," ","1 2","4次","3至5","<script>","-3","4e2","2.44444","0123456789","3\n4"])
    assert.throws(()=>policyAnswer(item,value));
  Object.assign(item.policy,{subject:"访客",attribute:"停留时限",relation:"时限",unit:"天",condition:""});
  assert.equal(policyAnswer(item,"3"),"访客的停留时限为3天。");
  assert.equal(policyAnswer(item,"0"),"访客的停留时限为0天。");
  assert.equal(policyAnswer(item,"０．１２５"),"访客的停留时限为0.125天。");
  assert.equal(policyAnswer(item,"999999999.1234"),"访客的停留时限为999999999.1234天。");
  item.policy=null;
  assert.throws(()=>policyAnswer(item,"3"));
});
test("单位不明须填写，取值型规则填写短语，无数字或单位的默认推断",async()=>{
  const {policyAnswer}=await import("../web/assistance.js");
  const {run,item}=learnedPolicy();
  delete item.policy.unit;
  assert.match(replyDialog(run,ui),/name="policy_unit"/);
  for(const unit of ["", "3", "次数。另加", "<img>"])assert.throws(()=>policyAnswer(item,"2",unit));
  assert.equal(policyAnswer(item,"2","次"),"日间开放，共享设备的借用次数上限为2次。");
  Object.assign(item.policy,{attribute:"借用方式",relation:"取值"});
  const form=replyDialog(run,ui);
  assert.doesNotMatch(form,/name="policy_unit"|inputmode="decimal"/);
  assert.match(form,/短语/);
  assert.equal(policyAnswer(item,"现场登记"),"日间开放，共享设备的借用方式为现场登记。");
  for(const text of ["", "  ", "现场登记。额外借用", "<img>"])assert.throws(()=>policyAnswer(item,text));
});
test("通用规则有冲突时只显示退回修订，不允许确认旧值或授权复用",()=>{
  const {run,ask}=learnedPolicy("conflict");
  ask.can_share=true;
  const form=replyDialog(run,ui);
  assert.match(form,/要求修订需求/);
  assert.match(form,/value="revise"/);
  assert.doesNotMatch(form,/name="policy_value"|name="share_decision"|value="confirm"|已审规则续跑/);
  const build=replyBuilder(run);
  assert.throws(()=>build("confirm","旧答复"));
  assert.equal(build("revise","重新核对条件").decision,"revise");
});
