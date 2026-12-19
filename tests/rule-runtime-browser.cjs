// Synthetic, commit-bound ingestion and retest snapshots. No backend or remote requests.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

function fixture() {
  const role={id:"product",name:"产品经理",output:"产品规格",roles:["产品"],duty:"核对业务规则",
    fields:[{id:"rules",label:"业务规则",hint:"保留裁决原文"}]};
  const evidence=["术语【调拨数量】指整单数量。","术语【释放口径】指调拨数量。","BR-03 库存释放数量为释放口径。"];
  const ctx={team:{id:"line",name:"门店售后",positions:[]},requirement:{id:"R",title:"订单部分取消"},
    revision:{number:7,status:"confirmed",source:evidence.join("\n")},
    role,roles:[role],project:{id:"p",name:"门店"},projects:[{id:"p",name:"门店"}]};
  const stage={role:"product",status:"empty",revision:0,can_edit:true,can_share:false,history:[],
    suggestions:{},sources:[],references:[]};
  const view={product:"line",project:"p",requirement:"R",version:7,latest:true,editable:true,stages:[stage]};
  const chain=[
    {repo:"store",service:"store-gateway",transport:"entry",path:"src/Store.java",line:5,method:"demo.Store.cancel"},
    {repo:"order",service:"inventory-production",transport:"rpc",path:"src/Order.java",line:17,method:"demo.Order.cancel"},
    {repo:"stock",service:"inventory-production",transport:"dynamic",path:"src/PartialCancelInventoryService.java",
      line:23,method:"demo.PartialCancelInventoryService.release"}
  ].map((h,i)=>({...h,commit:"abc"[i].repeat(40),span:String(i+1).repeat(16),parent:i?String(i).repeat(16):""}));
  const base={...chain.at(-1),kind:"stock",chain,trace:"1".repeat(32),actual:"orderQty",original:"return orderQty;",
    probe:{result:5,orderQty:5,cancelledQty:2},
    expected:"cancelledQty",replacement:"return cancelledQty;"};
  const staticRow={repo:"order",path:"src/Order.java",method:"demo.Order.release",line:25,commit:chain[1].commit,
    actual:"cancelledQty",kind:"stock",original:"return cancelledQty;"};
  staticRow.chain=[chain[0],{...staticRow}];
  const next=chain.map((h,i)=>({...h,line:h.line+1,commit:"def"[i].repeat(40)}));
  const correction={...base,...next.at(-1),chain:next,trace:"2".repeat(32),actual:"cancelledQty",original:"return cancelledQty;",
    probe:{...base.probe,result:2}};
  const challenge={workspace:"lab",project:"p",run:"req-v7",phase:"baseline",group:"",nonce:"4".repeat(64),
    source:"3".repeat(32),scope:"5".repeat(64),policies:["stock"],commits:Object.fromEntries(chain.map(h=>[h.repo,h.commit]))};
  const policies={stock:{subject:"BR-03",lines:[1,2,3],evidence,value:"cancelledQty",proposed:"orderQty"}};
  const ready={status:"ready",checked:0,token:"private-scan",policies,rule:"库存释放数量为本次取消数量。",run:"req-v7",
    can_scan:true,runtime:{challenge,static:[],candidate_static:[],differences:[],decision:null}};
  const disputed={...ready,status:"disputed",checked:3,token:"private-decision",can_scan:false,can_resolve:true,
    locations:[base],findings:[],runtime:{...ready.runtime,challenge:null,static:[staticRow],differences:["stock"]}};
  const reason="RPC 调用到动态实现，按本版裁决限定本次释放数量。";
  const repair={...disputed,status:"repair",findings:[base],can_resolve:false,can_retest:true,token:"private-retest",
    runtime:{...disputed.runtime,challenge:{...challenge,group:"CG-7",phase:"candidate",nonce:"6".repeat(64),
      commits:Object.fromEntries(next.map(h=>[h.repo,h.commit]))},decision:{reason,by:"产品负责人",at:"2026-12-17T05:05:05Z"}},
    tasks:[{role:"engineering",label:"修复库存释放",status:"已提交"},{role:"qa",label:"同组复验",status:"待复验"}]};
  const updatedStatic={...staticRow,commit:next[1].commit,chain:[next[0],{...staticRow.chain[1],commit:next[1].commit}]};
  const verified={...repair,status:"verified",can_retest:false,token:"private-final",group:"CG-7",corrections:[correction],
    runtime:{...repair.runtime,challenge:null,candidate_static:[updatedStatic]},
    commits:next.map(({repo,commit})=>({repo,commit})),tasks:[]};
  return {ctx,view,ready,disputed,repair,verified,reason};
}
exports.fixture=fixture;

