import test from "node:test";
import assert from "node:assert/strict";
import {reviewPanel,reviewPayload,reviewBody,transactionPaths} from "../web/acceptance-review.js";
import {gatePanel,gateState,holdsCompletion} from "../web/business-gate.js";

const esc=v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui={esc,time:v=>v,btn:(title,name,payload,style,show=true)=>show?title:"",isOwner:()=>true,canEdit:()=>true};
const profile="spring-mysql/v1";
const faults=["timeout_before","timeout_after","duplicate","rollback","restart"];
const path="src/main/java/rd/EffectService.java";
function fixture(){
  const repos=["refund","stock","coupon"];
  const criteria=["退款 1200 分","释放库存 2 件","返券 1 张"].map((text,i)=>({id:"AC-0"+(i+1),line:i+1,text}));
  const cases=criteria.flatMap((c,i)=>faults.map((fault,j)=>{
    const expected=[1200,2,1][i];
    return {id:c.id+"-"+j,criterion:c.id,fault,line:c.line,label:c.text,effect:c.text.split(" ")[0],
      function:"apply",repo:repos[i],args:[fault,expected],expected};
  }));
  const info={profile,status:"pending",can_review:true,criteria,cases,version:1,requirement:"R",token:"opaque",required:true,repos};
  const rev={number:1,status:"confirmed",source:criteria.map(c=>c.text).join("\n"),acceptance_review:info};
  const req={id:"R",active:1,revisions:[rev]};
  const commits=repos.map(repo=>({repo,commit:"a".repeat(40),base:"b".repeat(40)}));
  const results=cases.map(c=>{
    const timeout=c.fault.startsWith("timeout"),restart=c.fault==="restart";
    return {id:c.id,repo:c.repo,detail:"完成对账",passed:true,evidence:{
      local_count:1,external_count:1,local_total:c.expected,external_total:c.expected,control_passed:true,
      operation_id:`e45fc693-c84c-4b09-acdc-f41d12055c7${faults.indexOf(c.fault)}`,
      attempts:timeout?2:1,requests:c.fault==="duplicate"?4:c.fault==="rollback"?2:1,acknowledged:1,
      rolled_back:c.fault==="rollback",timed_out:timeout,intermediate_local:timeout||restart?1:0,
      intermediate_external:c.fault==="timeout_after"?1:0,restarts:restart?1:0,pending:0,
      runtime:"Spring Boot",database:"MySQL",sandbox:"MockWebServer",intermediate_pending:timeout||restart?1:0
    }};
  });
  const check={passed:true,group:"group",script_sha256:"a".repeat(64)};
  const ticket={group:"group",commits,results,passed:true,stage:"test",template:{review:check,test:check},
    script_sha256:"c".repeat(64),plan_sha256:"b".repeat(64)};
  const plan={profile,cases};
  const run={key:"K",requirement:"R",version:1,status:"tracked_verified",commit_group:{id:"group",commits},tasks:commits,
    business_gate:{plan,group:"group",history:[ticket],script_sha256:ticket.script_sha256,plan_sha256:ticket.plan_sha256,status:"passed"}};
  return {req,rev,info,run,ticket};
}

test("独立 Spring 服务 · 四岗共用同一原文和五个边界，固定授权到各仓服务实现",()=>{
  const {req,rev,info,run}=fixture();
  assert.equal(transactionPaths(run),info.repos.map(repo=>repo+":"+path).join("\n"));
  const guidance=new Set();
  for(const role of ["intake","product","engineering","qa"]){
    const panel=reviewPanel(req,rev,role,ui);
    for(const text of ["Spring Boot","服务重启","并发重试","15 条用例","复核用例",path])assert.ok(panel.includes(text),text);
    assert.doesNotMatch(panel,/Effect\.java|opaque|undefined/);
    guidance.add(panel.match(/class="ar-tip"[^>]*>([^<]+)/)[1]);
  }
  assert.equal(guidance.size,4);
  info.status="ready";info.cases=[];info.can_generate=true;
  assert.match(reviewPanel(req,rev,"engineering",ui),/5 类/);
});

