import {test} from "node:test";
import assert from "node:assert/strict";
import {pageRows} from "../web/doc-pages.js";
import {localMatches,libraryRows,moveOptions,dropPosition,highlight} from "../web/doc-library.js";

const doc = (id,position,parent=null,other={})=>Object.freeze({id,position,parent,project:"订单",can_edit:true,...other});
const rows = Object.freeze([
  doc("支付",0,null,{project:"账务"}),
  doc("退款",1,null,{favorite:true,visited_at:"2026-12-16T12:26:59.112233+00:00"}),
  doc("退单",1,"取消"),
  doc("对账",0,"支付",{project:"账务",favorite:true,visited_at:"2026-12-15T09:10:00.999999+00:00"}),
  doc("取消",0,null,{visited_at:"2026-12-16T12:26:59.112234+00:00"}),
  doc("返券",0,"取消"),
  doc("券过期",0,"返券"),
  doc("只读",2,null,{can_edit:false}),
]);
const ids = rows=>rows.map(d=>d.id);

test("目录按同项目、同父级的位置排序，不跟随上次编辑顺序",()=>{
  const tree = pageRows(rows,new Set());
  assert.deepEqual(tree.filter(r=>r.doc.project==="订单").map(r=>[r.doc.id,r.depth]),
    [["取消",0],["返券",1],["券过期",2],["退单",1],["退款",0],["只读",0]]);
  assert.deepEqual(ids(pageRows(rows,new Set(),true).map(r=>r.doc)),ids(rows));
  const cross = pageRows([doc("主",0),doc("其他",0,"主",{project:"其他"})],new Set(["主"]));
  assert.deepEqual(cross.map(r=>r.depth),[0,0]);
});

test("拖放和菜单均排除自身、子孙节点、只读页及其他项目",()=>{
  const {branch,targets} = moveOptions(rows,"取消");
  assert.deepEqual(branch,new Set(["取消","退单","返券","券过期"]));
  assert.deepEqual([...targets],["退款"]);
  assert.deepEqual([...moveOptions(rows,"只读").targets],[]);
  assert.deepEqual([...moveOptions(rows,"不可见").targets],[]);
  assert.deepEqual([0,0.2,0.5,0.8,1].map(dropPosition),["before","before","inside","after","after"]);
});

test("个人收藏和最近访问尊重项目筛选，精确区分同一秒的访问顺序",()=>{
  assert.deepEqual(ids(libraryRows(rows,"favorites")),["退款","对账"]);
  assert.deepEqual(ids(libraryRows(rows,"favorites","账务")),["对账"]);
  assert.deepEqual(ids(libraryRows(rows,"recent")),["取消","退款","对账"]);
  assert.deepEqual(ids(libraryRows(rows,"recent","订单")),["取消","退款"]);
  const many = Array.from({length:50},(_,i)=>doc(i,i,null,{visited_at:"2026-12-16T09:00:"+String(i).padStart(2,"0")}));
  const recent = libraryRows(many,"recent");
  assert.equal(recent.length,30);
  assert.equal(recent[0].id,49);
  assert.equal(recent.at(-1).id,20);
});

test("按字面量标记匹配项，正文或搜索词中的 HTML 不会注入界面",()=>{
  const esc = value=>value.replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
  assert.equal(highlight("<svg>[A.]+ & [a.]+","[a.]+",esc),
    "&lt;svg&gt;<mark>[A.]+</mark> &amp; <mark>[a.]+</mark>");
  assert.equal(highlight("<img src=x>","<img",esc),"<mark>&lt;img</mark> src=x&gt;");
  assert.equal(highlight("测试 ABC","ＡＢＣ",esc),"测试 <mark>ABC</mark>");
  assert.equal(highlight("前文".repeat(30)+"退款明细","退款",esc,true),"…前文前文前文<mark>退款</mark>明细");
});

test("等待全文结果时，按标题、需求编号、项目和归属标签马上定位",()=>{
  const doc = {id:"doc",title:"支付",project:"store",source:{requirement:"REQ-042"},
    catalog:{domain_name:"交易",system_name:"前台",type_name:"验收",related_names:["退款"]}};
  for (const word of ["支付","req-042","门店","交易","前台","验收","退款"]) {
    assert.deepEqual(localMatches([doc,{title:"其他"}],word,key=>key==="store" ? "门店" : ""),[doc]);
  }
});
