import {test} from "node:test";
import assert from "node:assert/strict";
import {parseTSV,pasteGrid,tableBlock,tableHTML,tableMarkdown} from "../web/doc-table.js";

test("新表格各行独立，尺寸限制与服务器一致",()=>{
  const block = tableBlock();
  assert.equal(block.type,"table");
  assert.equal(block.text,"");
  block.rows[0][0] = "场景";
  assert.equal(block.rows.length,3);
  assert.deepEqual(block.rows[1],["","",""]);
  assert.equal(tableBlock(100,20).rows.length,100);
  for (const dimensions of [[-1,1],[1,0],[101,1],[20,21],[1.5,1],["1",3]])
    assert.throws(()=>tableBlock(...dimensions),/行/);
});

test("粘贴 Excel 内容保留空白、单双引号、单元格内换行和原始公式",()=>{
  assert.equal(parseTSV("普通文本\n第二段"),null);
  assert.equal(parseTSV('"只有一个\t单元格"'),null);
  assert.deepEqual(parseTSV('编号\t核对项\t结果\r\nAC-03\t"核对\r\n""时间""\t券"\t\r\nAC-04\t=1+1\r\n').rows,[
    ["编号","核对项","结果"],["AC-03",'核对\n"时间"\t券',""],["AC-04","=1+1",""],
  ]);
  assert.deepEqual(parseTSV("\t\t\n\t\t\n").rows,[["","",""],["","",""]]);
  assert.deepEqual(parseTSV("a\tb\n\n").rows,[["a","b"],["",""]]);
  assert.throws(()=>parseTSV('未闭合\t"内容'),/引号/);
  assert.throws(()=>parseTSV("a\t\u0000"),/控制字符/);
});

test("从当前单元格粘贴扩展矩阵，超限整批拒绝且未改原表",()=>{
  const original = parseTSV("编号\t说明\nAC-03\t过期券");
  const result = pasteGrid(original,1,1,[["关闭绑定","库存释放"],["重复","不返还"]]);
  assert.deepEqual(result.rows,[["编号","说明",""],["AC-03","关闭绑定","库存释放"],["","重复","不返还"]]);
  assert.throws(()=>pasteGrid(original,99,0,[["多"],["行"]]),/行/);
  assert.throws(()=>pasteGrid(original,0,19,[["多","列"]]),/列/);
  assert.throws(()=>pasteGrid(original,0,0,[["🎫".repeat(2001)]]),/2,000/);
  assert.equal(pasteGrid(original,0,0,[["🎫".repeat(2000)]]).rows[0][0].length,4000);
  assert.throws(()=>pasteGrid(original,0,0,Array.from({length:21},()=>["a".repeat(2000)])),/40,000/);
  assert.deepEqual(original.rows,[["编号","说明"],["AC-03","过期券"]]);
});

test("只读版本没有增删控件，单元格文字的 HTML 字符安全显示",()=>{
  const row = tableBlock(1,1);
  row.rows[0][0] = '\n</textarea><img src=x> & 业务';
  const readonly = tableHTML(row,2,false);
  assert.match(readonly,/第 3 块表格/);
  assert.doesNotMatch(readonly,/<img|<button/);
  assert.match(readonly,/ readonly>\n\n&lt;\/textarea&gt;&lt;img src=x&gt; &amp; 业务/);
  const editable = tableHTML(row,2,true);
  assert.doesNotMatch(editable,/readonly/);
  assert.equal((editable.match(/ disabled/g)||[]).length,2);
  assert.equal((editable.match(/data-table-action=/g)||[]).length,4);
  assert.match(editable,/data-row="0" data-col="0"/);
});

test("Markdown 正确转义用户提供的管道符、换行、标签和外部图片语法",()=>{
  const row = tableBlock(2,2);
  row.rows = [["状态","说明"],["AC-03 | 过期券","![a](url)\n<img>"]];
  assert.equal(tableMarkdown(row),"| 状态 | 说明 |\n| --- | --- |\n| AC-03 \\| 过期券 | !\\[a\\](url)<br>&lt;img&gt; |");
});
