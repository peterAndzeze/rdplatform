import test from "node:test";
import assert from "node:assert/strict";
import {teamOutput, implementationPayload} from "../web/teams.js";
import {fixture,messageFixture} from "./rule-runtime-browser.cjs";

const ui={esc:value=>String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;"),
  time:v=>v,btn:label=>label,isOwner:()=>true,canEdit:()=>true};
const {ctx,view,ready,disputed,repair,verified,reason}=fixture();
const show=(implementation,changes={})=>teamOutput({...view,implementation,...changes},ctx,ui);
const noSuccess=html=>assert.doesNotMatch(html,/复验通过|已核对同组研发和测试回执|class="tm-state tm-shared"/);

test("采集单按授权导出，站内核对凭据和采集单分离",()=>{
  const html=show(ready);
  assert.match(html,/采集单/);
  assert.ok(html.includes(ready.runtime.challenge.nonce));
  assert.doesNotMatch(html,/private-scan/);
  for (const snapshot of [show(ready,{latest:false}),show(ready,{editable:false}),show({...ready,can_scan:false}),
      show({...ready,runtime:null})]) assert.doesNotMatch(snapshot,/444444444444|采集单/);
});

test("实际路径与静态分析分开，原文、值、调用类型和每跳来源完整",()=>{
  const html=show(disputed);
  for (const label of ["静态分析","实际执行","本次取消数量","整单数量","BR-03","1、2、3",
    ...disputed.policies.stock.evidence,disputed.locations[0].trace,"动态","RPC","入口","demo.Order.release",
    "以裁决规则修复实际执行路径"]) assert.ok(html.includes(label),label);
  for (const hop of disputed.locations[0].chain)
    for (const label of [hop.service,hop.method,hop.repo,hop.path+":"+hop.line,hop.commit]) assert.ok(html.includes(label),label);
  assert.match(html,/name="reason"/);
  assert.doesNotMatch(html,/private-decision|data-code="retest"/);
  noSuccess(html);
});

test("只能在可操作的当前争议版本确认，理由单独提交并可追溯",()=>{
  for (const html of [show(disputed,{latest:false}),show(disputed,{editable:false}),show({...disputed,can_resolve:false})])
    assert.doesNotMatch(html,/name="reason"|data-code="resolve"/);
  assert.deepEqual(implementationPayload({...view,implementation:disputed},"  "+reason+" \n"),
    {requirement:"R",version:7,token:"private-decision",reason});
  const html=show(repair);
  for (const label of [reason,"产品负责人","研发","测试",'data-code="retest"']) assert.ok(html.includes(label),label);
  assert.doesNotMatch(html,/name="reason"|private-retest/);
});

test("复验仅接受本组全部路径，旧组、混合提交和缺评价依据都不展示通过",()=>{
  const html=show(verified);
  for (const label of ["复验通过",reason,verified.corrections[0].trace,disputed.locations[0].trace,"CG-7"])
    assert.ok(html.includes(label),label);
  for (const patch of [{commits:[]},{corrections:[]},{limited:true},{group:""},
    {commits:[...verified.commits,{repo:"store",commit:"b".repeat(40)}]},
    {corrections:[{...verified.corrections[0],method:"demo.other"}]},
    {corrections:[{...verified.corrections[0],trace:""}]},
    {corrections:[{...verified.corrections[0],trace:disputed.locations[0].trace}]},
    {runtime:{...verified.runtime,candidate_static:[]}},
    {runtime:{...verified.runtime,decision:null}},{runtime:{...verified.runtime,candidate_static:verified.runtime.static}},
    {corrections:[{...verified.corrections[0],actual:"orderQty"}]}]) noSuccess(show({...verified,...patch}));
  for (const hop of verified.corrections[0].chain) {
    const broken=structuredClone(verified);
    broken.corrections[0].chain.find(h=>h.repo===hop.repo).commit="9".repeat(40);
    const text=show(broken);
    noSuccess(text);
    assert.doesNotMatch(text,/999999999999/);
  }
  for (const section of ["actual","static"]) {
    const broken=structuredClone(verified);
    const rows=section==="static"?broken.runtime.candidate_static:broken.corrections;
    rows[0].chain[0].method="foreign.Route.cancel";
    noSuccess(show(broken));
  }
});

