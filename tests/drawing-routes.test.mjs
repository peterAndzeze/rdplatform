import test from "node:test";
import assert from "node:assert/strict";
import {edgeGeometry} from "../web/drawing-routes.js";

function board(...points) {
  return new Map(points.map(([x,y],i)=>["n"+i,{id:"n"+i,x,y}]));
}
const rectangle=(n,x,y)=>{
  const dx=x-n.x,dy=y-n.y,scale=Math.max(1,Math.abs(dx)/75,Math.abs(dy)/35);
  return [n.x+dx/scale,n.y+dy/scale];
};
function line(map,fields={},back=false) {
  return edgeGeometry({from:"n0",to:"n1",label:"",...fields},map,back,rectangle);
}
function corners({path}) {
  const points=path.slice(1).split("L").map(p=>p.trim().split(" ").map(Number));
  for(let i=1;i<points.length;i++) {
    const [x,y]=points[i-1], [u,v]=points[i];
    assert.ok((x===u)!==(y===v),path);
  }
  return points;
}
function avoids(points, node) {
  for(let i=1;i<points.length;i++) {
    const [x,y]=points[i-1], [u,v]=points[i];
    assert.ok(Math.max(x,u)<=node.x-75 || Math.min(x,u)>=node.x+75 ||
      Math.max(y,v)<=node.y-35 || Math.min(y,v)>=node.y+35,JSON.stringify({node,points}));
  }
}

test("旧版直连仍按原来曲线导出，双向边分离且文字落在线上",()=>{
  const map=board([180,250],[580,250]);
  const original=JSON.stringify([...map]);
  assert.deepEqual(line(map),{path:"M255 250Q380 250 505 250",x:255,y:250,u:505,v:250,mx:380,my:250,angle:0});
  assert.equal(line(map,{},true).my,296.75);
  assert.equal(line(map,{from:"n1",to:"n0"},true).my,203.25);
  assert.equal(JSON.stringify([...map]),original);
});

test("直线与曲线支持锁定端口，移动节点重算并保留连接方向",()=>{
  const map=board([150,300],[560,300]);
  const fixed={fromPort:"bottom",toPort:"left"};
  assert.equal(line(map,{...fixed,route:"straight"}).path,"M150 335L485 300");
  const curve=line(map,{...fixed,route:"curve"});
  assert.match(curve.path,/^M150 335C/);
  assert.equal(curve.angle,0);
  assert.notEqual(curve.my,300);
  map.get("n1").x=700;
  const shifted=line(map,{...fixed,route:"curve"});
  assert.equal(shifted.u,625);
  assert.equal(shifted.v,300);
  assert.equal(shifted.angle,0);
  assert.notEqual(shifted.path,curve.path);
});

test("折线自动避让中间节点，互逆边分开，箭头紧贴目标",()=>{
  const map=board([120,300],[880,300],[350,300],[600,300]);
  const opts={route:"elbow"};
  const bend=line(map,opts,true);
  const reverse=line(map,{...opts,from:"n1",to:"n0"},true);
  for(const route of [bend,reverse]) {
    const points=corners(route);
    for(const node of map.values()) avoids(points,node);
    assert.ok(points.length>=4);
    assert.deepEqual(points.at(-1),[route.u,route.v]);
  }
  assert.notEqual(bend.my,reverse.my);
  assert.equal(bend.angle,0);
  assert.equal(Math.abs(reverse.angle),180);
});

test("同侧、背向和垂直端口的折线沿指定方向出入，不从节点内部绕回",()=>{
  const map=board([180,180],[730,180]);
  for (const [fromPort,toPort] of [["left","left"],["top","top"],["left","right"],["bottom","left"],["left","bottom"]]) {
    const edge=line(map,{route:"elbow",fromPort,toPort});
    const points=corners(edge);
    for (const node of map.values()) avoids(points,node);
    assert.ok(points.every(([x,y])=>x>=0&&x<=1000&&y>=0&&y<=600));
    assert.equal(Math.abs(edge.angle),{right:180,left:0,bottom:90,top:90}[toPort]);
  }
});

test("重合节点和边缘端口均输出可用的有限坐标",()=>{
  for (const map of [board([500,300],[500,300]),board([80,45],[920,555])]) {
    for(const route of [undefined,"straight","curve","elbow"]) {
      for(const fromPort of [undefined,"left","right","top","bottom"]) {
        const out=line(map,{route,fromPort,toPort:fromPort},true);
        assert.doesNotMatch(out.path,/NaN|Infinity|undefined/);
        for(const [k,v] of Object.entries(out)) if(k!=="path") assert.ok(Number.isFinite(v));
        if(route==="elbow") assert.ok(corners(out).length>1);
      }
    }
  }
});

test("自动路由在移动后绕开背向节点，相邻折线不回折",()=>{
  const map=board([180,300],[600,250]);
  const fields={fromPort:"right",toPort:"left"};
  assert.equal(line(map,fields).path,"M255 300L525 250");
  const close=line(map,{fromPort:"top",toPort:"left",route:"elbow"});
  assert.equal(close.path,"M180 265L180 250L525 250");
  map.get("n0").x=840;
  const points=corners(line(map,fields));
  for(const node of map.values()) avoids(points,node);
  map.get("n0").x=432;
  map.get("n0").y=250;
  assert.equal(line(map,{route:"elbow"}).path,"M507 250L525 250");
});
