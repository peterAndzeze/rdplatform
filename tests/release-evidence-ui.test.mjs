import assert from "node:assert/strict";
import test from "node:test";
import {releaseEvidenceCard, releaseVerdict} from "../web/release-evidence.js";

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
