// Exercise the actual product page renderer with commit-bound, synthetic Java evidence.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const ui = {esc, time:v=>v, btn:label=>esc(label), isOwner:()=>true, canEdit:()=>true};
const role = {id:"product", name:"产品经理", output:"产品规格", roles:["产品"], duty:"核对业务规则",
  fields:[{id:"rules", label:"业务规则", hint:"保留裁决原文"}]};
const evidence = ["术语【门店退款期】指14天。", "术语【退款窗口】指门店退款期。", "BR-01 退款时限为退款窗口。"];
const ctx = {team:{id:"line",name:"门店售后",positions:[]}, requirement:{id:"R",title:"订单部分取消"},
  revision:{number:6,status:"confirmed",source:["# 术语", ...evidence.slice(0,2),"", "# 业务规则", evidence[2]].join("\n")},
  role,roles:[role],project:{id:"p",name:"门店"},projects:[{id:"p",name:"门店"}]};
const stage = {role:"product",status:"empty",revision:0,can_edit:true,can_share:false,history:[],
  suggestions:{},sources:[],references:[]};
const view = {product:"line",project:"p",requirement:"R",version:6,latest:true,editable:true,stages:[stage]};
const chain = [
  {repo:"store",path:"src/main/java/demo/Store.java",line:5,method:"demo.Store.cancel",commit:"a".repeat(40)},
  {repo:"orders",path:"src/main/java/demo/Order.java",line:12,method:"demo.Order.cancel",commit:"b".repeat(40)},
  {repo:"refund",path:"src/main/java/demo/AfterSalesRefundRules.java",line:19,
   method:"demo.AfterSalesRefundRules.refundDays",commit:"c".repeat(64)}
];
const row = {...chain.at(-1),kind:"refund",chain,actual:"14",expected:"7",original:"return 14;",replacement:"return 7;"};
const repair = {run:"req-v6",rule:"退款时限为7天。",status:"repair",model:"local-qwen",
  can_scan:false,can_retest:false,blocked:"待联调通过",findings:[row],checked:3,limited:false,locations:[row],
  policies:{refund:{value:"7",subject:"BR-01",proposed:"14",lines:[2,3,6],evidence}},
  tasks:[{role:"engineering",label:"按裁决修复规则差异",status:"待提交"},{role:"qa",label:"同组复验",status:"等待提交"}]};
const css = ["styles.css","teams.css"].map(file=>fs.readFileSync(path.join(__dirname,"../web",file),"utf8")).join("\n");

async function checkLayout(page,width,state) {
  const overflow = await page.evaluate(async()=>{
    await document.fonts.ready;
    const nodes=[document.documentElement,...document.querySelectorAll(".tm-code,.tm-code *")];
    return nodes.filter(n=>n.clientWidth && n.scrollWidth>n.clientWidth+1)
      .map(n=>[n.tagName,n.className,n.clientWidth,n.scrollWidth]);
  });
  assert.deepEqual(overflow,[],width+" "+state+" overflow "+JSON.stringify(overflow));
}

(async()=>{
  const {teamOutput} = await import("../web/teams.js");
  const browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  const errors=[];
  const widths=[390,1280];
  try {
    const page=await browser.newPage({locale:"zh-CN",reducedMotion:"reduce"});
    page.setDefaultTimeout(4000);
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",route=>route.abort());
    const render = implementation => page.setContent('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>'+css+
      '</style><main class="content">'+teamOutput({...view,implementation},ctx,ui)+'</main></html>');
    for (const width of widths) {
      await page.setViewportSize({width,height:width===390?844:960});
      await render(repair);
      const panel=page.locator(".tm-code");
      const trace=panel.locator(".tm-trace");
      const summary=trace.locator(":scope > summary");
      const hops=trace.locator(".tm-chain > li");
      assert.equal(await trace.count(),1);
      assert.equal(await trace.getAttribute("open"),null);
      assert.equal(await hops.first().isVisible(),false);
      await checkLayout(page,width,"closed");
      await summary.click();
      assert.equal(await hops.count(),chain.length);
      for (const [index,hop] of chain.entries()) {
        const entry=hops.nth(index);
        assert.ok(await entry.isVisible());
        const text=await entry.innerText();
        for (const label of [hop.repo,hop.method,hop.path+":"+hop.line]) assert.ok(text.includes(label),label+" in "+text);
        await entry.locator("details > summary").click();
        assert.ok((await entry.innerText()).includes(hop.commit));
      }
      const body=await trace.innerText();
      for (const value of ["BR-01","2、3、6",...evidence]) assert.ok(body.includes(value),value+" in "+body);
      assert.equal(await panel.locator(".tm-state.tm-shared").count(),0);
      await checkLayout(page,width,"opened");
      if (process.env.RD_QA_DIR) {
        fs.mkdirSync(process.env.RD_QA_DIR,{recursive:true});
        await panel.screenshot({path:path.join(process.env.RD_QA_DIR,"java-trace-"+width+".png")});
      }
      await summary.press("Enter");
      assert.equal(await trace.getAttribute("open"),null);
      assert.equal(await hops.first().isVisible(),false);
      await render({...repair,status:"unknown",findings:[],limited:true,reason:"JDK 不可用",tasks:[],
        locations:[{...row,actual:"7",original:"return 7;"}]});
      assert.match(await panel.innerText(),/JDK 不可用/);
      assert.match(await summary.innerText(),/需核对/);
      assert.doesNotMatch(await panel.innerText(),/复验通过|实现匹配/);
      assert.equal(await panel.locator(".tm-state.tm-shared").count(),0);
      await checkLayout(page,width,"unknown");
    }
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({fixture:true,widths,hops:chain.length,errors,passed:true}));
  } finally {
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
