import test from "node:test";
import assert from "node:assert/strict";
import {orderBoard} from "../web/order-board.js";
import {versionChanges, versionDiff} from "../web/doc-version-diff.js";

const esc = t => String(t).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
const doc = (version, rows) => ({id:"doc",project:"retail",version,title:"部分取消",
  block_ids:rows.map(([id])=>id),blocks:rows.map(([,b])=>typeof b==="string" ? {type:"paragraph",text:b} : b)});
const compare = (a,b) => versionDiff(a,b,{esc});

test("只比较同一篇文档的已保存快照，不接受错配、缺少或重复的内容块标识",()=>{
  const a=doc(1,[["p","订单"],["q","库存"]]);
  for (const extra of [{id:"other"},{project:"other"},{version:0},{block_ids:["p","p"]},
                       {block_ids:[null,"q"]},{block_ids:["x"]},{block_ids:undefined}]) {
    const html=compare(a,{...a,version:2,title:"私有资料",...extra});
    assert.match(html,/无法对比/);
    assert.doesNotMatch(html,/私有资料|库存|订单/);
  }
});

test("只统计真正调整相对位置的块，插入和删除不会造成其他段落整体移位",()=>{
  const a=doc(1,[["a","重复"],["b","重复"],["c","库存"]]);
  const b=doc(7,[["x","新段落"],["a","重复"],["b","变动"]]);
  b.title="改名";
  const diff=versionChanges(a,b);
  assert.deepEqual(diff.counts,{added:1,removed:1,edited:1,moved:0});
  assert.ok(diff.title);
  assert.equal(diff.changes.find(r=>r.edited).from,1);
  assert.match(compare(a,b),/文档标题/);
  const c=doc(2,[["b","变动"],["a","重复"],["c","库存"]]);
  assert.ok(versionChanges(a,c).counts.moved);
  assert.match(compare(a,c),/顺序/);
  assert.match(compare(a,{...a,version:7}),/没有变化/);
});

test("支持中文和整颗表情，富文本样式与待办完成情况均可见，插入的标记只按文本显示",()=>{
  const a=doc(1,[["a","取消😀<img onerror=x>"],["b",{type:"todo",text:"核对",checked:false}],["c","流程"]]);
  const b=doc(2,[["a","取消😄<img onerror=x>"],["b",{type:"todo",text:"核对",checked:true}],
    ["c",{type:"paragraph",text:"流程",marks:[{kind:"bold",start:0,end:2}]}]]);
  b.title="<script>evil</script>";
  const html=compare(a,b);
  assert.doesNotMatch(html,/<img|<script|\uFFFD/);
  for (const t of ["😀","😄","待完成","已完成","加粗","&lt;script&gt;"]) assert.ok(html.includes(t),t);
  assert.equal(versionChanges(a,b).counts.edited,3);
});

test("表格按坐标标出旧值和新值，图片仅显示宽度、替换与题注信息",()=>{
  const a=doc(1,[["t",{type:"table",text:"",rows:[["项目","数量"],["订单","5"]]}],
    ["i",{type:"image",text:"旧图注",image:"IMG-private",width:50}]]);
  const b=structuredClone(a);
  b.version=2;
  b.blocks[0].rows[1][1]="3";
  b.blocks[0].rows.push(["<img>","取消"]);
  Object.assign(b.blocks[1],{image:"https://example.test/private",width:75,text:"新图注"});
  const html=compare(a,b);
  for (const t of ["B2","3 行","&lt;img&gt;","图片已替换","50%","75%","旧图注","新图注"]) assert.ok(html.includes(t),t);
  assert.doesNotMatch(html,/https:|IMG-private|<img/);
});

test("门店部分取消画板独立比较节点、端点和连线属性，数组重排不冒充连接变化",()=>{
  const board=orderBoard();
  const a=doc(1,[["d",{type:"drawing",text:"取消流程",drawing:board}]]);
  const b=structuredClone(a);
  b.version=3;
  const g=b.blocks[0].drawing;
  g.edges.reverse();
  assert.equal(versionChanges(a,b).changes.length,0);
  g.nodes[0].label="<script>改名</script>";
  g.nodes[0].width+=10;
  g.nodes[0].x+=16;
  g.edges[0].route=g.edges[0].route==="straight"?"curve":"straight";
  g.edges[0].label="重试";
  const old=g.edges[1];
  g.edges[1]={from:old.to,to:old.from,label:"回传"};
  const html=compare(a,b);
  for (const t of ["图形","连线","位置","尺寸","重试","回传","&lt;script&gt;"]) assert.ok(html.includes(t),t);
  assert.equal(html.match(/<svg /g)?.length,2);
  assert.equal(html.match(/data-dv-change/g)?.length,6);
  assert.doesNotMatch(html,/<script>|NaN|Infinity/);
  assert.equal(board.nodes.length,27);
  assert.equal(board.edges.length,32);
});

test("大表格保留修改计数，分两版呈现，细节设上限",()=>{
  const grid=value=>({type:"table",text:"",rows:Array.from({length:100},()=>Array(20).fill(value))});
  const html=compare(doc(1,[["a",grid("")]]),doc(2,[["a",grid("x")]]));
  assert.match(html,/2000/);
  assert.match(html,/仅列/);
  assert.ok(html.length<15000);
});

test("新增和移除图形不借用相同文字，删除连线显示原端点，旧数据不被改写",()=>{
  const drawing={nodes:[
    {id:"n1",kind:"ellipse",label:"开始",x:150,y:250,color:"blue"},
    {id:"n2",kind:"diamond",label:"核对",x:520,y:250,color:"orange"}],
    edges:[{from:"n1",to:"n2",label:"确认"}]};
  const a=doc(1,[["flow",{type:"drawing",text:"流程",drawing}]]);
  const copy=structuredClone(a),b=structuredClone(a);
  b.version=3;
  b.blocks[0].drawing.nodes[1].id="n3";
  b.blocks[0].drawing.edges[0].to="n3";
  const html=compare(a,b);
  assert.match(html,/新增 图形 · n3 · 核对/);
  assert.match(html,/删除 图形 · n2 · 核对/);
  assert.match(html,/删除 连线 · n1 · 开始 → n2 · 核对/);
  assert.match(html,/新增 连线 · n1 · 开始 → n3 · 核对/);
  assert.deepEqual(a,copy);
});

test("大画板保留文字对照和变更统计，不重复为两个最大画布计算路径",()=>{
  const nodes=Array.from({length:160},(_,i)=>({id:"n"+i,label:"处理"+i,x:i*300,y:0,kind:"rect",color:"blue"}));
  const edges=nodes.slice(1).map((n,i)=>({from:nodes[i].id,to:n.id,label:""}));
  const a=doc(1,[["d",{type:"drawing",text:"图",drawing:{version:2,nodes,edges}}]]);
  const b=structuredClone(a);
  b.version=20;
  b.blocks[0].drawing.nodes[159].label="重放取消";
  const html=compare(a,b);
  assert.match(html,/处理159/);
  assert.match(html,/重放取消/);
  assert.match(html,/放大查看/);
  assert.doesNotMatch(html,/<svg|<img/);
});
