import test from "node:test";
import assert from "node:assert/strict";
import {changedTarget, commentsPanel, compareForm, editedIds, noteTarget, participants, reconcileDraft, restoredIds, reviewPanel}
  from "../web/document-collaboration.js";
import {documentMarkdown, editBlocks, refreshDocumentLibrary} from "../web/documents.js";

const esc = s => String(s).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc,time:s => s};
const paragraph = text => ({type:"paragraph",text});

test("空文档目录接收第一篇及后续版本，拒绝跨身份、跨空间和本地保存之前的旧轮询", () => {
  const data = {actor:{id:"alice", role:"editor"}, workspace:"team-a", documents:[]};
  const added = {...data,documents:[{id:"doc",version:1}]};
  const prior = data.documents;
  assert.equal(refreshDocumentLibrary(data,added,prior),true);
  assert.equal(refreshDocumentLibrary(data,added,data.documents),false);
  const next = {...data,documents:[{id:"doc",version:2}]};
  assert.equal(refreshDocumentLibrary(data,next,data.documents),true);
  assert.equal(refreshDocumentLibrary(data,added,prior),false);
  for (const change of [{actor:{id:"bob",role:"editor"}}, {workspace:"team-b"}, {actor:{...data.actor,role:"viewer"}}]) {
    assert.equal(refreshDocumentLibrary(data,{...added,...change},data.documents),false);
  }
  assert.equal(data.documents[0].version,2);
});
const doc = (title = "门店订单",...texts) => ({
  title, blocks:(texts.length ? texts : ["订单","库存","券"]).map(paragraph),
  block_ids:["A","B","C"], version:2, comments:[], can_edit:true,
});

test("稳定标识随段落调整，新增标识由服务端分配", () => {
  const {blocks,block_ids:ids} = doc();
  const idsAfter = (index, action) => editedIds(ids,index,action,editBlocks(blocks,index,action,1));
  assert.deepEqual(idsAfter(1,"split"),["A","B",null,"C"]);
  assert.deepEqual(idsAfter(0,"down"),["B","A","C"]);
  assert.deepEqual(idsAfter(1,"up"),["B","A","C"]);
  assert.deepEqual(idsAfter(2,"merge"),["A","B"]);
  assert.deepEqual(idsAfter(0,"heading1"),ids);
  assert.deepEqual(idsAfter(1,"remove"),["A","C"]);
  assert.deepEqual(editedIds(["A"],0,"remove",{blocks:[paragraph("")]}),[null]);
  assert.deepEqual(ids,["A","B","C"]);
});

test("历史版恢复保留仍存在的标识，已删除的段落需要新标识", () => {
  assert.deepEqual(restoredIds(doc(),{block_ids:["C","A","D"]}),["A",null,"C"]);
});

test("逐块解决冲突保留另一侧不冲突的变更，合并结果与远端互相独立", () => {
  const base = doc(), mine = doc("草稿","订单甲","库存甲","券"), live = doc("同伴","订单乙","库存","券乙");
  live.version = 3;
  const {conflicts,value} = reconcileDraft(base,mine,live,{"0":"local",title:"saved"});
  assert.deepEqual(conflicts.map(c=>c.key),["title","0"]);
  assert.equal(value.title,"同伴");
  assert.equal(value.version,3);
  assert.deepEqual(value.blocks.map(b=>b.text),["订单甲","库存甲","券乙"]);
  value.blocks[2].text = "新草稿";
  assert.equal(live.blocks[2].text,"券乙");
  assert.deepEqual(reconcileDraft(base,mine,mine).conflicts,[]);
});

