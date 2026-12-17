// Disposable browser profiles, loopback server, synthetic document and PNG.
// Advance only the image staging clock to exercise the real expiry and 404.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");
const seed = `
import itertools, json, secrets, signal, tempfile
from unittest.mock import patch
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server
from tests.test_document_images import data, png

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    a = Actor("管理", "store-demo", "owner", "owner")
    b = Actor("编辑", "store-demo", "editor", "writer")
    admin,token = secrets.token_urlsafe(36),secrets.token_urlsafe(36)
    http = build_server(p, 0, {admin:a,token:b})
    p.apply(a,"set_access_grant",dict(project="P-01",kind="member",subject=b.identity,repos=list(REPOS)))
    attached = p.apply(a,"upload_document_image",dict(project="P-01",data=data(png())))
    docs = [p.apply(a, "save_document", dict(project="P-01", title="已有文档", expected_version=0,
        blocks=[dict(type="paragraph",text="原始段落"),attached]))["id"] for _ in range(13)]
    photos = [data(png(64,16,(b"\\0"+bytes([i*20,153,153,255])*64)*16)) for i in range(9)]
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",token=token,admin=admin,docs=docs,
        attached=attached["image"],
        photos=photos, other=data(png()))), flush=True)
    with patch("rdplatform.document_images.time", side_effect=itertools.count(1,8*86400)):
        http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const server = spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const proof = {isolated:true, identities:"simulated", browser:"Chromium", cases:{}, replacementUploads:{}, errors:[]};
let browser, fixture;
const field = page=>page.locator(".docs-text[contenteditable]").first();
const image = page=>page.locator('.di-open:enabled canvas[width="64"]');
const caption = page=>page.locator('.di-image:has(canvas[width="64"]) textarea');
const flush = async page=>assert.equal(await page.evaluate(async()=>(await import("/doc-offline.js")).flushDrafts()),true);
async function picture(page) {
  await page.locator(".docs-file").setInputFiles({name:"local.png",mimeType:"image/png",buffer:Buffer.from(fixture.photos.shift(),"base64")});
  await image(page).waitFor();
  await caption(page).fill("退款截图");
  await flush(page);
}
async function check(name,run,create=false) {
  const {origin,token,docs}=fixture;
  const doc=docs.shift();
  const context=await browser.newContext({viewport:{width:1366,height:900}});
  try {
    const page=await context.newPage();
    page.setDefaultTimeout(9000);
    page.on("pageerror",error=>proof.errors.push(error.message));
    page.on("request",request=>{if(new URL(request.url()).origin!==origin) proof.errors.push("outside origin");});
    page.on("dialog",dialog=>dialog.dismiss());
    const options={headers:{Origin:origin}};
    assert.ok((await page.request.post(origin+"/api/session",{...options,data:{token}})).ok());
    await page.goto(origin+"/#documents/"+(create ? "new" : doc));
    if (create) await page.locator(".docs-title").fill("待创建的图文稿");
    else {
      await page.locator(".doc-stream[data-state=online]").waitFor();
      await page.locator(".dc-auto").uncheck();
    }
    await page.waitForFunction(()=>navigator.serviceWorker.controller);
    await field(page).fill("离线核对的正文");
    await flush(page);
    await run(page,context,options,doc);
    proof.cases[name]=true;
  } catch(error) {
    proof.cases[name]=false;
    console.error(name,error);
    process.exitCode=1;
  } finally {await context.close();}
}
async function reconnect(page,context,status) {
  // A failure probing one page must not sign out this profile or erase a second draft.
  await context.setOffline(true);
  await page.reload();
  await page.locator("[data-local=new]").click();
  await page.waitForURL("**/#documents/new");
  await page.locator(".docs-title").fill("第二份新稿");
  await field(page).fill("新稿的正文");
  await picture(page);
  const probe=page.waitForResponse(r=>r.url().endsWith("/api/workspace") && r.status()===status);
  await page.route("**/api/workspace",route=>route.fulfill(status===404 ?
    {status,contentType:"text/html",body:"<h1>Unavailable</h1>"} : {status,json:{error:"访问被拒绝"}}),{times:1});
  await context.setOffline(false);
  await probe;
  await page.locator(".doc-offline-bar").waitFor({state:"detached"});
  await page.locator(".docs-title,.docs-blank").first().waitFor();
  assert.equal(await page.locator(".docs-title").count(),1,"未发布的新稿必须能再次打开");
  assert.equal(await field(page).textContent(),"新稿的正文");
  await image(page).waitFor();
  assert.equal(await caption(page).inputValue(),"退款截图");
  await page.locator("[data-doc=drafts]:visible").first().click();
  await page.locator(".local-row").first().waitFor();
  assert.equal(await page.locator(".local-row").count(),2);
  await page.locator(".local-row",{hasText:"已有文档"}).click();
  await field(page).filter({hasText:"离线核对的正文"}).waitFor();
}
async function lockOnOpen(page,context,status) {
  const refused=status===403 ? {status,json:{error:"拒绝访问"}} :
    {status,contentType:"text/html",body:status===401 ? "" : "<h1>Unavailable</h1>"};
  await page.route("**/api/workspace",route=>route.fulfill(refused));
  await page.reload();
  await page.locator('#app[aria-busy="false"]').waitFor();
  assert.equal(await field(page).count(),0,"拒绝访问时不能自动回退到离线内容");
  await page.unroute("**/api/workspace");
  await context.setOffline(true);
  await page.reload();
  await page.locator(".doc-offline-bar").waitFor();
  assert.equal(await field(page).count(),0,"再次断网不能沿用已被拒绝的权限");
  await context.setOffline(false);
  await page.locator(".doc-stream[data-state=online]").waitFor();
  assert.equal(await field(page).textContent(),"离线核对的正文","重新鉴权后还要能找回原有草稿");
}
// A failed save followed by an authoritative change of creation grant must
// also invalidate a LOCAL-id draft. No real membership or server data is altered.
async function replacedGrant(page,context) {
  const old=page.url();
  assert.match(old,/#documents\/new\/LOCAL-/);
  let submitted=false,checked=false;
  await page.route("**/api/actions",async route=>{
    if (route.request().postDataJSON().action!=="save_document") return route.continue();
    submitted=true;
    return route.fulfill({status:404,json:{error:"关联资源不可用"}});
  });
  await page.route("**/api/workspace",async route=>{
    if (!submitted) return route.continue();
    const response=await route.fetch();
    const updated=await response.json();
    updated.document_create_tokens["P-01"]="replaced";
    checked=true;
    return route.fulfill({response,json:updated});
  });
  await page.locator("[data-doc=save]").click();
  await page.locator(".docs-blank").waitFor();
  await flush(page);
  assert.ok(checked);
  await context.setOffline(true);
  await page.unroute("**/api/workspace");
  await page.goto(old);
  await page.reload();
  await page.locator(".doc-offline-bar").waitFor();
  assert.equal(await field(page).count(),0,"换授权后旧新稿不能再次离线打开");
}
async function unavailable(page) {
  await page.route("**/api/workspace",route=>route.fulfill({status:503,json:{error:"暂时维护"}}));
  await page.reload();
  await page.locator('#app[aria-busy="false"]').waitFor();
  assert.equal(await page.locator(".doc-offline-bar").count(),1,"工作区暂时不可用时应能离线续写");
  assert.equal(await field(page).textContent(),"离线核对的正文");
  await field(page).fill("维护期间续写");
  await flush(page);
  await page.unroute("**/api/workspace");
  await page.locator("[data-local=retry]").click();
  await page.locator(".doc-stream[data-state=online]").waitFor();
  assert.equal(await field(page).textContent(),"维护期间续写");
}
async function stagedImage(page,context,options,doc,mode) {
  const initial=page.waitForRequest(r=>r.url().endsWith("/api/actions") && r.postDataJSON().action==="upload_document_image");
  await picture(page);
  const pixels=(await initial).postDataJSON().payload.data;
  // A subsequent upload garbage-collects the first uncommitted image.
  const {origin,other,attached,admin}=fixture;
  const action=(action,payload)=>page.request.post(origin+"/api/actions",{...options,data:{action,payload}});
  const read=async()=> (await (await action("get_document",{document:doc})).json()).result;
  const original=await page.locator('.di-image:has(canvas[width="64"])').getAttribute("data-image");
  const uploaded=[];
  page.on("request",request=>{
    if (request.url().endsWith("/api/actions") && request.postDataJSON().action==="upload_document_image")
      uploaded.push(request.postDataJSON().payload.data);
  });
  if (mode==="available") {
    let injected=false;
    await page.route("**/api/actions",route=>{
      if (injected || route.request().postDataJSON().action!=="save_document") return route.continue();
      injected=true;
      return route.fulfill({status:404,json:{error:"缺少关联资源"}});
    });
  } else assert.ok((await action("upload_document_image",{project:"P-01",data:other})).ok());
  const result=()=>page.waitForResponse(r=>r.url().endsWith("/api/actions") && r.request().postDataJSON().action==="save_document");
  const save=()=>page.locator("[data-doc=save]").click();
  const rejected=result();
  if (mode==="auto") await page.locator(".dc-auto").check();
  else await page.locator("[data-doc=save]").click();
  const response=await rejected;
  assert.equal(response.status(),404);
  assert.match((await response.json()).error,mode==="available" ? /关联资源/ : /图片/);
  await page.locator(".docs-blank,.docs-message:visible").first().waitFor();
  await flush(page);
  assert.equal(await page.locator(".docs-title").count(),1,"暂存图过期不能丢弃整篇正文");
  assert.equal(await field(page).textContent(),"离线核对的正文");
  await context.setOffline(true);
  await page.reload();
  await page.locator(".doc-offline-bar").waitFor();
  assert.equal(await field(page).textContent(),"离线核对的正文");
  await image(page).waitFor();
  assert.equal(await caption(page).inputValue(),"退款截图");
  assert.equal((await read()).version,1);
  if (mode==="revoked") {
    const revoke=await page.request.post(origin+"/api/actions",{
      headers:{Origin:origin,Authorization:"Bearer "+admin},
      data:{action:"set_access_grant",payload:{project:"P-01",kind:"member",subject:"writer",repos:[]}}});
    assert.ok(revoke.ok());
    await context.setOffline(false);
    await page.locator(".docs-blank").waitFor();
    assert.equal((await action("get_document",{document:doc})).ok(),false);
    assert.equal(uploaded.length,0);
  } else {
    if (mode==="twice") await page.route("**/api/actions",async route=>{
      if (route.request().postDataJSON().action==="save_document")
        await action("upload_document_image",{project:"P-01",data:other});
      await route.continue();
    });
    const retry=result();
    await context.setOffline(false);
    if (mode==="create") await page.locator(".doc-offline-bar").waitFor({state:"detached"});
    else await page.locator(".doc-stream[data-state=online]").waitFor();
    if (mode!=="auto") await save();
    const response=await retry;
    assert.equal(uploaded.length,mode==="available" ? 0 : 1,"只补传丢失的暂存图片");
    if (uploaded.length) assert.equal(uploaded[0],pixels);
    if (mode==="twice") {
      assert.equal(response.status(),404);
      await page.locator(".docs-message:visible").waitFor();
      await flush(page);
      await page.reload();
      await page.locator(".doc-stream[data-state=online]").waitFor();
      const last=result();
      await save();
      assert.equal((await last).status(),404);
      await page.locator(".docs-message:visible").waitFor();
      assert.equal(uploaded.length,1,"第二次过期后，刷新和重新保存不能无限补传");
      assert.equal((await read()).version,1);
    } else {
      assert.equal(response.status(),200);
      const version=mode==="create" ? 1 : 2;
      if (mode==="create") doc=(await response.json()).result.id;
      await page.locator(".docs-version",{hasText:"v"+version+" · 已保存"}).waitFor();
      const saved=await read();
      assert.equal(saved.version,version);
      assert.equal(saved.blocks[0].text,"离线核对的正文");
      const [restored,kept]=saved.blocks.filter(b=>b.type==="image");
      if (mode==="create") assert.equal(kept,undefined);
      else assert.equal(kept.image,attached);
      if (mode==="available") assert.equal(restored.image,original);
      else assert.notEqual(restored.image,original);
      assert.equal(restored.text,"退款截图");
    }
  }
  proof.replacementUploads[mode]=uploaded.length;
}
(async()=>{
  try {
    const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("启动失败");})]);
    fixture=JSON.parse(String(bytes));
    assert.match(fixture.origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    for (const status of [403,404]) await check("workspace"+status,(page,context)=>reconnect(page,context,status));
    for (const status of [401,403,404]) await check("boot"+status,(page,context)=>lockOnOpen(page,context,status));
    await check("workspace503",unavailable);
    await check("newGrant",replacedGrant,true);
    for (const mode of ["create","manual","auto","available","twice","revoked"]) await check(mode+"Image404",
      (...args)=>stagedImage(...args,mode),mode==="create");
    assert.deepEqual(proof.errors,[]);
    console.log(JSON.stringify({...proof,passed:!process.exitCode}));
  } catch(error) {
    console.error(error);
    process.exitCode=1;
  } finally {
    await browser?.close();
    server.kill();
  }
})();
