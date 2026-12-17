import test from "node:test";
import assert from "node:assert/strict";
import * as documentUI from "../web/document-origin.js";
import {requirementDesignPanel} from "../web/requirement-design.js";

const esc = s => String(s ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, time: v=>v, btn:()=>"", badge:()=>"", empty:()=>""};
const fact = {kind:"rule",block:1,start_line:1,end_line:1,text:"补印退款小票 <script>",proposed_repos:["orders"]};
const link = {document:"doc",version:4,confirmation:"token",tasks:[],rules:[fact],scenarios:[],
  facts:[fact,{...fact,kind:"scenario",id:"AC-03",proposed_repos:[],text:"二次补印"}],
  questions:[{block:2,start_line:3,end_line:3,text:"多久内？",excerpt:"尽快通知 <span>"}]};
const check = {revision:2,reviewed_by:{name:"小李"},reviewed_at:"刚刚",
  decisions:[{decision:"adopted",repos:["printer","orders"],note:"都要支持"},
    {decision:"dismissed",repos:[],note:"移到下一版 <iframe>"}],
  answers:[{decision:"answered",note:"六分钟内"}]};

function workspace(extra={},role="editor",status="draft") {
  return {actor:{role},projects:{P:{repos:[{name:"orders"},{name:"printer"}]}},
    requirements:{R:{project:"P",title:"小票",revisions:[{number:2,status}]}},document_links:{"R/2":{...link,...extra}}};
}
const render = data => documentUI.documentOrigin(data,"R",2,null,ui);

test("文档需求待核对，可回看最新核对结果，已确认版或只读成员无法重写",()=>{
  const edit = /data-action="ui:review_document_suggestions"/;
  assert.match(render(workspace()),edit);
  assert.doesNotMatch(render(workspace({requires_review:true})),edit);
  assert.doesNotMatch(render(workspace({},"viewer")),edit);
  const html=render(workspace({check},"editor","confirmed"));
  assert.doesNotMatch(html,edit);
  assert.match(html,/小李/);
  assert.match(html,/六分钟内/);
  assert.match(html,/移到下一版/);
  assert.match(html,/printer、orders/);
  assert.doesNotMatch(html,/<script>|<iframe>|<span>尽快通知/);
  assert.match(render(workspace({check,check_stale:true})),/重新核对/);
});

test("新建议只预选仓库，采纳需要明确操作，无仓库建议的条目也能手动选仓",()=>{
  const form=documentUI.documentCheckPanel(workspace(),"R",2,esc);
  assert.match(form,/data-check-suggested/);
  assert.match(form,/data-check-fact="1"/);
  assert.match(form,/data-check-question="0"/);
  assert.match(form,/value="orders" checked/);
  assert.doesNotMatch(form,/value="adopted" selected/);
  assert.equal((form.match(/value="printer"/g)||[]).length,2);
  assert.match(form,/AC-03/);
  assert.match(form,/尽快通知 &lt;span>/);
  assert.doesNotMatch(form,/<script>|undefined/);
  const recheck=documentUI.documentCheckPanel(workspace({check}),"R",2,esc);
  assert.match(recheck,/value="printer" checked/);
  assert.match(recheck,/value="dismissed" selected/);
  assert.match(recheck,/六分钟内/);
  assert.match(recheck,/expected_revision&quot;:2/);
  assert.equal(documentUI.documentCheckPanel(workspace({check},"owner","confirmed"),"R",2,esc),"");
  assert.equal(documentUI.documentCheckPanel(workspace({},"viewer"),"R",2,esc),"");
});

test("未选、空仓、空白理由和未答复均不允许提交，排除时不带仓库",()=>{
  const value=(decision,note="",repos=[])=>({decision,note,repos});
  const validate=documentUI.checkedSuggestion;
  assert.ok(validate(value(""),false).error);
  assert.ok(validate(value("adopted"),false).error);
  assert.ok(validate(value("dismissed","   ",["orders"]),false).error);
  assert.ok(validate(value("answered","\n"),true).error);
  assert.ok(validate(value("dismissed"),true).error);
  assert.deepEqual(validate(value("dismissed"," 规则已废弃 ",["orders"]),false),value("dismissed","规则已废弃"));
  assert.deepEqual(validate(value("adopted","",["orders","printer"]),false),value("adopted","",["orders","printer"]));
  assert.deepEqual(validate(value("answered"," 三天 "),true),{decision:"answered",note:"三天"});
});

test("需求设计可查看核对说明，原文和设计结论仍独立",()=>{
  const html=requirementDesignPanel({requirement:"R",version:2,revision:0,
    items:[{...fact,id:"42",decision:"pending",repos:[],document_notes:["已核对 <script>"]}]},null,"",ui);
  assert.match(html,/已核对 &lt;script>/);
  assert.match(html,/待处理 1 项/);
  assert.doesNotMatch(html,/<script>/);
});

test("交付页保留人工核对结果并分开展示原始建议，不把建议误标为已拆分",()=>{
  const data=workspace({check,tasks:[{repo:"orders",text:"原始建议",block:1}]},"editor","confirmed");
  const html=documentUI.documentOrigin(data,"R",2,{tasks:[{repo:"orders"}]},ui);
  assert.match(html,/查看核对结果/);
  assert.match(html,/六分钟内/);
  assert.match(html,/原始建议/);
  assert.doesNotMatch(html,/已拆分|ui:review_document_suggestions/);
});

test("未改原文的上版核对与新建议分开展示，仓库冲突不得预选或批量采纳",()=>{
  const form=documentUI.documentCheckPanel(workspace({facts:[
    {...fact,prior:{version:1,repos:["orders","printer"]}}
  ]}),"R",2,esc);
  assert.match(form,/v1 已核对/);
  assert.match(form,/本次建议/);
  assert.match(form,/orders、printer/);
  assert.match(form,/data-check-prior/);
  assert.doesNotMatch(form,/value="orders" checked|data-proposed|value="adopted" selected/);
});
