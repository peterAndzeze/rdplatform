import test from "node:test";
import assert from "node:assert/strict";
import * as review from "../web/acceptance-review.js";
import {gateState,gatePanel} from "../web/business-gate.js";
import {completionDialog} from "../web/manual-completion.js";

const esc=v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui={esc,time:v=>v,btn:(title,name,payload,style,visible=true)=>visible?name+" "+title:"",isOwner:()=>true,canEdit:()=>true};
const faults=["timeout_before","timeout_after","duplicate","rollback"];
const profile="java-transaction/v1";
function sample(){
  const criteria=[{id:"AC-01",text:"退款 1200 分 <img>",line:2},{id:"AC-02",text:"释放库存 2 件",line:3}];
  const cases=criteria.flatMap((c,i)=>faults.map((fault,j)=>{
    const value=i?2:1200;
    return {id:c.id+"-"+j,criterion:c.id,fault,line:c.line,label:c.text,effect:i?"库存":"退款",
      function:"apply",repo:i?"stock":"refund",args:[fault,value],expected:value};
  }));
  const info={profile,status:"pending",can_review:true,can_generate:false,criteria,cases,version:1,requirement:"R",
    token:"proofToken",required:true,repos:["stock","refund"]};
  const rev={number:1,status:"confirmed",source:"## 验收标准\n- 退款 1200 分 <img>\n- 释放库存 2 件",acceptance_review:info};
  const req={id:"R",active:1,revisions:[rev]};
  const commits=info.repos.map(repo=>({repo,commit:"a".repeat(40),base:"b".repeat(40)}));
  const ticket={group:"g",commits,script_sha256:"a".repeat(64),plan_sha256:"b".repeat(64),stage:"test",at:"2026-02-01",
    template:{review:{passed:true,group:"g",script_sha256:"f".repeat(64)},test:{passed:true,group:"g",script_sha256:"f".repeat(64)}},
    passed:true,results:cases.map(c=>({id:c.id,repo:c.repo,detail:"已验证",passed:true,evidence:{
      local_count:1,external_count:1,local_total:c.expected,external_total:c.expected,control_passed:true,
      operation_id:`e45fc693-c84c-4b09-acdc-f41d12055c7${faults.indexOf(c.fault)}`,
      attempts:c.fault.startsWith("timeout")?2:1,requests:c.fault.startsWith("timeout")?1:2,acknowledged:1,rolled_back:c.fault==="rollback",timed_out:c.fault.startsWith("timeout"),
      intermediate_local:c.fault.startsWith("timeout")?1:0,intermediate_external:c.fault==="timeout_after"?1:0,
    }}))};
  const plan={profile,cases};
  const run={key:"K",requirement:"R",version:1,status:"tracked_verified",commit_group:{id:"g",commits},tasks:commits,
    business_gate:{plan,group:"g",history:[ticket],script_sha256:ticket.script_sha256,plan_sha256:ticket.plan_sha256,status:"passed"},
    completion:{confirmation:{run:"K",version:1,group:"g"}}};
  return {req,rev,info,run,ticket};
}
test("四岗共用同一份事务验收，原文与补齐的边界分开展示",()=>{
  const {req,rev,info}=sample();
  for(const role of ["intake","product","engineering","qa"]){
    const panel=review.reviewPanel(req,rev,role,ui);
    assert.match(panel,/2 项标准/);
    assert.match(panel,/8 条用例/);
    assert.match(panel,/Java/);
    assert.match(panel,/复核用例/);
    for(const label of ["入账前超时","入账后超时","重复请求","事务回滚","Effect.java","&lt;img>"])
      assert.ok(panel.includes(label),label);
    assert.doesNotMatch(panel,/<img>|service\.py|proofToken|undefined/);
  }
  Object.assign(info,{status:"ready",can_generate:true,can_review:false,cases:[]});
  const empty=review.reviewPanel(req,rev,"qa",ui);
  assert.match(empty,/本机 Qwen/);assert.match(empty,/补齐/);assert.match(empty,/generate_acceptance_cases/);
  assert.doesNotMatch(empty,/ui:review_acceptance_cases|undefined/);
});
test("Java 用例复核以原文分组，只能整组批准或带原因退回，缺失或重复边界不得批准",()=>{
  const {rev,info}=sample();
  const body=review.reviewBody(rev,info,ui);
  assert.match(body,/入账后超时/);assert.match(body,/&lt;img>/);
  assert.doesNotMatch(body,/name="(repo|function|args|expected)"|proofToken|<img>/);
  const rows=info.cases.map(c=>({...c,expected:0}));
  const payload=review.reviewPayload(info,"approve","已核对",rows);
  assert.equal(payload.token,info.token);
  assert.deepEqual(payload.cases,info.cases);
  assert.throws(()=>review.reviewPayload(info,"reject"," ",[]));
  for(const cases of [info.cases.slice(1),info.cases.slice(0,4),[info.cases[1],...info.cases.slice(1)]]){
    const bad={...info,cases};
    assert.throws(()=>review.reviewPayload(bad,"approve","",rows));
    assert.equal(review.reviewPayload(bad,"reject","重新生成",[]).decision,"reject");
  }
});
test("Java 授权限定当前每个交付仓库的 Effect.java，旧方案仍可自行指定",()=>{
  const {run}=sample();
  assert.equal(review.transactionPaths(run),"stock:Effect.java\nrefund:Effect.java");
  run.tasks.pop();assert.equal(review.transactionPaths(run),"Effect.java");
  delete run.business_gate;assert.equal(review.transactionPaths(run),null);
});
test("测试与返修历史可回查两个账本的计数、数量、故障和重试，旧组不充当本组回执",()=>{
  const {req,rev,run,ticket}=sample();
  const fail=structuredClone(ticket);
  fail.group="old";fail.passed=false;fail.results[0].passed=false;
  fail.results[0].evidence.external_count=2;
  fail.results[0].detail="重复执行 <img>";
  run.business_gate.history.unshift(fail);
  assert.equal(gateState(run).passed,true);
  const panel=gatePanel({req,rev,run,read:true},ui);
  for(const label of ["数据库","接口沙箱","重复执行 &lt;img>","请求","异键","e45fc693-c84c-4b09-acdc-f41d12055c70","历次验证","入账后超时","1200","业务通过"])
    assert.ok(panel.includes(label),label);
  assert.doesNotMatch(panel,/service\.py|<img>|undefined/);
  const denied=gatePanel({req,rev,run,read:false},ui);
  assert.doesNotMatch(denied,/1200|历次验证|重试/);
  for(const change of [null,{external_total:0},{external_count:2},{local_count:0},{local_total:0},{control_passed:false},{timed_out:false},{intermediate_local:0},{intermediate_external:1},{attempts:1},{requests:2},{acknowledged:0},{operation_id:""},{operation_id:"e45fc693-c84c-1b09-acdc-f41d12055c70"},{operation_id:"e45fc693-c84c-4b09-acdc-f41d12055c71"}]){
    const copy=structuredClone(run),result=copy.business_gate.history.at(-1).results[0];
    result.evidence=change&&{...result.evidence,...change};
    assert.equal(gateState(copy).status,"stale");
    assert.equal(completionDialog(copy,"",()=>true,esc),undefined);
  }
  ticket.results[3].evidence.rolled_back=false;
  assert.equal(gateState(run).passed,false);
});

test("同故障的跨仓请求编号一致，不同故障的请求编号不得复用",()=>{
  const {run,ticket}=sample();
  const receipt=ticket.results.map(r=>r.evidence);
  assert.equal(gateState(run).passed,true);
  receipt[4].operation_id=receipt[1].operation_id;
  assert.equal(gateState(run).passed,false);
  receipt[0].operation_id=receipt[1].operation_id;
  assert.equal(gateState(run).passed,false);
});
