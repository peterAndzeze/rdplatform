import test from "node:test";
import assert from "node:assert/strict";
import {serviceMapPanel,bindServiceMap} from "../web/service-map.js";

const esc = s=>String(s ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc,time:x=>x,empty:esc,btn:(label,action,args)=>label+" "+action+" "+args.page};
const provider = {project:"P-01",name:"订单",repo:"orders",owner:"服务组",path:"routes.py",
  line:9,baseline:"1".repeat(40),revision:3};
const consumer = {project:"P-02",name:"门店",repo:"store",owner:"门店组",path:"src/Store.java",
  line:17,baseline:"2".repeat(64),revision:1};
const scenario = {project:"P-02",requirement:"REQ-F",title:"门店订单部分取消",version:2,id:"AC-03",repo:"store"};
const edge = {id:"a".repeat(64),proof:"b".repeat(64),kind:"http",value:"POST /orders/cancel",
  provider,consumer,ambiguous:false,status:"pending",scenarios:[scenario],decision:null,history:[]};
const decision = {status:"confirmed",reviewer:"阿满",at:"2026-12-10",note:"已核对调用方"};
const view = {project:"P-01",name:"订单",can_review:true,rows:[edge],limited:false};
const render = (props={}, override={})=>serviceMapPanel({...view,rows:[{...edge,...props}],...override},ui);

test("both ends expose the reviewed Git evidence and the versioned scenario",()=>{
  const body=render();
  for (const s of ["orders","store","routes.py","Store.java",provider.baseline,consumer.baseline,
    "POST /orders/cancel","AC-03",'href="#requirements/REQ-F/2"','data-direction="provider"',edge.proof])
    assert.ok(body.includes(s),s);
  assert.match(body,/name="note"[^>]*required/);
  assert.match(body,/maxlength="200"/);
  assert.match(body,/name="status" value="confirmed"/);
  assert.match(body,/name="status" value="dismissed"/);
  assert.doesNotMatch(body,/name="status" value="pending"/);
  const event=render({kind:"event",value:"order.cancelled",ambiguous:true},{project:"P-02"});
  assert.match(event,/data-direction="consumer"/);
  assert.match(event,/多个提供方/);
  assert.match(event,/发布方/);
  assert.match(event,/订阅方/);
});

test("stale evidence never looks confirmed and history is distinct from an active decision",()=>{
  const body=render({status:"stale",decision,history:[decision]});
  assert.match(body,/data-status="stale"/);
  assert.match(body,/需复核/);
  assert.match(body,/data-map-history/);
  assert.match(body,/阿满/);
  assert.match(body,/已核对调用方/);
  assert.match(body,/name="status" value="confirmed"/);
  assert.match(body,/name="status" value="dismissed"/);
  for (const status of ["confirmed","dismissed"]) {
    const saved=render({status,decision:{...decision,status}});
    assert.match(saved,/name="status" value="pending"/);
    assert.ok(!saved.includes(`name="status" value="${status}"`));
  }
});

test("readers and rows without a current proof have no write controls or embedded proof",()=>{
  for (const body of [render({}, {can_review:false}),render({}, {can_review:"true"}),render({proof:null})]) {
    assert.doesNotMatch(body,/data-map-review|type="submit"|<textarea/);
    assert.ok(!body.includes(edge.proof));
  }
  const body=render({}, {rows:[],limited:true});
  assert.match(body,/服务核对/);
  assert.match(body,/部分/);
  assert.doesNotMatch(body,/data-form|data-map-row/);
  assert.doesNotThrow(()=>bindServiceMap({querySelector:()=>null}));
});

test("all user, repository and review fields are displayed as data, including navigation targets",()=>{
  const raw='"><img src=x onerror=1>';
  const record={...decision,reviewer:raw,note:raw,at:raw};
  const body=render({value:raw,id:raw,proof:raw,provider:{...provider,name:raw,path:raw,line:raw,owner:raw},
    scenarios:[{...scenario,title:raw,id:raw,requirement:"x/y?z#1"}],
    status:"confirmed",decision:record,history:[record]}, {query:raw,name:raw});
  assert.doesNotMatch(body,/<img|<script/);
  assert.match(body,/&lt;img/);
  assert.match(body,/#requirements\/x%2Fy%3Fz%231\/2/);
});

test("paging controls retain the active project, optional message and current search",()=>{
  const body=render({}, {page:2,has_more:true,message:"已保存 <img>",query:"order AC-03",limited:true});
  assert.match(body,/上一页 preview_service_map 1/);
  assert.match(body,/下一页 preview_service_map 3/);
  assert.match(body,/&quot;project&quot;:&quot;P-01&quot;,&quot;page&quot;:2/);
  assert.match(body,/已保存 &lt;img>/);
  assert.match(body,/value="order AC-03"/);
  assert.match(body,/部分关联场景/);
  assert.doesNotMatch(render(),/下一页|上一页/);
  assert.doesNotMatch(render({}, {page:3,rows:[]}),/服务核对/);
});

test("a stale decision is only in history and may be withdrawn, the most recent record appears first",()=>{
  const body=render({status:"stale",decision,history:[{...decision,note:"历史依据"}],revision:2});
  assert.ok(body.indexOf("data-map-history")<body.indexOf(decision.note));
  assert.ok(body.indexOf(decision.note)<body.indexOf("历史依据"));
  assert.match(body,/name="status" value="pending"/);
  assert.match(body,/第 2 版/);
});
