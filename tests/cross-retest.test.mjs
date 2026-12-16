import test from "node:test";
import assert from "node:assert/strict";
import {crossRetestPanel} from "../web/cross-retest.js";
import {releaseEvidenceCard,releaseVerdict} from "../web/release-evidence.js";

const esc = v=>String(v ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc,time:esc,empty:esc,card:(title,body,tag)=>tag+body,btn:(label,name,args)=>
  '<button data-action="'+name+'" data-payload="'+esc(JSON.stringify(args))+'">'+label+'</button>'};
const view = {run:"req-a-v1",name:"订单中心",project:"P-1",group:"CG-"+"1".repeat(64)};
const row = {id:"a".repeat(64),proof:"c".repeat(64),status:"ready",action:"create",run:"req-z-v2",
  name:"门店收银",project:"P-2",requirement:"REQ-Z",title:"门店订单部分取消",version:2,
  links:[{value:"POST /cancel",risk:true,provider:"orders",consumer:"store"}],scenarios:["AC-03"],
  cases:[{id:"AC-03",title:"小票显示剩余三件"}],
  group:"CG-"+"2".repeat(64),source_commits:[{repo:"orders",commit:"a".repeat(40)}],
  target_commits:[{repo:"store",commit:"b".repeat(64)}],employee:"测试员",suite:"跨项目退款校验"};
const receipt = {passed:true,elapsed_ms:240,at:"2026-12-16",group:"CG-"+"3".repeat(64),error:"",
  scenarios:[{id:"AC-03",passed:true},{id:"AC-04",passed:true}]};
const draw = (props={}, extra={})=>crossRetestPanel({...view,rows:[{...row,...props}],...extra},ui);

test("the fixed delivery opens a separate on-demand view only for the source project",()=>{
  const run={key:view.run,release_evidence:{group:view.group,contracts:[{kind:"route",value:"POST /cancel"}]}};
  const project={mode:"existing",reviewed_services:1,delivery_repositories_accessible:true};
  const render=(changes={})=>releaseEvidenceCard(run,{...ui,project:{...project,...changes}});
  assert.match(render(),/data-action="preview_cross_retest"/);
  assert.doesNotMatch(render(),/execute_cross_retest|create_cross_retest/);
  for (const patch of [{mode:"new"},{delivery_repositories_accessible:false},{reviewed_services:0}])
    assert.doesNotMatch(render(patch),/preview_cross_retest/);
  run.release_evidence.contracts[0].kind="subscribe";
  assert.doesNotMatch(render(),/preview_cross_retest/);
  run.release_evidence.contracts[0].kind="publish";
  assert.match(render(),/preview_cross_retest/);
  run.release_evidence.group=null;
  assert.doesNotMatch(render(),/preview_cross_retest/);
});

