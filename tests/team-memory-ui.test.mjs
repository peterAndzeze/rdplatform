import test from "node:test";
import assert from "node:assert/strict";
import * as teams from "../web/teams.js";

const esc = x => String(x ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, time:x=>x, btn:(_,name)=>name, isOwner:()=>false};
const role = {id:"product",name:"产品经理",output:"产品规格",roles:["产品"],fields:[{id:"rules",label:"业务规则",hint:"规则"}]};
const ctx = {team:{id:"line",name:"订单",positions:[]},requirement:{id:"R",title:"门店退款"},revision:{number:3},
  role,roles:[role],project:{id:"p",name:"门店"},projects:[{id:"p",name:"门店"},{id:"s",name:"订单后台"}]};
const rule = {id:"o",digest:"a",label:"产品规格",kind:"output",project:"p",requirement:"R",title:"门店退款",
  version:2,role:"product",revision:4,fields:{业务规则:"支持 <script>退一件",产品决策:"仅限到店自提"},current:false,at:"昨天"};
const receipt = {id:"s",digest:"b",label:"测试回执",kind:"receipt",project:"s",requirement:"S",title:"改价",
  version:1,role:"qa",revision:1,fields:{验证回执:"CG-ABC 缺少错误码"},current:true,at:"今天"};
const notice = {requirement:"R",title:"门店退款",version:3,role:"product",reason:"引用的规则 <已改>"};
const stage = {role:"product",status:"empty",revision:0,can_edit:true,can_share:true,history:[],
  suggestions:{},sources:[],references:[{...rule,reason:"同一需求上一版"}]};
const view = {product:"line",project:"p",requirement:"R",version:3,latest:true,editable:true,stages:[stage],
  memory:{items:[rule,receipt],reviews:[notice]}};

test("产品团队展示变更原因，通知定位到对应产品、需求版本与岗位",()=>{
  const html=teams.teamOutput(view,ctx,ui);
  assert.match(html,/data-memory="open"/);
  assert.match(html,/href="#teams\/line\/R\/3\/product"/);
  assert.match(html,/引用的规则 &lt;已改>/);
  assert.doesNotMatch(html,/CG-ABC|<已改>/);
  assert.doesNotMatch(teams.teamOutput({...view,memory:{items:[rule],reviews:[]}},ctx,ui),/data-memory="notice"/);
});

test("知识库跨项目按业务文本、项目与回执编号搜索，区分历史与本版，保留来源链接",()=>{
  const {items}=view.memory;
  const old=teams.memoryResults(items,ctx,ui,{query:"自提   门店",kind:"output"});
  assert.match(old,/历史/);
  assert.match(old,/&lt;script>退一件/);
  assert.match(old,/href="#teams\/line\/R\/2\/product"/);
  assert.doesNotMatch(old,/CG-ABC|<script>/);
  assert.match(teams.memoryResults(items,ctx,ui,{query:"cg-abc 订单后台"}),/href="#teams\/line\/S\/1\/qa"/);
  assert.doesNotMatch(teams.memoryResults(items,ctx,ui,{query:"自提",kind:"receipt"}),/退一件/);
  assert.doesNotMatch(teams.memoryResults(items,ctx,ui,{current:true}),/退一件/);
});

test("自动引用只供阅读，新版编辑框不填旧值，受限岗位看不到引用",()=>{
  const form=teams.teamEditBody(view,ctx,stage,ui);
  assert.match(form,/同一需求上一版/);
  assert.match(form,/&lt;script>退一件/);
  assert.match(form,/<textarea [^>]*><\/textarea>/);
  assert.doesNotMatch(form,/data-memory="review"|<script>/);
  const denied={...stage,status:"restricted",can_edit:false};
  const hidden=teams.teamOutput({...view,stages:[denied]},ctx,ui);
  assert.doesNotMatch(hidden,/退一件|同一需求上一版|data-memory="reference"/);
});

test("共享变更后的记忆必须明确核对，草稿和常规共享不附带复核标志",()=>{
  const review={...stage,status:"stale",review_reason:"旧回执已撤回",references:[],revision:1,
    history:[{revision:1,status:"shared",fields:{rules:"原文"},author:{name:"李"},at:"今天",references:[rule]}]};
  const form=teams.teamEditBody(view,ctx,review,ui);
  assert.match(form,/旧回执已撤回/);
  assert.match(form,/data-memory="review"/);
  assert.match(form,/门店退款 · v2/);
  const values=new Map([["rules","复核后"],["reviewed","on"]]);
  assert.equal(teams.teamPayload(view,role,review,values,"shared").reviewed,true);
  assert.equal(teams.teamPayload(view,role,review,new Map(),"shared").reviewed,undefined);
  assert.equal(teams.teamPayload(view,role,review,values,"draft").reviewed,undefined);
  assert.equal(teams.teamPayload(view,role,stage,values,"shared").reviewed,undefined);
});

test("已核对条款能从产品知识追到需求原文，搜索摘要直接显示命中决策",()=>{
  const decision={...rule,kind:"decision",label:"已核对条款"};
  const html=teams.memoryResults([rule,decision,receipt],ctx,ui,{kind:"decision",query:"自提"});
  assert.match(html,/href="#requirements\/R\/2"/);
  assert.match(html,/仅限到店自提[\s\S]*<\/summary>/);
  assert.doesNotMatch(html,/产品规格|CG-ABC/);
});

test("工作台复核通知在多条业务线中区分同名需求，仅链接到对应岗位",()=>{
  const line={...ctx.team,reviews:[notice]};
  const html=teams.reviewNotices([line,{id:"other",name:"<别的产品>",reviews:[notice]}],ctx.roles,esc);
  assert.match(html,/href="#teams\/line\/R\/3\/product"/);
  assert.match(html,/href="#teams\/other\/R\/3\/product"/);
  assert.match(html,/&lt;别的产品>/);
  assert.doesNotMatch(html,/<别的产品>/);
  assert.equal(teams.reviewNotices([{...line,reviews:[]}],ctx.roles,esc),"");
});

test("复核弹窗仅按保存时的编号和指纹展开获授权的旧条目，不能串用同名记录",()=>{
  const {fields,...pin}=rule;
  const old={...stage,status:"stale",review_reason:"产品规则调整",references:[],revision:1,
    history:[{revision:1,status:"shared",fields:{rules:"自行编写的原文"},references:[pin]}]};
  const form=teams.teamEditBody(view,ctx,old,ui);
  assert.match(form,/仅限到店自提/);
  assert.match(form,/<textarea [^>]*>自行编写的原文<\/textarea>/);
  for (const changed of [{id:"other"},{digest:"revised"}]) {
    const mismatch={...view,memory:{items:[{...rule,...changed}]}};
    assert.doesNotMatch(teams.teamEditBody(mismatch,ctx,old,ui),/仅限到店自提/);
  }
});
