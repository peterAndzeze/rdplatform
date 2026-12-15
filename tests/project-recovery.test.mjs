import assert from "node:assert/strict";
import test from "node:test";
import * as recovery from "../web/recovery.js";

const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {
  esc,
  btn: (label, action, payload) => `<button data-action="${action}" data-payload="${esc(JSON.stringify(payload))}">${label}</button>`,
  link: (label, route) => `<a href="#${route}">${label}</a>`,
};

function workspace() {
  const project = "P-13AC4567";
  const repositories = [["orders",40],["audit",64]].map(([repo,n]) => ({
    repo,base:"a".repeat(n),commit:"b".repeat(n),artifact_sha256:"c".repeat(64),tree_sha256:"d".repeat(64),
  }));
  return {workspace:"recovered",actor:{role:"owner"},projects:{
    [project]:{id:project,name:"门店<订单>",baseline_generation:2,
      repos:repositories.map(({repo,commit})=>({name:repo,baseline:commit}))}},
    recovery:{source_workspace:"north",project,generation:2,run:"req-123-v1",deployment:"TD-123",group:"CG-123",
      approval:"MB-123",approved_at:"2026-12-15T04:00:00Z",created_at:"2026-12-15T05:00:00Z",
      accepted_at:"2026-12-15T03:00:00Z",acceptance_sha256:"1".repeat(64),source_sha256:"2".repeat(64),
      restored_at:"2026-12-15T06:00:00Z",package_sha256:"e".repeat(64),repositories},
    access:{approval:{[project]:{test:true}},grants:{},employees:[]}};
}

test("the restoration panel and clipboard are available only to the owner of a visible recovered project", () => {
  for (const change of [{recovery:null},{actor:{role:"editor"}},{actor:{role:"viewer"}},{projects:{}}]) {
    const data = {...workspace(), ...change};
    assert.equal(recovery.projectRecoveryCard(data,ui),"");
    assert.equal(recovery.recoverySettings(data,ui),"");
    assert.equal(recovery.recoveryProof(data),null);
  }
});

test("the project page explains the scope of the restored baseline and original receipts", () => {
  const data=workspace();
  const html=recovery.projectRecoveryCard(data,ui);
  for (const snippet of ["门店&lt;订单>", "north", "req-123-v1", "TD-123", "MB-123", "CG-123",
    "orders", "audit", "b".repeat(40), "b".repeat(64), "c".repeat(64), "d".repeat(64), "e".repeat(64),
    "1".repeat(64), "2".repeat(64), "验收时间",
    "原测试环境验收通过", "重新授权", "旧任务", "重新审批", "ui:copy_recovery", "ui:manage_project_access",
    "ui:create", data.recovery.project]) assert.ok(html.includes(snippet),snippet);
  assert.doesNotMatch(html, /<订单>|#delivery|已恢复上线|data-action="deploy"|Invalid Date/);
  assert.match(html, /#employees/);
});

test("clipboard content preserves archived hashes, without extra workspace data or later baselines", () => {
  const data = workspace();
  const expected = structuredClone(data.recovery);
  data.projects[data.recovery.project].repos[0].baseline = "f".repeat(40);
  data.projects[data.recovery.project].baseline_generation++;
  data.recovery.extra = "hidden";
  data.recovery.repositories[0].internal = "hidden";
  assert.deepEqual(JSON.parse(recovery.recoveryProof(data)),expected);
  const html = recovery.projectRecoveryCard(data,ui);
  assert.match(html, /已更新/);
  assert.doesNotMatch(html, /hidden|f{40}/);
});

test("settings refer back to the recovery receipt and display current permissions for the correct project", () => {
  const data = workspace();
  data.access.grants.unrelated = {member:{irrelevant:{}}};
  const first = recovery.recoverySettings(data,ui);
  assert.match(first, /href="#projects"/);
  assert.match(first, /成员 0/);
  assert.match(first, /AI 员工 0/);
  assert.match(first, /测试发布需审批/);
  data.access.approval[data.recovery.project].test=false;
  data.access.grants[data.recovery.project]={member:{someone:{}},employee:{dev:{},test:{}}};
  const changed = recovery.recoverySettings(data,ui);
  assert.match(changed,/成员 1/);
  assert.match(changed,/AI 员工 2/);
  assert.doesNotMatch(changed,/测试发布需审批/);
});

test("untrusted receipt labels are rendered as text", () => {
  const data=workspace();
  data.recovery.source_workspace="<script>";
  data.recovery.repositories[0].repo="<img src=x>";
  data.recovery.approved_at="invalid";
  assert.doesNotMatch(recovery.projectRecoveryCard(data,ui), /<script|<img|Invalid Date/);
  assert.doesNotMatch(recovery.recoverySettings(data,ui), /<订单>/);
});

function source() {
  const data=workspace();
  const id=data.recovery.project;
  delete data.recovery;
  data.projects[id].mode="new";
  data.test_environments={[id]:{healthy:"TD-123"}};
  return data;
}

test("export is offered only to owners of managed projects with approved baselines and a healthy deployment", () => {
  const data=source();
  const [id]=Object.keys(data.projects);
  assert.equal(recovery.canExportRecovery(data,id),true);
  assert.equal(recovery.canExportRecovery(data,"unrelated"),false);
  assert.equal(recovery.canExportRecovery({...data,actor:{role:"editor"}},id),false);
  assert.equal(recovery.canExportRecovery({...data,test_environments:{}},id),false);
  data.projects[id].mode="existing";
  assert.equal(recovery.canExportRecovery(data,id),false);
  data.projects[id].mode="new";
  data.projects[id].baseline_generation=0;
  assert.equal(recovery.canExportRecovery(data,id),false);
});

test("recovery download obtains only the selected project, verifies the binary SHA-256 and keeps secrets out of requests", async () => {
  const body=new TextEncoder().encode("PK\x03\x04fixture");
  const digest=Buffer.from(await crypto.subtle.digest("SHA-256",body)).toString("hex");
  const fetcher=async (path, options)=>{
    assert.equal(path,"/api/recovery/package");
    assert.equal(options.method,"POST");
    assert.equal(options.redirect,"error");
    assert.deepEqual(JSON.parse(options.body),{project:"P-13AC4567"});
    return new Response(body,{headers:{"Content-Type":"application/zip","X-Recovery-SHA256":digest}});
  };
  const result=await recovery.fetchRecoveryPackage("P-13AC4567",fetcher);
  assert.equal(result.sha256,digest);
  assert.deepEqual(new Uint8Array(await result.blob.arrayBuffer()),body);
});

test("wrong, absent and malformed digest, unexpected response type and empty archives all prevent a download", async () => {
  for (const [type,digest,body] of [["application/zip","f".repeat(64),"data"],
    ["application/zip","","data"],["application/zip","NO","data"],["text/html","b".repeat(64),"data"],
    ["application/zip","e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",""]]) {
    const response=()=>new Response(body,{headers:{"Content-Type":type,"X-Recovery-SHA256":digest}});
    await assert.rejects(recovery.fetchRecoveryPackage("P-13AC4567",response),/恢复包/);
  }
});

test("export failures preserve the authentication response and readable rejection reasons", async () => {
  for (const status of [401,403,409]) {
    await assert.rejects(recovery.fetchRecoveryPackage("P-13AC4567",()=>Response.json({error:"授权已撤销"},{status})),
      {status,message:"授权已撤销"});
  }
});
