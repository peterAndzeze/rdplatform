import assert from "node:assert/strict";
import test from "node:test";
import {activeRelease, bindCanaryOption, liveGroup, releaseEvidenceCard, releaseVerdict, reuseOption, serviceRollout,
  stagedServicesOption} from "../web/release-evidence.js";

const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll('"',"&quot;").replaceAll("<","&lt;").replaceAll(">","&gt;");
const ui = {esc, card:(title, body, tag, note) => [title, tag, note, body].join("\n"), time:value=>value};
const repo = (name, pull) => ({repo:name, repository:"retail/"+name, pull, commit:"f".repeat(40),
  ci:["review","test"].map((stage,i)=>({stage,id:420+i,workflow_id:24,run_attempt:2,conclusion:"success"}))});
const group = "CG-" + "c".repeat(64);
const run = () => ({key:"run-1", requirement:"REQ-1", version:2, release_evidence:{
  group, repositories:[repo("store-order",7), repo("stock",8)], passed:true,
  contracts:[{repo:"stock",kind:"route",value:"POST /return",id:"c1",passed:true,path:"api.py",line:12}],
  scenarios:[{id:"AC-03", title:"仅退未核销的行", review:true, test:true, deployment:false}],
  releases:[{id:"D2", group, status:"rolled_back",at:"2026-12-15T10:00:00Z",
    rollback:{target:"D1",group:"CG-previous",passed:true}, scenarios:[{id:"AC-03",passed:false}]}],
  history:[{group:"CG-failed",stage:"review",passed:false,error:"接口被移除",round:1,at:"2026-12-15T09:00:00Z"}]
}});

test("service staging is an explicit first-launch choice for a reviewed multi-repository run",()=>{
  const data={...run(),tasks:[{},{}],requirement_design:{}};
  const html=stagedServicesOption(data, false);
  assert.match(html,/name="staged_services"/);
  assert.match(html,/验收通过后整组切换/);
  assert.doesNotMatch(html,/checked/);
  assert.equal(stagedServicesOption(data, true),"");
  for(const change of [{tasks:[{}]},{release_evidence:null},{requirement_design:null},{workflow:{}}])
    assert.equal(stagedServicesOption({...data,...change}, false),"");
});

function staged() {
  const data=run();
  data.workflow={staged_services:true};
  data.status="tracked_verified";
  data.release_evidence.releases[0].rollout={traffic:"restored",reverted:["store-order","stock"],services:[
    {repo:"stock",commit:"f".repeat(40),requires:[],status:"reverted",elapsed_ms:0},
    {repo:"store-order",commit:"a".repeat(64),requires:["stock"],status:"reverted",elapsed_ms:71}
  ]};
  return data;
}

test("canary routing needs explicit staging, and removing staging clears the selection",()=>{
  const html=stagedServicesOption({...run(),tasks:[{},{}],requirement_design:{}}, false);
  assert.match(html,/name="canary_enabled"[^>]+disabled/);
  for (const text of ["灰度发布","10%","50%","本机测试网关","5 分钟","20 次请求"]) assert.ok(html.includes(text),text);
  const staged_services=Object.assign(new EventTarget(),{checked:false});
  const canary_enabled={checked:false,disabled:true};
  bindCanaryOption({elements:{staged_services,canary_enabled}});
  staged_services.checked=true;
  staged_services.dispatchEvent(new Event("change"));
  assert.equal(canary_enabled.disabled,false);
  assert.equal(canary_enabled.checked,false);
  canary_enabled.checked=true;
  staged_services.checked=false;
  staged_services.dispatchEvent(new Event("change"));
  assert.equal(canary_enabled.disabled,true);
  assert.equal(canary_enabled.checked,false);
  bindCanaryOption({elements:{}});
});

