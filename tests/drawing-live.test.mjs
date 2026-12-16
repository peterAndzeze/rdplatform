import test from "node:test";
import assert from "node:assert/strict";
import {drawingSession,mergeDrawing,rebaseDrawing} from "../web/drawing-live.js";

const node=(n,label="节点"+n,props={})=>({id:"n"+n,label,kind:"rect",color:"blue",x:n*120,y:120,...props});
const edge=(a,b,label="",props={})=>({from:"n"+a,to:"n"+b,label,...props});
const base=()=>({version:2,nodes:[node(1),node(2),node(3)],edges:[edge(1,2)]});
function edit(graph,index,delta){
  const next=structuredClone(graph);
  Object.assign(next.nodes[index],delta);
  return next;
}
function extend(graph,prefix){
  return {...graph,nodes:[...graph.nodes,node(4,prefix+"A",{group:"g1"}),node(5,prefix+"B",{group:"g1"})],
    edges:[...graph.edges,edge(1,4),edge(4,5,prefix),edge(5,2)]};
}

test("Same node and connection accept different independent properties",()=>{
  const initial=base();
  initial.edges[0].route="curve";
  const mine=edit(initial,0,{label:"送审",width:140,height:86});
  const theirs=edit(initial,0,{color:"orange",x:300});
  delete mine.edges[0].route;
  theirs.edges[0].label="通过";
  const combined=mergeDrawing(initial,mine,theirs);
  assert.deepEqual(combined.nodes[0],{...mine.nodes[0],x:300,color:"orange"});
  assert.deepEqual(combined.edges,[edge(1,2,"通过")]);
  assert.deepEqual(initial.edges,[edge(1,2,"",{route:"curve"})]);
  combined.nodes[2].x=550;
  assert.equal(theirs.nodes[2].x,360);
  assert.equal(mergeDrawing(initial,mine,edit(theirs,0,{label:"驳回"})),null);
});

test("Edits to the same edge and dangling endpoints cannot be guessed",()=>{
  const initial=base();
  const left={...base(),edges:[edge(1,2,"通过")]};
  const right={...base(),edges:[edge(1,2,"驳回")]};
  const deleted={version:2,nodes:[node(1),node(3)],edges:[]};
  assert.equal(mergeDrawing(initial,left,right),null);
  assert.equal(mergeDrawing(initial,deleted,left),null);
  assert.equal(mergeDrawing(initial,deleted,edit(initial,1,{label:"拒绝"})),null);
  assert.equal(mergeDrawing(initial,deleted,{...initial,edges:[edge(1,2),edge(2,3)]}),null);
  assert.equal(mergeDrawing(initial,{...initial,edges:[edge(3,2)]},{...initial,edges:[edge(1,3)]}),null);
  assert.equal(mergeDrawing(initial,{...initial,extra:0},initial),null);
  assert.deepEqual(mergeDrawing(initial,deleted,edit(initial,2,{label:"处理"})),edit(deleted,1,{label:"处理"}));
});

test("Concurrent allocation of the same shape and group ids never crosses connections",()=>{
  const initial=base(), mine=extend(initial,"通知"), saved=extend(initial,"入库");
  const next=rebaseDrawing({base:initial,local:mine,saved,undo:[initial]});
  assert.deepEqual(next.graph.nodes,[...saved.nodes,{...node(4,"通知A",{group:"g2"}),id:"n6"},
    {...node(5,"通知B",{group:"g2"}),id:"n7"}]);
  assert.deepEqual(next.graph.edges,[...saved.edges,edge(1,6),edge(6,7,"通知"),edge(7,2)]);
  assert.deepEqual(next.undo,[saved]);
  assert.equal(next.nodeId("n4"),"n6");
  assert.equal(next.nodeId("n1"),"n1");
});

test("A late ack rekeys unsent input, edges, selection, undo and redo alike",()=>{
  const initial=base(), ack=extend(initial,"通知"), other=extend(initial,"入库");
  const saved=mergeDrawing(initial,ack,other);
  const local=edit(ack,3,{label:"短信通知"});
  const redo=edit(local,4,{color:"purple"});
  const updated=rebaseDrawing({base:initial,local,saved,ack,undo:[initial,ack],redo:[redo]});
  assert.deepEqual(updated.graph,edit(saved,5,{label:"短信通知"}));
  assert.equal(updated.nodeId("n4"),"n6");
  assert.deepEqual(updated.undo,[other,saved]);
  assert.deepEqual(updated.redo,[edit(updated.graph,6,{color:"purple"})]);
  assert.equal(ack.nodes[3].id,"n4");
});

