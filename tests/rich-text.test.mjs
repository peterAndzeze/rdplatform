import {test} from "node:test";
import assert from "node:assert/strict";
import {pasteRichBlocks,richField,formattedText,toggleRich,spliceRich,sliceRich} from "../web/rich-text.js";

const esc = text => text.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const text = "A🎫订单";
const row = {type:"todo",checked:true,text};
const mark = (start,end,kind="bold") => ({start,end,kind});

test("编辑框只允许既定格式及纯文本，中文换行、特殊符号和只读状态完整", () => {
  const value = {type:"paragraph",text:"订单\n<img src=x> & 退款",marks:[mark(0,2),mark(4,9,"script")]};
  const html = richField(value,1,false,esc,"请输入");
  assert.match(html,/contenteditable="false"/);
  assert.match(html,/第 2 块 · 正文/);
  assert.match(html,/<strong data-rt="bold">订单<\/strong>\n&lt;img src=x> &amp; 退款/);
  assert.doesNotMatch(html,/<img|script|请输入/);
  assert.match(richField(row,0,true,esc,'"'), /data-placeholder="&quot;"/);
});

test("格式按 UTF-16 索引切换，保留待办状态，禁止拆开表情", () => {
  const bold = toggleRich(row,0,text.length,"bold");
  assert.deepEqual(toggleRich(row,1,2,"bold"),row);
  assert.deepEqual(toggleRich(bold,1,3,"bold"),{...row,marks:[mark(0,1),mark(3,5)]});
  assert.deepEqual(toggleRich(bold,0,text.length,"bold"),row);
  assert.equal(formattedText(toggleRich(row,1,3,"bold")),"A**🎫**订单");
  assert.deepEqual(row,{type:"todo",checked:true,text});
});

test("重叠格式正确嵌套，取消一类格式仍保留其他格式", () => {
  const bold = toggleRich(row,0,4,"bold");
  const overlap = toggleRich(bold,1,5,"italic");
  assert.match(richField(overlap,0,true,esc),/A<em data-rt="italic">🎫订<\/em><\/strong><em data-rt="italic">单<\/em>/);
  assert.deepEqual(toggleRich(overlap,0,4,"bold").marks,[mark(1,5,"italic")]);
  for (const kind of ["strike","highlight","underline","code"]) {
    assert.equal(toggleRich(row,0,1,kind).marks[0].kind,kind);
  }
});

test("换行、纯文本替换、分段后标记随正文变化", () => {
  const tagged = toggleRich(row,1,5,"italic");
  const inserted = spliceRich(tagged,3,3,"\n");
  assert.deepEqual(inserted,{...row,text:"A🎫\n订单",marks:[mark(1,6,"italic")]});
  assert.deepEqual(spliceRich(tagged,1,5,""),{...row,text:"A"});
  assert.deepEqual(sliceRich(tagged,3),{...row,text:"订单",marks:[mark(0,2,"italic")]});
  assert.deepEqual(sliceRich(tagged,0,1),{...row,text:"A"});
});

test("整段代码及超限格式请求不会写入新标记", () => {
  const code = {type:"code",text};
  assert.equal(toggleRich(code,0,1,"bold"),code);
  assert.equal(formattedText({...code,marks:[mark(0,1)]}),text);
  const full = {...row,text:"x".repeat(520),marks:Array.from({length:256},(_,i)=>mark(i*2,i*2+1))};
  assert.equal(toggleRich(full,516,519,"italic"),full);
});

test("多行粘贴解析 Markdown，保留空行，仅将 HTML 当纯文本", () => {
  const input = "# 门店\r\n## 部分取消\r### AC-03\n\n- [ ] 核对\n* [X] 完成\n- 列表\n2. 顺序\n> 引用\n<img src=x>\n";
  const {rows,caret} = pasteRichBlocks({type:"paragraph",text:""},0,0,input);
  assert.deepEqual(rows,[
    {type:"heading1",text:"门店"},{type:"heading2",text:"部分取消"},{type:"heading3",text:"AC-03"},
    {type:"paragraph",text:""},{type:"todo",text:"核对",checked:false},{type:"todo",text:"完成",checked:true},
    {type:"bullet",text:"列表"},{type:"ordered",text:"顺序"},{type:"quote",text:"引用"},
    {type:"paragraph",text:"<img src=x>"},{type:"paragraph",text:""}
  ]);
  assert.equal(caret,0);
  assert.doesNotMatch(richField(rows.at(-2),1,true,esc),/<img/);
});

test("选区两侧的待办状态、emoji 和跨选区格式保留，光标位于插入末尾", () => {
  const item = {...row,marks:[mark(0,5),mark(3,5,"italic")]};
  assert.deepEqual(pasteRichBlocks(item,1,3,"# 字面\n- 新🎫"),{
    rows:[{...row,text:"A# 字面",marks:[mark(0,1)]},
          {type:"bullet",text:"新🎫订单",marks:[mark(3,5),mark(3,5,"italic")]}],
    caret:3
  });
  assert.equal(item.text,text);
  assert.deepEqual(pasteRichBlocks(item,0,5,"# 新标题\n正文").rows,
    [{type:"heading1",text:"新标题"},{type:"paragraph",text:"正文"}]);
});

test("超过 2000 字按 Unicode 拆分，末尾原文和标记始终在末块", () => {
  const input = "券".repeat(1998)+"🎫"+"文".repeat(2000)+"🎫";
  const result = pasteRichBlocks({...row,marks:[mark(3,5)]},1,3,input);
  assert.equal(result.rows.map(r=>r.text).join(""),"A"+input+"订单");
  assert.ok(result.rows.every(r=>Array.from(r.text).length <= 2000 && !/[\ud800-\udfff]/u.test(r.text)));
  assert.equal(result.rows.at(-1).text.slice(result.caret),"订单");
  assert.deepEqual(result.rows.at(-1).marks,[mark(result.caret,result.caret+2)]);
  assert.equal(pasteRichBlocks(row,0,0,"短文本"),null);
  assert.equal(pasteRichBlocks({type:"code",text:""},0,0,"# 原文\n- 列表"),null);
  const oversized = {type:"paragraph",text:"券".repeat(2001)};
  const repaired = pasteRichBlocks(oversized,0,0,"首行\n");
  assert.equal(repaired.rows.map(r => r.text).join(""),"首行"+oversized.text);
  assert.equal(repaired.caret,0);
});