test("整组复核 · 缺失重启用例、错用金额、重复仓库或降为四类时拒绝批准",()=>{
  const {rev,info}=fixture();
  const body=reviewBody(rev,info,ui);
  for(const label of ["5 类","服务重启","4 路","MySQL","1200 分",path])assert.ok(body.includes(label),label);
  assert.doesNotMatch(body,/name="(args|repo|expected|function)"|Effect\.java|opaque/);
  const original=info.cases;
  assert.deepEqual(reviewPayload(info,"approve","复核",[]).cases,original);
  for(const cases of [original.filter(c=>c.fault!=="restart"),original.slice(1),
      original.map(c=>c.fault==="restart"?{...c,expected:0}:c),original.map(c=>({...c,repo:"stock"}))]){
    assert.throws(()=>reviewPayload({...info,cases},"approve","",[]));
    assert.equal(reviewPayload({...info,cases},"reject","需重新核对",[]).decision,"reject");
  }
});

test("对账 · 展开重启中间态，追溯失败轮次，权限受限时无泄漏",()=>{
  const {req,rev,run,ticket}=fixture();
  const first=structuredClone(ticket);
  first.group="previous";first.passed=false;
  first.results[4].passed=false;
  first.results[4].detail="未补发 <img>";
  Object.assign(first.results[4].evidence,{external_count:0,pending:1,sandbox:"<img>"});
  run.business_gate.history.unshift(first);
  assert.ok(gateState(run).passed);
  const html=gatePanel({req,rev,run,read:true},ui);
  for(const label of ["服务重启","重启前","待补发 1 笔","15 / 15 项通过","历次验证","接口契约联调通过","MockWebServer","MySQL","未补发 &lt;img>",path])
    assert.ok(html.includes(label),label);
  assert.doesNotMatch(html,/<img>|Effect\.java|undefined|模板联调|模板脚本/);
  rev.business_plan=run.business_gate.plan;
  assert.equal(gatePanel({req,rev,run,read:false},ui),"");
  run.status="scope_limited";
  assert.equal(gatePanel({req,rev,run,read:true},ui),"");
});

test("回执 · 重启、并发、事务回滚或跨仓请求证据不完整不能确认上线",()=>{
  for(const [index,diff] of [[4,{intermediate_pending:0}],[4,{restarts:0}],[4,{pending:1}],[4,{intermediate_local:0}],[2,{requests:1}],
      [3,{rolled_back:false}],[3,{intermediate_external:1}],[0,{timed_out:false}],[0,{external_count:2}],
      [1,{runtime:""}],[1,{database:"H2"}],[1,{sandbox:""}],[4,{operation_id:"e45fc693-c84c-4b09-acdc-f41d12055c70"}]]){
    const {run,ticket}=fixture();
    Object.assign(ticket.results[index].evidence,diff);
    assert.equal(gateState(run).status,"stale",JSON.stringify(diff));
    assert.equal(holdsCompletion(run),true);
  }
});

test("按同类故障跨仓对账，返修中可只看失败用例，历史失败不计入当前组",()=>{
  const {req,rev,run,ticket}=fixture();
  const render=()=>gatePanel({req,rev,run,read:true},ui);
  const passed=render();
  assert.match(passed,/data-bg-filter/);
  assert.equal(passed.match(/data-fault="restart"/g)?.length,3);
  assert.doesNotMatch(passed,/仅看失败/);
  ticket.results[4].passed=false;
  ticket.passed=false;
  run.business_gate.status="repairing";
  assert.match(render(),/仅看失败 · 1/);
});

test("更新验收回执后应保持同一需求版本的筛选，不能套用其他方案的结果",()=>{
  const {run,req,rev}=fixture();
  assert.match(gatePanel({req,rev,run,read:true},ui),/data-bg-filter="R-1"/);
  run.business_gate.profile=profile;
  run.business_gate.plan.profile="reviewed-examples/v1";
  assert.equal(gateState(run).status,"stale");
});