function messageFixture() {
  const data=fixture();
  data.view.version=data.ctx.revision.number=8;
  const {ready,disputed,verified,repair}=data;
  const channel="order.cancelled";
  for (const impl of [ready,repair,verified,disputed]) impl.run="req-v8";
  data.reason=repair.runtime.decision.reason="消息消费经多层派发，按裁决限定本次释放数量。";
  verified.group=repair.runtime.challenge.group="CG-8";
  for (const impl of [ready,repair]) {
    const ticket=impl.runtime.challenge;
    ticket.channels={[channel]:["store-gateway","inventory-production"]};
    ticket.run="req-v8";
  }
  for (const [i,row] of [disputed.locations[0],verified.corrections[0]].entries()) {
    const id="ab"[i].repeat(32);
    row.message={channel,deliveries:[
      {id,seq:2,sent:2000,received:2018+i,status:"applied",effects:1},
      {id,seq:2,sent:2000,received:2020,status:"duplicate",effects:0},
      {id:"cd"[i].repeat(32),seq:1,sent:1900,received:2250,status:"stale",effects:0}
    ]};
    const [entry,recv,leaf]=row.chain;
    row.chain=[entry,{...recv,transport:"consume"},
      {...recv,transport:"dynamic",method:"demo.Router.route",line:30,span:"4".repeat(16),parent:recv.span},
      {...leaf,parent:"4".repeat(16)}];
    row.parent=row.chain.at(-1).parent;
  }
  return data;
}
exports.messageFixture=messageFixture;

function streamFixture() {
  const data=messageFixture();
  const {view,ctx,ready,repair,disputed,verified}=data;
  view.version=ctx.revision.number=9;
  const stream={channel:"order.cancelled",group:"order-workers",nodes:["worker-a","worker-b","worker-c"]};
  for (const item of [ready,repair,disputed,verified]) {
    item.runtime.stream=stream;
    item.run="req-v9";
    if (item.runtime.challenge) Object.assign(item.runtime.challenge,{run:item.run,stream});
  }
  verified.group=repair.runtime.challenge.group="CG-9";
  for (const [i,rows] of [disputed.locations,verified.corrections].entries()) {
    const statics=i?verified.runtime.candidate_static:verified.runtime.static;
    for (const [n,kind] of ["refund","coupon"].entries()) {
      const row=structuredClone(rows[0]);
      row.kind=kind;
      row.trace=String(3+2*i+n).repeat(32);
      row.actual=kind==="refund"?(i?"7":"14"):(i?"acceptedAt":"paidAt");
      row.probe=kind==="refund"?{result:Number(row.actual)}:{result:i,acceptedAt:99,paidAt:101,expiresAt:100};
      const proposed=kind==="refund"?"14":"paidAt",value=kind==="refund"?"7":"acceptedAt";
      ready.policies[kind]={subject:"BR-0"+(n+1),lines:[1],evidence:["规则原文"],proposed,value};
      const method="demo.Effective."+kind;
      row.method=row.chain.at(-1).method=method;
      statics.push({...statics[0],kind,actual:value});
      rows.push(row);
    }
    const hex=(n,len=32)=>(i*100+n).toString(16).padStart(len,"0");
    const broker={engine:"redis-streams",channel:stream.channel,group:stream.group,scope:hex(11,64),
      operation:hex(12),ledger:hex(13,64),traces:Object.fromEntries(rows.map(r=>[r.kind,r.trace])),
      totals:{refunds:2,releases:2,decisions:1,vouchers:i,units:i?5:10},pending:0,restart:true,overlap:true};
    broker.attempts=["interrupted","applied","duplicate","recovered","duplicate","stale"].map((status,j)=>({
      status,entry:String(1797497896608+i)+"-"+[1,1,2,1,3,4][j],
      id:hex([1,1,1,1,2,3][j]),seq:j===5?1:2,node:stream.nodes[[0,1,2,0,0,0][j]],
      boot:hex(20+Math.min(j,3)),ack:j>=2,effects:Number(j===1)
    }));
    for (const row of rows) row.message.broker=structuredClone(broker);
  }
  return data;
}
exports.streamFixture=streamFixture;

