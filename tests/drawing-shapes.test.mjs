import test from "node:test";
import assert from "node:assert/strict";
import {shapes, shapeGlyphs, shapeGroups, outline, caption, endpoint} from "../web/drawing-shapes.js";

const colors={blue:["蓝","#4269d7","#edf3ff","#1c3d95"]};
const node=kind=>({kind,x:500,y:300,label:shapes[kind],color:"blue"});
const kinds=Object.keys(shapes);

test("图形菜单各组与缩略图、画布一一对应",()=>{
  assert.equal(kinds.length,20);
  assert.deepEqual(Object.values(shapeGroups).flat().sort(),kinds.slice().sort());
  assert.deepEqual(Object.keys(shapeGlyphs).sort(),kinds.slice().sort());
  assert.equal(new Set(Object.values(shapes)).size,kinds.length);
  assert.equal(new Set(Object.values(shapeGlyphs)).size,kinds.length);
  for (const kind of kinds) {
    assert.match(shapeGlyphs[kind],/^M[MLHVACTQSZmlhvactqsz0-9., -]+$/);
    assert.doesNotMatch(outline(node(kind),colors),/undefined|NaN|Infinity|href|<image|script|url\(/);
  }
});

test("短标签、50 字中文和特殊字符完整保留，文字始终按 XML 文本输出",()=>{
  for (const kind of kinds) {
    for (const label of [shapes[kind],"门店部分取消".repeat(8)+"退款","🍦".repeat(50),'</text><image href="a"/> & 图']) {
      const xml=caption({...node(kind),label},colors);
      assert.doesNotMatch(xml,/<image|NaN|undefined|Infinity|[\ud800-\udfff]/u);
      assert.equal(xml.replace(/<[^>]*>/g,"").replaceAll("&lt;","<").replaceAll("&gt;",">")
        .replaceAll("&quot;",'"').replaceAll("&amp;","&"),label);
    }
  }
});

test("从任意角度引线时端点在有效范围内，拖拽方向与移动偏移保持一致",()=>{
  for (const kind of kinds) {
    const item=node(kind);
    assert.deepEqual(endpoint(item,item.x,item.y),[item.x,item.y]);
    for (let t=0;t<360;t+=5) {
      const dx=Math.cos(t*Math.PI/180),dy=Math.sin(t*Math.PI/180);
      const [x,y]=endpoint(item,item.x+dx,item.y+dy);
      const [u,v]=endpoint({...item,x:80,y:45},80+dx*400,45+dy*400);
      assert.ok(u>=0 && u<=160 && v>=0 && v<=90,kind);
      assert.ok(Math.abs(x-u-420)<1e-6 && Math.abs(y-v-255)<1e-6,kind);
      assert.ok(Math.abs((x-item.x)*dy-(y-item.y)*dx)<1e-6,kind);
      assert.ok((x-item.x)*dx+(y-item.y)*dy>12,kind);
    }
  }
});

test("连线落在各自轮廓上，圆形、判断、斜边和圆角使用不同截点",()=>{
  assert.deepEqual(endpoint(node("diamond"),578,343),[539,321.5]);
  assert.deepEqual(endpoint(node("ellipse"),500,340),[500,339]);
  assert.deepEqual(endpoint(node("rect"),501,300),[575,300]);
  assert.ok(endpoint(node("rect"),575,335)[0]<575);
  assert.ok(endpoint(node("triangle"),575,300)[0]<550);
  assert.ok(endpoint(node("terminator"),575,335)[0]<570);
  assert.ok(endpoint(node("data"),575,300)[0]<575);
});
