import test from "node:test";
import assert from "node:assert/strict";
import {catalogPanel, scenarioTrace, mergeDependencies, serviceReferences} from "../web/service-catalog.js";

const esc = s => String(s ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, time:esc, btn:label=>esc(label), empty:esc};
const fact = {id:"id1", value:"order.cancelled", kind:"subscribe", path:"<img>.ts", line:41};
const view = {repo:"stock", repos:["orders","stock"], project:"P-123", name:"业务域", branch:"main",
  reviewed:["orders"], revision:0, proof:"12345", files:4, limited:true, baseline:"f".repeat(40), links:[],
  candidates:[fact], owner_hint:{value:"@team", path:"CODEOWNERS",line:1},can_review:true};

test("profile form presents unconfirmed evidence unchecked and escapes git paths",()=>{
  const body = catalogPanel(view, true, ui);
  assert.match(body,/订阅/);
  assert.match(body,/&lt;img>/);
  assert.doesNotMatch(body,/<img>| checked/);
  assert.match(body,/扫描范围有限/);
  assert.match(body,/CODEOWNERS/);
});
test("viewers can inspect evidence without a review submission or preselected checkboxes",()=>{
  const body=catalogPanel({...view,can_review:false,review:{facts:[fact],owner:"A",environment:"test",
    data_scope:"订单",reviewer:"B"}}, false, ui);
  assert.doesNotMatch(body,/type="submit"|type="checkbox"/);
  assert.match(body,/已核实/);
  assert.doesNotMatch(catalogPanel({...view,gap:"缺提交",proof:null,can_review:false},false,ui),/type="submit"/);
});
test("dependency suggestions preserve typed order and do not duplicate existing edges",()=>{
  assert.equal(mergeDependencies("audit:stock\n",["stock:orders","audit:stock"]),"audit:stock\nstock:orders");
  assert.equal(mergeDependencies("",["audit:stock"]),"audit:stock");
});
test("scenarios separate a retest from a confirmed PR and approved reference",()=>{
  const impact={downstream:["stock"],scenarios:[{version:2,reason:"retest",line:4,text:"AC-03 <img>",
    targets:[{repo:"stock",path:["order","stock"],pull:null},{repo:"order",path:["order"],pull:17,
      repository:"org/order",commit:"a".repeat(40)}]}]};
  const html=scenarioTrace(impact,ui);
  assert.match(html,/建议复验/);
  assert.match(html,/org\/order #17/);
  assert.match(html,/无匹配 PR/);
  assert.doesNotMatch(html,/<img>/);
  assert.match(serviceReferences([{...fact,repo:"stock",owner:"Test",baseline:"a".repeat(40)}],ui),/41/);
});