function canaryExample() {
  const data=staged(), release=data.release_evidence.releases[0];
  data.workflow.canary_enabled=true;
  Object.assign(release,{status:"accepting",previous:"D1",rollback:null,scenarios:[{id:"AC-03",passed:true}]});
  const canary={state:"observing",weight:50,windows:[
    {weight:10,total:20,candidate:2,errors:0,max_ms:40,started_at:release.at,closed_at:release.at},
    {weight:50,total:6,candidate:3,errors:0,max_ms:86,started_at:release.at}
  ]};
  Object.assign(release.rollout,{traffic:"held",reverted:[],canary});
  for(const service of release.rollout.services) service.status="ready";
  const environment={active:"D1",healthy:"D1",releases:{D1:{status:"passed",group:{id:"CG-old"}},
    D2:{...release,group:{id:group}}}};
  return {data,release,canary,environment};
}

test("only an active observation displays both groups and the current request window",()=>{
  const {data,environment,release}=canaryExample();
  const html=releaseEvidenceCard(data,{...ui,environment});
  for(const text of ["灰度观察中","上版 50%","候选 50%", "10%", "20/20", "6/20", "86 ms","CG-old",group])
    assert.ok(html.includes(text),text);
  assert.match(releaseVerdict(data,String),/灰度观察中/);
  assert.doesNotMatch(html,/保持上版|部署通过|已整组切换/);
  assert.ok(liveGroup(environment,ui).includes(group));
  delete environment.releases.D2;
  assert.ok(!liveGroup(environment,ui).includes(group));
  assert.doesNotMatch(serviceRollout(release,ui),/当前运行组/);
});

test("a stopped window records its escaped alert once and waits for a separate recovery proof",()=>{
  const {data,release,canary}=canaryExample();
  const reason="响应 <503> 异常";
  Object.assign(canary,{state:"stopped",weight:0,alert:{at:release.at,reason}});
  Object.assign(canary.windows[1],{total:5,errors:1,closed_at:release.at});
  release.rollout.error=reason;
  release.status="rolling_back";
  const html=serviceRollout(release,ui);
  for(const text of ["灰度告警","已停止扩量","候选 0%","错误 1","响应 &lt;503&gt; 异常"]) assert.ok(html.includes(text),text);
  assert.equal(html.split("响应 &lt;503&gt; 异常").length,2);
  assert.doesNotMatch(html,/恢复上版|恢复验证通过|<503>/);
  release.status="rolled_back";
  release.rollout.traffic="restored";
  release.rollback={passed:true,target:"D1",group:"CG-old"};
  const recovered=releaseEvidenceCard(data,ui);
  assert.match(recovered,/恢复验证通过/);
  assert.match(recovered,/灰度告警/);
  assert.doesNotMatch(recovered,/部署通过|已整组切换/);
});

test("complete observation windows still need a final switch, incomplete metrics never claim success",()=>{
  const {data,release,canary}=canaryExample();
  Object.assign(canary,{state:"passed",weight:100});
  Object.assign(canary.windows[1],{total:20,candidate:10,closed_at:release.at});
  assert.match(releaseVerdict(data,String),/等待最终复核/);
  assert.doesNotMatch(serviceRollout(release,ui),/已整组切换|候选 100%/);
  release.status="passed";
  release.rollout.traffic="switched";
  assert.match(releaseVerdict(data,String),/测试部署通过/);
  const second=canary.windows[1];
  for (const change of [{total:19},{candidate:9},{weight:10},{errors:1},{max_ms:1001},{max_ms:-1},{max_ms:"<svg>"},
    {closed_at:null},{closed_at:"2026-12-15T10:05:00Z"}]){
    canary.windows[1]={...second,...change};
    assert.doesNotMatch(releaseVerdict(data,String),/部署通过/);
    assert.doesNotMatch(serviceRollout(release,ui),/已整组切换|候选 100%|<svg>/);
  }
  canary.windows=[null];
  assert.match(serviceRollout(release,ui),/待核实/);
});

