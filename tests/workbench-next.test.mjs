import {test} from "node:test";
import assert from "node:assert/strict";
import {renderWorkbench, workbenchRoute} from "../web/workbench.js";

const ui = {
  esc: value => String(value ?? "").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
  heading: (title, detail, actions) => title + detail + actions,
  card: (title, body, actions) => title + body + (actions ?? ""),
  empty: message => message, time: value => value,
};

function seed() {
  const req = {id:"REQ-1", title:"库存回补", project:"a", active:2,
    revisions:[{number:1, status:"confirmed"}, {number:2, status:"confirmed"}]};
  return {
    actor:{role:"editor"}, workbench:{projects:[{id:"a",name:"订单"}, {id:"b",name:"门店"}],items:[]},
    projects:{a:{id:"a", delivery_repositories_accessible:true}, b:{id:"b"}},
    requirements:{[req.id]:req}, runs:{},
    delivery_metrics:[{requirement:req.id, project:req.project, version:2, title:req.title, run:null, accepted:false},
      {requirement:req.id, project:req.project, version:1, title:req.title, run:null, accepted:false}],
  };
}

function manual(data) {
  data.delivery_metrics[0].run = "req-1-v2";
  return data.runs["req-1-v2"] = {
    key:"req-1-v2", requirement:"REQ-1", version:2, kind:"tracked", status:"tracked_started",
    tasks:[{repo:"stock"}, {repo:"orders",change:{commit:"a".repeat(40)}}],
  };
}

const render = (data, project="a", kind="all") => renderWorkbench(data, {project,kind}, ui);

test("after confirmation the intake stays reachable at its exact active version until delivery starts", () => {
  const data=seed();
  assert.match(render(data), /href="#requirements\/REQ-1\/2"/);
  assert.doesNotMatch(render(data), /href="#requirements\/REQ-1\/1"/);
  assert.match(render(data,"a","resume"), /库存回补/);
  assert.doesNotMatch(render(data,"a","approval"), /库存回补/);
  assert.doesNotMatch(render(data,"b"), /库存回补/);
  assert.equal(workbenchRoute("a","resume"), "#home/project/a/resume");
  assert.match(render(data), /href="#home\/project\/a\/resume"/);
  manual(data);
  assert.match(render(data), /href="#delivery\/req-1-v2\/section\/overview"/);
  assert.doesNotMatch(render(data), /href="#requirements\/REQ-1\/2"/);
});

test("manual delivery points to pending repository registration, then to failed tests without replaying a write", () => {
  const data=seed(), run=manual(data);
  assert.match(render(data), /1\s*\/\s*2/);
  assert.doesNotMatch(render(data), /[a-f0-9]{40}/);
  run.status="tracked_failed";
  assert.match(render(data), /href="#delivery\/req-1-v2\/section\/tests"/);
  run.status="tracked_verified";
  assert.doesNotMatch(render(data), /库存回补/);
});

test("one primary entry per pending handoff, workbench approvals and running workflows take precedence", () => {
  const data=seed();
  data.workbench.items=[{id:"design-approval:REQ-1:2",kind:"approval",title:"库存回补",project:"a",path:"requirements/REQ-1/2"}];
  assert.equal(render(data).match(/href="#requirements\/REQ-1\/2"/g)?.length,1);
  assert.doesNotMatch(render(data,"a","resume"),/库存回补/);
  manual(data);
  data.workbench.items=[{id:"workflow:req-1-v2",kind:"execution",title:"库存回补",project:"a",path:"delivery/req-1-v2"}];
  assert.match(render(data),/href="#delivery\/req-1-v2\/section\/workflow"/);
  assert.doesNotMatch(render(data),/\/overview/);
  assert.doesNotMatch(render(data,"a","resume"),/库存回补/);
});

test("a stale metrics row cannot disclose a revoked, superseded or mis-scoped continuation", () => {
  for (const change of [
    d=>{d.actor.role="viewer";}, d=>{d.requirements["REQ-1"].sample=true;},
    d=>{delete d.projects.a.delivery_repositories_accessible;}, d=>{d.projects.a.id="b";},
    d=>{d.requirements["REQ-1"].id="REQ-2";}, d=>{manual(d).key="different";},
    d=>{d.projects.a.delivery_repositories_accessible=false;}, d=>{delete d.requirements["REQ-1"];},
    d=>{d.delivery_metrics[0].project="b";}, d=>{d.delivery_metrics[0].run="hidden";},
    d=>{manual(d).version=1;}, d=>{manual(d).status="superseded";}, d=>{manual(d).requirement="other";},
    d=>{manual(d).workflow={status:"completed"};}, d=>{d.requirements["REQ-1"].revisions.push({number:3,status:"draft"});},
  ]) {
    const data=seed();
    change(data);
    assert.doesNotMatch(render(data,"all"), /库存回补/,String(change));
  }
});

test("recent acceptance requires a visible project and matching run, independent of manual completion", () => {
  const data=seed(), run=manual(data);
  run.status="tracked_verified";
  data.delivery_metrics[0].accepted=true;
  assert.match(render(data), /最近通过验收/);
  assert.doesNotMatch(render(data), /最近人工确认上线/);
  assert.doesNotMatch(render(data,"b"), /库存回补/);
  data.workbench.projects.shift();
  assert.doesNotMatch(render(data,"all"), /库存回补/);
  data.workbench.projects.push({id:"a",name:"订单"});
  delete data.runs[run.key];
  assert.doesNotMatch(render(data), /库存回补/);
});

test("a project switch scopes related teams and a malicious link cannot open outside the app", () => {
  const data=seed();
  data.product_teams=[{id:"one",projects:["a"],name:"订单团队"}, {id:"two",projects:["b"],name:"经营团队"}];
  data.workbench.items=[{id:"workflow:attack",kind:"attention",title:"<img>",project:"a",path:"https://bad.example"}];
  const shown=render(data);
  assert.match(shown,/href="#teams\/one"/);
  assert.doesNotMatch(shown,/经营团队|#teams\/two|bad.example|<img>/);
  assert.match(shown,/&lt;img>/);
  assert.doesNotMatch(render(data,"b"), /订单团队|#teams\/one/);
});