function recoveryFixture() {
  const data=streamFixture();
  const {view,ctx,ready,repair,disputed,verified}=data;
  view.version=ctx.revision.number=10;
  const binding={cluster:"orders-ha",provider:"fulfilment",hosts:{"worker-a":"linux-a","worker-b":"linux-b"}};
  for (const item of [ready,repair,disputed,verified]) {
    item.runtime.stream.recovery=binding;
    item.run="req-v10";
    if (item.runtime.challenge) item.runtime.challenge.run=item.run;
  }
  verified.group=repair.runtime.challenge.group="CG-10";
  for (const [i,records] of [disputed.locations,verified.corrections].entries()) {
    const hex=(n,len=32)=>(i*1000+n).toString(16).padStart(len,"e");
    const rows=["refund","release","refund","release","coupon"].map((kind,j)=>({
      kind,qty:[3,i?3:5,2,i?2:5,i][j],key:hex(30+j,64),receipt:hex(50+j)
    }));
    const entries=[String(1797497896630+i)+"-0",String(1797497896630+i)+"-1"];
    const recovery={cluster:binding.cluster,provider:binding.provider,
      workers:Object.entries(binding.hosts).map(([node,host],j)=>({node,host,boot:hex(1+j)})),
      masters:[hex(12),hex(13)],entries,claimed:entries[0],pending:[1,1,0],
      faults:["interrupted","timeout","disconnect","not_sent"],retries:3,queries:10,writes:6,
      replay_writes:0,digest:hex(20,64),rows,matched:rows.map(r=>r.receipt)};
    for (const row of records) row.message.broker.recovery=structuredClone(recovery);
  }
  return data;
}
exports.recoveryFixture=recoveryFixture;

