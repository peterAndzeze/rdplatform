import test from "node:test";
import assert from "node:assert/strict";
import {drawingTemplate, drawingSVG, deleteSelection, validateDrawing, nextPlacement, editConnection} from "../web/drawing.js";

test("流程图、思维导图和门店模板均可保存、重开并导出独立 SVG", () => {
  for (const type of ["flow","mind","store"]) {
    const model = drawingTemplate(type);
    const snapshot = JSON.stringify(model);
    const svg = drawingSVG(JSON.parse(snapshot));
    assert.match(svg,/^<svg xmlns="http:\/\/www.w3.org\/2000\/svg" .*viewBox="0 0 1000 600"/);
    assert.equal(svg.match(/data-node=/g).length,model.nodes.length);
    assert.equal(svg.match(/data-edge=/g).length,model.edges.length);
    assert.equal(svg,drawingSVG(model));
    assert.doesNotMatch(svg,/NaN|undefined|Infinity|<script|href=|url\(|<foreignObject|stroke-dasharray/);
    assert.equal(snapshot,JSON.stringify(model));
    model.nodes[0].label="副本";
    assert.equal(JSON.stringify(drawingTemplate(type)),snapshot);
  }
  assert.match(drawingSVG(drawingTemplate("store")),/AC-03/);
  assert.throws(()=>drawingSVG(drawingTemplate("blank")));
  assert.throws(()=>drawingTemplate("unknown"));
});

test("图形、连线和辅助标题都转义文字，不接受附加属性", () => {
  const graph = drawingTemplate("flow");
  graph.nodes[0].label = '</title><image href="a" /> & 图';
  graph.edges[0].label = '<script>坏</script>';
  const svg = drawingSVG(graph);
  assert.doesNotMatch(svg,/<image|<script|& 图/);
  assert.match(svg,/&lt;image href=&quot;a&quot;/);
  assert.match(svg,/&lt;script&gt;坏&lt;\/script&gt;/);
  assert.throws(()=>drawingSVG({...graph, html:"x"}));
  graph.nodes[0].onload="x";
  assert.throws(()=>drawingSVG(graph));
  delete graph.nodes[0].onload;
  graph.edges[0].style="x";
  assert.throws(()=>drawingSVG(graph));
});

test("位置、编号、颜色、单行字数的边界与服务端一致", () => {
  const graph=drawingTemplate("flow");
  const node={...graph.nodes[0],id:"n12345678",x:80,y:45,label:"🍦".repeat(50)};
  const single=overrides=>({nodes:[{...node,...overrides}],edges:[]});
  assert.doesNotThrow(()=>drawingSVG(single({})));
  assert.doesNotThrow(()=>drawingSVG(single({x:920,y:555,kind:"text",color:"gray"})));
  for (const bad of [
    {x:79},{x:921},{x:200.1},{x:"123"},{y:44},{y:556},{kind:"constructor"},{color:"__proto__"},
    {label:"  "},{label:"A\nB"},{label:"\u0000"},{label:"\ud800"},{label:"字".repeat(51)},
    {id:"n"},{id:"m2"},{id:"n123456789"},{id:"n1\n"},
  ]) assert.throws(()=>validateDrawing(single(bad)));
  graph.nodes[1].id=graph.nodes[0].id;
  assert.throws(()=>validateDrawing(graph));
});

test("拒绝失效、自连、重复和超长的连线，允许双向连接及重叠节点", () => {
  const graph=drawingTemplate("flow");
  const add=edge=>({...graph,edges:[...graph.edges,{from:"n2",to:"n1",label:"",...edge}]});
  for (const bad of [{from:"n1"},{from:"n6"},{to:"n6"},{from:"n1",to:"n2"},{label:"a\nb"},{label:"字".repeat(21)}]) {
    assert.throws(()=>validateDrawing(add(bad)));
  }
  assert.doesNotThrow(()=>validateDrawing(add({label:"🍦".repeat(20)})));
  graph.nodes[1].x=graph.nodes[0].x;
  assert.doesNotMatch(drawingSVG(add({})),/NaN|Infinity/);
});

test("每幅图最多 40 个节点、64 条有向边", () => {
  const base=drawingTemplate("mind").nodes[0];
  const nodes=Array.from({length:41},(_,i)=>({...base,id:"n"+i}));
  const edges=Array.from({length:65},(_,i)=>({from:i<39?"n0":"n1",to:"n"+(i<39?i+1:i-37),label:""}));
  assert.doesNotThrow(()=>validateDrawing({nodes:nodes.slice(0,40),edges:edges.slice(0,64)}));
  assert.throws(()=>validateDrawing({nodes,edges:[]}));
  assert.throws(()=>validateDrawing({nodes:nodes.slice(0,40),edges}));
});

test("删除节点清理相关连线，单删连线保留节点，原图不变", () => {
  const original=drawingTemplate("flow");
  const saved=JSON.stringify(original);
  const smaller=deleteSelection(original,"n3");
  assert.equal(smaller.nodes.length,original.nodes.length-1);
  assert.ok(smaller.edges.every(edge=>edge.from!=="n3" && edge.to!=="n3"));
  assert.doesNotThrow(()=>validateDrawing(smaller));
  const unlinked=deleteSelection(original,0);
  assert.deepEqual(unlinked.nodes,original.nodes);
  assert.deepEqual(unlinked.edges,original.edges.slice(1));
  assert.equal(JSON.stringify(original),saved);
});

test("按指定方向扩展并优先避免遮挡现有节点",()=>{
  const origin={x:500,y:300};
  const nodes=[origin];
  for (const [side,dx,dy] of [["right",214,0],["left",-214,0],["top",0,-136],["bottom",0,136]]) {
    const point=nextPlacement(nodes,origin,side);
    assert.deepEqual(point,{x:origin.x+dx,y:origin.y+dy});
    nodes.push(point);
  }
  const alternative=nextPlacement(nodes,origin,"right");
  assert.ok(nodes.every(({x,y})=>Math.abs(x-alternative.x)>=160 || Math.abs(y-alternative.y)>=90));
});

test("画布边缘和密集布局仍产生可保存的整数位置",()=>{
  const model=drawingTemplate("store");
  for (let i=0;i<32;i++) {
    const parent=model.nodes.at(-1);
    model.nodes.push({...parent,id:"n"+(i+9),...nextPlacement(model.nodes,parent,"left")});
  }
  assert.ok(model.nodes.some(n=>n.x<0));
  assert.throws(()=>validateDrawing(model));
  model.version=2;
  assert.deepEqual(validateDrawing(model),model);
  assert.equal(new Set(model.nodes.map(({x,y})=>x+","+y)).size,40);
});

test("连线调整保留条件、交换端口，恢复自动后兼容旧图",()=>{
  const graph=drawingTemplate("flow");
  const original=structuredClone(graph);
  const move=editConnection(graph,2,"to","n1","top");
  const anchor=editConnection(move,2,"from","n3","right");
  const bent=editConnection(anchor,2,"route","elbow");
  assert.deepEqual(editConnection(bent,2,"reverse").edges[2],
    {from:"n1",to:"n3",label:"是",route:"elbow",fromPort:"top",toPort:"right"});
  assert.deepEqual(editConnection(bent,2,"route","auto").edges[2],{from:"n3",to:"n1",label:"是"});
  assert.deepEqual(graph,original);
  assert.throws(()=>editConnection(graph,2,"to","n5"));
  assert.throws(()=>editConnection(graph,2,"to","n3"));
});

test("在判断分支中插入步骤时条件仅随第一段保留，端口归属不变",()=>{
  const graph=drawingTemplate("flow");
  graph.nodes.push({...graph.nodes[0],id:"n6",kind:"manual",label:"复核"});
  Object.assign(graph.edges[2],{fromPort:"right",toPort:"left",route:"curve"});
  const result=editConnection(graph,2,"insert","n6");
  assert.deepEqual(result.edges.slice(2,4),[
    {from:"n3",to:"n6",label:"是",fromPort:"right",route:"curve"},
    {from:"n6",to:"n4",label:"",toPort:"left",route:"curve"},
  ]);
  assert.equal(graph.edges.length,5);
  assert.throws(()=>editConnection(graph,2,"insert","n7"));
});

test("图形端口及走线只允许枚举字符串，同向边换样式仍算重复",()=>{
  const graph=drawingTemplate("flow");
  const extra=bits=>({...graph,edges:[{from:"n3",to:"n4",label:"",...bits}]});
  for (const key of ["route","toPort","fromPort"]) {
    for (const bad of ["auto","__proto__","x",["left"],null,false,undefined,{}])
      assert.throws(()=>drawingSVG(extra({[key]:bad})));
  }
  for (const route of ["straight","elbow","curve"]) {
    const e=extra({route,fromPort:"bottom",toPort:"left"});
    assert.doesNotMatch(drawingSVG(e),/undefined|NaN|Infinity/);
    assert.throws(()=>validateDrawing({...graph,edges:graph.edges.concat(e.edges)}));
  }
});
