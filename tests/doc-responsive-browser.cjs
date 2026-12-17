// Disposable workspace, Chrome viewport and touch emulation. No user profile or real credentials.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");

const fixture = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    actor = Actor("产品 · 齐悦", "store-demo", "owner", "writer")
    peer = Actor("研发 · 顾青", "store-demo", "editor", "peer")
    token, editor = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    http = build_server(p, 0, {token: actor, editor: peer})
    p.apply(actor, "set_access_grant", dict(project="P-01",kind="member",subject="peer",repos=list(REPOS)))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",token=token,editor=editor)),flush=True)
    http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
const server = spawn("python3",["-B","-c",fixture],{env,stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true,identities:"simulated",emulated:true,errors:[],views:[],sessions:[]};
const title = "门店订单部分取消与原路退款 · 到账时效及异常处理验收记录";
const caption = "图 1　顾客确认后，按原支付渠道退回";
let browser,phase="启动";

async function paste(page) {
  await page.locator(".docs-text[contenteditable]").first().evaluate(async target=>{
    const canvas=document.createElement("canvas");
    canvas.width=800;
    canvas.height=200;
    const ctx=canvas.getContext("2d");
    ctx.fillStyle="#eef5ff";
    ctx.fillRect(0,0,800,200);
    ctx.font="bold 28px sans-serif";
    ctx.fillStyle="#28509b";
    ctx.textAlign="center";
    ["门店确认","→","核对金额","→","原路退款"].forEach((s,i)=>ctx.fillText(s,120+i*140,110));
    const clipboardData=new DataTransfer();
    clipboardData.items.add(new File([await new Promise(resolve=>canvas.toBlob(resolve))],"flow.png",{type:"image/png"}));
    target.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
  });
  await page.locator('.di-open:enabled canvas[width="800"]').waitFor();
  await page.locator(".di-image textarea").fill(caption);
}

async function exercise(origin,token,touch,admin) {
  const ctx=await browser.newContext({locale:"zh-CN",hasTouch:touch,isMobile:touch});
  const login=await ctx.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.ok(login.ok());
  const page=await ctx.newPage();
  const at=selector=>page.locator(selector);
  const action=selector=>touch ? at(selector).tap() : at(selector).click();
  const size=async (width,height)=>page.setViewportSize({width,height});
  const top=()=>page.evaluate(()=>window.scrollTo(0,0));
  let uploads=0;
  page.setDefaultTimeout(10000);
  page.on("dialog",d=>d.accept());
  page.on("pageerror",error=>proof.errors.push(error.message));
  page.on("request",request=>{
    if (new URL(request.url()).origin!==origin) proof.errors.push("页面请求访问外部地址");
    if (request.url()===origin+"/api/actions" && request.postDataJSON().action==="upload_document_image") uploads++;
  });

  async function observe(name) {
    phase=name;
    await page.evaluate(async()=>{
      await document.fonts.ready;
      // Wait for compositor updates after rotating a touch viewport.
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    });
    const view=await page.evaluate(()=>{
      const find=selector=>document.querySelector(selector);
      const all=selector=>[...document.querySelectorAll(selector)].filter(el=>el.offsetWidth);
      const controls=all(".doc-offline-bar button,.doc-local,.doc-stream:enabled,.doc-actions button,"+
        ".docs-toolbar button,.di-sizes button,.docs-dialog[open] button,.di-open,.di-preview button,.doc-options button");
      const heading=find(".docs-title");
      const draft=find(".docs-dialog[open] .local-row strong");
      const action=find(".doc-actions");
      const clip=all(".docs-title,.doc-offline-bar [role=status],.docs-dialog[open],.doc-local,.doc-stream,.docs-version,.di-sizes")
        .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>el.className);
      return {width:innerWidth,height:innerHeight,overflow:document.documentElement.scrollWidth-innerWidth,clip,
        minWidth:Math.min(...controls.map(el=>el.offsetWidth)),minHeight:Math.min(...controls.map(el=>el.offsetHeight)),
        titleHidden:heading.scrollHeight-heading.clientHeight,draftHeight:draft?.clientHeight,
        actionHeight:action.offsetHeight,position:getComputedStyle(find(".docs-head")).position,
        version:find(".docs-version").textContent};
    });
    if (qa) await page.screenshot({path:path.join(qa,"responsive-"+name+".png"),animations:"disabled"});
    proof.views.push({name,...view});
    assert.ok(view.overflow<=1 && view.titleHidden<=1 && !view.clip.length,JSON.stringify(view));
    if (touch) {
      assert.ok(view.minHeight>=44 && view.minWidth>=44,JSON.stringify(view));
      assert.ok(view.actionHeight<=44,JSON.stringify(view));
    }
    if (view.draftHeight && view.width===320) assert.ok(view.draftHeight>30,"窄屏草稿标题只剩一行");
    console.log(name,JSON.stringify(view));
  }

  const views=touch ? [["phone-small",320,568],["phone",390,844],["phone-wide",844,390],
    ["tablet",768,1024],["tablet-wide",1024,768]] : [["desktop",1366,900]];
  const tag=touch ? "touch" : "desktop";
  await size(views[0][1],views[0][2]);
  await page.goto(origin+"/#documents/new");
  await at(".docs-title").waitFor();
  await page.waitForFunction(()=>navigator.serviceWorker.controller);
  await ctx.setOffline(true);
  await page.reload();
  await at(".doc-offline-bar").filter({hasText:"离线编辑"}).waitFor();
  await at(".docs-title").fill(title);
  await at(".docs-text[contenteditable]").first().fill("仅退回取消部分的实付金额，客服可查询退款进度。");
  await paste(page);
  if (touch) await action("[data-doc=save]");
  else await page.keyboard.press("Control+s");
  await at(".doc-local").filter({hasText:"待同步"}).waitFor();
  await page.reload();
  await at('.di-open:enabled canvas[width="800"]').waitFor();
  assert.equal(await at(".docs-title").inputValue(),title);
  assert.equal(await at(".di-image textarea").inputValue(),caption);
  for (const [name,width,height] of views) {
    await size(width,height);
    await top();
    if (!touch) await at(".di-open").hover();
    await observe(name);
    await action("[data-local=drafts]");
    await at(".local-row").waitFor();
    await page.keyboard.press("Tab");
    assert.ok(await at(".local-row").evaluate(el=>el===document.activeElement),"无法用键盘选择草稿");
    await observe(name+"-drafts");
    await page.keyboard.press("Escape");
    await at(".docs-dialog").waitFor({state:"hidden"});
  }
  if (touch) {
    // A reduced viewport approximates the space left by a keyboard, without an OS keyboard.
    await size(320,290);
    await at("[data-image-width='100']").press("Tab");
    const visible=await at(".di-image textarea").evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return el===document.activeElement && el===document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
    });
    assert.ok(visible,"图注在缩小视口中被遮挡");
    await observe("reduced-height");
  }
  await size(views[0][1],views[0][2]);
  if (!touch) await at(".di-open").hover();
  await action("[data-image-width='25']");
  await at(".doc-local").filter({hasText:"待同步"}).waitFor();
  await observe(tag+"-small-image");
  await action(".di-open");
  await at(".di-preview[open]").waitFor();
  assert.equal(await at(".di-preview p").innerText(),caption);
  await observe(tag+"-preview");
  await page.keyboard.press("Escape");
  await at(".di-open").press("Enter");
  await at(".di-preview[open]").waitFor();
  assert.equal(uploads,0);
  await ctx.setOffline(false);
  await at(".doc-offline-bar [role=status]").filter({hasText:"网络已恢复"}).waitFor();
  assert.equal(uploads,0,"查看原图时应等待用户完成操作");
  await page.keyboard.press("Escape");
  await at(".doc-stream[data-state=online]").waitFor();
  await at(".docs-version").filter({hasText:"已保存"}).waitFor();
  await top();
  await observe(tag+"-saved");
  assert.equal(uploads,1);
  assert.equal(await at(".di-local").count(),0);
  assert.equal(await at(".di-frame").evaluate(el=>el.style.width),"25%");
  const field=at(".docs-text[contenteditable]").first();
  const edit="退款完成后，客服复核到账时间。";
  await ctx.setOffline(true);
  await at(".doc-stream[data-state=offline]").waitFor();
  await field.fill(edit);
  await at(".doc-stream").filter({hasText:"已存本机"}).waitFor();
  assert.equal(await at(".docs-version").textContent(),"v1 · 待同步");
  await top();
  await observe(tag+"-disconnected");
  await page.reload();
  await at(".doc-offline-bar").waitFor();
  await at('.di-open:enabled canvas[width="800"]').waitFor();
  assert.equal(await field.textContent(),edit);
  assert.equal(await at(".docs-version").textContent(),"v1 · 待同步");
  await action("[data-local=retry]");
  await at(".doc-offline-bar [role=status]").filter({hasText:"仍处于离线"}).waitFor();
  await observe(tag+"-retry");
  await action("[data-doc=more]");
  await observe(tag+"-menu");
  await action(".doc-options [data-doc=drafts]");
  await at(".local-row").waitFor();
  await ctx.setOffline(false);
  await at(".doc-offline-bar [role=status]").filter({hasText:"网络已恢复"}).waitFor();
  await observe(tag+"-reconnecting");
  await at(".local-row").press("Enter");
  await at(".docs-version").filter({hasText:"v2 · 已保存"}).waitFor();
  await at(".doc-stream[data-state=online]").waitFor();
  assert.equal(await field.textContent(),edit);
  assert.equal(uploads,1);
  phase=tag+" 自动保存关闭，离线刷新后需手动保存";
  await at(".dc-auto").uncheck();
  await field.fill("人工核对退款差额后再保存。");
  await at(".docs-version").filter({hasText:"未保存"}).waitFor();
  await ctx.setOffline(true);
  await at(".doc-stream").filter({hasText:"已存本机"}).waitFor();
  assert.equal(await at(".docs-version").textContent(),"v2 · 待手动保存");
  await page.reload();
  await at(".doc-offline-bar").waitFor();
  await at(".doc-stream").filter({hasText:"已存本机"}).waitFor();
  assert.equal(await at(".docs-version").textContent(),"v2 · 待手动保存");
  await observe(tag+"-manual");
  await ctx.setOffline(false);
  await at(".doc-stream[data-state=online]").waitFor();
  assert.equal(await at(".dc-auto").isChecked(),false);
  await at(".docs-version").filter({hasText:"v2 · 未保存"}).waitFor();
  await action("[data-doc=save]");
  await at(".docs-version").filter({hasText:"v3 · 已保存"}).waitFor();
  assert.equal(await field.textContent(),"人工核对退款差额后再保存。");
  if (admin) {
    phase="断线期间撤权，不再显示待保存状态";
    await ctx.setOffline(true);
    await at(".doc-stream[data-state=offline]").waitFor();
    await field.fill("仅留于本机的修改。");
    await at(".doc-stream").filter({hasText:"已存本机"}).waitFor();
    const revoke=await admin.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{
      action:"set_access_grant",payload:{project:"P-01",kind:"member",subject:"peer",repos:[]},
    }});
    assert.ok(revoke.ok());
    await ctx.setOffline(false);
    await at(".docs-blank").waitFor();
    assert.equal(await at(".docs-version,.doc-stream,.doc-local").count(),0);
    proof.revocationCleared=true;
  }
  proof.sessions.push({touch,uploads,offlineReloads:3,rejoinedVersion:2,manualVersion:3,keyboard:true});
  await ctx.close();
}

(async()=>{
  try {
    const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("启动失败");})]);
    const {origin,token,editor}=JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    proof.browser=browser.version();
    const admin=await browser.newContext();
    const login=await admin.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.ok(login.ok());
    await exercise(origin,editor,true,admin);
    await exercise(origin,token,false);
    assert.deepEqual(proof.errors,[]);
    proof.passed=true;
  } catch(error) {
    proof.passed=false;
    proof.errors.push(phase+": "+error.message);
    console.error(phase,error);
    process.exitCode=1;
  } finally {
    await browser?.close();
    server.kill();
    if (qa) fs.writeFileSync(path.join(qa,"responsive.json"),JSON.stringify(proof,null,2)+"\n");
    console.log(JSON.stringify({passed:proof.passed,browser:proof.browser,views:proof.views.length,sessions:proof.sessions}));
  }
})();