test("a separately authorized cross-project block is visible without exposing the target",()=>{
  const run={key:view.run,completion:{cross_retest_blocked:true},release_evidence:{group:view.group,passed:true,
    contracts:[{kind:"route",passed:true}]}};
  const render=()=>releaseEvidenceCard(run,ui);
  assert.match(render(),/badge danger">跨项目复验失败/);
  assert.match(render(),/项目内核对通过/);
  assert.doesNotMatch(render(),/交付前核对通过|门店收银/);
  assert.match(releaseVerdict(run,()=>"ok"),/跨项目复验失败/);
  run.completion={reason:"跨项目复验",cross_retest_blocked:"true"};
  assert.doesNotMatch(render(),/跨项目复验失败/);
});

test("consumer impact keeps both immutable groups and the affected scenario in view",()=>{
  const body=draw();
  for (const s of [view.name,row.name,row.title,row.employee,row.suite,view.group,row.group,
    "POST /cancel","AC-03",row.source_commits[0].commit,row.target_commits[0].commit,
    "#delivery/req-z-v2/section/acceptance","#requirements/REQ-Z/2","data-retest-commits",
    "create_cross_retest","生成复验任务",esc(JSON.stringify({run:view.run,id:row.id,proof:row.proof}))])
    assert.ok(body.includes(s),s);
  assert.match(body,/小票显示剩余三件/);
  assert.doesNotMatch(body,/execute_cross_retest/);
  const task=draw({status:"queued",action:"execute",task:"T-12"});
  assert.match(task,/T-12/);
  assert.match(task,/execute_cross_retest/);
  assert.doesNotMatch(task,/create_cross_retest/);
});

test("the latest full receipt is distinct from the affected subset and earlier failures",()=>{
  const failure={...receipt,passed:false,scenarios:[{id:"AC-03",passed:false}],error:"退款计算不符"};
  const failed=draw({status:"failed",task:"T-12",action:"execute",receipt:failure});
  assert.match(failed,/重新复验/);
  assert.match(crossRetestPanel({...view,rows:[]},{...ui,crossRetestBlocked:true}),/本组不能标记完成/);
  assert.doesNotMatch(draw({status:"failed",action:"",receipt:failure,reason:"历史交付仅供查看"}),/本组不能标记完成/);
  assert.match(failed,/AC-03 · 失败<\/span>小票显示剩余三件/);
  assert.doesNotMatch(failed,/class="cr-case"/);
  assert.match(failed,/退款计算不符/);
  const body=draw({status:"passed",action:"",receipt,history:[failure]});
  assert.match(body,/复验通过/);
  assert.match(body,/data-retest-scenario="AC-04"/);
  assert.match(body,/随套件执行/);
  assert.match(body,/data-retest-history/);
  assert.match(body,/240 ms/);
  assert.ok(body.includes(receipt.group));
  assert.doesNotMatch(body,/execute_cross_retest|create_cross_retest/);
});

test("invalid, incomplete or contradictory receipts cannot claim success",()=>{
  for (const invalid of [null,{...receipt,passed:"true"},{...receipt,group:""},{...receipt,error:"回执有误"},
    {...receipt,scenarios:[]},{...receipt,scenarios:[receipt.scenarios[1]]},
    {...receipt,scenarios:[receipt.scenarios[0],receipt.scenarios[0]]},
    {...receipt,scenarios:[{id:"AC-03",passed:1}]},{...receipt,scenarios:[{id:"AC-03",passed:false}]}])
    assert.doesNotMatch(draw({status:"passed",receipt:invalid}),/复验通过|badge success/);
});

test("missing permission, stale tasks and incomplete data never embed a write proof",()=>{
  for (const props of [{proof:null},{action:""},{action:"execute"},{status:"unavailable"},
    {status:"queued",action:"execute",proof:null},{status:"failed",action:"",reason:"历史交付仅供查看"}]) {
    const body=draw(props);
    assert.doesNotMatch(body,/create_cross_retest|execute_cross_retest/);
    assert.ok(!body.includes(row.proof));
  }
  assert.match(draw({status:"unavailable",reason:"暂无联调配置",group:"",target_commits:[]}),/暂无联调配置/);
  assert.match(draw({}, {rows:[]}),/跨项目依赖/);
});

test("names, receipts and link targets are treated as data and raw logs are never echoed",()=>{
  const raw='"><img src=x onerror=1>';
  const body=draw({name:raw,title:raw,cases:[{id:"AC-03",title:raw}],run:"a/b?x",requirement:"x/y",reason:raw,
    links:[{value:raw,provider:raw,consumer:raw}],employee:raw,suite:raw,task:raw,
    target_commits:[{repo:raw,commit:raw}],receipt:{...receipt,passed:false,error:raw,output:"secret-output"}},
    {name:raw,message:raw});
  assert.doesNotMatch(body,/<img|secret-output/);
  assert.match(body,/&lt;img/);
  assert.match(body,/#delivery\/a%2Fb%3Fx\/section\/acceptance/);
  assert.match(body,/#requirements\/x%2Fy\/2/);
});