function stoppedAlert() {
  const {data,release,canary}=canaryExample();
  Object.assign(canary,{state:"stopped",weight:0,alert:{at:release.at,reason:"HTTP 503"}});
  Object.assign(canary.windows[1],{total:5,errors:1,closed_at:release.at});
  Object.assign(release,{status:"rolled_back",run:data.key,rollback:{target:"D1",passed:true}});
  release.rollout.traffic="restored";
  release.incident={channel:false,can_ack:true,ack:null,notifications:[]};
  return {data,release,incident:release.incident};
}

test("a local-only stop can be claimed once in deployment, never in the evidence preview",()=>{
  const {data,release,incident}=stoppedAlert();
  const calls=[], button=(...args)=>{calls.push(args);return "<button>认领告警</button>"};
  const preview=releaseEvidenceCard(data,{...ui,btn:button});
  assert.match(preview,/仅站内/);
  assert.match(preview,/尚未认领/);
  assert.doesNotMatch(preview,/认领告警|已认领|端点已接收/);
  const detail=serviceRollout(release,{...ui,claimButton:button});
  assert.equal(detail.split("认领告警").length,2);
  assert.deepEqual(calls[0].slice(0,3),["认领告警","acknowledge_canary_alert",{run:data.key,release:release.id}]);
  incident.can_ack=false;
  assert.doesNotMatch(serviceRollout(release,{...ui,claimButton:button}),/认领告警/);
  assert.equal(calls.length,1);
});

test("endpoint confirmation and an operator claim are independent of automatic recovery",()=>{
  const {data,release,incident}=stoppedAlert();
  incident.channel=true;
  incident.notifications=[{kind:"stopped",id:"N-1",status:"delivered",at:release.at,delivered_at:release.at,
    attempts:2,receipt_sha256:"a".repeat(64)},{kind:"rolled_back",id:"N-2",status:"retrying",attempts:1,
      at:release.at,retry_at:"2026-12-15T10:01:00Z"}];
  const html=releaseEvidenceCard(data,ui);
  for(const part of ["端点已接收","N-1","尝试 2 次","a".repeat(64),"等待重试","N-2","10:01:00",
    "尚未认领","恢复上版","停止扩量","回滚完成"]) assert.ok(html.includes(part),part);
  assert.doesNotMatch(html,/已认领|已处理|仅站内/);
  incident.ack={name:"值班 <A>",at:release.at};
  const claimed=serviceRollout(release,{...ui,claimButton:()=>assert.fail("repeated claim")});
  assert.match(claimed,/已认领/);
  assert.match(claimed,/值班 &lt;A&gt;/);
  assert.doesNotMatch(claimed,/<A>|尚未认领|认领告警/);
  assert.match(claimed,/等待重试/);
});

test("notification failures and pending events display their own receipt state",()=>{
  const {release,incident}=stoppedAlert();
  incident.channel=true;
  incident.notifications=["pending","sending","failed","blocked"].map((status,i)=>({
    id:"N-"+i,kind:["stopped","rolled_back","rollback_failed","resolved"][i],status,attempts:i,at:release.at}));
  const html=serviceRollout(release,ui);
  for(const part of ["待发送","发送中","发送失败","发送受阻","回滚失败","重试通过"]) assert.ok(html.includes(part),part);
  assert.equal(html.split('class="re-notification"').length-1,4);
  assert.doesNotMatch(html,/已认领|端点已接收/);
});

test("older alerts and malformed notification receipts cannot claim delivery or acknowledgement",()=>{
  const {release,incident}=stoppedAlert();
  incident.channel=true;
  incident.ack={name:"<em>",at:"invalid"};
  incident.notifications=[null,{status:"delivered",kind:"stopped",id:'<img>"',receipt_sha256:"<svg>",at:release.at},
    {status:"<b>",kind:"constructor",id:"<script>",attempts:-5}];
  const html=serviceRollout(release,ui);
  assert.match(html,/待核实/);
  assert.doesNotMatch(html,/已认领|端点已接收|<img>|<em>|<svg>|<script>|undefined|NaN/);
  delete release.incident;
  const legacy=serviceRollout(release,ui);
  assert.match(legacy,/灰度告警/);
  assert.doesNotMatch(legacy,/re-incident|仅站内|已认领|端点已接收|认领告警/);
});

