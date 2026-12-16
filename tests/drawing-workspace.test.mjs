import assert from "node:assert/strict";
import test from "node:test";
import {drawingSVG,validateDrawing,deleteSelection,drawingTemplate} from "../web/drawing.js";
import {endpoint} from "../web/drawing-shapes.js";
import {edgeGeometry} from "../web/drawing-routes.js";
import {expanded,groupNodes,translate,resize,subset,duplicate,frame,inside,LIMIT} from "../web/drawing-workspace.js";

const flow=()=>drawingTemplate("flow"), ids=new Set(["n1","n2"]);
test("旧图仍严格校验，新图坐标、尺寸和组合与后端约束一致",()=>{
  const legacy=flow();
  assert.equal(expanded(legacy),legacy);
  const wide={...flow(),version:2};
  const override=props=>({...wide,nodes:[{...wide.nodes[0],...props}],edges:[]});
  const good=override({x:-LIMIT,y:LIMIT,width:48,height:900});
  assert.equal(validateDrawing(good),good);
  assert.throws(()=>validateDrawing({...good,version:3}));
  for (const bad of [{width:200},{height:50},{height:0,width:240},{width:1201,height:90},{width:48,height:31},
    {width:48.5,height:48},{group:"g1"},{group:1},{x:LIMIT+1},{y:-LIMIT-1},{x:0.5},{x:false},{script:"x"}])
    assert.throws(()=>validateDrawing(override(bad)));
  assert.throws(()=>validateDrawing({...legacy,version:undefined}));
  const nodes=Array.from({length:161},(_,i)=>({...legacy.nodes[0],id:"n"+i}));
  const edges=Array.from({length:257},(_,i)=>({from:i<159?"n0":"n1",to:"n"+(i<159?i+1:i-157),label:""}));
  const full={version:2,nodes:nodes.slice(0,160),edges:edges.slice(0,256)};
  assert.equal(validateDrawing(full),full);
  assert.throws(()=>validateDrawing({...full,nodes}));
  assert.throws(()=>validateDrawing({...full,edges}));
});

test("框选触及组成员即包含整组，复制保留内部连线，删除不留孤儿",()=>{
  const graph=groupNodes(flow(),ids);
  const primary=new Set(["n1"]);
  assert.equal(inside(graph.nodes,{x:100,y:180},{x:121,y:203}).length,2);
  const piece=subset(graph,primary);
  assert.equal(piece.nodes.length,2);
  assert.equal(piece.edges.length,1);
  const {graph:copy,copies}=duplicate(graph,piece);
  assert.equal(copies[0].group,copies[1].group);
  assert.notEqual(copies[0].group,graph.nodes[0].group);
  assert.deepEqual(copy.edges.at(-1),{from:copies[0].id,to:copies[1].id,label:""});
  assert.deepEqual(deleteSelection(copy,copies[0].id),graph);
  const moved=translate(graph,primary,-LIMIT,LIMIT).graph;
  validateDrawing(moved);
  assert.equal(moved.nodes[1].x-moved.nodes[0].x,240);
  assert.equal(moved.nodes[0].y,moved.nodes[1].y);
  const ungroup=groupNodes(moved,primary,true);
  assert.ok(ungroup.nodes.every(n=>!n.group));
});

test("负坐标、远端分支、放大缩小及旧版边缘折线均在 SVG 内",()=>{
  const graph=translate(flow(),ids,-4570,-3210).graph;
  graph.nodes[2].x=17030;
  const svg=drawingSVG(graph);
  const box=svg.match(/viewBox="([^"]+)"/)[1].split(" ").map(Number);
  for (const node of graph.nodes) {
    const f=frame(node);
    assert.ok(f.left>=box[0] && f.top>=box[1] && f.right<=box[0]+box[2] && f.bottom<=box[1]+box[3]);
  }
  const legacy=flow();
  legacy.nodes[0].x=80;
  Object.assign(legacy.edges[0],{route:"elbow",fromPort:"left"});
  const output=drawingSVG(legacy);
  const start=Number(output.match(/viewBox="(-?\d+)/)[1]);
  assert.ok(start<0);
  assert.doesNotMatch(output,/data-resize|data-guide|draw-frame/);
});

test("八个拖动方向锚定对边，等比缩放、辅助线和禁用吸附可区分",()=>{
  const graph=flow();
  for(const dir of ["ne","n","nw","e","w","se","s","sw"]) {
    const n=resize(graph,"n1",dir,36,24).graph.nodes[0];
    const old=frame(graph.nodes[0]), next=frame(n);
    assert.equal(old[dir.includes("w")?"right":"left"],next[dir.includes("w")?"right":"left"]);
    assert.equal(old[dir.includes("n")?"bottom":"top"],next[dir.includes("n")?"bottom":"top"]);
  }
  const node=resize(graph,"n1","se",80,12,true).graph.nodes[0];
  assert.equal(node.width/node.height,160/90);
  const snapped=translate(graph,new Set(["n5"]),-246,0,5);
  assert.equal(snapped.graph.nodes[4].x,360);
  assert.equal(snapped.guides[0].axis,"x");
  assert.equal(translate(graph,new Set(["n5"]),-246,0,0).graph.nodes[4].x,364);
  assert.equal(snapped.graph.nodes[4].y,400);
  assert.equal(graph.nodes[4].x,610);
});

test("完整模板移动障碍节点后自动绕路，手动直线保持指定样式",()=>{
  const graph=drawingTemplate("storeV2");
  const edge=graph.edges.find(e=>e.from==="n14" && e.to==="n15");
  assert.equal(edge.route,undefined);
  const geometry=(graph,edge)=>edgeGeometry(edge,new Map(graph.nodes.map(n=>[n.id,n])),false,endpoint);
  assert.match(geometry(graph,edge).path,/Q/);
  const moved=translate(graph,new Set(["n16"]),0,-180).graph;
  const path=geometry(moved,edge).path;
  assert.ok(path.split("L").length>=4,path);
  assert.equal(geometry(moved,{...edge,route:"straight"}).path.split("L").length,2);
});
