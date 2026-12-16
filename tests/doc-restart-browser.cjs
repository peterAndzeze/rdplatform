// Real process exits between stages. The profile is disposable, and no cookies
// or private storage are exported into a replacement browser.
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
const os=require("node:os"),fs=require("node:fs"),path=require("node:path");
const profile=fs.mkdtempSync(path.join(os.tmpdir(),"doc-profile-"));
const qa=process.env.RD_QA_DIR;
let device,page,phase="启动",browser,origin;
const proof={isolated:true,identities:"simulated",errors:[],restarts:0,uploads:0};
const field=()=>page.locator(".docs-text[contenteditable]").first();
const board=()=>page.locator(".draw-dialog[open]");
const draw=action=>board().locator("[data-draw="+action+"]");
const btn=action=>page.locator(".docs-work [data-doc="+action+"]:visible").first();
const title=()=>page.locator(".docs-title");
const persisted=async()=>{
  assert.ok(await page.evaluate(async()=> (await import("/doc-offline.js")).flushDrafts()));
};
async function launch(offline,route) {
  if (device) {
    await persisted();
    await device.close();
    proof.restarts++;
  }
  device=await chromium.launchPersistentContext(profile,{executablePath:process.env.BROWSER_EXECUTABLE,
    headless:true,viewport:{width:1380,height:900},locale:"zh-CN"});
  await device.setOffline(offline);
  page=device.pages()[0] || await device.newPage();
  page.setDefaultTimeout(12000);
  page.on("dialog",d=>d.accept());
  page.on("pageerror",error=>proof.errors.push(error.message));
  page.on("request",r=>{
    if (new URL(r.url()).origin!==origin) proof.errors.push("outside origin");
    if (r.url()===origin+"/api/actions" && r.postDataJSON().action==="upload_document_image") proof.uploads++;
  });
  if (route) await page.goto(origin+route);
  if (offline) await page.locator(".doc-offline-bar",{hasText:"离线编辑"}).waitFor();
}
async function snap(name) {
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  if (qa) await page.screenshot({path:path.join(qa,"restart-"+name+".png"),animations:"disabled"});
}
async function picture() {
  await field().evaluate(async target=>{
    const canvas=document.createElement("canvas");canvas.width=720;canvas.height=160;
    const ctx=canvas.getContext("2d");
    ctx.fillStyle="#edf5ff";ctx.fillRect(0,0,720,160);
    ctx.font="bold 22px sans-serif";ctx.fillStyle="#284c8a";
    for (const [i,t] of ["门店接单","确认可退金额","原路退款"].entries())
      ctx.fillText(t,i*245+50,88);
    for (const x of [197,458]) ctx.fillText("→",x,88);
    const file=await new Promise(resolve=>canvas.toBlob(resolve));
    const clipboardData=new DataTransfer();
    clipboardData.items.add(new File([file],"private.png",{type:"image/png"}));
    target.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
  });
  await page.locator('.di-open:enabled canvas[width="720"]').waitFor();
  await page.locator(".di-image").hover();
  await page.locator("[data-image-width='75']").click();
  await page.locator(".di-image textarea").fill("退款核对示例");
}
const saved=n=>page.locator(".docs-version").filter({hasText:"v"+n+" · 已保存"}).waitFor();
(async()=>{
  try {
    const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("启动失败");})]);
    const seed=JSON.parse(String(bytes));
    origin=seed.origin;
    const {tokens,doc}=seed;
    const headers={Origin:origin};
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    const peer=await browser.newContext();
    const auth=(ctx,i)=>ctx.request.post(origin+"/api/session",{headers,data:{token:tokens[i]}});
    async function api(action,payload) {
      const res=await peer.request.post(origin+"/api/actions",{headers,data:{action,payload}});
      assert.ok(res.ok(),action+" "+res.status());
      return (await res.json()).result;
    }
    const read=id=>api("get_document",{document:id});
    assert.ok((await auth(peer,1)).ok());
    await launch(false);
    assert.ok((await auth(device,0)).ok());
    await page.goto(origin+"/#documents/"+doc);
    await saved(1);
    await page.waitForFunction(()=>navigator.serviceWorker.controller);
    await device.setOffline(true);
    await page.locator(".doc-stream[data-state=offline]").waitFor();
    await field().fill("断网后确认到账时效");
    await page.locator(".doc-stream",{hasText:"已存本机"}).waitFor();
    const peerEdit=await read(doc);
    peerEdit.blocks[1].text="客服发送到账通知";
    await api("save_document",{document:doc,title:peerEdit.title,project:"P-01",expected_version:1,
      block_ids:peerEdit.block_ids,blocks:peerEdit.blocks,edit_token:peerEdit.edit_token});

    phase="关闭进程后断网打开原文档";
    await launch(true,"/#documents/"+doc);
    assert.equal(await field().textContent(),"断网后确认到账时效");
    await field().fill("断网后确认到账时效与支付渠道");
    await device.setOffline(false);
    await saved(3);
    const joined=await read(doc);
    assert.equal(joined.blocks[0].text,"断网后确认到账时效与支付渠道");
    assert.equal(joined.blocks[1].text,"客服发送到账通知");
    proof.recoveredOriginal=joined.version;

    phase="断网冷启动新建一份含图文与未完成画板的新稿";
    await launch(true,"/#documents/new");
    await title().fill("门店订单部分取消 · 退款核对");
    await field().fill("同一笔退款仅处理一次，断线后可继续核对。");
    await picture();
    await page.locator(".doc-local",{hasText:"已存本机"}).waitFor();
    const route=new URL(page.url()).hash;
    assert.match(route,/^#documents\/new\/LOCAL-/);
    await snap("new");
    await btn("drawing").click();
    await draw("rect").click();
    await board().locator(".draw-label").fill("门店确认退款");
    await board().locator(".draw-label").press("Enter");
    await draw("draft").filter({hasText:"已存本机"}).waitFor();

    phase="画板尚未应用就退出，重启继续编辑";
    await launch(true,"/#documents");
    await board().waitFor();
    assert.equal((await board().evaluate(el=>el.snapshot())).nodes[0].label,"门店确认退款");
    await draw("ellipse").click();
    await board().locator(".draw-label").fill("退款成功");
    await board().locator(".draw-label").press("Enter");
    await draw("apply").click();
    await page.locator('[data-diagram] [data-node]').first().waitFor();
    await page.locator('.di-open:enabled canvas[width="720"]').waitFor();
    assert.equal(await page.locator(".di-image textarea").inputValue(),"退款核对示例");
    assert.equal(await page.locator(".di-frame").evaluate(el=>el.style.width),"75%");
    await page.locator("[data-local=drafts]").click();
    await page.locator(".local-row",{hasText:"门店订单部分取消"}).waitFor();
    await snap("drafts");
    await page.locator(".docs-dialog [data-doc=close]").click();
    await page.setViewportSize({width:390,height:850});
    await snap("mobile");
    assert.equal(proof.uploads,0);
    await btn("save").click();
    await page.locator(".doc-local",{hasText:"待同步"}).waitFor();

    phase="仍断网时重启，验证队列与重连创建";
    await launch(true,"/"+route);
    assert.equal(await title().inputValue(),"门店订单部分取消 · 退款核对");
    assert.equal(await page.locator('[data-diagram] [data-node]').count(),2);
    const operations=[];
    let accepted;
    const committed=new Promise(ok=>{accepted=ok;});
    await page.route("**/api/actions",async handler=>{
      const request=handler.request().postDataJSON();
      if (request.action!=="save_document") return handler.continue();
      operations.push(request.payload.mutation_id);
      const response=await handler.fetch();
      assert.ok(response.ok(),String(response.status()));
      const {result}=await response.json();
      if (operations.length===1) {
        await device.setOffline(true);
        await handler.abort("connectionreset");
        accepted(result.id);
      } else await handler.fulfill({response});
    });
    // Simulate a full disk exactly when persisting the creation request.
    await page.evaluate(()=>{
      const put=IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put=function(...args) {
        if (this.name==="drafts") queueMicrotask(()=>this.transaction.abort());
        return put.apply(this,args);
      };
      window.recoverStorage=()=>{ IDBObjectStore.prototype.put=put; };
    });
    await device.setOffline(false);
    await page.locator(".docs-message",{hasText:"已暂停创建"}).waitFor();
    assert.equal(operations.length,0);
    assert.equal(proof.uploads,0);
    proof.queueProtected=true;
    await page.evaluate(()=>window.recoverStorage());
    await btn("save").click();
    const created=await Promise.race([committed,page.waitForTimeout(13000).then(()=>{throw Error("没有创建回执");})]);
    await page.locator(".docs-title:not([readonly])").waitFor();
    await field().fill("首次保存回执丢失后补充复核说明");
    await persisted();
    phase="首次创建回执丢失，再次退出进程并联网恢复";
    await launch(false);
    await page.route("**/api/actions",async handler=>{
      const body=handler.request().postDataJSON();
      if (body.action==="save_document") operations.push(body.payload.mutation_id);
      return handler.continue();
    });
    await page.goto(origin+"/"+route);
    await saved(2);
    assert.ok(operations[0] && operations[0]===operations[1] && operations[1]!==operations[2]);
    assert.equal(operations.length,3);
    const result=await read(created);
    assert.equal(result.version,2);
    assert.equal(result.blocks.find(b=>b.type==="paragraph").text,"首次保存回执丢失后补充复核说明");
    const diagram=result.blocks.find(b=>b.type==="drawing");
    assert.deepEqual(diagram.drawing.nodes.map(n=>n.label),["门店确认退款","退款成功"]);
    const image=result.blocks.find(b=>b.type==="image");
    assert.equal(image.width,75);
    assert.equal(image.text,"退款核对示例");
    assert.match(image.image,/^IMG-/);
    assert.equal(proof.uploads,1);
    const workspace=await (await peer.request.get(origin+"/api/workspace")).json();
    assert.equal(workspace.documents.length,3);
    assert.equal(workspace.documents.filter(d=>d.id===created).length,1);
    await page.locator("[data-diagram]").click();
    await draw("live").filter({hasText:"已同步"}).waitFor();
    await draw("apply").click();
    Object.assign(proof,{once:true,tail:true,boardRecovered:true,liveDefault:true});
    await snap("saved");

    phase="不同标签页各有未发布的新稿，退出后能分别找回";
    await page.goto(origin+"/#documents/new");
    await page.waitForFunction(()=>document.querySelector(".docs-title")?.value==="");
    await title().fill("验收记录甲");
    await field().fill("独立草稿甲");
    await persisted();
    const sibling=await device.newPage();
    await sibling.goto(origin+"/#documents/new");
    await sibling.locator(".docs-title").fill("验收记录乙");
    await sibling.locator(".docs-text[contenteditable]").first().fill("独立草稿乙");
    await sibling.locator(".doc-local",{hasText:"已存本机"}).waitFor();
    await launch(true,"/#documents");
    const current=await title().inputValue();
    assert.ok(["验收记录甲","验收记录乙"].includes(current));
    await page.locator("[data-local=drafts]").click();
    const rows=page.locator(".local-row");
    await rows.first().waitFor();
    assert.equal(await rows.count(),2);
    const other=current.endsWith("甲") ? "乙" : "甲";
    await rows.filter({hasText:"验收记录"+other}).click();
    await field().filter({hasText:"独立草稿"+other}).waitFor();
    assert.equal(await title().inputValue(),"验收记录"+other);
    proof.multiTabRecovery=true;
    assert.deepEqual(proof.errors,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  }catch(error){
    console.error(phase,error,proof);
    if(page) console.error(await page.evaluate(()=>document.body.innerText.slice(-430)).catch(()=>null));
    process.exitCode=1;
  }finally{
    await device?.close();
    await browser?.close();
    server.kill();
    fs.rmSync(profile,{recursive:true,force:true});
  }
})();