test("the deployment and evidence pages share ordered rollout receipts and reverse recovery",()=>{
  const data=staged(), release=data.release_evidence.releases[0];
  const detail=serviceRollout(release,ui);
  assert.ok(detail && releaseEvidenceCard(data,ui).includes(detail));
  for(const part of ["分服务发布","上游 · stock","0 ms","71 ms","已撤回","逆序撤回","store-order → stock",
    "恢复上版","f".repeat(12),"a".repeat(12)]) assert.ok(detail.includes(part),part);
  assert.ok(detail.indexOf("stock")<detail.indexOf("store-order"));
  assert.doesNotMatch(detail,/已整组切换|当前运行|undefined/);
  assert.equal(serviceRollout(run().release_evidence.releases[0],ui),"");
  assert.doesNotMatch(releaseEvidenceCard(run(),ui),/re-rollout|分服务发布/);
});

test("failed service checks keep the earlier group distinct and escape all diagnostics",()=>{
  const data=staged(), release=data.release_evidence.releases[0];
  Object.assign(release,{status:"rolling_back",rollback:null});
  Object.assign(release.rollout,{traffic:"held",reverted:[],error:"<svg>安装中止"});
  Object.assign(release.rollout.services[0],{status:"ready"});
  Object.assign(release.rollout.services[1],{repo:"<script>",requires:["<stock>"],status:"failed",error:"<img>未就绪"});
  const environment={active:"D1",healthy:"D1",releases:{D1:{status:"passed",group:{id:"CG-running"}}}};
  const html=releaseEvidenceCard(data,{...ui,environment});
  for(const part of ["保持上版","已就绪","检查失败","&lt;script&gt;","&lt;stock&gt;","&lt;img&gt;","&lt;svg&gt;",
    "当前运行组","CG-running",group]) assert.ok(html.includes(part),part);
  assert.doesNotMatch(html,/<img>|<script>|<stock>|<svg>|已整组切换|已恢复至/);
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/CG-running|当前运行组/);
  environment.healthy=null;
  assert.doesNotMatch(releaseEvidenceCard(data,{...ui,environment}),/CG-running/);
});

test("a pending, incomplete or inconsistent rollout cannot claim a switch or a verified release",()=>{
  const data=staged(), release=data.release_evidence.releases[0];
  Object.assign(release,{status:"accepting",rollback:null});
  Object.assign(release.rollout,{traffic:"closed",reverted:[]});
  for(const service of release.rollout.services) service.status="ready";
  assert.match(releaseEvidenceCard(data,ui),/入口关闭/);
  release.rollout.traffic="switched";
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/已整组切换|部署通过/);
  release.status="passed";
  release.rollout.services[1].status="pending";
  assert.match(releaseEvidenceCard(data,ui),/待检查/);
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/已整组切换|部署通过/);
  assert.doesNotMatch(releaseVerdict(data,String),/部署通过/);
  release.rollout.services[1].status="ready";
  assert.match(releaseEvidenceCard(data,ui),/已整组切换/);
  assert.match(releaseVerdict(data,String),/测试部署通过/);
});

test("a historical rollout cannot supply a live group, and only a verified rollback claims recovery",()=>{
  const data=staged(), release=data.release_evidence.releases[0];
  release.rollback.passed=false;
  const html=releaseEvidenceCard(data,ui);
  assert.doesNotMatch(html,/恢复上版|已恢复至|当前运行/);
  data.release_evidence.releases=[];
  assert.match(releaseEvidenceCard(data,ui),/分服务发布/);
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/已整组切换|当前运行/);
});

