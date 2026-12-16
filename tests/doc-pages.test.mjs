import test from "node:test";
import assert from "node:assert/strict";
import {ancestors,pageRows} from "../web/doc-pages.js";

const page=(id,parent=null,project="P-01")=>Object.freeze({id,parent,project});
const main=page("订单"), detail=page("按行取消","订单"), checks=page("验收","按行取消");
const other=page("结算"), second=page("退款","订单");
const rows=Object.freeze([checks,other,detail,second,main]);
const visible=(rows,folded=new Set(),flat=false)=>pageRows(rows,folded,flat)
  .map(({doc,depth,children})=>[doc.id,depth,children]);

test("按文档层级显示子页，同级保留接口顺序，先返回子页也能挂到正确上级",()=>{
  assert.deepEqual(visible(rows),[
    ["结算",0,false],["订单",0,true],["按行取消",1,true],["验收",2,false],["退款",1,false],
  ]);
  assert.deepEqual(ancestors(rows,checks),[main,detail]);
  assert.deepEqual(ancestors(rows,main),[]);
});

test("父页收起后不显示整条子树，重新展开时仍保留各子页折叠状态",()=>{
  const folded=new Set([main.id,detail.id]);
  assert.deepEqual(visible(rows,folded),[["结算",0,false],["订单",0,true]]);
  folded.delete(main.id);
  assert.deepEqual(visible(rows,folded),[
    ["结算",0,false],["订单",0,true],["按行取消",1,true],["退款",1,false],
  ]);
  assert.deepEqual([...folded],[detail.id]);
});

test("搜索平铺匹配项，不受折叠影响，不补入未命中的父页",()=>{
  const matches=[checks,detail,other];
  const folded=new Set([main.id,detail.id]);
  assert.deepEqual(visible(matches,folded,true),[
    ["验收",0,false],["按行取消",0,false],["结算",0,false],
  ]);
  assert.deepEqual(visible([],folded,true),[]);
});

test("上级不可见时以可见页为根，面包屑不跨越缺失或其他项目的上级",()=>{
  assert.deepEqual(visible([checks,detail]),[["按行取消",0,true],["验收",1,false]]);
  assert.deepEqual(ancestors([detail],checks),[detail]);
  assert.deepEqual(ancestors([main],checks),[]);
  assert.deepEqual(ancestors([page(main.id,null,"P-02"),detail],checks),[detail]);
  assert.deepEqual(ancestors(rows,null),[]);
});

test("异常的重复标识、循环引用或自引用不会造成递归或重复导航",()=>{
  const a=page("A","B"), b=page("B","A"), self=page("C","C");
  assert.deepEqual(ancestors([a,b],a),[b]);
  assert.deepEqual(ancestors([self],self),[]);
  assert.deepEqual(visible([main,detail,main,detail]),[["订单",0,true],["按行取消",1,false]]);
});
