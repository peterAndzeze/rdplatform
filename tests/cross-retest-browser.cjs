// Exercise real, isolated four-repository checks across two independently verified projects.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const assert = require("node:assert/strict");
const path = require("node:path");

const fixture = String.raw`
import json, secrets, signal, sys, threading
from rdplatform.server import build_server
from tests.test_cross_retest import CrossRetestTests

def stop(*args):
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
case = CrossRetestTests()
try:
    case.setUp()
    old = case.deliver(1)
    token = secrets.token_urlsafe(32)
    with build_server(case.platform, 0, {token: case.owner}, token) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            print(json.dumps(dict(origin="http://127.0.0.1:%d" % server.server_port,
                                  old=old, consumer=case.consumer_run)), flush=True)
            if sys.stdin.readline().strip() == "revise":
                print(json.dumps(dict(fixed=case.deliver(2))), flush=True)
                sys.stdin.readline()
        finally:
            server.shutdown()
finally:
    case.doCleanups()
`;

function commits(rows) {
  return Object.fromEntries(rows.map(({repo,commit})=>[repo,commit]));
}

(async()=>{
  const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
  const proc = spawn("python3",["-B","-c",fixture],{cwd:path.join(__dirname,".."),env,stdio:["pipe","pipe","inherit"]});
  const lines = createInterface({input:proc.stdout})[Symbol.asyncIterator]();
  const read = async()=>{
    const timeout=setTimeout(()=>proc.kill(),120000);
    try {
      const {value,done}=await lines.next();
      assert.ok(!done,"Isolated delivery fixture exited before returning a run");
      return JSON.parse(value);
    } finally {
      clearTimeout(timeout);
    }
  };
  let browser;
  try {
    const {origin,old,consumer}=await read();
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    const page=await browser.newPage({viewport:{width:1440,height:980},serviceWorkers:"block"});
    page.setDefaultTimeout(12000);
    const errors=[], blocked=[], actions=[];
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",route=>{
      if (new URL(route.request().url()).origin===origin) return route.continue();
      blocked.push("unexpected origin");
      return route.abort();
    });
    const panel=page.locator("[data-cross-retest]");
    const row=panel.locator("[data-retest-row]");
    const shot=async name=>{
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      for (const node of [page.locator("html"),page.locator("#dialog"),panel,row]) {
        assert.ok(await node.evaluate(el=>el.scrollWidth<=el.clientWidth+1),name+" overflows "+node);
      }
      if (process.env.RD_QA_DIR) await page.screenshot({path:path.join(process.env.RD_QA_DIR,name+".png")});
    };
    const workspace=async()=>{
      const response=await page.request.get(origin+"/api/workspace");
      assert.equal(response.status(),200);
      return response.json();
    };
    const action=async(verb,status,scope=row)=>{
      const name=verb+"_cross_retest";
      const [response]=await Promise.all([
        page.waitForResponse(r=>r.url()===origin+"/api/actions" && r.request().postDataJSON().action===name,{timeout:60000}),
        scope.locator('[data-action="'+name+'"]').click()
      ]);
      assert.equal(response.status(),200,await response.text());
      const {result}=await response.json();
      assert.equal(result.rows.length,1);
      const [record]=result.rows;
      assert.equal(record.status,status);
      await panel.locator('[data-retest-row][data-status="'+status+'"]').waitFor();
      actions.push([verb,status]);
      return result;
    };
    const open=async(run,status)=>{
      // Force a fresh workspace read even after the fixture advances to a new version.
      await page.goto(origin+"/?run="+run+"#delivery/"+run+"/section/acceptance");
      await page.locator(".release-evidence").waitFor();
      const result=await action("preview",status,page);
      assert.equal(result.run,run);
      assert.equal(result.rows[0].run,consumer);
      return result.rows[0];
    };
    const check=async(run,passed)=>{
      const pending=await open(run,"ready");
      const world=await workspace();
      const source=world.runs[run], target=world.runs[consumer];
      for (const delivery of [source,target]) {
        assert.equal(delivery.release_evidence.passed,true);
        assert.deepEqual(delivery.integration_review.commits,delivery.integration_validation.commits);
        assert.deepEqual(delivery.integration_validation.commits,delivery.commit_group.commits);
      }
      assert.equal(pending.group,target.commit_group.id);
      assert.deepEqual(commits(pending.source_commits),commits(source.commit_group.commits));
      assert.deepEqual(commits(pending.target_commits),commits(target.commit_group.commits));
      assert.deepEqual([...pending.scenarios].sort(),["AC-03","AC-04"]);
      assert.equal(source.completion.confirmation.group,source.commit_group.id);
      assert.match(await row.innerText(),/POST \/orders\/cancel/);
      const detail=row.locator("[data-retest-commits]");
      if (!await detail.evaluate(el=>el.open)) await detail.locator("summary").click();
      const text=await detail.innerText();
      for (const {repo,commit} of [...pending.source_commits,...pending.target_commits]) {
        assert.ok(text.includes(repo) && text.includes(commit),repo);
      }
      if (!passed) await shot("cross-retest-impact");
      const [queued]=(await action("create","queued")).rows;
      assert.ok(queued.task);
      await row.locator("[data-retest-task]").waitFor();
      const [done]=(await action("execute",passed?"passed":"failed")).rows;
      assert.equal(done.task,queued.task);
      assert.equal(done.receipt.passed,passed);
      assert.equal(done.receipt.scenarios.length,2);
      assert.ok(!Object.hasOwn(done.receipt,"output"));
      assert.deepEqual(Object.fromEntries(done.receipt.scenarios.map(s=>[s.id,s.passed])),
        {"AC-03":true,"AC-04":passed});
      const receipt=row.locator("[data-retest-receipt]");
      await receipt.waitFor();
      assert.match(await receipt.locator('[data-retest-scenario="AC-03"]').innerText(),/通过/);
      assert.match(await receipt.locator('[data-retest-scenario="AC-04"]').innerText(),passed?/通过/:/失败/);
      await receipt.scrollIntoViewIfNeeded();
      await shot(passed?"cross-retest-passed":"cross-retest-failed");
      if (!passed) {
        const replay=await page.request.post(origin+"/api/actions",{headers:{Origin:origin},
          data:{action:"complete_delivery",payload:source.completion.confirmation}});
        assert.equal(replay.status(),409);
        assert.match((await replay.json()).error,/复验/);
      }
      const after=await workspace();
      const confirmation=after.runs[run].completion.confirmation;
      assert.equal(await page.locator('.mc-card [data-action="ui:complete_delivery"]').count(),passed?1:0);
      if (passed) assert.equal(confirmation.group,source.commit_group.id);
      else assert.equal(confirmation,null);
      for (const delivery of [source,target]) {
        const current=after.runs[delivery.key];
        assert.deepEqual(current.release_evidence,delivery.release_evidence);
        assert.equal(current.completion.current,null);
      }
      assert.deepEqual(after.test_environments,{});
      assert.deepEqual(after.preproduction_environments,{});
      return {task:done.task,group:source.commit_group.id,consumerGroup:target.commit_group.id,
              receipt:done.receipt,commits:commits([...pending.source_commits,...pending.target_commits])};
    };

    const before=await check(old,false);
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:940});
      await row.locator("[data-retest-receipt]").scrollIntoViewIfNeeded();
      await shot("cross-retest-mobile-"+width);
    }
    proc.stdin.write("revise\n");
    const {fixed}=await read();
    await page.setViewportSize({width:1440,height:980});
    const after=await check(fixed,true);
    assert.notEqual(before.task,after.task);
    assert.notEqual(before.commits.orders,after.commits.orders);
    assert.notEqual(before.group,after.group);
    assert.notEqual(before.receipt.group,after.receipt.group);
    assert.equal(before.consumerGroup,after.consumerGroup);
    for (const repo of ["store","receipts"]) assert.equal(before.commits[repo],after.commits[repo]);
    const archived=await open(old,"failed");
    assert.deepEqual(archived.receipt,before.receipt);
    assert.ok(!archived.action && !archived.proof);
    assert.equal(await row.locator('[data-action="execute_cross_retest"], [data-action="create_cross_retest"]').count(),0);
    await row.locator("[data-retest-receipt]").scrollIntoViewIfNeeded();
    await shot("cross-retest-history");
    assert.deepEqual(errors,[]);
    assert.deepEqual(blocked,[]);
    console.log(JSON.stringify({passed:true,identity:"simulated",model:"fixture",projects:2,repositories:4,
      old,fixed,consumer,before,after,history:true,oldConfirmationRejected:true,newConfirmationAvailable:true,actions,widths:[1440,390,320],errors,blocked}));
  } finally {
    proc.stdin.end();
    if (browser) await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
