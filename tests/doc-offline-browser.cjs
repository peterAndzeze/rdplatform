// Real HTTP + Chromium, disposable workspace, two simulated users. No external assets.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");

const seed = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    a = Actor("产品 · 宋初", "store-demo", "owner", "writer")
    b = Actor("研发 · 姜溪", "store-demo", "editor", "reader")
    tokens = [secrets.token_urlsafe(36) for _ in range(2)]
    http = build_server(p, 0, dict(zip(tokens, [a, b])))
    p.apply(a, "set_access_grant", dict(project="P-01", kind="member", subject=b.identity, repos=list(REPOS)))
    doc = p.apply(a, "save_document", dict(project="P-01", title="退款时效讨论稿", expected_version=0, blocks=[
        dict(type="paragraph",text="到账规则"),
        dict(type="paragraph",text="客服复核"),
        dict(type="paragraph",text="库存更新",marks=[dict(kind="bold",start=0,end=2)]),
        dict(type="table",text="",rows=[["状态","时效"],["原路退回","待定"]]),
        dict(type="drawing",text="退款流程",drawing=dict(
            nodes=[dict(id="n1",kind="rect",x=200,y=100,label="顾客确认",color="blue")],edges=[])),
    ]))
    p.apply(a, "save_document", dict(project="P-01", title="未打开的文档", expected_version=0,
        blocks=[dict(type="paragraph",text="不可出现在草稿中")]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",tokens=tokens,doc=doc["id"])),flush=True)
    http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const server = spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
let browser, page, phase = "启动";
const proof = {isolated:true,identities:"simulated",errors:[]};
const field = (tab,i=0)=>tab.locator('.docs-block[data-index="'+i+'"] .docs-text');
const cell = tab=>tab.locator('.dt-cell[data-row="1"][data-col="1"]');
const saved = (tab,v)=>tab.locator(".docs-version").filter({hasText:"v"+v+" · 已保存"}).waitFor();
const flush = async tab=>assert.equal(await tab.evaluate(async()=>{
  const drafts = await import("/doc-offline.js");
  return drafts.flushDrafts();
}),true);
const records = tab=>tab.evaluate(()=>new Promise((resolve,reject)=>{
  const request = indexedDB.open("rd-doc-drafts-v1");
  request.onerror = ()=>reject(request.error);
  request.onsuccess = ()=>{
    const count = request.result.transaction("drafts").objectStore("drafts").count();
    count.onsuccess = ()=>resolve(count.result);
    count.onerror = ()=>reject(count.error);
  };
}));
const offlineBar = tab=>tab.locator(".doc-offline-bar").filter({hasText:"离线编辑"}).waitFor();
const save = tab=>tab.locator('[data-doc="save"]').click();

(async()=>{
  try {
    const [bytes] = await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("启动失败");})]);
    const {origin,tokens,doc} = JSON.parse(String(bytes));
    const url = origin+"/#documents/"+doc;
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    async function login(token) {
      const session = await browser.newContext({viewport:{width:1366,height:900},locale:"zh-CN"});
      const tab = await session.newPage();
      tab.setDefaultTimeout(14000);
      tab.on("pageerror",error=>proof.errors.push(error.message));
      tab.on("dialog",dialog=>dialog.type()==="beforeunload" ? dialog.accept() : dialog.dismiss());
      const login = await tab.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
      assert.ok(login.ok());
      await tab.goto(url);
      await saved(tab,1);
      await tab.locator('.doc-stream[data-state="online"]').waitFor();
      return tab;
    }
    const read = async tab=>{
      const result = await tab.request.post(origin+"/api/actions",{headers:{Origin:origin},
        data:{action:"get_document",payload:{document:doc}}});
      assert.ok(result.ok());
      return (await result.json()).result;
    };

    phase = "准备离线资源";
    page = await login(tokens[0]);
    const other = await login(tokens[1]);
    const context = page.context();
    const original = await read(page);
    await page.waitForFunction(()=>navigator.serviceWorker.controller);
    await page.locator(".dc-auto").uncheck();
    await field(page).fill("刷新后保留本地修改");
    await flush(page);
    const cache = await page.evaluate(async()=>{
      const paths = (await Promise.all((await caches.keys()).map(async name=>{
        const entries = await (await caches.open(name)).keys();
        return entries.map(entry=>new URL(entry.url).pathname);
      }))).flat();
      return {paths,session:JSON.stringify(sessionStorage),local:JSON.stringify(localStorage)};
    });
    assert.ok(cache.paths.includes("/doc-shell.html"));
    for (const path of cache.paths) assert.match(path,/^\/[a-z-]+\.(?:js|css|html|svg)$/);
    assert.doesNotMatch(cache.session+cache.local,/退款时效讨论稿|刷新后保留本地修改|未打开的文档/);
    for (const secret of [...tokens,original.edit_token]) assert.ok(!(cache.session+cache.local).includes(secret));
    proof.publicAssets = cache.paths.length;

    phase = "复制标签页与在线刷新";
    const [sibling] = await Promise.all([
      page.waitForEvent("popup"),page.evaluate(url=>{window.open(url);},url),
    ]);
    await saved(sibling,1);
    assert.equal(await field(sibling).textContent(),"到账规则");
    await sibling.close();
    await page.reload();
    await field(page).filter({hasText:"刷新后保留本地修改"}).waitFor();
    assert.equal(await page.locator(".dc-auto").isChecked(),false);
    assert.equal((await read(other)).version,1);
    await save(page);
    await Promise.all([saved(page,2),saved(other,2)]);
    proof.tabIsolation = proof.onlineRecovery = true;

    phase = "断网期间双方继续写作";
    await page.locator(".dc-auto").check();
    await context.setOffline(true);
    await page.locator('.doc-stream[data-state="offline"]').waitFor();
    await field(page).fill("断网前半段");
    await cell(page).fill("三个工作日");
    await flush(page);
    await other.locator(".dc-auto").uncheck();
    await field(other,1).fill("客服复核后发短信");
    await save(other);
    await saved(other,3);

    phase = "离线刷新与二次编辑";
    await page.reload();
    await offlineBar(page);
    assert.equal(await field(page).textContent(),"断网前半段");
    assert.equal(await cell(page).inputValue(),"三个工作日");
    assert.equal(await field(page,2).locator("strong").textContent(),"库存");
    await page.locator("[data-diagram]").waitFor();
    assert.equal(await page.getByText("未打开的文档",{exact:true}).count(),0);
    await page.setViewportSize({width:390,height:840});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
    await field(page).fill("离线刷新后补充说明");
    await save(page);
    await flush(page);
    await page.reload();
    await offlineBar(page);
    assert.equal(await field(page).textContent(),"离线刷新后补充说明");
    proof.offlineReloads = 2;
    proof.richBlocks = true;

    phase = "新标签页不能恢复旧标签页的私有草稿";
    const fresh = await context.newPage();
    await fresh.goto(url);
    await fresh.locator(".doc-offline-bar").filter({hasText:"当前离线"}).waitFor();
    assert.equal(await fresh.locator(".docs-title").count(),0);
    await fresh.close();

    phase = "最后一次输入后立即重连";
    await field(page).fill("离线刷新后补充说明。到账后提醒🍧");
    await context.setOffline(false);
    await Promise.all([saved(page,4),saved(other,4)]);
    const latest = await read(other);
    assert.equal(latest.version,4);
    assert.equal(latest.blocks[0].text,"离线刷新后补充说明。到账后提醒🍧");
    assert.equal(latest.blocks[1].text,"客服复核后发短信");
    assert.deepEqual(latest.blocks[2],original.blocks[2]);
    assert.equal(latest.blocks[3].rows[1][1],"三个工作日");
    assert.deepEqual(latest.blocks[4],original.blocks[4]);
    proof.reconnectedVersion = latest.version;

    phase = "断线期间撤权，重连后清除旧稿";
    await other.waitForFunction(()=>navigator.serviceWorker.controller);
    const dormant=await other.context().newPage();
    await dormant.goto(origin+"/#documents/new");
    await dormant.locator(".docs-title").fill("已关闭的未发布新稿");
    await field(dormant).fill("撤权后不得离线再打开");
    await flush(dormant);
    const oldUrl=dormant.url();
    assert.match(oldUrl,/#documents\/new\/LOCAL-/);
    await dormant.close();
    assert.equal(await records(other),2);
    await other.context().setOffline(true);
    await other.locator('.doc-stream[data-state="offline"]').waitFor();
    await field(other).fill("撤权后不得写回的草稿");
    await flush(other);
    await other.reload();
    await offlineBar(other);
    assert.equal(await field(other).textContent(),"撤权后不得写回的草稿");
    const revoked = await page.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{
      action:"set_access_grant",payload:{project:"P-01",kind:"member",subject:"reader",repos:[]},
    }});
    assert.ok(revoked.ok());
    await other.context().setOffline(false);
    await other.locator(".doc-offline-bar").waitFor({state:"hidden"});
    await other.locator(".docs-blank").waitFor();
    assert.equal(await records(other),0);
    assert.equal((await read(page)).version,4);
    await other.context().setOffline(true);
    const locked=await other.context().newPage();
    await locked.goto(oldUrl);
    await locked.locator(".doc-offline-bar",{hasText:"当前离线"}).waitFor();
    assert.equal(await locked.locator(".docs-title").count(),0);
    await locked.close();
    proof.closedTabPurge = proof.revocationPurge = true;

    phase = "注销后删除加密草稿";
    await page.setViewportSize({width:1366,height:900});
    await page.locator(".doc-sign-out").click();
    await page.waitForFunction(()=>!document.querySelector("#documents") && !sessionStorage.getItem("rd-doc-drafts-v1"));
    assert.equal(await records(page),0);
    proof.logoutPurge = true;
    assert.deepEqual(proof.errors,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (error) {
    console.error(phase,error,proof);
    if (page) console.error(await page.evaluate(()=>document.body.innerText.slice(-450)).catch(()=>null));
    process.exitCode = 1;
  } finally {
    await browser?.close();
    server.kill();
  }
})();