test("运行探针保留数字零、基线和复验输入，时间探针只按相对刻度展示",()=>{
  const html=show(verified);
  for (const fragment of ["整单 5 件","本次取消 2 件","返回值 5 件","返回值 2 件"]) assert.ok(html.includes(fragment));
  const impl=structuredClone(disputed);
  impl.policies.coupon={...impl.policies.stock,value:"acceptedAt",proposed:"paidAt"};
  impl.policies.refund={...impl.policies.stock,value:"7",proposed:"14"};
  const row=impl.locations[0];
  impl.locations=[{...row,kind:"refund",actual:"14",probe:{result:14}},
    {...row,kind:"coupon",actual:"paidAt",probe:{result:0,acceptedAt:99,paidAt:101,expiresAt:100}}];
  const output=show(impl);
  for (const fragment of ["返回值 14 天","相对刻度","首次受理 99","支付回执 101","过期 100","返回值 0"])
    assert.ok(output.includes(fragment),fragment);
  assert.doesNotMatch(output,/1970|00:00/);
  delete impl.locations[0].probe;
  assert.doesNotMatch(show(impl),/返回值 14 天/);
});

test("仅静态有误时也显示需修复的路径及建议，禁止把单条值相同当成复验通过",()=>{
  const impl=structuredClone(disputed);
  Object.assign(impl.locations[0],{actual:"cancelledQty",original:"return cancelledQty;"});
  Object.assign(impl.runtime.static[0],{actual:"orderQty",original:"return orderQty;",replacement:"return cancelledQty;"});
  const html=show(impl);
  for (const fragment of ["静态调用链 · 存在差异","静态修复建议","return orderQty;","return cancelledQty;"])
    assert.ok(html.includes(fragment),fragment);
  noSuccess(html);
});

test("采集单、成员说明和服务名按纯文本展示",()=>{
  const impl=structuredClone(repair);
  impl.runtime.decision.reason="<b>理由</b>";
  impl.runtime.challenge.workspace="</textarea><script>malicious()</script>";
  impl.locations[0].chain[1].service="<img onerror=bad()>";
  const html=show(impl);
  assert.match(html,/&lt;img/);
  assert.match(html,/&lt;b>理由/);
  assert.doesNotMatch(html,/<img |<script>|<b>理由/);
});

test("消息时间线区分延迟、重复和乱序，多层派发可回到原文与代码",()=>{
  const data=messageFixture();
  const html=show(data.verified);
  for (const label of ["复验通过","消息时间线","order.cancelled","3 次投递","1 次生效","18 ms","19 ms",
      "350 ms","已生效","重复拦截","乱序忽略","消息消费","demo.Router.route","BR-03","动态调用"])
    assert.ok(html.includes(label),label);
  for (const receipt of [data.verified.corrections[0],data.disputed.locations[0]])
    for (const item of receipt.message.deliveries) assert.ok(html.includes(item.id));
  assert.match(show(data.ready),/消息通道/);
  assert.doesNotMatch(show(data.ready,{editable:false}),/order.cancelled|消息通道/);
  assert.doesNotMatch(show(verified),/消息时间线|消息消费/);
});

test("消息复验不能混用通道、消息标识和提交，缺失投递或产生重复效果时隐藏通过结论",()=>{
  for (const change of [
    row=>delete row.message,
    row=>row.message.channel="order2",
    row=>row.message.deliveries.pop(),
    row=>row.message.deliveries[0].seq=9,
    row=>row.message.deliveries[2].id="c".repeat(32),
    row=>row.message.deliveries[1].effects=1,
    row=>row.message.deliveries[1].id="f".repeat(32),
    row=>row.chain[2].commit="f".repeat(40),
    row=>row.chain[1].transport="rpc"
  ]) {
    const data=messageFixture();
    change(data.verified.corrections[0]);
    noSuccess(show(data.verified));
  }
});

test("消息通道与标识只渲染为文本",()=>{
  const data=messageFixture();
  const message=data.disputed.locations[0].message;
  message.channel="<b>topic</b>";
  message.deliveries[0].id="<img onerror=alert()>";
  const html=show(data.disputed);
  assert.match(html,/&lt;b>topic/);
  assert.doesNotMatch(html,/<img|<b>topic/);
});
