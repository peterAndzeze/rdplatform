import test from "node:test";
import assert from "node:assert/strict";
import {businessFailure,gateState,gatePanel,gateSummary} from "../web/business-gate.js";
import {journeyState} from "../web/journey.js";
import {completionDialog,completionLabel,completionCard} from "../web/manual-completion.js";
import {spaceContext,spacePage} from "../web/product-space.js";
import {renderWorkbench} from "../web/workbench.js";

const esc=value=>String(value??"").replaceAll("&","&amp;").replaceAll('"',"&quot;").replaceAll("<","&lt;");
const ui={esc,btn:(name,verb)=>verb,time:t=>t,isOwner:()=>true,canEdit:()=>true,heading:()=>"",link:()=>""};
const plan={profile:"order",blocked:"",cases:[
  {id:"AC-01",repo:"orders",line:1,label:"保留券"},
  {id:"AC-02",repo:"stock",line:2,label:"重复释放库存"},
  {id:"AC-03",repo:"orders",line:3,label:"返券边界"},
]};
function sample(status="passed"){
  const commits=["orders","stock"].map((repo,i)=>({repo,base:"b".repeat(40),commit:String(i+1).repeat(40)}));
  const ticket={group:"g",commits,script_sha256:"a".repeat(64),plan_sha256:"b".repeat(64),stage:"test",at:"2026-02-01",
    template:{review:{passed:true,group:"g",script_sha256:"f".repeat(64)},test:{passed:true,group:"g",script_sha256:"f".repeat(64)}},
    passed:status==="passed",results:plan.cases.map(c=>({id:c.id,repo:c.repo,detail:"<invalid>",passed:c.id==="AC-01"||status==="passed"}))};
  const gate={plan,status,group:"g",history:[structuredClone(ticket)],script_sha256:ticket.script_sha256,plan_sha256:ticket.plan_sha256};
  const run={kind:"tracked",requirement:"R",version:1,key:"K",status:"tracked_verified",commit_group:{id:"g",commits},
    tasks:commits.map(c=>({repo:c.repo,base:c.base,change:{commit:c.commit}})),
    completion:{confirmation:{run:"K",version:1,group:"g"},current:null},business_gate:gate};
  const rev={number:1,business_plan:plan,source:"验收一\n<原文>\n返券",status:"confirmed"};
  const req={id:"R",active:1,project:"P",title:"部分取消",revisions:[rev]};
  const data={actor:{role:"owner"},projects:{P:{id:"P",name:"订单",delivery_repositories_accessible:true}},
    requirements:{R:req},runs:{K:run},product_teams:[{id:"T",name:"门店",projects:["P"]}]};
  return {gate,run,rev,data,req};
}
const journey=data=>journeyState(data,{page:"requirements",requirement:"R",version:1});
const product=data=>spacePage(data,spaceContext(data,["teams","T","space","P","tests"]),ui);

test("标准从原文逐行回查，角色能查看失败和历史，正文、回执按文本渲染",()=>{
  const {run,gate,rev,req}=sample("repairing");
  const planOnly=gatePanel({req,rev},ui);
  assert.match(planOnly,/AC-03/);
  assert.match(planOnly,/&lt;原文>/);
  for(const role of ["intake","product","engineering","qa"]){
    const panel=gatePanel({req,rev,run,role,read:true},ui);
    assert.match(panel,/data-bg-case="AC-02" data-result="failed"/);
    assert.match(panel,/自动返修/);
    assert.doesNotMatch(panel,/<invalid>|<原文>/);
    assert.match(panel,/&lt;invalid>/);
  }
  gate.history[0].group="old";
  const after=gatePanel({req,rev,run,read:true},ui);
  assert.match(after,/bg-history/);
  assert.doesNotMatch(after,/data-bg-case="AC-02" data-result="failed"/);
});

