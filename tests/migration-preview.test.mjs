import test from "node:test";
import assert from "node:assert/strict";
import {requirementDesignPanel} from "../web/requirement-design.js";

const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, table:()=>"", btn:esc, badge:esc, empty:esc};
const changes = {added:[], removed:[], changed:[], unchanged:0, affected:[]};
const evidence = {status:"unrecorded", prs:[]};
const impact = {previous_version:1, current_version:2, clauses:changes, repositories:changes,
  designs:{previous:"approved", current:"draft"}, delivery:{previous:evidence, current:evidence}, gaps:[]};
const panel = migration => requirementDesignPanel({requirement:"REQ-ORDERS",version:2,items:[],
  revision:1,editable:false,impact:{...impact,migration}},null,null,ui);

test("older and restricted views do not infer previous tasks or expose migration controls",()=>{
  for (const preview of [null,undefined,{run:"old",repositories:[]}]) {
    assert.doesNotMatch(panel(preview),/data-migration-preview|#delivery\/|任务迁移/);
  }
});

test("the migration preview links previous tasks without any mutation control",()=>{
  const rows = [{repo:"orders",task:"T-01",state:"candidate",action:"change",failed_contracts:["POST /cancel"],commit:"d".repeat(40),reason:"依赖变化"},
    {repo:"stock",task:"T-02",state:"pending",action:"retest",reason:"orders → stock"},
    {repo:"sku",task:"T-03",state:"recorded",action:"remove",reason:"核对遗留改动"}];
  const html=panel({run:"req-orders-v1",status:"active",repositories:rows});
  for(const value of ["上版未提交 1","契约失败涉及 1 仓","核对失败回执","POST /cancel","重做或复验 2","已有候选","下游复验","移除待核对",
    "确认新版会归档上版交付","不迁移任务或复用提交","orders → stock",'href="#delivery/req-orders-v1"',
    'data-design-jump="design-notes-title"']) assert.ok(html.includes(value),value);
  assert.doesNotMatch(html,/type="submit"|data-verb=/);
});

test("archived tasks distinguish pending review and escape untrusted text",()=>{
  const html=panel({run:'old"/test',status:"archived",repositories:[
    {repo:'x"><img>',task:"<img>",state:"unverified",action:"pending",reason:"<img>"},
    {repo:"order",task:"T-03",state:"pending",action:"review",reason:"核对提交"}]});
  assert.match(html,/上版交付已归档/);
  assert.match(html,/提交待核实/);
  assert.match(html,/无变化待核对/);
  assert.match(html,/old%22%2Ftest/);
  assert.doesNotMatch(html,/<img>/);
});
