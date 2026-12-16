import test from "node:test";
import assert from "node:assert/strict";
import {mentionContent, mentionControls, mentionPayload, validSelection} from "../web/doc-mentions.js";
import {changedTarget, commentsPanel, noteTarget} from "../web/document-collaboration.js";

const esc = s=>String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const tools={esc,time:s=>s};
const selection={start:2,end:6,quote:"退券🟡"};
const doc=()=>({
  id:"D",version:1,block_ids:["A"],blocks:[{type:"paragraph",text:"🧋退券🟡请核对"}],
  comments:[],can_edit:true,
});

test("选区直接使用 DOM 偏移，不得拆分辅助平面字符或指向附件",()=>{
  const d=doc();
  assert.ok(validSelection(d,"A",selection));
  for (const [start,end] of [[0,1],[1,2],[0,0],[2,5],[5,7],[3,99]]) {
    assert.equal(validSelection(d,"A",{start,end,quote:d.blocks[0].text.slice(start,end)}),false);
  }
  assert.equal(validSelection(d,"B",selection),false);
  assert.equal(validSelection(d,"A",{...selection,quote:"退券"}),false);
  d.blocks[0].type="image";
  assert.equal(validSelection(d,"A",selection),false);
});

test("改动原文后不允许用原位置确认发送，可以解除引用并核对新位置",()=>{
  const d=doc(), notes={selection,block:"A",text:"请核对"};
  notes.origin=noteTarget(d,notes);
  assert.equal(changedTarget(d,notes),false);
  assert.match(commentsPanel(d,notes,tools),/dm-selection[^]*退券🟡/);
  d.version++;
  d.blocks[0].text="先"+d.blocks[0].text;
  assert.equal(changedTarget(d,notes),true);
  const stale=commentsPanel(d,notes,tools);
  assert.match(stale,/选中文字已变动/);
  assert.match(stale,/data-dc="post"[^>]*disabled/);
  assert.doesNotMatch(stale,/data-dc="confirm-anchor"/);
  delete notes.selection;
  assert.match(commentsPanel(d,notes,tools),/data-dc="confirm-anchor"/);
  notes.origin=noteTarget(d,notes);
  assert.equal(changedTarget(d,notes),false);
});

test("回复不带引用位置，删除成员标签不会继续发出提醒",()=>{
  const notes={selection,text:"@方远 @研发 · 李 原因是什么？",mentions:[
    {id:"a",name:"方远"},{id:"b",name:"研发 · 李"},{id:"c",name:"方"}]};
  assert.deepEqual(mentionPayload(notes),{selection,mentions:["a","b"]});
  notes.reply="thread";
  notes.text="@方远 原因是什么？";
  assert.deepEqual(mentionPayload(notes),{mentions:["a"]});
  notes.text="@方远组 原因是什么？";
  assert.deepEqual(mentionPayload(notes),{});
});

test("按实际选择显示成员名，正则符号与 HTML 始终按文字展示",()=>{
  const person={id:'id"><a>',name:"前端 (+.*) <script>"};
  const row={text:'请 @'+person.name+' 核对 <img>。',mentions:[person]};
  assert.deepEqual(mentionPayload(row),{mentions:[person.id]});
  const sent=mentionContent(row,esc);
  assert.match(sent,/class="dm-mention"[^]*@前端 \(\+\.\*\) &lt;script>/);
  assert.doesNotMatch(sent+mentionControls(row,esc),/<a>|<img>|<script>/);
  assert.equal(mentionContent({...row,mentions:[]},esc),esc(row.text));
});

test("仅在引用能定位时提供跳转，历史或只读文档不提供选人和编辑入口",()=>{
  const d=doc(), notes={text:"",currentThread:"c"};
  d.comments=[{id:"c",version:1,block_id:"A",anchor:"relocated",selection,quote:selection.quote,
    text:"@研发 确认",mentions:[{id:"a",name:"研发"}],replies:[],author:"产品",at:"2026"}];
  const html=commentsPanel({...d,can_edit:false},notes,tools);
  assert.match(html,/data-dm="locate" data-thread="c"/);
  assert.match(html,/已重新定位/);
  assert.match(html,/dc-thread dm-current/);
  assert.doesNotMatch(html,/data-dm="mention"|dc-compose/);
  delete d.comments[0].selection;
  d.comments[0].anchor="orphan";
  const orphan=commentsPanel(d,notes,tools);
  assert.match(orphan,/无法定位/);
  assert.doesNotMatch(orphan,/data-dm="locate"|data-dc="locate"/);
});