test("Undoing local input preserves other edits and doesn't revert a superseding revision",()=>{
  const first=base(), second=edit(first,0,{label:"已受理"}), mine=edit(second,1,{color:"red"});
  const saved=edit(mine,0,{label:"新状态"}), redo=edit(mine,2,{label:"检查"});
  const updated=rebaseDrawing({base:mine,local:mine,saved,undo:[first,second],redo:[redo]});
  assert.deepEqual(updated.undo,[edit(first,0,{label:"新状态"})]);
  assert.deepEqual(updated.redo,[edit(saved,2,{label:"检查"})]);
});

test("A shared board is live from the first edit, opening and receiving revisions never echo",()=>{
  const original=base(), events=[];
  let model=base(), dragging=false;
  const session=drawingSession({initial:original,read:()=>model,install:({graph})=>{model=graph;},
    busy:()=>dragging,notify:()=>{},onLive:g=>events.push(g),undo:[],redo:[]});
  const saved=edit(original,1,{label:"仓储"});
  session.changed();
  session.receive(saved);
  assert.equal(events.length,0);
  assert.equal(model.nodes[1].label,"仓储");
  model=edit(model,0,{label:"待应用"});
  session.changed();
  assert.deepEqual(events,[edit(saved,0,{label:"待应用"})]);
  session.changed();
  assert.equal(events.length,1);
  const ack=events[0];
  session.receive(ack,{ack});
  const updated=edit(ack,0,{color:"teal"});
  session.receive(updated);
  session.changed();
  assert.equal(events.length,1);
  assert.deepEqual(model,updated);
  dragging=true;
  model=edit(model,0,{x:600});
  const incoming=edit(updated,1,{label:"发货"});
  session.receive(incoming);
  session.changed();
  assert.equal(events.length,1);
  assert.deepEqual(session.snapshot(),updated);
  dragging=false;
  session.changed();
  assert.deepEqual(events[1],edit(incoming,0,{x:600}));
  assert.equal(session.receive(edit(incoming,0,{x:900})),false);
  assert.equal(session.conflicted(),true);
  assert.equal(model.nodes[0].x,600);
});

test("A conflict received mid-gesture is reported with the complete finished local edit",()=>{
  const initial=base(), events=[];
  let model=base(), busy=false;
  const session=drawingSession({initial,read:()=>model,install:()=>assert.fail("conflicting local state replaced"),
    busy:()=>busy,notify:()=>{},onLive:(graph,options)=>events.push({graph,options}),undo:[],redo:[]});
  session.changed();
  busy=true;
  model=edit(model,1,{x:520});
  assert.equal(session.receive(edit(initial,1,{x:410})),true);
  assert.equal(session.busy(),true);
  session.changed();
  assert.equal(events.length,0);
  model=edit(model,1,{x:610,y:240});
  busy=false;
  session.changed();
  assert.deepEqual(events,[{graph:model,options:{conflict:true,base:initial}}]);
  assert.equal(session.busy(),false);
  assert.equal(session.conflicted(),true);
  assert.equal(session.receive({...initial,extra:true}),false);
});

test("Deleted shape ids cannot be recycled onto a new node or a copied group",()=>{
  const initial=base();
  const session=drawingSession({initial,read:()=>base(),install:()=>{},busy:()=>false,
    notify:()=>{},onLive:()=>{},undo:[],redo:[]});
  assert.notEqual(session.fresh("n2"),"n2");
  const first=session.fresh("n8");
  assert.match(first,/^n[0-9]{8}$/);
  assert.notEqual(session.fresh("n8"),first);
  const graph=extend(base(),"通知");
  session.identifyCopies({graph,copies:graph.nodes.slice(3)});
  const [a,b]=graph.nodes.slice(3);
  assert.notEqual(a.id,b.id);
  assert.match(a.id,/^n[0-9]{8}$/);
  assert.match(a.group,/^g[0-9]{8}$/);
  assert.equal(a.group,b.group);
  assert.deepEqual(graph.edges[2],{from:a.id,to:b.id,label:"通知"});
  assert.deepEqual(graph.edges[0],edge(1,2));
});
