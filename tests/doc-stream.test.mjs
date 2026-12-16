import assert from "node:assert/strict";
import test from "node:test";
import {continueWriting,mergeGrid,liveCursor} from "../web/doc-live.js";
import {reconcileDraft} from "../web/document-collaboration.js";

const grid=rows=>({title:"订单",block_ids:["1"],blocks:[{type:"table",text:"",rows}]});

test("Keep unsent table input on a concurrent acknowledgement",()=>{
  const sent=grid([["门店","订单"],["A","1"]]);
  const local=grid([["门店","订单"],["A","12"]]);
  const saved=grid([["门店","订单"],["B","1"]]);
  assert.deepEqual(continueWriting(sent,local,saved),grid([["门店","订单"],["B","12"]]));
  assert.deepEqual(local.blocks[0].rows[1],["A","12"]);
  assert.equal(continueWriting(sent,local,grid([["门店","订单"],["B","13"]])),null);
});

test("Only overlapping cells require a choice; retain disjoint edits on both sides",()=>{
  const before=grid([["门店","数","备注"],["A","0",""]]);
  const local=grid([["门店","数","备注"],["B","1",""]]);
  const remote=grid([["门店","数","备注"],["A","2","过期"]]);
  const {conflicts}=reconcileDraft(before,local,remote);
  assert.equal(conflicts.length,1);
  assert.match(conflicts[0].label,/第 2 行第 2 列/);
  const {value}=reconcileDraft(before,local,remote,{[conflicts[0].key]:"local"});
  assert.deepEqual(value.blocks[0].rows[1],["B","1","过期"]);
  assert.deepEqual(remote.blocks[0].rows[1],["A","2","过期"]);
});

test("Do not attach edits to reordered, inserted or deleted rows or columns",()=>{
  const before=[["1","2"],["3","4"]], mine=[["1","2"],["3","5"]];
  for(const remote of [[before[1],before[0]],[["2","1"],["4","3"]],[before[1]],[...before,["6","7"]]])
    assert.equal(mergeGrid(before,mine,remote),null);
});

test("Newly allocated ids survive continued typing while the receipt is missing",()=>{
  const sent={...grid([["abc"]]),block_ids:[null]};
  const next={...grid([["abcd"]]),block_ids:[null]};
  assert.deepEqual(continueWriting(sent,next,grid([["abc"]])),grid([["abcd"]]));
  assert.equal(continueWriting(sent,next,grid([["another"]])),null);
});

test("Grid cursor coordinates stay inside the wire's selection bounds",()=>{
  const doc={...grid([[""]]),block_ids:["a".repeat(32)]};
  const field={matches:()=>true,closest:()=>({dataset:{index:0}}),dataset:{row:"99",col:"19"}};
  assert.deepEqual(liveCursor(doc,field),{block_id:doc.block_ids[0],start:1999,end:1999});
});

test("A drawing caption and a node edit are independent, two caption edits need review",()=>{
  const diagram=(text,label="确认")=>({title:"订单",block_ids:["1"],blocks:[{type:"drawing",text,
    drawing:{version:2,nodes:[{id:"n1",kind:"rect",label,x:200,y:90,color:"blue"}],edges:[]}}]});
  const before=diagram("图名"), local=diagram("取消过程"), saved=diagram("图名","已确认");
  assert.deepEqual(continueWriting(before,local,saved),diagram("取消过程","已确认"));
  const other=diagram("门店订单","已确认");
  assert.equal(continueWriting(before,local,other),null);
  const {conflicts}=reconcileDraft(before,local,other);
  assert.equal(conflicts.length,1);
  assert.match(conflicts[0].label,/图名/);
  assert.deepEqual(reconcileDraft(before,local,other,{[conflicts[0].key]:"local"}).value,diagram("取消过程","已确认"));
});

test("Choosing a conflicting shape label keeps both independent moves and color changes",()=>{
  const page=(label,x,color)=>({title:"图",block_ids:["1"],blocks:[{type:"drawing",text:"",
    drawing:{version:2,nodes:[{id:"n1",kind:"rect",label,x,y:90,color}],edges:[]}}]});
  const base=page("审批",160,"blue"), local=page("财务审批",250,"blue"), saved=page("复核",160,"teal");
  const {conflicts}=reconcileDraft(base,local,saved);
  assert.equal(conflicts.length,1);
  assert.match(conflicts[0].label,/图形.*文字/);
  for (const [choice,text] of [["local","财务审批"],["saved","复核"]]) {
    const merged=reconcileDraft(base,local,saved,{[conflicts[0].key]:choice});
    assert.deepEqual(merged.value,page(text,250,"teal"));
  }
});
