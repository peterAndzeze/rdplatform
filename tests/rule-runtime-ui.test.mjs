import test from "node:test";
import assert from "node:assert/strict";
import {teamOutput, implementationPayload} from "../web/teams.js";
import {fixture,messageFixture,streamFixture,recoveryFixture} from "./rule-runtime-browser.cjs";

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

test("单组共享消费记录，复验与基线可展开查看六次尝试和实际业务计数",()=>{
  const d=streamFixture(), html=show(d.verified);
  assert.equal((html.match(/class="tm-stream"/g)||[]).length,1);
  assert.equal((html.match(/class="tm-attempts"/g)||[]).length,2);
  for (const label of ["Redis Streams","复验通过","提交前中断","提交后中断","重启接管","并发去重",
    "同业务去重","旧消息拦截","退款授权","库存释放","返券判定","实际返券","累计释放","10 件","5 件","1 张","0 张"])
    assert.ok(html.includes(label),label);
  for (const row of [d.verified.corrections[0],d.disputed.locations[0]]) {
    const b=row.message.broker;
    for (const s of [b.ledger,b.operation,b.group,...b.attempts.flatMap(a=>[a.id,a.boot,a.node,a.entry])])
      assert.ok(html.includes(s),s);
    assert.ok(!html.includes(b.scope));
  }
  assert.match(show(d.ready),/消费组/);
  assert.doesNotMatch(show(d.ready,{editable:false}),/order-workers|消费组/);
  assert.doesNotMatch(show(messageFixture().verified),/Redis Streams/);
});

test("缺少消费证据、跨组拼接、跨轮重放和重复副作用均不显示通过",()=>{
  for (const change of [
    b=>b.pending=1,b=>b.restart=false,b=>b.overlap=false,b=>b.totals.vouchers=2,b=>b.totals.units=10,
    b=>b.channel="different",b=>b.group="other",b=>b.traces.stock="other",b=>b.attempts.pop(),
    b=>b.attempts[2].effects=1,b=>b.attempts[1].ack=true,b=>b.attempts[0].node="other",
    b=>b.attempts[3].boot=b.attempts[0].boot,b=>b.attempts[3].entry=b.attempts[2].entry,
    (b,a)=>b.scope=a.scope,(b,a)=>b.operation=a.operation,(b,a)=>b.ledger=a.ledger,
    (b,a)=>b.attempts[4].id=a.attempts[4].id
  ]) {
    const impl=streamFixture().verified;
    for (const row of impl.corrections) change(row.message.broker,impl.locations[0].message.broker);
    noSuccess(show(impl));
  }
  for (const change of [
    i=>i.corrections[1].message.broker.ledger="a".repeat(64),
    i=>i.locations[0].message.broker.group="foreign",
    i=>delete i.corrections[2].message.broker,
    i=>[...i.locations,...i.corrections].forEach(r=>delete r.message.broker)
  ]) {
    const impl=streamFixture().verified;
    change(impl);
    const html=show(impl);
    noSuccess(html);
    assert.doesNotMatch(html,/class="tm-stream"|foreign/);
  }
});

test("消费证据不符时隐藏裁决入口和原始内容",()=>{
  const d=streamFixture();
  for (const row of d.disputed.locations) row.message.broker.group="<img onerror=bad()>";
  const html=show(d.disputed);
  assert.doesNotMatch(html,/data-code="resolve"|<img |order-workers|tm-stream/);
});

test("单规则采集只核对本次提供的探针，不能丢失当前政策的证据",()=>{
  const impl=streamFixture().verified;
  delete impl.policies.stock;
  delete impl.policies.refund;
  impl.runtime.differences=["coupon"];
  for (const list of [impl.locations,impl.runtime.static,impl.corrections,impl.runtime.candidate_static])
    list.splice(0,2);
  for (const list of [impl.locations,impl.corrections])
    list[0].message.broker.traces={coupon:list[0].trace};
  assert.match(show(impl),/复验通过/);
  impl.corrections[0].message.broker.totals.vouchers=0;
  noSuccess(show(impl));
});

test("重复退款授权和库存释放、基线账本与实测值不符时都不显示成功",()=>{
  for (const change of [b=>b.totals.refunds=b.totals.releases=4,b=>b.totals.vouchers=1,b=>b.totals.units=5]) {
    const impl=streamFixture().verified;
    for (const row of impl.locations) change(row.message.broker);
    noSuccess(show(impl));
  }
});