test("do not identify a mismatched or incomplete service receipt as the live group",()=>{
  const release=staged().release_evidence.releases[0];
  Object.assign(release,{status:"passed",rollback:null,group:{id:group,
    commits:release.rollout.services.map(({repo,commit})=>({repo,commit}))}});
  Object.assign(release.rollout,{traffic:"switched",reverted:[]});
  for(const row of release.rollout.services) row.status="ready";
  const env={active:"D2",healthy:"D2",releases:{D2:release}};
  assert.equal(activeRelease(env),release);
  const [provider, consumer]=release.rollout.services;
  for(const change of [{repo:provider.repo},{commit:"0".repeat(64)},{elapsed_ms:-2},{requires:["other"]}]){
    release.rollout.services[1]={...consumer,...change};
    assert.equal(activeRelease(env),null);
    assert.doesNotMatch(serviceRollout(release,ui),/已整组切换/);
  }
});

test("failed first installation explains unstarted steps and deduplicates worker errors",()=>{
  const release=staged().release_evidence.releases[0];
  Object.assign(release,{status:"failed",rollback:null});
  Object.assign(release.rollout,{traffic:"closed",reverted:[],error:"stock · 检查中止"});
  Object.assign(release.rollout.services[0],{status:"failed",error:"检查中止"});
  release.rollout.services[1].status="pending";
  const html=serviceRollout(release,ui);
  assert.match(html,/未执行/);
  assert.equal(html.split("检查中止").length,2);
  assert.doesNotMatch(html,/待检查|保持上版|已整组切换/);
});

test("reuse needs an explicit opt-in before launch, naming only authorized eligible repositories",()=>{
  const current = run();
  assert.equal(reuseOption(current, ui), "");
  current.release_evidence.iteration = {version:1,previous_release:"D1",repositories:[
    {repo:"orders<&",action:"reuse",previous_commit:"f".repeat(40)},
    {repo:"stock",action:"retest"},{repo:"client",action:"change"}]};
  const html = reuseOption(current, ui);
  assert.match(html,/name="reuse_previous"/);
  assert.match(html,/orders&lt;&amp;/);
  assert.match(html,/v1/);
  assert.doesNotMatch(html,/checked|stock|client/);
  const prior = {remote_pr:{}, repositories:[{repo:"orders<&",paths:["lib/batch.py"]}]};
  const remote = reuseOption(current, {...ui, prior});
  assert.match(remote,/填入上版文件清单/);
  assert.match(remote,/需同时勾选/);
  assert.doesNotMatch(remote,/checked|lib\/batch.py/);
  assert.doesNotMatch(html,/填入上版文件清单/);
  current.workflow = {};
  assert.equal(reuseOption(current, ui), "");
});

test("the card is absent when the server did not return an authorized projection",()=>{
  assert.equal(releaseEvidenceCard({commit_group:{id:group}},ui),"");
});

test("the release outcome takes precedence in the overview and list only for the current group",()=>{
  const data={...run(),status:"tracked_verified"};
  assert.match(releaseVerdict(data,String),/已回滚/);
  assert.match(releaseEvidenceCard(data,ui),/AC-03 未通过/);
  data.release_evidence.group="CG-new";
  assert.match(releaseVerdict(data,String),/待部署/);
  assert.ok(!releaseEvidenceCard(data,ui).includes("re-notice"));
  data.status="superseded";
  assert.equal(releaseVerdict(data,String),"superseded");
});

test("independent CI links to the verified commit without inventing an Actions run",()=>{
  const data=run(), row=data.release_evidence.repositories[1];
  row.ci=["review","test"].map(stage=>({stage,status:{id:45,sha:row.commit,creator_id:82,
    state:"success",context:"acceptance/<consumer>"}}));
  const html=releaseEvidenceCard(data,ui);
  assert.match(html,/双岗 CI 2\/2/);
  assert.match(html,/独立 CI · acceptance\/&lt;consumer&gt;/);
  assert.ok(html.includes("https://github.com/retail/stock/commit/"+row.commit));
  assert.ok(!html.includes("stock/actions"));
  row.ci[0].status.sha="d".repeat(40);
  assert.match(releaseEvidenceCard(data,ui),/双岗 CI 1\/2/);
});

