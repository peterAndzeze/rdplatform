import test from "node:test";
import assert from "node:assert/strict";
import {continueWriting,liveCursor,shiftSelection} from "../web/doc-live.js";

const doc=(text,extra={})=>({title:"订单",blocks:[{type:"paragraph",text}],block_ids:["1"],...extra});

test("A remote insertion moves an active caret by its UTF-16 length",()=>{
  assert.deepEqual(shiftSelection("订单取消","🍧订单取消",[2,4]),[4,6]);
  assert.deepEqual(shiftSelection("部分取消","部分商品取消",[2,2]),[4,4]);
  assert.deepEqual(shiftSelection("订单明细","明细",[2,4]),[0,2]);
  assert.deepEqual(shiftSelection("订单","订单（已确认）",[0,1]),[0,1]);
});

test("Committed prefix isn't duplicated when more input follows an in-flight save",()=>{
  const sent=doc("订单退券"), draft=doc("订单退券，库存释放");
  const next=continueWriting(sent,draft,doc("门店订单退券",{version:3}));
  assert.deepEqual(next,doc("门店订单退券，库存释放",{version:3}));
  assert.deepEqual(draft,doc("订单退券，库存释放"));
  assert.equal(continueWriting(sent,draft,doc("订单退券。")).blocks[0].text,"订单退券。，库存释放");
});

test("Concurrent conflicting continuations keep a draft for review",()=>{
  const sent=doc("过期券退回"), draft=doc("过期券作废");
  assert.equal(continueWriting(sent,draft,doc("过期券解绑")),null);
  assert.equal(continueWriting(sent,draft,doc("过期券退回",{block_ids:["new"]})),null);
  assert.equal(continueWriting(sent,doc("过期券退回",{title:"草稿"}),doc("过期券退回",{title:"评审"})),null);
});

test("A new block or inactive field never supplies a foreign cursor",()=>{
  const field={matches:()=>true,closest:()=>({dataset:{index:"0"}})};
  const saved=doc("订单",{block_ids:["d".repeat(32)]});
  assert.equal(liveCursor(saved,null),undefined);
  assert.equal(liveCursor(doc("订单"),field),undefined);
  assert.deepEqual(liveCursor(saved,field,()=>[0,2]),{block_id:"d".repeat(32),start:0,end:2});
});
