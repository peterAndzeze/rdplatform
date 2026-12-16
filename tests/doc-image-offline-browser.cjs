// Disposable HTTP workspace. Two simulated users and a local PNG, no live services.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");
const seed = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server
from tests.test_document_images import data, png

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM,stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    owner = Actor("产品", "store-demo", "owner", "owner")
    editor = Actor("研发", "store-demo", "editor", "editor")
    a,b = secrets.token_urlsafe(36),secrets.token_urlsafe(36)
    http = build_server(p, 0, {a:owner,b:editor})
    p.apply(owner,"set_access_grant",dict(project="P-01",kind="member",subject="editor",repos=list(REPOS)))
    pixels = (b"\\0"+b"\\x33\\x99\\x99\\xff"*260)*110
    image = p.apply(owner,"upload_document_image",dict(project="P-01",data=data(png(260,110,pixels))))
    doc = p.apply(owner,"save_document",dict(project="P-01",title="图文草稿",expected_version=0,
        blocks=[dict(type="paragraph",text="验收步骤"),image]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",a=a,b=b,doc=doc["id"],image=image["image"])),flush=True)
    http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const proc = spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const proof = {isolated:true,identities:"simulated",errors:[],uploads:0};
let browser,page,phase="启动";
const field=()=>page.locator(".docs-block .docs-text[contenteditable]").first();
const images=()=>page.locator(".di-image");
const caption=i=>images().nth(i).locator(".docs-text");
const flush=()=>page.evaluate(async()=> (await import("/doc-offline.js")).flushDrafts());
const saved=v=>page.locator(".docs-version").filter({hasText:"v"+v+" · 已保存"}).waitFor();
async function ready(i,width) {
  const frame=images().nth(i);
  await frame.locator('.di-open:enabled canvas[width="'+width+'"]').waitFor();
}
async function paste(count,color="#ddeeff") {
  await field().evaluate(async(target,color)=>{
    const canvas=document.createElement("canvas");
    canvas.width=480;
    canvas.height=180;
    const ctx=canvas.getContext("2d");
    ctx.fillStyle=color;
    ctx.fillRect(0,0,480,180);
    const file=await new Promise(resolve=>canvas.toBlob(resolve));
    const clipboardData=new DataTransfer();
    clipboardData.items.add(new File([file],"sensitive-name.png",{type:"image/png"}));
    target.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
  },color);
  await images().nth(count-1).waitFor();
  await ready(0,480);
}
async function resize(i,width,text) {
  const frame=images().nth(i);
  await frame.hover();
  await frame.locator('[data-image-width="'+width+'"]').click();
  await caption(i).fill(text);
}
async function check(i,width,text) {
  const frame=images().nth(i);
  assert.equal(await frame.locator(".di-frame").evaluate(el=>el.style.width),width+"%");
  assert.equal(await caption(i).inputValue(),text);
  await frame.locator(".di-open").press("Enter");
  const dialog=page.locator("dialog.di-preview");
  assert.equal(await dialog.locator("p").textContent(),text);
  assert.equal(await dialog.locator("canvas").evaluate(c=>c.width),i===2 ? 260 : 480);
  await page.keyboard.press("Escape");
  await dialog.waitFor({state:"detached"});
}

(async()=>{
  try {
    const [bytes]=await Promise.race([once(proc.stdout,"data"),once(proc,"exit").then(()=>{throw Error("启动失败");})]);
    const {origin,a,b,doc,image}=JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    const owner=await browser.newContext(), session=await browser.newContext({viewport:{width:1366,height:960}});
    const headers={Origin:origin};
    for (const [ctx,token] of [[owner,a],[session,b]]) {
      const login=await ctx.request.post(origin+"/api/session",{headers,data:{token}});
      assert.ok(login.ok());
    }
    page=await session.newPage();
    page.setDefaultTimeout(14000);
    page.on("pageerror",e=>proof.errors.push(e.message));
    page.on("dialog",d=>d.type()==="beforeunload" ? d.accept() : d.dismiss());
    const actions=[],writes=[];
    page.on("request",req=>{
      if (!req.url().endsWith("/api/actions")) return;
      const {action,payload}=req.postDataJSON();
      actions.push(action);
      if (action==="upload_document_image") proof.uploads++;
      if (action==="save_document") writes.push(payload);
    });
    phase="加载已有插图";
    await page.goto(origin+"/#documents/"+doc);
    await saved(1);
    await ready(0,260);
    await page.waitForFunction(()=>navigator.serviceWorker.controller);
    await page.locator('.doc-stream[data-state="online"]').waitFor();
    await session.setOffline(true);
    await page.locator('.doc-stream[data-state="offline"]').waitFor();
    await resize(0,75,"已有图注");
    assert.equal(await flush(),true);

    phase="模拟本机图片存储空间不足";
    await page.evaluate(()=>{
      const put=IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put=function(...args) {
        if (this.name==="media") queueMicrotask(()=>this.transaction.abort());
        else return put.apply(this,args);
      };
      window.resumeStorage=()=>{IDBObjectStore.prototype.put=put;};
    });
    await paste(2);
    assert.equal(await flush(),false,"不能将失败的图片写入误报为保存成功");
    await page.evaluate(()=>window.resumeStorage());
    proof.quotaFailureDetected=true;

    phase="重复粘贴、改宽和改图注";
    await paste(3);
    await resize(0,50,"本机截图");
    await resize(1,25,"同图另一处");
    assert.equal(await page.locator(".di-local").count(),2);
    assert.equal(await images().nth(0).getAttribute("data-image"),await images().nth(1).getAttribute("data-image"));
    assert.equal(await flush(),true);
    assert.equal(proof.uploads,0);
    await page.reload();
    await page.locator(".doc-offline-bar").waitFor();
    await ready(0,480);
    await ready(1,480);
    await ready(2,260);
    await check(0,50,"本机截图");
    await check(1,25,"同图另一处");
    await check(2,75,"已有图注");
    assert.equal(await page.evaluate(async()=>{
      const all=JSON.stringify([localStorage,sessionStorage]);
      if (/iVBORw0KGgo|本机截图|同图另一处|sensitive-name/.test(all)) return false;
      for (const name of await caches.keys())
        if ((await (await caches.open(name)).keys()).some(req=>req.url.includes("/api/"))) return false;
      const read=req=>new Promise((resolve,reject)=>{
        req.onsuccess=()=>resolve(req.result);
        req.onerror=()=>reject(req.error);
      });
      const db=await read(indexedDB.open("rd-doc-drafts-v1"));
      const assets=await read(db.transaction("media").objectStore("media").getAll());
      db.close();
      return assets.length===1 && assets.every(asset=>asset.body instanceof ArrayBuffer &&
        Object.keys(asset).sort().join()==="body,expires,iv" &&
        !/iVBORw0KGgo|本机截图|同图另一处|sensitive-name/.test(new TextDecoder().decode(asset.body)));
    }),true);
    proof.ciphertextOnly=true;
    proof.offlinePreviews=3;
    await resize(0,75,"重开后改图注");
    assert.equal(await flush(),true);

    phase="重连时核对权限、按图去重，保存响应丢失后重放";
    actions.length=0;
    let lost=false;
    await page.route("**/api/actions",async route=>{
      if (lost || route.request().postDataJSON().action!=="save_document") return route.continue();
      lost=true;
      const result=await route.fetch();
      if (!result.ok()) return route.fulfill({response:result});
      await route.abort("connectionreset");
    });
    await session.setOffline(false);
    await saved(2);
    assert.equal(proof.uploads,1);
    assert.ok(actions.indexOf("get_document")>=0 && actions.indexOf("get_document")<actions.indexOf("upload_document_image"));
    assert.ok(lost && writes.length>=2);
    assert.ok(writes[0].mutation_id);
    assert.equal(writes[0].mutation_id,writes[1].mutation_id);
    assert.deepEqual(writes[0].blocks,writes[1].blocks);
    assert.doesNotMatch(JSON.stringify(writes),/LOCAL-|iVBORw0KGgo|sensitive-name/);
    const request=async(action,payload)=>{
      const res=await owner.request.post(origin+"/api/actions",{headers,data:{action,payload}});
      assert.ok(res.ok());
      return (await res.json()).result;
    };
    const savedDoc=await request("get_document",{document:doc});
    assert.equal(savedDoc.version,2);
    const blocks=savedDoc.blocks.filter(row=>row.type==="image");
    assert.deepEqual(blocks.map(row=>[row.text,row.width]),[["重开后改图注",75],["同图另一处",25],["已有图注",75]]);
    assert.equal(blocks[0].image,blocks[1].image);
    assert.notEqual(blocks[0].image,image);
    assert.equal(blocks[2].image,image);
    assert.equal(await page.locator(".di-local").count(),0);
    proof.replayVersion=savedDoc.version;

    phase="断网撤权后不能上传图片";
    await page.locator('.doc-stream[data-state="online"]').waitFor();
    await session.setOffline(true);
    await page.locator('.doc-stream[data-state="offline"]').waitFor();
    await paste(4,"#220011");
    assert.equal(await flush(),true);
    await page.reload();
    await page.locator(".doc-offline-bar").waitFor();
    await ready(0,480);
    await request("set_access_grant",{project:"P-01",kind:"member",subject:"editor",repos:[]});
    await session.setOffline(false);
    await page.locator(".docs-blank").waitFor();
    assert.equal(await images().count(),0);
    assert.equal(proof.uploads,1);
    assert.equal((await request("get_document",{document:doc})).version,2);
    proof.deniedUploadBlocked=true;
    assert.deepEqual(proof.errors,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (error) {
    console.error(phase,error,proof);
    if (page) console.error(await page.evaluate(()=>document.body.innerText.slice(-440)).catch(()=>null));
    process.exitCode=1;
  } finally {
    await browser?.close();
    proc.kill();
  }
})();