test("并发调整结构时显式选择完整正文，显示对照时转义两端输入", () => {
  const base = doc(), mine = doc("门店订单","<b>标题</b>","库存","券"), live = doc();
  live.block_ids = ["B","C","D"];
  const {conflicts,value} = reconcileDraft(base,mine,live,{layout:"local"});
  assert.deepEqual(value.block_ids,[null,"B","C"]);
  const form = compareForm(conflicts,esc,documentMarkdown);
  assert.match(form,/内容块或顺序已变化/);
  assert.match(form,/&lt;b>/);
  assert.doesNotMatch(form,/<b>/);
});

test("未发意见绑定起草时的版本和段落，核对新版前不能发送，下一次更新仍需核对", () => {
  const draft = {block:"A", text:"额度需明确", reply:""};
  const item = doc();
  draft.origin = noteTarget(item,draft);
  assert.equal(changedTarget(item,draft),false);
  item.version++;
  item.blocks[0].text = "<新规则>";
  assert.equal(changedTarget(item,draft),true);
  const warning = commentsPanel(item,draft,ui);
  assert.match(warning,/起草时 · v2　订单/);
  assert.match(warning,/当前 · v3　&lt;新规则>/);
  assert.match(warning,/data-dc="post"[^>]*disabled/);
  assert.match(warning,/data-dc="confirm-anchor"/);
  draft.origin = noteTarget(item,draft);
  assert.equal(changedTarget(item,draft),false);
  draft.block = "B";
  assert.equal(changedTarget(item,draft),true);
  draft.block = "A";
  item.version++;
  assert.equal(changedTarget(item,draft),true);
});

test("在线成员按身份去重，显示名作为纯文本", () => {
  const html = participants([{id:"A",name:"张三"},{id:"A",name:"张三"},{id:"B",name:"<script>"}],"A",esc);
  assert.match(html,/2 人在线/);
  assert.doesNotMatch(html,/<script>/);
});

test("评论侧栏区分删除与改动的原文，按当前标识定位，显式重新打开已解决意见", () => {
  const item = doc();
  const row = {id:"thread",version:1,text:"<img>",quote:"<正文>",at:"2026",author:"<A>",
    replies:[{author:"研发",text:"</textarea><img>",at:"2026"}]};
  item.comments = [{...row,anchor:"changed",block_id:"C"},{...row,anchor:"deleted",block_id:"OLD",resolved:true}];
  const html = commentsPanel(item,{text:"</textarea><img>"},ui);
  assert.match(html,/已改动/);
  assert.match(html,/已移除/);
  assert.match(html,/data-dc="locate" data-id="2"/);
  assert.match(html,/重新打开/);
  assert.doesNotMatch(html,/<img>|<正文>|<A>/);
  const readonly = commentsPanel({...item,can_edit:false},{unresolved:true},ui);
  assert.doesNotMatch(readonly,/已移除|dc-compose|data-dc="(?:resolve|reply|reopen)"/);
});

test("未结评论、终版作者和历史视图分别受评审权限约束，场景和仓库可以互相核对", () => {
  const item = doc();
  item.comments = [{resolved:false}];
  item.review = {analysis:{model_name:"本机",questions:[{block:2,text:"<img>"}],
    scenarios:[{block:2,id:"AC-03",repo:"service",text:"过期券"}],
    tasks:[{repo:"promotion-service",block:3,text:"核对状态",scenarios:["AC-02","AC-03"]}]},
    reason:"请另一人确认",can_approve:false};
  const html = reviewPanel(item,ui);
  assert.match(html,/尚有 1 条意见未解决/);
  assert.match(html,/data-dc="approve"[^>]*disabled/);
  assert.match(html,/AC-02 · AC-03/);
  assert.doesNotMatch(html,/<img>/);
  item.review.approved_by = "负责人";
  item.review.can_transfer = true;
  item.review.target = {version:2,status:"draft"};
  const linked = reviewPanel(item,ui);
  assert.match(linked,/查看需求 v2/);
  assert.match(linked,/更新评审记录/);
  assert.doesNotMatch(reviewPanel(item,ui,true),/data-dc="(?:analyze|approve|convert)"/);
});
