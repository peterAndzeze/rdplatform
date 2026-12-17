import test from "node:test";
import assert from "node:assert/strict";
import * as teams from "../web/teams.js";

const esc = x=>String(x ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, time:x=>x, btn:(_,name)=>name, isOwner:()=>true, canEdit:()=>true};
const role = {id:"product",name:"产品经理",output:"产品规格",roles:["产品"],fields:[{id:"rules",label:"业务规则",hint:"规则"}]};
const ctx = {team:{id:"line",name:"门店售后",positions:[]},requirement:{id:"R",title:"门店订单部分取消"},revision:{number:4},
  role,roles:[role],project:{id:"p",name:"门店"},projects:[{id:"p",name:"门店"},{id:"s",name:"订单后台"},{id:"m",name:"额外项目"}]};
const stage = {role:"product",status:"empty",revision:0,can_edit:true,can_share:false,history:[],
  blocked:"请先裁决规则冲突",suggestions:{},sources:[],references:[]};
const base = {product:"line",project:"p",requirement:"R",version:4,latest:true,editable:true,stages:[stage],
  memory:{items:[],reviews:[]}};

const conflict = {id:"C",subject:"券有效期",origin:"门店 v3 <归档>",old:"按首次受理时间",new:"按最终完成时间",
  can_decide:true,can_propose:false,decision:null};
const decision={choice:"new",rule:conflict.new,reason:"按新约定 <复核>",by:"产品同学",at:"今天",revision:1};
const chosen={...conflict,decision,can_propose:true};
const approval={id:"A",subject:"券有效期",rule:conflict.new,target:"s",target_name:"订单后台",status:"pending",
  applicant:"产品同学",at:"今天",scope:"仅限预售订单",keyword:"分行退款",can_review:true,can_withdraw:false};
const view={...base,governance:{token:"server-bound",conflicts:[conflict],targets:[ctx.projects[1]],promotions:[],history:[]}};
const withChanges=values=>({...view,governance:{...view.governance,...values}});

test("未裁决只在授权时开放新旧对照操作，依据与选择均明确",()=>{
  const html=teams.teamOutput(view,ctx,ui);
  assert.match(html,/data-rule="conflict"/);
  assert.match(html,/按首次受理时间/);
  assert.match(html,/按最终完成时间/);
  assert.match(html,/门店 v3 &lt;归档>/);
  assert.match(html,/data-rule="resolve"/);
  assert.doesNotMatch(html,/data-rule="promote"|<归档>|server-bound/);
  const blocked=withChanges({conflicts:[{...conflict,can_decide:false}]});
  assert.doesNotMatch(teams.teamOutput(blocked,ctx,ui),/data-rule="resolve"/);
  assert.doesNotMatch(teams.teamOutput({...view,latest:false},ctx,ui),/data-rule="resolve"/);
  const body=teams.ruleForm("resolve",conflict,view,ctx,ui);
  assert.match(body,/name="choice" value="new"/);
  assert.match(body,/name="choice" value="old"/);
  assert.doesNotMatch(body,/checked|server-bound/);
});

test("已裁决规则有修订与理由，晋升必须显式选定白名单项目",()=>{
  const ruled=withChanges({conflicts:[chosen],history:[{...decision,subject:"券有效期"}]});
  const html=teams.teamOutput(ruled,ctx,ui);
  assert.match(html,/data-rule="history"/);
  assert.match(html,/按新约定 &lt;复核>/);
  assert.match(html,/产品同学/);
  assert.match(html,/data-rule="promote"/);
  const form=teams.ruleForm("promote",chosen,ruled,ctx,ui);
  assert.match(form,/<option value="">/);
  assert.match(form,/<option value="s">订单后台/);
  assert.doesNotMatch(form,/额外项目|<option value="p"|selected/);
  assert.match(form,/按最终完成时间/);
  assert.doesNotMatch(form,/按首次受理时间|按新约定/);
});