test("one group links to exact PRs and CI attempts without confusing rollback with a deployment pass",()=>{
  const html=releaseEvidenceCard(run(),ui);
  for(const part of ["跨仓验收",group,"PR 2/2","双岗 CI 2/2","https://github.com/retail/stock/pull/8",
    "https://github.com/retail/stock/actions/runs/421/attempts/2","POST /return","api.py","第 12 行",
    "AC-03","仅退未核销的行","已回滚","CG-previous","D1","D2","接口被移除","CG-failed",
    "data-release-evidence","#delivery/run-1/section/release"]) assert.ok(html.includes(part),part);
  assert.doesNotMatch(html,/部署通过|全部通过|undefined|NaN/);
});

test("missing test CI, missing scenarios and absent releases do not count as success",()=>{
  const data=run(), view=data.release_evidence;
  view.repositories[1].ci.pop();
  view.passed=null;
  view.history=[];
  view.scenarios[0].test=null;
  view.scenarios[0].deployment=null;
  view.releases=[];
  const html=releaseEvidenceCard(data,ui);
  assert.match(html,/双岗 CI 1\/2/);
  assert.match(html,/待回执/);
  assert.doesNotMatch(html,/已回滚|部署通过|核对通过|历史核对|undefined|NaN/);
  const missing = releaseEvidenceCard({key:"run",release_evidence:{}},ui);
  assert.doesNotMatch(missing,/通过|已回滚|undefined|NaN/);
});

test("failed and unverified CI never increase dual verification coverage",()=>{
  const data=run();
  data.release_evidence.repositories[0].ci.push({...repo("stock",8).ci[0],conclusion:"failure"});
  data.release_evidence.repositories[1].ci[1].conclusion=null;
  const html=releaseEvidenceCard(data,ui);
  assert.match(html,/双岗 CI 0\/2/);
  assert.match(html,/失败/);
});

test("receipt text is escaped, malformed links stay inactive, historical errors stay separate",()=>{
  const data=run(), view=data.release_evidence;
  view.contracts[0].passed=false;
  view.contracts[0].reason="<em>旧接口消失</em>";
  view.scenarios[0].title="<img>";
  view.repositories=[{...repo("stock",9),repository:"../stock"},{...repo("orders",7),pull:"bad",ci:[]}];
  view.passed=false;
  view.error="<svg/onload=alert()>";
  view.releases[0].status="rollback_failed";
  view.releases[0].rollback.passed=false;
  const html=releaseEvidenceCard(data,ui);
  assert.match(html,/回滚失败/);
  assert.match(html,/&lt;em&gt;旧接口消失/);
  assert.match(html,/&lt;svg/);
  assert.doesNotMatch(html,/github\.com\/|<em>|<img>|<svg\/onload|已恢复至/);
});

function revisedRun() {
  const data=run();
  data.release_evidence.iteration={
    previous_run:"req-1-v1", version:1, status:"superseded",
    previous_group:"CG-prior", previous_release:"TD-previous", repositories:[
      {repo:"store-order",action:"change",previous_commit:"e".repeat(40),commit:"f".repeat(40),reason:"取消规则调整"},
      {repo:"stock",action:"reuse",previous_commit:"f".repeat(40),commit:"f".repeat(40),reason:"未改变库存计算"},
      {repo:"audit",action:"retest",previous_commit:"a".repeat(64),commit:null,reason:"下游复验"}
    ]
  };
  return data;
}

test("version trace distinguishes a reuse plan from an installed artifact and links to the superseded run",()=>{
  const data=revisedRun(), plan=releaseEvidenceCard(data,ui);
  for(const text of ["版本迁移","v1 → v2","#delivery/req-1-v1/section/acceptance","CG-prior","TD-previous",
    "计划复用","取消规则调整","下游复验","待提交","研发和测试","a".repeat(64)]) assert.ok(plan.includes(text),text);
  assert.doesNotMatch(plan,/已复用制品|归档 SHA-256|undefined|null/);
  Object.assign(data.release_evidence.iteration.repositories[1],{reused_from:"TD-previous",sha256:"b".repeat(64)});
  const installed=releaseEvidenceCard(data,ui);
  assert.match(installed,/已复用制品/);
  assert.match(installed,/归档 SHA-256/);
  assert.ok(installed.includes("b".repeat(64)));
  assert.match(installed,/已回滚/);
});

