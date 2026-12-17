// Two browser sessions, three projects and the real service catalogue API.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const assert = require("node:assert/strict");
const path = require("node:path");

const fixture = String.raw`
import json, secrets, signal
from rdplatform.server import build_server
from tests.test_service_map import ServiceMapTests

def stop(*_):
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
case = ServiceMapTests()
case.setUp()
try:
    req = case.approve()
    run = case.act("start_delivery", requirement=req, version=1)["key"]
    case.grant(case.order, "orders")
    case.grant(case.store, "store", "accounts")
    owner, viewer = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    server = build_server(case.platform, 0, {owner:case.owner,viewer:case.reader}, None)
    print(json.dumps(dict(origin="http://127.0.0.1:%d" % server.server_port, req=req,run=run,
                          orders=case.order,store=case.store,owner=owner,viewer=viewer)),flush=True)
    server.serve_forever()
finally:
    case.doCleanups()
`;

(async()=>{
  const env = Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
  const proc = spawn("python3",["-B","-c",fixture],{cwd:path.join(__dirname,".."),env,stdio:["ignore","pipe","inherit"]});
  const timeout = setTimeout(()=>proc.kill(),60000);
  let browser;
  try {
    const [message] = await Promise.race([once(proc.stdout,"data"),once(proc,"exit").then(()=>{throw Error("fixture exited")})]);
    clearTimeout(timeout);
    const {origin,req,run,orders,store,owner,viewer} = JSON.parse(String(message));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    const blocked=[], errors=[], decisions=[];
    const open=async(token,width)=>{
      const page=await browser.newPage({viewport:{width,height:980}});
      page.setDefaultTimeout(9000);
      page.on("pageerror",e=>errors.push(e.message));
      page.on("response",r=>{
        if (r.url()===origin+"/api/actions" && r.request().postDataJSON()?.action==="review_service_map") {
          decisions.push(r.status());
        }
      });
      await page.route("**/*",route=>{
        if (new URL(route.request().url()).origin===origin) return route.continue();
        blocked.push("unexpected origin");
        return route.abort();
      });
      const session=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
      assert.equal(session.status(),200);
      await page.goto(origin+"/#projects");
      return page;
    };
    const page=await open(owner,1440);
    const api=async(action,payload,client=page)=>{
      const r=await client.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action,payload}});
      assert.equal(r.status(),200,await r.text());
      return (await r.json()).result;
    };
    const projectButton=client=>client.locator('[data-action="preview_service_map"]').filter({hasText:"跨项目依赖"})
      .and(client.locator('[data-payload*="'+orders+'"]')).first();
    const map = page.locator("[data-service-map]");
    const row = map.locator("[data-map-row]").filter({hasText:"POST /orders/cancel"});
    const query = map.locator("#service-map-query");
    const shot=async name=>{
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1 &&
        document.querySelector("#dialog").scrollWidth<=document.querySelector("#dialog").clientWidth+1),name);
      if (process.env.RD_QA_DIR) await page.screenshot({path:path.join(process.env.RD_QA_DIR,name+".png")});
    };
    const choose=async(status,reason)=>{
      await row.locator("[data-map-review] summary").click();
      await row.locator('textarea[name="note"]').fill(reason);
      await row.locator('button[name="status"][value="'+status+'"]').click();
    };
    await projectButton(page).click();
    await row.waitFor();
    assert.equal(await map.locator("[data-map-row]").count(),2);
    await query.fill("门店 AC-03");
    assert.equal(await map.locator("[data-map-row]:visible").count(),1);
    await row.locator("[data-map-evidence] summary").click();
    assert.match(await row.innerText(),/api\.ts/);
    await shot("service-map-evidence");
    await map.locator("[data-map-reset]").click();
    await choose("confirmed","门店收银读取订单的取消结果");
    await row.locator('.sm-state:text-is("已确认")').waitFor();
    await shot("service-map-owner");
    await row.locator("[data-map-scenario]").click();
    await page.waitForURL(origin+"/#requirements/"+req+"/1");
    // The hash changes before the project list is replaced. Wait for the
    // matching requirement, then require exactly one dependency entry.
    await page.locator('.selected-requirement a[aria-current="true"][href="#requirements/'+req+'"]').waitFor();
    await page.getByRole("button",{name:"跨项目依赖",exact:true}).click();
    await row.waitFor();
    assert.equal(await row.getAttribute("data-direction"),"consumer");
    await row.locator("[data-map-scenario]").click();
    await map.waitFor({state:"detached"});
    await page.goto(origin+"/#projects");
    await projectButton(page).click();
    await row.waitFor();
    const reader=await open(viewer,390);
    await projectButton(reader).click();
    const readonly=reader.locator("[data-service-map]");
    await readonly.getByText("已确认",{exact:true}).waitFor();
    assert.equal(await readonly.locator("[data-map-row]").count(),1);
    assert.equal(await readonly.locator("form").count(),0);
    assert.doesNotMatch(await readonly.innerText(),/库存服务|order\.cancelled/);
    await api("revoke_access_grant",{project:store,kind:"member",subject:"reader"});
    await readonly.waitFor({state:"detached"});
    const reduced=await api("preview_service_map",{project:orders},reader);
    assert.equal(reduced.rows.length,0);
    assert.doesNotMatch(await reader.locator("body").innerText(),/门店收银|门店组/);
    await reader.close();
    // Change the reviewed evidence while the original owner's decision form is still open.
    const scan=await api("preview_service_catalog",{project:store,repo:"store"});
    await api("review_service_catalog",{project:store,repo:"store",expected_revision:scan.revision,
      proof:scan.proof,owner:"门店运营组",environment:"测试",data_scope:"取消记录",selected:scan.review.facts.map(f=>f.id)});
    await choose("pending","旧页面尝试撤回");
    await map.waitFor({state:"detached"});
    await projectButton(page).click();
    await row.locator('.sm-state:text-is("需复核")').waitFor();
    await map.locator("#service-map-status").selectOption("stale");
    assert.equal(await map.locator("[data-map-row]:visible").count(),1);
    await row.locator("[data-map-history] summary").click();
    await shot("service-map-stale");
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:940});
      await row.scrollIntoViewIfNeeded();
      await shot("service-map-mobile-"+width);
    }
    await choose("dismissed","核对变更说明后先排除");
    await row.locator('.sm-state:text-is("已排除")').waitFor();
    await choose("pending","待补接入证据");
    await row.locator('.sm-state:text-is("待核实")').waitFor();
    assert.deepEqual(decisions,[200,409,200,200]);
    await page.setViewportSize({width:1400,height:960});
    await page.goto(origin+"/#delivery/"+run+"/section/acceptance");
    const section=page.locator('.re-section:has(#release-contracts)');
    await section.waitFor();
    if (!await section.evaluate(el=>el.open)) await section.locator("summary").first().click();
    await section.locator('[data-action="preview_service_map"]').filter({hasText:"查看当前跨项目依赖"}).first().click();
    await row.waitFor();
    assert.equal(await query.inputValue(),"POST /orders/cancel");
    assert.equal(await row.getAttribute("data-direction"),"consumer");
    assert.equal(await row.locator("[data-map-scenario]").count(),0);
    const current=await api("preview_service_map",{project:orders});
    const http=current.rows.find(item=>item.kind==="http");
    assert.equal(http.history.length,2);
    assert.equal(http.revision,3);
    assert.deepEqual(errors,[]);
    assert.deepEqual(blocked,[]);
    console.log(JSON.stringify({passed:true,identity:"simulated",req,run,projects:3,links:2,decisions,
      revision:http.revision,scenarioJump:true,scopeCleared:true,rechecked:true,fromDelivery:true,staleScenarioHidden:true,
      widths:[1440,390,320],errors,blocked}));
  } finally {
    clearTimeout(timeout);
    proc.kill();
    if (browser) await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
