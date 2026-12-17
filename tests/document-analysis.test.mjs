import test from "node:test";
import assert from "node:assert/strict";
import {reviewPanel} from "../web/document-collaboration.js";
import {documentOrigin} from "../web/document-origin.js";

const esc = value => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc,time: value => value};
const analysis = {
  model_name:"本机", rules:[{block:2,line:1,start_line:2,end_line:2,text:"按账期出单。"}],
  questions:[{block:2,line:3,start_line:4,end_line:4,text:"超时是否重发？<script>",excerpt:"付款后发出通知。<img>"}]
};
const origin = {document:"doc",version:3,approved_by:"研发",approved_at:"今天",tasks:[],scenarios:[]};
function requirement(extra, run, options=ui) {
  return documentOrigin({requirements:{R:{}},document_links:{"R/2":{...origin,...extra}}},"R",2,run,options);
}

test("文档分析区展示同块中问题的行号、原文和定位按钮，且仅作建议", () => {
  const html = reviewPanel({version:3,review:{analysis}},ui);
  assert.match(html,/data-dc="locate" data-id="1"[^>]*>[^]*?第 2 块[^]*?第 3 行/);
  assert.match(html,/超时是否重发？/);
  assert.match(html,/付款后发出通知。/);
  assert.match(html,/仅供核对/);
  assert.doesNotMatch(html,/<script>|<img>/);
});

test("无仓库建议也能在需求里展开核对规则、原文和问题，正文和文档行号分开", () => {
  for (const html of [requirement(analysis),requirement(analysis,{tasks:[]},{...ui,showAnalysis:true})]) {
    assert.match(html,/<details [^>]*><summary>[^<]*1 条规则[^<]*1 个问题/);
    assert.doesNotMatch(html,/<details [^>]*\bopen\b/);
    assert.match(html,/按账期出单。/);
    assert.match(html,/需求原文第 4 行/);
    assert.match(html,/第 2 块[^<]*第 3 行/);
    assert.match(html,/付款后发出通知。/);
    assert.match(html,/超时是否重发？/);
    assert.match(html,/不会自动采纳/);
    assert.match(html,/href="#documents\/doc\/v\/3"/);
    assert.doesNotMatch(html,/<script>|<img>/);
  }
});

test("文档附件不虚构需求行号，旧记录和紧凑交付页没有额外核对区", () => {
  const html = requirement({rules:[{block:3,text:"附件依据",attachment:true}],questions:[]});
  assert.match(html,/附件依据/);
  assert.match(html,/0 条规则 · 0 个问题 · 1 条附件依据/);
  assert.match(html,/<details data-release-evidence="attachments-R\/2"><summary>查看附件依据/);
  assert.doesNotMatch(html,/需求原文第|undefined/);
  assert.doesNotMatch(requirement({}),/条规则|个问题|undefined/);
  assert.doesNotMatch(requirement(analysis,{tasks:[]}),/条规则|个问题/);
});
