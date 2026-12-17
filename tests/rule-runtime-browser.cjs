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

async function exercise(browser,width,asyncMode=false) {
  const page=await browser.newPage({locale:"zh-CN",viewport:{width,height:900},reducedMotion:"reduce"});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  const origin="http://127.0.0.1:8080";
  await page.route("**/*",route=>{
    const url=route.request().url();
    if (url===origin+"/") return route.fulfill({contentType:"text/html",body:'<!doctype html><html lang="zh-CN">'+
      '<meta charset="utf-8"><main class="content"></main></html>'});
    if (url===origin+"/teams.js") return route.fulfill({contentType:"text/javascript",path:path.join(__dirname,"../web/teams.js")});
    return route.abort();
  });
  await page.goto(origin);
  for (const css of ["styles.css","teams.css"])
    await page.addStyleTag({path:path.join(__dirname,"../web",css)});
  const data=asyncMode?messageFixture():fixture();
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
      await panel.screenshot({path:path.join(process.env.RD_QA_DIR,(asyncMode?"messages-":"runtime-")+phase+"-"+width+".png")});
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
  const trace=panel.locator(".tm-trace");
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
    await page.evaluate(()=>{window.restore=true;window.mixed=false;});
    await panel.locator("[data-team-refresh]").click();
    await trace.locator(":scope > summary").click();
    await trace.locator(".tm-messages > summary").click();
    await panel.locator(".tm-collector > summary").click();
    assert.ok((await panel.innerText()).includes("order.cancelled"));
    await page.evaluate(()=>{window.revoked=true;});
    await panel.locator("[data-code=retest]").click();
    await page.waitForFunction(()=>window.denied);
    assert.equal(await panel.count(),0);
    assert.doesNotMatch(await page.locator("main").innerHTML(),/order.cancelled|demo.Router/);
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
    console.log(JSON.stringify({fixture:true,widths,retries:2,confirmed:true,mixedBlocked:true,passed:true,
      asyncWidths,timeline:true,multiDynamic:true,revoked:true}));
  } finally {
    await browser.close();
  }
}

if (require.main===module) main().catch(e=>{console.error(e);process.exitCode=1;});
