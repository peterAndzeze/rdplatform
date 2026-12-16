import {test} from "node:test";
import assert from "node:assert/strict";
import {editSelection} from "../web/doc-selection.js";

const p = (text,marks) => ({type:"paragraph",text,...(marks ? {marks} : {})});

test("跨段删除保留前后片段及格式，定位合并光标",()=>{
  const first = p("库存释放",[{start:0,end:4,kind:"bold"}]);
  const last = p("不返还券",[{start:1,end:4,kind:"italic"}]);
  const result = editSelection([first,p("中间段落"),last],2,1);
  assert.deepEqual(result,{rows:[p("库存返还券",[
    {start:0,end:2,kind:"bold"},{start:2,end:5,kind:"italic"},
  ])],caret:2});
  assert.equal(first.text,"库存释放");
  assert.equal(last.marks[0].start,1);
});

test("跨段粘贴换行，首段与尾段格式按 UTF-16 偏移保留",()=>{
  const result = editSelection([p("首次修改"),p("原文🎫",[{start:2,end:4,kind:"underline"}])],2,2,"受理\n- [ ] 核对");
  assert.deepEqual(result,{rows:[p("首次受理"),
    {type:"todo",checked:false,text:"核对🎫",marks:[{start:2,end:4,kind:"underline"}]}],caret:2});
  assert.deepEqual(editSelection([p("🎫"),p("🎫")],1,1).rows,[p("🎫")]);
});

test("不静默覆盖中间的图文、代码、表格或超长正文",()=>{
  for (const type of ["image","drawing","table","code"])
    assert.throws(()=>editSelection([p("a"),{type,text:"常规"},p("b")],0,1),/连续/);
  assert.throws(()=>editSelection([p("原".repeat(2000)),p("权")],2000,0),/段落太长/);
  assert.deepEqual(editSelection([p("a"),p("b")],0,1),{rows:[p("")],caret:0});
});
