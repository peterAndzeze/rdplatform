import test from "node:test";
import assert from "node:assert/strict";
import {orderBoard} from "../web/order-board.js";
import {drawingTemplate,drawingSVG,validateDrawing} from "../web/drawing.js";

const graph=orderBoard();
const node=n=>graph.nodes.find(item=>item.id==="n"+n);
function outgoing(n) {
  return Object.fromEntries(graph.edges.filter(edge=>edge.from===node(n).id)
    .map(edge=>[edge.label,Number(edge.to.slice(1))]));
}

test("门店订单 v2 全流程可编辑、可导出，全部节点从入口可达",()=>{
  assert.equal(validateDrawing(graph).version,2);
  assert.deepEqual(drawingTemplate("storeV2"),graph);
  const other=orderBoard();
  other.nodes[0].label="修改副本";
  assert.notEqual(graph.nodes[0].label,other.nodes[0].label);
  const visited=new Set(["n1"]);
  for (const id of visited) for (const e of graph.edges) if(e.from===id) visited.add(e.to);
  assert.equal(visited.size,graph.nodes.length);
  assert.deepEqual(graph.nodes.flatMap(n=>n.label.match(/AC-\d{2}/g)||[]).sort(),
    ["AC-01","AC-02","AC-03","AC-04","AC-05","AC-06"]);
  for (const [i,a] of graph.nodes.entries()) for (const b of graph.nodes.slice(i+1)) {
    assert.ok(Math.abs(a.x-b.x)>(a.width+b.width)/2 || Math.abs(a.y-b.y)>(a.height+b.height)/2,
      a.id+" 与 "+b.id+" 重叠");
  }
  const svg=drawingSVG(graph);
  assert.equal(svg.match(/data-edge=/g).length,graph.edges.length);
  assert.equal(svg.match(/data-node=/g).length,graph.nodes.length);
  assert.doesNotMatch(svg,/NaN|Infinity|undefined/);
});

test("AC-04、AC-05 先去重再校验，重复、冲突和拒绝不触发库存与营销",()=>{
  assert.deepEqual(outgoing(2),{是:3,否:6});
  assert.deepEqual(outgoing(3),{是:4,否:5});
  assert.match(node(4).label,/沿用原记录/);
  assert.match(node(5).label,/拒绝冲突/);
  assert.deepEqual(outgoing(6),{是:7,否:8});
  assert.deepEqual(outgoing(7),{是:9,否:8});
  for (const n of [4,5,8]) assert.deepEqual(outgoing(n),{});
  assert.equal(outgoing(9)[""],10);
  assert.equal(outgoing(10)[""],11);
});

test("AC-01 至 AC-03 只在取消最后一件时比对首次受理时间，临界时刻按过期处理",()=>{
  assert.deepEqual(outgoing(11),{营销:12,库存:20});
  assert.equal(outgoing(12)[""],13);
  assert.equal(outgoing(13)[""],14);
  assert.deepEqual(outgoing(14),{否:15,是:16});
  assert.match(node(15).label,/AC-01 保留原券绑定/);
  assert.match(node(16).label,/首次受理时间早于券到期时间/);
  assert.deepEqual(outgoing(16),{早于:17,等于或晚于:18});
  assert.match(node(17).label,/AC-02 有效券返还一次/);
  assert.match(node(18).label,/AC-03 过期券关闭绑定/);
  for (const n of [15,17,18]) assert.equal(outgoing(n)[""],19);
});

test("AC-06 独立消费、核对两份回执，迟到可恢复，超时先对账",()=>{
  assert.match(node(12).label,/营销按操作号去重/);
  assert.match(node(20).label,/库存按操作号去重/);
  assert.match(node(21).label,/仅释放本次取消的数量/);
  for (const n of [20,21,22]) assert.equal(outgoing(n)[""],n+1);
  assert.deepEqual(outgoing(19),{营销回执:24});
  assert.deepEqual(outgoing(23),{库存回执:24});
  assert.deepEqual(outgoing(24),{是:27,否:25});
  assert.deepEqual(outgoing(25),{回执到齐:27,超时:26});
  assert.match(node(26).label,/三方对账/);
  assert.deepEqual(outgoing(26),{补齐确认:27});
  assert.deepEqual(outgoing(27),{});
});