async function exercise(browser,width,asyncMode=false,streamMode=false,recoveryMode=false) {
  const page=await browser.newPage({locale:"zh-CN",viewport:{width,height:900},reducedMotion:"reduce"});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  const origin="http://127.0.0.1:8080";
  await page.route("**/*",route=>{
    const url=route.request().url();
    if (url===origin+"/") return route.fulfill({contentType:"text/html",body:'<!doctype html><html lang="zh-CN">'+
      '<meta charset="utf-8"><main class="content"></main></html>'});
    const asset=["teams.js","decision-graph.js","project-repair.js","business-gate.js","assistance.js","acceptance-review.js"]
      .find(name=>url===origin+"/"+name);
    if (asset) return route.fulfill({contentType:"text/javascript",path:path.join(__dirname,"../web",asset)});
    return route.abort();
  });
  await page.goto(origin);
  for (const css of ["styles.css","teams.css"])
    await page.addStyleTag({path:path.join(__dirname,"../web",css)});
  const data=recoveryMode?recoveryFixture():streamMode?streamFixture():asyncMode?messageFixture():fixture();
  await page.evaluate(async({ctx,view,ready,disputed,repair,verified})=>{
    const {mountTeam}=await import("/teams.js");
    Object.defineProperty(navigator,"clipboard",{value:{writeText:async text=>{window.copied=text;}}});
    window.calls=[];
    window.notices=[];
    let state=ready;
    const ui={esc:v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;"),
      time:v=>v,btn:label=>label,isOwner:()=>true,canEdit:()=>true,notify:v=>window.notices.push(v),
      denied:()=>{window.denied=true;},
      request:async(action,payload)=>{
        if (window.revoked) throw Object.assign(new Error("权限已撤回"),{status:403});
        window.calls.push({action,payload});
        if (action==="audit_rule_code" || action==="retest_rule_code") {
          if (window.calls.filter(c=>c.action===action).length===1)
            throw Object.assign(new Error("缺少同组采集回执"),{status:409});
          state=action==="audit_rule_code"?disputed:verified;
        }
        if (action==="resolve_runtime_rule") {
          if (window.calls.filter(c=>c.action===action).length===1)
            throw Object.assign(new Error("请补充理由"),{status:400});
          state=repair;
        }
        if (window.restore) state=repair;
        if (window.badStream && action==="retest_rule_code") {
          state=structuredClone(verified);
          for(const row of state.corrections) row.message.broker.pending=1;
        }
        if (window.badRecovery && action==="retest_rule_code") {
          state=structuredClone(verified);
          for(const row of state.corrections) row.message.broker.recovery.matched.pop();
        }
        if (window.mixed) {
          state=structuredClone(verified);
          state.corrections[0].chain[0].commit="9".repeat(40);
        }
        return {...view,implementation:state};
      }};
    await mountTeam(document.querySelector("main"),ctx,ui);
  },data);
  const panel=page.locator("[data-code=panel]");
  async function layout(phase) {
    const bad=await page.evaluate(async()=>{
      await document.fonts.ready;
      const nodes=[document.documentElement,...document.querySelectorAll(".tm-code,.tm-code *")];
      return nodes.filter(n=>n.clientWidth && n.scrollWidth>n.clientWidth+1)
        .map(n=>[n.tagName,n.className,n.clientWidth,n.scrollWidth]);
    });
    assert.deepEqual(bad,[],[width,phase,JSON.stringify(bad)].join(" "));
    if (process.env.RD_QA_DIR) {
      fs.mkdirSync(process.env.RD_QA_DIR,{recursive:true});
      await panel.screenshot({path:path.join(process.env.RD_QA_DIR,(recoveryMode?"ha-":streamMode?"streams-":asyncMode?"messages-":"runtime-")+phase+"-"+width+".png")});
    }
  }
  async function collect(action,challenge) {
    await panel.locator(".tm-collector > summary").click();
    await panel.locator("[data-runtime=copy]").click();
    assert.deepEqual(JSON.parse(await page.evaluate(()=>window.copied)),challenge);
    const button=panel.locator("[data-code="+action+"]");
    await button.click();
    await panel.locator("[role=alert]").waitFor();
    assert.match(await panel.innerText(),/缺少同组采集回执.*重试/);
    assert.ok(await button.isEnabled());
    assert.ok(await panel.locator(".tm-collector textarea").isVisible());
    await layout(action);
    await button.click();
  }
  await collect("scan",data.ready.runtime.challenge);
  const trace=panel.locator('.tm-trace[data-policy="stock"]');
  await trace.locator(":scope > summary").click();
  await trace.locator(".tm-previous > summary").click();
  const actual=trace.locator(".tm-trace-body > .tm-chain > li");
  assert.equal(await actual.count(),asyncMode?4:3);
  for (const [i,hop] of data.disputed.locations[0].chain.entries()) {
    const node=actual.nth(i);
    await node.locator("details > summary").click();
    const text=await node.innerText();
    for (const fragment of [hop.repo,hop.method,hop.service,hop.path+":"+hop.line,hop.commit,hop.span])
      assert.ok(text.includes(fragment),fragment+" in "+text);
  }
  const source=await trace.innerText();
  for (const text of [...data.disputed.policies.stock.evidence,"demo.Order.release",asyncMode?"消息消费":"RPC","动态","整单数量","本次取消数量"])
    assert.ok(source.includes(text),text);
  if (asyncMode) {
    assert.equal((source.match(/动态调用/g)||[]).length,2);
    await trace.locator(".tm-messages > summary").press("Enter");
    const deliveries=trace.locator(".tm-messages li");
    assert.equal(await deliveries.count(),3);
    for (const [i,name] of ["已生效","重复拦截","乱序忽略"].entries()) {
      const item=deliveries.nth(i);
      assert.ok((await item.innerText()).includes(name));
      await item.locator("summary").click();
      assert.ok((await item.innerText()).includes(data.disputed.locations[0].message.deliveries[i].id));
    }
    await layout("timeline");
  }
  async function inspectStream(rows,stage) {
    const broker=rows[0].message.broker;
    const block=panel.locator(".tm-stream");
    assert.equal(await block.count(),1);
    const history=block.locator(".tm-attempts").first();
    if(!await history.evaluate(n=>n.open)) await history.locator(":scope > summary").press("Enter");
    const items=history.locator("li");
    assert.equal(await items.count(),6);
    for (const [n,a] of broker.attempts.entries()) {
      const li=items.nth(n);
      await li.locator("summary").click();
      const txt=await li.innerText();
      for (const fragment of [a.node,a.entry,a.boot,a.id]) assert.ok(txt.includes(fragment),fragment);
      await li.locator("summary").click();
    }
    const txt=await block.innerText();
    for (const label of ["提交前中断","提交后中断","重启接管","并发去重","同业务去重","旧消息拦截",broker.group])
      assert.ok(txt.includes(label),label);
    assert.ok(!(await block.innerHTML()).includes(broker.scope));
    await layout(stage);
  }
  async function inspectRecovery(records,index) {
    const block=panel.locator(".tm-stream .tm-recovery").nth(index);
    const recovery=records[0].message.broker.recovery;
    await block.locator(":scope > summary").press("Enter");
    const text=await block.innerText();
    for (const bit of ["测试接口",recovery.cluster,recovery.provider,recovery.claimed,"查单 10 次","重试 3 次",
                       "写请求 6 次","重投新增 0 笔","响应超时","连接中断","未送达"])
      assert.ok(text.includes(bit),bit);
    const route=block.locator(".tm-failover");
    if (!await route.evaluate(n=>n.open)) await route.locator(":scope > summary").click();
    for (const bit of [...recovery.masters,...recovery.entries,...recovery.workers.flatMap(w=>[w.host,w.node,w.boot])])
      assert.ok((await route.innerText()).includes(bit),bit);
    const effects=block.locator(".tm-postings > li");
    assert.equal(await effects.count(),5);
    for (const [i,item] of recovery.rows.entries()) {
      const li=effects.nth(i);
      await li.locator("summary").click();
      for (const fragment of [item.key,item.receipt,item.qty+(i===4?" 张":" 件")])
        assert.ok((await li.innerText()).includes(fragment),fragment);
    }
    await layout("effects-"+index);
    await block.locator(":scope > summary").click();
  }
  if (streamMode) await inspectStream(data.disputed.locations,"interrupted");
  if (recoveryMode) {
    assert.equal(await panel.locator(".tm-recovery").count(),1);
    await inspectRecovery(data.disputed.locations,0);
  }
  const reason=panel.locator("textarea[name=reason]");
  const resolve=panel.locator("[data-code=resolve]");
  await reason.fill("   ");
  await resolve.click();
  assert.ok(await reason.evaluate(el=>!el.validity.valid));
  await reason.fill("  "+data.reason+"\n");
  await layout("disputed");
  await resolve.click();
  await panel.locator("[role=alert]").waitFor();
  assert.equal((await reason.inputValue()).trim(),data.reason);
  await resolve.click();
  await panel.locator("[data-code=retest]").waitFor();
  assert.ok((await panel.innerText()).includes(data.reason));
  await collect("retest",data.repair.runtime.challenge);
  await trace.locator(":scope > summary").click();
  await trace.getByText("查看基线调用链",{exact:true}).click();
  if (asyncMode) {
    const timelines=trace.locator(".tm-messages");
    assert.equal(await timelines.count(),2);
    for (const [i,delay] of [19,18].entries()) {
      const timeline=timelines.nth(i);
      await timeline.locator(":scope > summary").click();
      const text=await timeline.innerText();
      for (const label of ["order.cancelled","3 次投递","1 次生效",delay+" ms","350 ms"])
        assert.ok(text.includes(label),label);
    }
  }
  if (streamMode) {
    await inspectStream(data.verified.corrections,"recovery");
    const history=panel.locator(".tm-attempts");
    assert.equal(await history.count(),2);
    await history.last().locator(":scope > summary").click();
    assert.ok((await history.last().innerText()).includes("基线"));
  }
  if (recoveryMode) {
    assert.equal(await panel.locator(".tm-recovery").count(),2);
    await inspectRecovery(data.verified.corrections,0);
    await inspectRecovery(data.disputed.locations,1);
  }
  const verified=await panel.innerText();
  for (const value of [data.reason,"复验通过","符合规则","整单 5 件","返回值 5 件","返回值 2 件",
      data.verified.corrections[0].trace,data.disputed.locations[0].trace])
    assert.ok(verified.includes(value),value);
  await layout("verified");
  const requests=await page.evaluate(()=>window.calls);
  assert.deepEqual(requests.map(r=>r.action),["preview_team_outputs","audit_rule_code","audit_rule_code",
    "resolve_runtime_rule","resolve_runtime_rule","retest_rule_code","retest_rule_code"]);
  assert.deepEqual(requests[3].payload,{requirement:"R",version:data.view.version,token:data.disputed.token,reason:data.reason});
  await page.evaluate(()=>{window.mixed=true;});
  await panel.locator("[data-team-refresh]").click();
  await panel.getByText(/与本组提交不符/).waitFor();
  assert.equal(await panel.locator(".tm-shared").count(),0);
  assert.doesNotMatch(await panel.innerText(),/复验通过/);
  await layout("mixed");
  if (asyncMode) {
    if (recoveryMode) {
      await page.evaluate(()=>{window.restore=true;window.mixed=false;});
      await panel.locator("[data-team-refresh]").click();
      await page.evaluate(()=>{window.badRecovery=true;window.notices=[];});
      await panel.locator("[data-code=retest]").click();
      await panel.getByText(/与本组提交不符/).waitFor();
      assert.equal(await panel.locator(".tm-recovery").count(),0);
      assert.doesNotMatch(await page.evaluate(()=>window.notices.join("")),/已完成同组复验/);
      await page.evaluate(()=>{window.badRecovery=false;});
    }
    if(streamMode) {
      await page.evaluate(()=>{window.restore=true;window.mixed=false;});
      await panel.locator("[data-team-refresh]").click();
      await page.evaluate(()=>{window.badStream=true;window.notices=[];});
      await panel.locator("[data-code=retest]").click();
      await panel.getByText(/与本组提交不符/).waitFor();
      assert.equal(await panel.locator(".tm-stream").count(),0);
      assert.doesNotMatch(await page.evaluate(()=>window.notices.join("")),/已完成同组复验/);
    }
    await page.evaluate(()=>{window.restore=true;window.mixed=false;});
    await panel.locator("[data-team-refresh]").click();
    await trace.locator(":scope > summary").click();
    await trace.locator(".tm-messages > summary").click();
    await panel.locator(".tm-collector > summary").click();
    assert.ok((await panel.innerText()).includes("order.cancelled"));
    if(streamMode) {
      await inspectStream(data.disputed.locations,"prior");
      assert.ok((await panel.innerText()).includes("order-workers"));
    }
    if (recoveryMode) {
      await panel.locator(".tm-recovery > summary").click();
      assert.ok((await panel.innerText()).includes("fulfilment"));
    }
    await page.evaluate(()=>{window.revoked=true;});
    await panel.locator("[data-code=retest]").click();
    await page.waitForFunction(()=>window.denied);
    assert.equal(await panel.count(),0);
    if (recoveryMode)
      assert.doesNotMatch(await page.locator("main").innerHTML(),/orders-ha|linux-a|fulfilment|tm-recovery/);
    assert.doesNotMatch(await page.locator("main").innerHTML(),/order.cancelled|demo.Router|order-workers|worker-a/);
  }
  assert.deepEqual(errors,[]);
  await page.close();
}

async function main() {
  const {chromium}=require("playwright");
  const browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  try {
    const widths=[390,1280];
    for (const width of widths) await exercise(browser,width);
    const asyncWidths=[320,...widths];
    for (const width of asyncWidths) await exercise(browser,width,true);
    for (const width of asyncWidths) await exercise(browser,width,true,true);
    for (const width of asyncWidths) await exercise(browser,width,true,true,true);
    console.log(JSON.stringify({recoveryWidths:asyncWidths,failover:true,reconciled:true,recoveryBlocked:true,recoveryRevoked:true,
      fixture:true,streamWidths:asyncWidths,recovered:true,streamRevoked:true,widths,retries:2,confirmed:true,mixedBlocked:true,passed:true,
      asyncWidths,timeline:true,multiDynamic:true,revoked:true}));
  } finally {
    await browser.close();
  }
}

if (require.main===module) main().catch(e=>{console.error(e);process.exitCode=1;});