test("a partial, mismatched, or stale receipt never counts as artifact reuse",()=>{
  for(const change of [{reused_from:"TD-other"},{sha256:"incomplete"},{previous_commit:"c".repeat(40)},
    {commit:"d".repeat(40)},{action:"change"},{commit:null},{repo:"unregistered"}]){
    const data=revisedRun();
    Object.assign(data.release_evidence.iteration.repositories[1],{reused_from:"TD-previous",sha256:"b".repeat(64)},change);
    assert.doesNotMatch(releaseEvidenceCard(data,ui),/已复用制品|归档 SHA-256/);
  }
});

test("legacy and unauthorized projections cannot use raw iteration plans as history",()=>{
  const data=run();
  data.iteration_plan=revisedRun().release_evidence.iteration;
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/版本迁移|CG-prior|req-1-v1/);
  data.release_evidence.iteration={...data.iteration_plan,previous_run:'other-v1" onclick="x'};
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/版本迁移|CG-prior|other-v1|onclick/);
});

test("an interface declaration alone is not counted as a field compatibility check",()=>{
  const data=run();
  assert.match(releaseEvidenceCard(data,ui),/仅核对静态声明/);
  data.release_evidence.contracts[0].schema={passed:true,checked:3,issues:[],path:"openapi.json"};
  const html=releaseEvidenceCard(data,ui);
  for(const text of ["openapi.json","字段兼容","3 个字段"]) assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/仅核对静态声明/);
});

test("field failures reveal escaped diagnostics and supersede any optimistic static verdict",()=>{
  const data=revisedRun();
  data.release_evidence.iteration.repositories[1].reason="<i>库存</i>";
  data.release_evidence.contracts[0].schema={
    passed:false,checked:2,issues:["删除响应字段 <id>","请求新增必填项 <line>"],path:'<img>'
  };
  const html=releaseEvidenceCard(data,ui);
  for(const text of ["1 项失败","字段不兼容","删除响应字段 &lt;id&gt;","请求新增必填项 &lt;line&gt;",
    "&lt;img&gt;","&lt;i&gt;库存"]) assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/1\/1 兼容|<img>|<i>库存|<id>|<line>/);
  assert.match(html,/data-release-evidence="run-1-02" open/);
});

test("a missing field count stays pending, and duplicate failure reasons display once",()=>{
  const data=run(), item=data.release_evidence.contracts[0];
  data.release_evidence.releases=[];
  item.schema={passed:true,issues:[],path:"openapi.json"};
  assert.doesNotMatch(releaseEvidenceCard(data,ui),/交付前核对通过|字段兼容|仅静态声明/);
  item.reason="响应数组元素类型变更";
  item.passed=false;
  item.schema={passed:false,checked:1,issues:[item.reason],path:"openapi.json"};
  assert.equal(releaseEvidenceCard(data,ui).split(item.reason).length,2);
});

function contractRun() {
  const data=run();
  data.status="tracked_verified";
  const view=data.release_evidence;
  view.releases=[];
  view.contracts[0].impact={providers:["stock"],consumers:["store-order"],scenarios:["AC-03"],ambiguous:false};
  view.contracts[0].schema={path:"openapi.json",passed:true,checked:7,issues:[],
    statuses:["201","409","default"],candidate_statuses:["201","409","default"],references:2};
  return data;
}

test("contract details tie the baseline and candidate statuses to consumers and recheck suggestions",()=>{
  const data=contractRun(),html=releaseEvidenceCard(data,ui);
  for(const word of ["基线响应","候选响应","201","409","default","引用 2 项","7 个字段","提供方","消费方",
    'data-contract-scenario="AC-03"',"建议复验",'data-scenario="AC-03"','id="release-contracts"',
    'data-result="passed"',"交付前核对通过"]) assert.ok(html.includes(word),word);
  assert.match(html,/消费方[\s\S]*?store-order/);
  assert.doesNotMatch(html,/实际调用|建议复验已通过|未匹配|只看失败/);
});