test("业务序号可变，跨轮可复用进程，复验必须沿用相同的六步场景",()=>{
  const impl=streamFixture().verified;
  const attempts=impl.locations[0].message.broker.attempts;
  for (const row of [...impl.locations,...impl.corrections]) {
    row.message.broker.attempts.forEach((a,i)=>{
      a.seq=i===5?3:13;
      a.boot=attempts[i].boot;
    });
  }
  assert.match(show(impl),/复验通过/);
  for (const row of impl.corrections) row.message.broker.attempts[5].seq=4;
  noSuccess(show(impl));
  for (const row of [...impl.locations,...impl.corrections]) {
    const steps=row.message.broker.attempts;
    steps.push({...steps[4],entry:steps[4].entry.replace("-3","-5")});
  }
  noSuccess(show(impl));
});

test("跨主机接管、主从切换、两轮外部对账相互独立，版本未绑定时不展示",()=>{
  const d=recoveryFixture(), html=show(d.verified);
  assert.equal((html.match(/class="tm-recovery"/g)||[]).length,2);
  assert.equal((show(d.disputed).match(/class="tm-recovery"/g)||[]).length,1);
  assert.doesNotMatch(show(streamFixture().verified),/tm-recovery|主从切换|外部对账/);
  assert.match(show(d.ready),/跨主机接管/);
  assert.doesNotMatch(show(d.ready,{editable:false}),/orders-ha|fulfilment|linux-a|跨主机接管/);
  for (const label of ["复验通过","主从切换","跨主机接管","外部对账","测试接口","查单 10 次","写请求 6 次",
      "重投新增 0 笔","复验 · 外部对账","基线 · 外部对账","幂等键","接口回执","5 笔一致"])
    assert.ok(html.includes(label),label);
  for (const item of [d.disputed.locations[0],d.verified.corrections[0]]) {
    const r=item.message.broker.recovery;
    for (const bit of [r.cluster,r.provider,r.digest,...r.masters,...r.entries,
         ...r.workers.flatMap(w=>[w.node,w.boot,w.host]),...r.rows.flatMap(v=>[v.key,v.receipt])])
      assert.ok(html.includes(bit),bit);
  }
});

test("无法核实跨主机恢复、业务回执或作用域不得展示通过和任何对账明细",()=>{
  for (const change of [
    r=>r.cluster="other",r=>r.provider="other",r=>r.workers[0].host=r.workers[1].host,
    r=>r.workers[1].boot=r.workers[0].boot,r=>r.workers[1].node="worker-c",r=>r.workers[1]=null,
    r=>r.masters[0]=r.masters[1],r=>r.masters.pop(),r=>r.claimed=r.entries[1],r=>r.entries.reverse(),
    r=>r.entries[1]=r.entries[0],r=>r.pending[2]=1,r=>r.pending[2]=false,r=>r.faults.pop(),
    r=>r.retries=1,r=>r.queries=2,r=>r.replay_writes=1,r=>r.writes=7,r=>r.digest="",
    r=>r.rows[1].qty=5,r=>r.rows[4].qty=true,r=>r.rows[2].kind="coupon",r=>r.rows[1].url="private",
    r=>r.rows[4].receipt=r.matched[4]=r.matched[0],r=>r.rows[0].key=r.rows[1].key,
    r=>r.rows.pop(),r=>r.matched.reverse(),r=>r.rows[0]=null,r=>delete r.matched,
    (r,a)=>r.rows[1].key=a.rows[4].key,(r,a)=>r.digest=a.digest,
    (r,a)=>r.rows[1].receipt=r.matched[1]=a.rows[0].receipt
  ]) {
    const d=recoveryFixture().verified;
    for (const row of d.corrections) change(row.message.broker.recovery,d.locations[0].message.broker.recovery);
    const html=show(d);
    noSuccess(html);
    assert.doesNotMatch(html,/tm-recovery|fulfilment|tm-stream/);
  }
  for (const change of [
    d=>d.corrections[2].message.broker.recovery.queries++,
    d=>delete d.runtime.stream.recovery,
    d=>delete d.locations[0].message.broker.recovery,
    d=>d.corrections.forEach(row=>delete row.message.broker.recovery),
    d=>d.locations.forEach(row=>row.message.broker.recovery=null)
  ]) {
    const d=recoveryFixture().verified;
    change(d);
    noSuccess(show(d));
  }
  const disputed=recoveryFixture().disputed;
  for (const row of disputed.locations) row.message.broker.recovery.workers[0].host="<img onerror=bad()>";
  assert.doesNotMatch(show(disputed),/data-code="resolve"|<img |linux-b|tm-recovery/);
});
