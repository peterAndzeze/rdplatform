// A real, isolated three-repository journey. The development proposals are fixed fixtures.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const assert = require("node:assert/strict");
const path = require("node:path");

const fixture = String.raw`
import json, secrets, signal
from rdplatform.server import build_server
from tests.test_contract_journey import ContractJourneyTests

def stop(*_):
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
case = ContractJourneyTests()
case.setUp()
try:
    first = case.deliver(case.prepare(1))
    second = case.deliver(case.prepare(2))
    assert first["release_evidence"]["passed"] is False and second["release_evidence"]["passed"] is True
    token = secrets.token_urlsafe(32)
    server = build_server(case.platform, 0, {token: case.owner}, token)
    print(json.dumps({"origin": "http://127.0.0.1:%d" % server.server_port, "req": case.req,
                      "old": first["key"], "fixed": second["key"]}), flush=True)
    server.serve_forever()
finally:
    case.doCleanups()
`;

(async () => {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("AI_RD_")));
  const proc = spawn("python3", ["-B","-c",fixture], {cwd:path.join(__dirname,".."), env, stdio:["ignore","pipe","inherit"]});
  const timeout = setTimeout(() => proc.kill(), 90000);
  let browser;
  try {
    const [line] = await Promise.race([once(proc.stdout,"data"),once(proc,"exit").then(() => {throw Error("fixture exited");})]);
    clearTimeout(timeout);
    const {origin, req, old, fixed} = JSON.parse(String(line));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true, executablePath:process.env.BROWSER_EXECUTABLE});
    const page = await browser.newPage({viewport:{width:1440,height:980}});
    const errors=[], blocked=[];
    page.setDefaultTimeout(8000);
    page.on("pageerror",e => errors.push(e.message));
    await page.route("**/*",route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      blocked.push("unexpected origin");
      return route.abort();
    });
    const shot = async name => {
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1),name+" overflows");
      if (process.env.RD_QA_DIR) await page.screenshot({path:path.join(process.env.RD_QA_DIR,name+".png")});
    };
    const button = name=>page.getByRole("button",{name,exact:true});
    await page.goto(origin+"/#requirements/"+req+"/2");
    await button("需求核对与设计").click();
    const preview = page.locator("[data-migration-preview]");
    await preview.waitFor();
    assert.match(await preview.innerText(),/上版未提交 0 · 契约失败涉及 2 仓 · 重做或复验 3/);
    assert.equal(await preview.locator('[data-migration-state="candidate"]').count(),3);
    const links = preview.getByRole("link",{name:"核对失败回执"});
    assert.equal(await links.count(),2);
    await preview.scrollIntoViewIfNeeded();
    await shot("contract-migration");
    await links.first().click();
    const failed = page.locator('.re-contract[data-result="failed"]');
    await failed.waitFor();
    assert.equal(page.url(),origin+"/#delivery/"+old+"/section/acceptance");
    assert.equal(await button("完成").count(),0);
    assert.match(await failed.innerText(),/HTTP 409 响应.errorCode/);
    assert.match(await failed.locator(".re-impact").innerText(),/store/);
    const query = page.locator("#release-contracts");
    await page.locator("[data-contract-failures]").check();
    await query.fill("store AC-01 409 errorCode");
    assert.equal(await page.locator(".re-contract:visible").count(),1);
    await failed.scrollIntoViewIfNeeded();
    await shot("contract-block");
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:940});
      await query.scrollIntoViewIfNeeded();
      await shot("contract-mobile-"+width);
      assert.ok(await failed.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    }
    await query.fill("stock");
    assert.equal(await page.locator(".re-contract:visible").count(),0);
    await page.locator("[data-contract-reset]").click();
    assert.equal(await page.locator(".re-contract:visible").count(),4);
    await failed.locator('[data-contract-scenario="AC-01"]').click();
    await page.locator('.re-scenario[data-scenario="AC-01"]:focus').waitFor();
    await page.setViewportSize({width:1440,height:980});
    await page.goto(origin+"/#delivery/"+fixed+"/section/acceptance");
    await button("完成").waitFor();
    const section = page.locator('.re-section:has(#release-contracts)');
    if (!await section.evaluate(el=>el.open)) await section.locator("summary").first().click();
    assert.equal(await section.locator('.re-contract[data-result="passed"]').count(),4);
    await query.fill("409");
    assert.equal(await section.locator(".re-contract:visible").count(),1);
    await query.scrollIntoViewIfNeeded();
    await shot("contract-fixed");
    await button("完成").click();
    await button("确认已上线").click();
    await page.locator(".mc-card.mc-done").waitFor();
    const world = await (await page.request.get(origin+"/api/workspace")).json();
    const before=world.runs[old], after=world.runs[fixed];
    assert.equal(before.release_evidence.passed,false);
    assert.equal(after.release_evidence.passed,true);
    assert.equal(after.completion.current.group.commits.length,3);
    assert.deepEqual(after.integration_review.commits,after.integration_validation.commits);
    assert.deepEqual(after.integration_validation.commits,after.completion.current.group.commits);
    assert.notEqual(before.commit_group.id,after.commit_group.id);
    assert.equal(Object.keys(world.test_environments).length,0);
    assert.deepEqual(errors,[]);
    assert.deepEqual(blocked,[]);
    console.log(JSON.stringify({passed:true,req,old,fixed,model:"fixture",identity:"simulated",
      blockedGroup:before.commit_group.id,confirmedGroup:after.completion.current.group.id,
      commits:after.integration_review.commits,scenarios:after.release_evidence.scenarios,
      failedContract:before.release_evidence.contracts.find(c=>c.passed===false),
      widths:[1440,390,320],errors,blocked}));
  } finally {
    clearTimeout(timeout);
    proc.kill();
    if (browser) await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
