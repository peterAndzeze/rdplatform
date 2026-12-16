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

function sizedBoard(...rows) {
  return new Map(rows.map(([x,y,width=160,height=90],i)=>["n"+i,{id:"n"+i,x,y,width,height}]));
}

function scaled(node,cx,cy) {
  const dx=cx-node.x,dy=cy-node.y;
  const scale=Math.max(Math.abs(dx)/(node.width/2),Math.abs(dy)/(node.height/2));
  return [node.x+dx/scale,node.y+dy/scale];
}

function freeRoute(map,options={}) {
  const edge={from:"n0",to:"n1",label:"提交",...options};
  const route=edgeGeometry(edge,map,false,scaled);
  const points=corners(route);
  for (const node of map.values()) {
    for(let i=1;i<points.length;i++) {
      const [x,y]=points[i-1],[u,v]=points[i];
      assert.ok(Math.max(x,u)<=node.x-node.width/2 || Math.min(x,u)>=node.x+node.width/2 ||
        Math.max(y,v)<=node.y-node.height/2 || Math.min(y,v)>=node.y+node.height/2,route.path);
    }
  }
  return {points,route};
}

test("自动与折线均在交错障碍间多次转弯，指定端口保持方向",()=>{
  const map=sizedBoard([0,0],[1400,0],[300,-200,160,550],[600,200,160,550],
    [900,-200,160,550],[1200,200,160,550]);
  for (const route of [undefined,"elbow"]) {
    const {points}=freeRoute(map,{route,fromPort:"right",toPort:"left"});
    assert.ok(points.length>=10);
    assert.deepEqual(points[0],[80,0]);
    assert.deepEqual(points.at(-1),[1320,0]);
    assert.ok(points.every(([,y])=>Math.abs(y)<200));
  }
});

test("超出旧画布的宽高、负坐标和极远坐标均按真实外框避让",()=>{
  for (const offset of [-9_995_000,9_995_000]) {
    const map=sizedBoard([offset-2100,offset,1200,600],[offset+2000,offset,320,150],[offset,offset,1200,900]);
    const {route}=freeRoute(map,{fromPort:"right",toPort:"left"});
    assert.ok(Math.abs(route.my-offset)>=450);
    assert.equal(Math.abs(route.x-offset),1500);
    assert.equal(Math.abs(route.u-offset),1840);
  }
});

test("障碍移动或缩放触发重算，手动直线和曲线保留用户选择",()=>{
  const map=board([-480,0],[480,0],[0,0]);
  const original=line(map);
  assert.match(original.path,/L/);
  assert.equal(line(map,{route:"straight"}).path,"M-405 0L405 0");
  assert.match(line(map,{route:"curve"}).path,/Q/);
  map.get("n2").y=200;
  assert.match(line(map).path,/Q/);
  map.get("n2").height=500;
  assert.match(line(map).path,/L/);
  map.get("n2").height=90;
  map.get("n2").y=0;
  assert.deepEqual(line(map),original);
});

test("双向连线检查弧线本身，避开直线外的障碍",()=>{
  const map=board([180,250],[580,250],[380,330]);
  const forward=line(map,{},true);
  const reverse=line(map,{from:"n1",to:"n0"},true);
  for (const n of map.values()) avoids(corners(forward),n);
  assert.match(reverse.path,/Q/);
});

test("分支条件沿线滑动，避免长文字压住邻近节点",()=>{
  const map=sizedBoard([-600,0],[600,0],[0,52,160,90]);
  const {route}=freeRoute(map,{route:"elbow",label:"受理成功后回写"});
  assert.equal(route.my,0);
  assert.ok(Math.abs(route.mx)>130);
});

test("紧靠的节点可沿共用边界引出锁定的连接点",()=>{
  const map=board([0,0],[-160,-28]);
  for (const [fromPort,toPort] of [["left","top"],["bottom","right"],["left","left"]]) {
    const points=corners(line(map,{route:"elbow",fromPort,toPort}));
    for(const n of map.values()) avoids(points,n);
  }
});
