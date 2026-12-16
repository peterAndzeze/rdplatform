import test from "node:test";
import assert from "node:assert/strict";
import {outlineMarkup,outlineRows} from "../web/doc-outline.js";

const esc = s => s.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
const markup = (doc,folded=[]) => outlineMarkup(outlineRows(doc),new Set(folded),esc);
const block = (type,text="") => ({type,text});

test("标题与画板保留原始块序号，跳级标题归入最近的上级，画板不产生子标题",()=>{
  const doc={title:"门店订单部分取消 v2",blocks:[
    block("drawing","系统概览"),block("heading1","取消规则"),block("paragraph","可退金额"),
    block("heading3","数量"),block("drawing","数量锁定"),block("heading2","金额"),
    block("heading1","验收"),block("heading2","金额"),block("heading3","退款超时"),
  ]};
  const rows=outlineRows(doc);
  assert.deepEqual(rows.map(r=>[r.index,r.depth]),[[-1,0],[0,1],[1,1],[3,2],[4,3],[5,2],[6,1],[7,2],[8,3]]);
  assert.deepEqual(rows[2].children.map(c=>c.index),[3,5]);
  assert.deepEqual(rows[4].children,[]);
  const html=markup(doc);
  assert.match(html,/data-outline-index="-1"/);
  assert.match(html,/data-outline-index="8"/);
  assert.doesNotMatch(html,/data-outline-fold="4"|可退金额|data-jump/);
});

test("稳定块标识跟随标题移动，折叠状态各自独立，草稿空标识不会互相覆盖",()=>{
  const doc={title:"订单",blocks:[block("heading1","A"),block("heading2","B"),
    block("drawing","C"),block("heading1","D"),block("heading2","E")],block_ids:["a","b","c",null,null]};
  const html=markup(doc,["b"]);
  assert.match(html,/data-outline-fold="0" aria-expanded="true"/);
  assert.match(html,/data-outline-fold="1" aria-expanded="false"/);
  assert.match(html,/data-outline-fold="3" aria-expanded="true"/);
  assert.equal((html.match(/<ul hidden>/g)||[]).length,1);
  doc.blocks.unshift(block("paragraph"));
  doc.block_ids.unshift(null);
  assert.match(markup(doc,["b"]),/data-outline-fold="2" aria-expanded="false"/);
  const rows=outlineRows(doc);
  assert.notEqual(rows.at(-1).key,rows.at(-2).key);
});

test("空白文档、空标题和无图注画板均有可识别入口，正文不会成为标题",()=>{
  assert.equal(markup(null),"");
  const blank=markup({title:" ",blocks:[block("paragraph","不进目录"),block("table"),block("image")]});
  assert.match(blank,/未命名文档/);
  assert.doesNotMatch(blank,/不进目录|data-outline-fold/);
  const draft=markup({blocks:[block("heading2"),block("drawing")]});
  assert.match(draft,/未命名标题/);
  assert.match(draft,/画板/);
});

test("完整保留长标题和特殊字符，HTML 标记、内部标识与图形正文不会进入导航属性",()=>{
  const fullTitle="门店订单".repeat(120);
  const html=markup({title:fullTitle,blocks:[
    block("heading1",'" onfocus="alert(1)<img src=x>'),
    {type:"drawing",text:"<流程>",drawing:{nodes:[{label:"隐私正文"}]}}],
    block_ids:["internal-1","internal-2"]});
  assert.ok(html.includes('title="'+fullTitle+'"'));
  assert.match(html,/&quot; onfocus=&quot;alert\(1\)&lt;img src=x&gt;/);
  assert.match(html,/&lt;流程&gt;/);
  assert.doesNotMatch(html,/" onfocus=|<img|<流程>|隐私正文|internal-/);
});