test("failed contracts appear first, status set drift blocks success and filter includes every row",()=>{
  const data=contractRun(),row=data.release_evidence.contracts[0];
  data.release_evidence.contracts.push({...row,id:"removed",value:"GET /refund",
    schema:{...row.schema,candidate_statuses:["201","default"]}});
  const html=releaseEvidenceCard(data,ui);
  assert.ok(html.indexOf("GET /refund") < html.indexOf("POST /return"));
  for(const word of ["只看失败","data-contract-failures","data-contract-reset",'data-result="failed"',
    "1 项失败","交付前核对失败","字段不兼容"]) assert.ok(html.includes(word),word);
  assert.doesNotMatch(releaseVerdict(data,String),/联调通过/);
  assert.equal(row.value,"POST /return");
});

test("incomplete, unsorted, duplicate or malformed OpenAPI projections stay unverified",()=>{
  for(const change of [{unknown:true},{statuses:null},{references:undefined},{references:2049},{references:-1},{references:true},
    {statuses:[201]}, {candidate_statuses:[]},{statuses:["201","201"]},{statuses:["409","201"]},
    {statuses:["200\n"]},{candidate_statuses:["<img>"]},{issues:""},{path:"other.json"}]) {
    const data=contractRun(),row=data.release_evidence.contracts[0];
    Object.assign(row.schema,change);
    row.reason="已核对且确认兼容";
    const html=releaseEvidenceCard(data,ui);
    assert.match(html,/待核实/);
    assert.doesNotMatch(html,/交付前核对通过|字段兼容|已核对且确认兼容|<img>|1\/1 通过|undefined|NaN/);
    assert.doesNotMatch(releaseVerdict(data,String),/联调通过/);
  }
});

test("missing links, ambiguous providers and incomplete impact metadata never invent calls or scenarios",()=>{
  const data=contractRun(),row=data.release_evidence.contracts[0];
  row.impact={providers:[],consumers:[],scenarios:[],ambiguous:false};
  const empty=releaseEvidenceCard(data,ui);
  assert.match(empty,/未匹配提供方/);
  assert.match(empty,/未匹配消费方/);
  assert.match(empty,/未关联场景/);
  row.impact={providers:["stock","stock-2"],consumers:["<img>"],scenarios:["AC-77"],ambiguous:true};
  const multiple=releaseEvidenceCard(data,ui);
  assert.match(multiple,/多个提供方待核实/);
  assert.match(multiple,/&lt;img&gt;/);
  assert.doesNotMatch(multiple,/data-contract-scenario="AC-77"|<img>/);
  for(const change of [{providers:"stock"},{ambiguous:null},{ambiguous:true},{consumers:[false]},
    {scenarios:['AC-77" autofocus']},{scenarios:["AC-03","AC-03"]}]) {
    const invalid=contractRun();
    Object.assign(invalid.release_evidence.contracts[0].impact,change);
    const html=releaseEvidenceCard(invalid,ui);
    assert.match(html,/影响范围待核实/);
    assert.doesNotMatch(html,/交付前核对通过|1\/1 通过|autofocus/);
  }
});

test("a frozen event before the first receipt distinguishes planned scope from static checks",()=>{
  const data=contractRun(),row=data.release_evidence.contracts[0];
  delete row.schema;
  Object.assign(row,{passed:null,kind:"publish",value:"orders.cancelled",reason:"等待核对"});
  const html=releaseEvidenceCard(data,ui);
  assert.match(html,/发布事件 · orders.cancelled/);
  assert.match(html,/等待核对/);
  assert.match(html,/data-result="pending"/);
  assert.match(html,/建议复验/);
  assert.doesNotMatch(html,/交付前核对通过|仅核对静态声明|仅静态声明/);
});