test("同主题已生效或待审批的项目不重复申请，可申请其他已授权项目",()=>{
  const state=changes=>withChanges({conflicts:[chosen],promotions:[{...approval,...changes}]});
  const multiple={...view, governance:{...state({}).governance,targets:ctx.projects}};
  for(const status of ["pending","active"]) assert.doesNotMatch(teams.teamOutput(state({status}),ctx,ui),/data-rule="promote"/);
  for(const status of ["stale","withdrawn","rejected"]) assert.match(teams.teamOutput(state({status}),ctx,ui),/data-rule="promote"/);
  assert.match(teams.teamOutput(state({subject:"其他规则"}),ctx,ui),/data-rule="promote"/);
  const form=teams.ruleForm("promote",chosen,multiple,ctx,ui);
  assert.match(form,/<option value="m">额外项目/);
  assert.doesNotMatch(form,/订单后台|<option value="p"/);
});

test("申请、裁决和评审只提交本次服务端快照关联的指定字段",()=>{
  const values=new Map([["choice","new"],["reason"," 券过期判定 "],["conflict","假编号"],["rule","篡改"],
    ["target","s"],["scope"," 会员订单 "],["keyword","取消退款"],["note"," 适用 "],["action","approve"]]);
  const fixed={requirement:"R",version:4,token:"server-bound"};
  assert.deepEqual(teams.rulePayload("resolve",conflict,view,values),{...fixed,conflict:"C",choice:"new",reason:"券过期判定"});
  assert.deepEqual(teams.rulePayload("promote",chosen,view,values),{...fixed,conflict:"C",target:"s",scope:"会员订单",keyword:"取消退款"});
  assert.deepEqual(teams.rulePayload("reject",approval,view,values),{...fixed,promotion:"A",action:"reject",note:"适用"});
});

test("申请人、审批人与停用者按服务端权限看到不同入口，过期记录不可再处理",()=>{
  const row=changes=>teams.teamOutput(withChanges({promotions:[{...approval,...changes}]}),ctx,ui);
  assert.match(row({}),/data-rule="approve"/);
  assert.match(row({}),/data-rule="reject"/);
  assert.doesNotMatch(row({can_review:false}),/data-rule="approve"|data-rule="reject"/);
  assert.match(row({status:"active",can_review:false,can_withdraw:true}),/data-rule="withdraw"/);
  assert.doesNotMatch(row({status:"stale"}),/data-rule="withdraw"|data-rule="approve"/);
  const form=teams.ruleForm("approve",approval,view,ctx,ui);
  for (const value of [approval.scope,approval.target_name,approval.keyword,approval.rule]) assert.ok(form.includes(value));
});

test("目标项目只显示获批规则、范围与关键词，不会暴露来源项目、版本、链接或原作者",()=>{
  const ref={kind:"promotion",project:"p",title:"券有效期",label:"跨项目规则",current:true,
    requirement:"私有来源",version:3,revision:99,fields:{业务规则:"到期时钟",适用范围:"仅限到店",匹配关键词:"退款",作者:"不可展开的来源"}};
  const history={author:{name:"编辑"},revision:1,status:"shared",fields:{},references:[ref]};
  const target={...base,stages:[{...stage,history:[history],references:[ref]}]};
  for(const html of [teams.teamOutput(target,ctx,ui), teams.memoryResults([ref],ctx,ui,{kind:"promotion",query:"退款"})]) {
    assert.match(html,/到期时钟/);
    assert.match(html,/仅限到店/);
    assert.match(html,/data-kind="promotion"/);
    assert.doesNotMatch(html,/私有来源|v3|第 99 版|不可展开的来源|data-memory="source"|undefined|null/);
  }
});

test("编辑产品规格时只在主动选择后替换被否决的独立行，保留其他内容且不重复写入",()=>{
  const ruled=withChanges({conflicts:[chosen]});
  assert.match(teams.teamEditBody(ruled,ctx,stage,ui),/data-rule="insert"/);
  assert.doesNotMatch(teams.teamEditBody(view,ctx,stage,ui),/data-rule="insert"/);
  const revised=teams.insertRuling("按件退款\n- 按首次受理时间\n保留原记录",chosen);
  assert.equal(revised,"按件退款\n- 按最终完成时间\n保留原记录");
  assert.equal(teams.insertRuling(revised,chosen),revised);
  assert.equal(teams.insertRuling("",chosen),"按最终完成时间");
  assert.equal(teams.insertRuling("已有正文",chosen),"已有正文\n按最终完成时间");
});
