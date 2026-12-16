// Isolated document acceptance with spreadsheet text and a locally rendered screenshot.
const {chromium} = require("playwright");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const assert = require("node:assert/strict");
const path = require("node:path");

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
    viewer = Actor("观察者 · 明远", "store-demo", "viewer", "viewer")
    a, b = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    server = build_server(p, 0, {a: author, b: viewer})
    p.apply(author, "set_access_grant", dict(project="P-01", kind="member", subject=viewer.identity,
                                            repos=list(REPOS), environments={}))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", a=a, b=b)), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([name])=>!name.startsWith("AI_RD_")));
const proc = spawn("python3",["-B","-c",script],{env,stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true, identities:"simulated", actions:[], widths:[], errors:[], unexpectedOrigins:[]};
const cell = (page,row,col)=>page.locator('.dt-cell[data-row="'+row+'"][data-col="'+col+'"]');
const caption = page=>page.locator(".di-image .docs-text");
const diagram = page=>page.locator(".di-open:enabled");
const trigger = (page,action)=>page.locator("[data-doc="+action+"]");
let browser, writer, reader, phase="启动临时项目";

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

async function layout(page,width,name) {
  await page.setViewportSize({width,height:width<600 ? 900 : 1050});
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
  assert.ok(await page.evaluate(()=>[...document.querySelectorAll("html,.docs,.docs-paper")].every(
    el=>el.scrollWidth <= el.clientWidth + 1)),width+"px 布局溢出");
  proof.widths.push(width);
  if (name && qa) await page.screenshot({path:path.join(qa,name),animations:"disabled"});
}

async function check(page,label,readonly) {
  await diagram(page).waitFor();
  assert.equal(await cell(page,3,2).inputValue(),"仅关闭绑定");
  assert.equal(await caption(page).inputValue(),label);
  assert.equal(await cell(page,1,1).isEditable(),!readonly);
  assert.equal(await caption(page).isEditable(),!readonly);
  assert.equal(await page.locator(".di-frame").evaluate(el=>el.style.width),"75%");
  assert.equal(await page.locator(".di-open canvas").evaluate(el=>el.width),1700);
  if (readonly) {
    assert.equal(await page.locator("[data-table-action],[data-image-width],[data-doc=save]").count(),0);
    await diagram(page).click();
    await page.locator("dialog.di-preview canvas").waitFor();
    await page.keyboard.press("Escape");
    await page.locator("dialog.di-preview").waitFor({state:"detached"});
  }
}

(async()=>{
  try {
    const [bytes] = await Promise.race([once(proc.stdout,"data"),once(proc,"exit").then(()=>{throw Error("服务启动失败");})]);
    const {origin,a,b}=JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    writer = await login(origin,a);
    reader = await login(origin,b);
    const png = await screenshot();
    phase = "空白文档粘贴表格";
    await writer.goto(origin+"/#documents/new");
    await writer.locator(".docs-title").fill("门店订单部分取消 · 验收说明");
    const field = writer.locator(".docs-text[contenteditable]").last();
    await paste(field,"编号\t验收场景\t预期结果\r\nAC-01\t部分取消\t保留券绑定\r\nAC-02\t有效券\t返还一次\r\nAC-03\t过期券\t待核对\r\n");
    await cell(writer,3,1).click();
    await writer.keyboard.press("Tab");
    assert.ok(await cell(writer,3,2).evaluate(el=>el === document.activeElement));
    await cell(writer,3,2).fill("仅关闭绑定");
    phase = "粘贴本机截图并调整宽度";
    await trigger(writer,"append").click();
    await paste(field,null,png);
    await diagram(writer).waitFor();
    await writer.locator(".di-image").hover();
    await writer.locator('[data-image-width="75"]').click();
    const label = "AC-03 · 过期券处理示例";
    await caption(writer).fill(label);
    phase = "保存版本并刷新";
    const first = await save();
    const image = first.blocks.find(item=>item.type === "image");
    assert.equal(image.width,75);
    assert.equal(image.text,label);
    assert.equal(first.blocks.find(row=>row.type === "table").rows.length,4);
    assert.equal(first.version,1);
    assert.ok(!JSON.stringify(first).includes(png.slice(0,40)));
    await writer.reload();
    await check(writer,label,false);
    await writer.evaluate(()=>window.scrollTo(0,0));
    await layout(writer,1440,"media-edit.png");
    phase = "第二账号只读检查";
    await reader.goto(origin+"/#documents/"+first.id);
    await check(reader,label,true);
    await reader.evaluate(()=>window.scrollTo(0,0));
    await layout(reader,390,"media-mobile.png");
    await layout(reader,320);
    phase = "更新图注并回看旧版";
    const next = label + "（已复核）";
    await caption(writer).fill(next);
    const second = await save();
    assert.equal(second.version,2);
    assert.equal(second.blocks.find(item=>item.type === "image").image,image.image);
    await reader.locator(".docs-version").filter({hasText:"v2 · 只读"}).waitFor();
    assert.equal(await caption(reader).inputValue(),next);
    await writer.goto(origin+"/#documents/"+first.id+"/v/1");
    await writer.locator(".docs-version").filter({hasText:"v1 · 只读"}).waitFor();
    await check(writer,label,true);
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    assert.equal(proof.actions.filter(action=>action==="upload_document_image").length,1);
    console.log(JSON.stringify({...proof,rows:4,cols:3,imageWidth:75,versions:2,readonly:true,history:true,passed:true}));
  } catch (error) {
    console.error(phase,error,proof.errors);
    if (writer) console.error(await writer.evaluate(()=>document.body.innerText.slice(-360)).catch(()=>null));
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    proc.kill();
  }
})();
