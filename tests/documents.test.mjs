import test from "node:test";
import assert from "node:assert/strict";
import {draftDocument, editBlocks, renderBlocks, documentMarkdown} from "../web/documents.js";

const esc = text => String(text).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const req = {id:"REQ-042", project:"P1", title:"门店订单部分取消", revisions:[
  {number:1, source:"原始规则"},
  {number:2, source:"部分取消\nAC-03 过期券返还\n\n验收"},
]};

test("按指定项目、需求、版本起草并保留空行，拒绝跨项目或静默回落", () => {
  const draft = draftDocument("P1", "requirement", req, 2);
  assert.deepEqual(draft.source, {requirement:"REQ-042", version:2});
  assert.equal(draft.blocks.map(b => b.text).join("\n"), req.revisions[1].source);
  assert.equal(draftDocument("P1", "requirement", req, 1).blocks[0].text, "原始规则");
  assert.throws(() => draftDocument("P2", "requirement", req, 1));
  assert.throws(() => draftDocument("P1", "requirement", req, 3));
});

test("长需求按字符边界分块，超限时明确阻止截断", () => {
  function blocks(source) {
    return draftDocument("P1", "requirement", {...req, revisions:[{source, number:3}]}, 3).blocks;
  }
  const paragraphs = Array.from({length:370}, (_, i) => "验收项" + i).join("\n");
  const grouped = blocks(paragraphs);
  assert.ok(grouped.length <= 200);
  assert.equal(grouped.map(b => b.text).join("\n"), paragraphs);
  assert.equal(blocks("📁".repeat(2001))[1].text, "📁");
  assert.throws(() => blocks("字".repeat(40001)), /40,000/);
});

test("空白、方案和清单模板独立，勾选状态独立", () => {
  const blank = draftDocument("P", "blank");
  assert.deepEqual(blank.blocks, [{type:"paragraph",text:""}]);
  assert.ok(draftDocument("P", "plan").blocks.some(b => b.type === "heading2"));
  const item = draftDocument("P", "test").blocks.find(b => b.type === "todo");
  item.checked = true;
  assert.equal(draftDocument("P", "test").blocks.find(b => b.type === "todo").checked, false);
});

test("工具栏、分段和重排保留选区，不丢失待办状态", () => {
  const original = [{type:"todo", text:"已测过期券", checked:true}];
  const split = editBlocks(original, 0, "split", 2);
  assert.deepEqual(split.blocks, [{type:"todo", text:"已测", checked:true}, {type:"todo", text:"过期券", checked:false}]);
  assert.equal(split.target, 1);
  assert.equal(original[0].text, "已测过期券");
  const moved = editBlocks(split.blocks, 0, "down", 1, 2);
  assert.deepEqual([moved.target, moved.start, moved.end], [1, 1, 2]);
  assert.equal(moved.blocks[1].checked, true);
  const heading = editBlocks(moved.blocks, 1, "heading3", 1, 2);
  assert.deepEqual(heading.blocks[1], {type:"heading3", text:"已测"});
  assert.deepEqual([heading.start,heading.end], [1,2]);
  assert.equal(editBlocks([{type:"todo", text:"", checked:false}], 0, "split", 0).blocks[0].type, "paragraph");
});

test("退格合并、删除最后一块、限额与段内选区替换", () => {
  const single = [{type:"paragraph",text:"联调和验收"}];
  const split = editBlocks(single, 0, "split", 2, 3);
  assert.equal(split.blocks[1].text, "验收");
  const merged = editBlocks(split.blocks, 1, "merge", 0);
  assert.equal(merged.blocks[0].text, "联调验收");
  assert.equal(merged.start, 2);
  assert.deepEqual(editBlocks(single, 0, "remove", 0).blocks, [{type:"paragraph", text:""}]);
  assert.throws(() => editBlocks(Array(200).fill(single[0]), 5, "add", 0), /200/);
  assert.throws(() => editBlocks([{type:"paragraph",text:"字".repeat(2000)}, ...single], 1, "merge", 0), /2,000/);
});

test("Markdown 导出保留类型、代码内围栏、连续序号与换行", () => {
  const md = documentMarkdown({title:"验收", blocks:[
    {type:"heading1", text:"目标"}, {type:"heading2", text:"测试"}, {type:"heading3", text:"清单"},
    {type:"ordered",text:"一"}, {type:"ordered",text:"二"}, {type:"todo", text:"旧单", checked:true},
    {type:"todo", text:"新单", checked:false}, {type:"ordered", text:"三"},
    {type:"quote", text:"说明\n补充"}, {type:"bullet", text:"列表"}, {type:"code", text:"```\n代码"},
  ]});
  assert.ok(md.startsWith("# 验收\n\n# 目标\n\n## 测试\n\n### 清单"));
  assert.match(md,/1\. 一\n2\. 二\n\n- \[x\] 旧单\n- \[ \] 新单\n\n1\. 三/);
  assert.ok(md.endsWith("> 说明\n> 补充\n\n- 列表\n\n````\n```\n代码\n````\n"));
});

test("正文作为纯文本，查看模式禁用勾选和编辑", () => {
  const blocks = [{type:"todo", checked:true, text:'</textarea><img src=x onerror="alert()">'}];
  const html = renderBlocks(blocks,false,esc);
  assert.doesNotMatch(html,/<img/);
  assert.match(html,/&lt;img/);
  assert.match(html,/checked disabled/);
  assert.match(html,/contenteditable="false"|aria-readonly="true"/);
  assert.doesNotMatch(renderBlocks(blocks,true,esc),/readonly="true"|disabled/);
});

test("段落切分与合并保留格式，图注不能被转换成普通段落", () => {
  const row = {type:"paragraph", text:"最后一件", marks:[{start:1,end:4,kind:"bold"}]};
  const split = editBlocks([row],0,"split",2);
  assert.deepEqual(split.blocks[1].marks,[{start:0,end:2,kind:"bold"}]);
  const joined = editBlocks(split.blocks,1,"merge",0);
  assert.equal(joined.blocks[0].text,row.text);
  assert.equal(joined.blocks[0].marks.at(-1).end,4);
  const image = {type:"drawing",text:"",drawing:{nodes:[],edges:[]}};
  assert.deepEqual(editBlocks([image],0,"heading1",0).blocks,[image]);
  assert.deepEqual(editBlocks([image,row],1,"merge",0).blocks,[image,row]);
});