test("模板成功但业务失败或返修中，交付列表、旅程与完成表单不能放行",()=>{
  for(const status of ["pending","repairing","failed","blocked"]){
    const {run,data}=sample(status);
    assert.ok(!gateState(run).passed);
    assert.doesNotMatch(completionCard(run,ui),/ui:complete_delivery/);
    assert.doesNotMatch(completionLabel(run),/待确认上线/);
    assert.equal(completionDialog(run,"",()=>true,esc),undefined);
    const state=journey(data);
    assert.notEqual(state.steps.find(t=>t.name==="test").tone,"done");
    assert.notEqual(state.steps.find(t=>t.name==="online").status,"待确认");
    assert.doesNotMatch(product(data),/测试通过|已上线/);
    assert.match(gateSummary(run,ui),new RegExp('data-bg-status="'+status+'"'));
    data.workbench={projects:[{id:"P",name:"订单"}],items:[
      {id:"completion:K",path:"delivery/K",project:"P",kind:"confirmation",title:"部分取消"}]};
    data.delivery_metrics=[{run:"K",requirement:"R",project:"P",version:1,accepted:true}];
    assert.doesNotMatch(renderWorkbench(data,{},ui),/最近通过验收|确认上线/);
  }
});

test("过期组、错仓、遗漏或重复条款、不同脚本和版本不作为有效回执",()=>{
  for(const mutate of [r=>r.group="old",r=>r.commits[0].base="c".repeat(40),r=>r.commits[1].commit="c".repeat(40),
    r=>r.results.pop(),r=>r.results.reverse(),r=>r.results[1].detail="",r=>r.results[0]=r.results[1],r=>r.results[1].repo="orders",r=>r.results[2].passed=false,
    r=>r.plan_sha256="a".repeat(64),r=>r.script_sha256="b".repeat(64),r=>r.stage="review",r=>r.template.test.group="old"]){
    const {run,gate,data}=sample();
    mutate(gate.history[0]);
    assert.equal(gateState(run).passed,false);
    assert.equal(completionDialog(run,"",()=>true,esc),undefined);
    assert.doesNotMatch(product(data),/业务通过|测试通过/);
  }
  const {run,gate,data,req,rev}=sample();
  assert.equal(gateState(run).passed,true);
  assert.match(product(data),/测试通过/);
  assert.match(completionLabel(run),/待确认上线/);
  gate.history.push({...gate.history[0],group:"older"});
  assert.equal(gateState(run).passed,false);
  assert.doesNotMatch(gatePanel({req,rev:{...rev,number:2},run,read:true},ui),/invalid|业务通过/);
});

test("测试权限不足隐藏结果；历史无门禁的交付不改变操作",()=>{
  const {data,run,req,rev}=sample("failed");
  data.actor.role="viewer";
  assert.doesNotMatch(product(data),/AC-01|invalid|业务验收/);
  assert.doesNotMatch(gatePanel({req,rev,run,read:false},ui),/invalid|bg-history|自动返修|验收失败/);
  assert.equal(journey(data).steps.some(s=>s.name==="test"),false);
  delete run.business_gate;
  assert.equal(gateState(run),null);
  assert.match(completionLabel(run),/待确认上线/);
});

test("返修只引用同组、有匹配指纹的业务诊断，不输出模型输入或原始回执",()=>{
  const {gate,run}=sample("repairing");
  gate.history[0].digest="f".repeat(64);
  const failure={group:gate.group,receipt_sha256:gate.history[0].digest,
    script_sha256:gate.script_sha256,output:"privateOutput"};
  assert.match(businessFailure(run,failure,ui),/AC-02 · stock.+AC-03 · orders/);
  assert.doesNotMatch(businessFailure(run,failure,ui),/privateOutput|AC-01|<invalid>/);
  for(const change of [{group:"old"},{receipt_sha256:"0".repeat(64)},{script_sha256:"1".repeat(64)}]){
    assert.doesNotMatch(businessFailure(run,{...failure,...change},ui),/AC-02|orders|privateOutput/);
  }
  delete run.business_gate;
  assert.doesNotMatch(businessFailure(run,failure,ui),/AC-02|orders|privateOutput/);
});
