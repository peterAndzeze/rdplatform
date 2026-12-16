// Isolated document project change, undo/redo, revocation and image proof. Run from the repository root.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const assert = require("node:assert/strict");

const script = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*_):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    assert not p.models
    author = Actor("产品 · 林岚", "store-demo", "owner", "author")
    viewer = Actor("编辑 · 明远", "store-demo", "editor", "viewer")
    a, b = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    server = build_server(p, 0, {a: author, b: viewer})
    p.apply(author, "set_access_grant", dict(project="P-01", kind="member", subject=viewer.identity,
                                            repos=list(REPOS), environments={}))
    other=p.apply(author,"create_project",dict(name="其他项目",mode="existing",repos="other"))["id"]
    p.apply(author, "set_access_grant", dict(project=other, kind="member", subject=viewer.identity,repos=["other"], environments={}))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", a=a, b=b,other=other)), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([name])=>!name.startsWith("AI_RD_")));
const proc = spawn("python3",["-B","-c",script],{env,stdio:["ignore","pipe","inherit"]});

const proof = {isolated:true, identities:"simulated", actions:[], errors:[], unexpectedOrigins:[]};

const caption = page=>page.locator(".di-image .docs-text");
const imageButton = page=>page.locator(".di-open:enabled");
const trigger = (page,action)=>page.locator("[data-doc="+action+"]");
let browser, writer, phase="启动临时项目";

async function screenshot() {
  // The clipboard payload is a PNG screenshot of a self-contained test order.
  const fixture = await browser.newPage({viewport:{width:850,height:220},deviceScaleFactor:2});
  await fixture.route("**/*",r=>r.abort());
  await fixture.setContent('<meta charset="utf-8"><style>'+
    'body{background:#eef4ff;padding:25px;margin:0;font:18px/1.6 system-ui;color:#193056}'+
    'article{background:white;padding:19px 26px;border-radius:14px;box-shadow:0 5px 12px #375da016}'+
    'b{font-size:21px} small{float:right;color:#117559;background:#e1f8f1;padding:3px 12px;border-radius:16px}'+
    'section{display:flex;justify-content:space-between;margin-top:18px;border-top:1px solid #dee6f3;padding-top:13px}'+
    'span{display:block;color:#627395;font-size:15px}</style><article><small>取消已受理</small>'+
    '<b>门店订单 · 示例 042</b><section><div><span>首次受理时间</span>18:02</div>'+
    '<div><span>优惠券到期时间</span>18:00</div><div><span>库存</span>已释放</div>'+
    '<div><span>过期券</span>已关闭绑定</div></section></article>');
  const png = await fixture.screenshot({type:"png"});
  await fixture.close();
  return png.toString("base64");
}

async function login(origin,token) {
  const page = await browser.newPage({viewport:{width:1440,height:1050}, locale:"zh-CN"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",e=>proof.errors.push(e.message));
  await page.route("**/*",route=>{
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== origin) {
      proof.unexpectedOrigins.push(url.origin);
      return route.abort();
    }
    if (url.pathname === "/api/actions") proof.actions.push(req.postDataJSON().action);
    return route.continue();
  });
  const loggedIn = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.equal(loggedIn.status(),200);
  return page;
}

async function paste(field,text,png) {
  await field.click();
  await field.evaluate((target,{text,png})=>{
    const clipboardData = new DataTransfer();
    if (text) clipboardData.setData("text/plain",text);
    if (png) {
      const bytes = Uint8Array.from(atob(png),ch=>ch.charCodeAt(0));
      clipboardData.items.add(new File([bytes],"receipt.png",{type:"image/png"}));
    }
    target.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
  },{text,png});
}

async function save() {
  const response = writer.waitForResponse(r=>r.url().endsWith("/api/actions") &&
    r.request().postDataJSON().action === "save_document");
  await trigger(writer,"save").click();
  const res = await response, data = await res.json();
  assert.equal(res.status(),200,data.error);
  await writer.locator(".docs-version").filter({hasText:"v"+data.result.version+" · 已保存"}).waitFor();
  return data.result;
}

(async()=>{
  try {
    const [bytes] = await Promise.race([once(proc.stdout,"data"),once(proc,"exit").then(()=>{throw Error("服务启动失败");})]);
    const {origin,a,b,other}=JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    const owner = await login(origin,a);
    writer = await login(origin,b);
    const png = await screenshot();
    await writer.goto(origin+"/#documents/new");
    const select = writer.locator(".doc-owner");
    await select.selectOption("P-01");
    await writer.locator(".docs-title").fill("先留在甲");
    const field = writer.locator(".docs-text[contenteditable]").first();
    await field.fill("准备改为乙");
    const revoke = async project => {
      const response = await owner.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{
        action:"revoke_access_grant",payload:{project,kind:"member",subject:"viewer"}}});
      assert.equal(response.status(),200);
      await writer.waitForFunction(id => ![...document.querySelectorAll(".docs-project option")]
        .some(option=>option.value===id),project);
    };
    phase = "甲图撤销后切至乙，不能重做甲的图片";
    await paste(field,null,png);
    await imageButton(writer).waitFor();
    await caption(writer).press("Control+z");
    await writer.locator(".di-image").waitFor({state:"detached"});
    assert.ok(await select.isEnabled());
    await select.selectOption(other);
    assert.equal(await select.inputValue(),other);
    await field.press("Control+Shift+z");
    assert.equal(await writer.locator(".di-image").count(),0);
    proof.undoIsolated = true;
    await select.selectOption("P-01");
    phase = "甲项目已有草稿，撤销乙项目权限";
    await revoke(other);
    const options = await select.locator("option").evaluateAll(items=>items.map(o=>o.value));
    assert.ok(!options.includes(other),"已撤权的乙项目仍可选中");
    if(await select.count()) assert.equal(await select.inputValue(),"P-01");
    else assert.ok((await writer.locator(".doc-location").textContent()).includes("门店订单"));
    assert.equal(await writer.locator(".docs-title").inputValue(),"先留在甲");
    assert.equal(await field.textContent(),"准备改为乙");
    proof.revokedRemoved = true;
    phase = "甲项目粘贴和保存的实际目标一致";
    const upload = writer.waitForRequest(req=>req.url().endsWith("/api/actions") &&
      req.postDataJSON().action==="upload_document_image");
    await paste(field,null,png);
    const project=(await upload).postDataJSON().payload.project;
    assert.equal(project,"P-01");
    await imageButton(writer).waitFor();
    const first=await save();
    assert.equal(first.project,project);
    proof.uploadProject = project;
    proof.savedProject = first.project;
    phase = "撤销甲项目后正在预览的旧图清屏并拒绝再次取图";
    await imageButton(writer).click();
    await writer.locator("dialog.di-preview canvas").waitFor();
    await revoke(project);
    await writer.locator("dialog.di-preview").waitFor({state:"detached"});
    await writer.locator(".di-image").waitFor({state:"detached"});
    const image = first.blocks.find(block=>block.type==="image").image;
    const denied = await writer.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{
      action:"get_document_image",payload:{project,image}}});
    assert.ok([401,403,404].includes(denied.status()));
    proof.afterRevoke = denied.status();
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (error) {
    console.error(phase,error,proof.errors);
    if (writer) console.error(await writer.evaluate(()=>document.body.innerText.slice(-360)).catch(()=>null));
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    proc.kill();
  }
})();
