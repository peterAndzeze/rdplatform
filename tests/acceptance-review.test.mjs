import test from "node:test";
import assert from "node:assert/strict";
import {reviewPanel,reviewPayload,reviewBody,requiresCases} from "../web/acceptance-review.js";
import {gatePanel} from "../web/business-gate.js";
import {journeyState} from "../web/journey.js";

const esc=v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui={esc,time:v=>v,btn:(title,name,payload,style,visible=true)=>visible?name+" "+title:"",isOwner:()=>true,canEdit:()=>true};
function fixture(status="pending") {
  const item={id:"AC-10",repo:"fees",label:"会员 <img> 免运费",line:2,text_sha256:"a".repeat(64),
    function:"freight",args:[100,true],expected:0};
  const review={status,required:true,can_generate:status==="ready",can_review:status==="pending",
    version:3,requirement:"R",token:"opaque",cases:status==="ready"?[]:[item],repos:["fees","delivery"],
    criteria:[{id:item.id,line:2,text:item.label}],model:"local-qwen"};
  const rev={number:3,status:"confirmed",source:"# 验收\n- AC-10 会员 <img> 免运费",acceptance_review:review};
  const req={id:"R",active:3,title:"配送",project:"P",revisions:[rev]};
  const data={requirements:{R:req},actor:{role:"owner"},projects:{P:{id:"P",delivery_repositories_accessible:true}}};
  return {data,review,req,rev,item};
}
test("四岗共享同一版本的验收用例；历史、无权限和错位版本不能复核",()=>{
  const {req,rev,review}=fixture();
  for(const role of ["intake","product","engineering","qa"]) {
    const html=reviewPanel(req,rev,role,ui);
    assert.match(html,/ui:review_acceptance_cases/);
    assert.match(html,/freight/);
    assert.match(html,/&lt;img>/);
    assert.doesNotMatch(html,/opaque|<img>/);
  }
  assert.doesNotMatch(reviewPanel(req,rev,"qa",{...ui,isOwner:()=>false}),/ui:review_acceptance_cases/);
  review.can_review=false;
  assert.doesNotMatch(reviewPanel(req,rev,"qa",ui),/ui:review_acceptance_cases/);
  review.can_review=true;
  req.active=4;
  assert.doesNotMatch(reviewPanel(req,rev,"qa",ui),/ui:review_acceptance_cases/);
  review.version=5;
  assert.equal(reviewPanel(req,rev,"qa",ui),"");
});
test("未批准前从需求流程指向验收用例，不把模型提案当作已验证",()=>{
  const {req,rev,review,data}=fixture("ready");
  const nav=()=>journeyState(data,{page:"requirements",requirement:req.id,version:3});
  assert.match(reviewPanel(req,rev,null,ui),/generate_acceptance_cases/);
  for(const s of ["pending","generating","ready","blocked","failed","rejected"]) {
    review.status=s;
    assert.equal(requiresCases(req,rev),true);
    assert.equal(nav().next.control,"acceptance");
    assert.doesNotMatch(reviewPanel(req,rev,null,ui),/业务通过/);
  }
  review.status="approved";review.can_generate=false;
  assert.equal(requiresCases(req,rev),false);
  assert.equal(nav().next.control,"design");
  delete rev.acceptance_review;
  assert.equal(requiresCases(req,rev),false);
  assert.equal(reviewPanel(req,rev,null,ui),"");
});
test("复核只允许修改已授权的仓库、函数与输入输出，保留原文定位与令牌",()=>{
  const {item,review,rev}=fixture();
  const rows=[{repo:"delivery",function:"calc",args:'[30,"AA",true]',expected:'{"amount":0}',id:"AC-99",line:100}];
  const result=reviewPayload(review,"approve","  核对金额 ",rows);
  assert.deepEqual(result,{requirement:"R",version:3,token:"opaque",decision:"approve",note:"核对金额",
    cases:[{...item,repo:"delivery",function:"calc",args:[30,"AA",true],expected:{amount:0}}]});
  assert.deepEqual(review.cases[0],item);
  const body=reviewBody(rev,review,ui);
  assert.match(body,/第 2 行/);
  assert.doesNotMatch(body,/<img>|opaque/);
  for(const change of [{repo:"unknown"},{function:"x()"}, {args:"false"},{expected:"abc"},{expected:"1e409"}])
    assert.throws(()=>reviewPayload(review,"approve","",[{...rows[0],...change}]));
  assert.throws(()=>reviewPayload(review,"approve","",[]));
  assert.throws(()=>reviewPayload(review,"reject","  ",rows));
  assert.deepEqual(reviewPayload(review,"reject","材料有误",rows).cases,review.cases);
});
test("交付证据可回查复核后的函数、输入和期望，安全显示结构化内容",()=>{
  const {rev,review,req}=fixture("approved");
  review.cases[0].expected="<img>";
  const plan={profile:"reviewed-examples/v1",cases:review.cases};
  const run={requirement:req.id,version:3,status:"tracked_ready",business_gate:{plan,status:"pending"}};
  const html=gatePanel({req,rev,run,read:true},ui);
  assert.match(html,/freight/);assert.match(html,/100,true/);assert.match(html,/&lt;img>/);
  assert.doesNotMatch(html,/<img>|业务通过|ui:review_acceptance_cases/);
});
