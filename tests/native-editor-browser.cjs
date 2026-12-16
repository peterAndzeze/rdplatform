// Browser acceptance with a temporary database. No model, external endpoint or live workspace.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const script = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as temp:
    platform = Platform(temp, tracked_repos={})
    assert not platform.models
    token = secrets.token_urlsafe(36)
    actor = Actor("产品 · 林岚", "store-demo", "owner", "product")
    server = build_server(platform, 0, {token: actor})
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", token=token)), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("AI_RD_")));
const server = spawn("python3", ["-B","-c",script], {env, stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true, requests:[], widths:[], errors:[], unexpectedOrigins:[]};
let browser, page, phase = "启动临时平台";

async function layout(width, name) {
  await page.setViewportSize({width,height:width < 600 ? 860 : 1080});
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  const overflow = await page.evaluate(() => {
    const offenders = [];
    for (const el of document.querySelectorAll("html, .docs, dialog[open]")) {
      if (el.scrollWidth > el.clientWidth + 1) offenders.push([el.tagName, el.scrollWidth, el.clientWidth]);
    }
    return offenders;
  });
  assert.deepEqual(overflow, [], phase + " " + width + "px " + JSON.stringify(overflow));
  proof.widths.push(width);
  if (qa && name) await page.screenshot({path:path.join(qa,name),animations:"disabled"});
}

async function saved(trigger) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/actions") && r.request().postDataJSON().action === "save_document"),
    trigger(),
  ]);
  const body = await response.json();
  assert.equal(response.status(), 200, body.error);
  await page.locator(".docs-version").filter({hasText:"v"+body.result.version+" · 已保存"}).waitFor();
  return body.result;
}

(async () => {
  try {
    const [bytes] = await Promise.race([once(server.stdout,"data"), once(server,"exit").then(() => {
      throw Error("临时服务启动失败");
    })]);
    const {origin,token} = JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    page = await browser.newPage({viewport:{width:1440,height:1080},locale:"zh-CN",acceptDownloads:true});
    page.setDefaultTimeout(10000);
    page.on("pageerror",e=>proof.errors.push(e.message));
    await page.route("**/*",route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin) {
        proof.unexpectedOrigins.push(url.origin);
        return route.abort();
      }
      if (url.pathname === "/api/actions") {
        const action = req.postDataJSON().action;
        proof.requests.push(action);
        if (!["get_document","sync_document","save_document"].includes(action)) return route.abort();
      }
      return route.continue();
    });
    const auth = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.equal(auth.status(),200);
    const doc = key => page.locator("[data-doc="+key+"]");
    const draw = key => page.locator("[data-draw="+key+"]");
    const field = page.locator(".docs-text[contenteditable]").first();
    const board = page.locator(".draw-dialog[open]");
    const node = board.locator("g[data-node='n1']");
    const preview = page.locator("[data-diagram]");
    const title = "门店订单部分取消 · 评审稿";
    const body = "最后一件取消时，以首次受理时间判断券有效期。有效券只返还一次，过期券关闭绑定。";
    const phrase = "首次受理时间";
    const task = "核对 AC-03 过期券关闭绑定，不重复返还。";
    const label = "受理按行取消";
    const caption = "订单取消与返券判断";
    phase = "空白文档和选区格式";
    await page.goto(origin+"/#documents/new");
    await page.locator(".docs-title").waitFor();
    assert.equal(await page.locator(".docs-dialog[open]").count(),0);
    phase = "空白页快捷入口、段落加号和斜杠画板";
    await layout(1440,"writing-blank.png");
    await field.click();
    await page.locator("[data-plus='0']").click();
    await page.locator(".doc-pop [data-insert=table]").click();
    assert.equal(await page.locator(".dt-cell").count(),9);
    await doc("undo").click();
    assert.equal(await page.locator(".dt-cell").count(),0);
    await field.pressSequentially("/hb");
    await page.locator(".rt-commands [data-command=drawing]").click();
    await board.waitFor();
    await draw("close").click();
    await board.waitFor({state:"hidden"});
    assert.equal(await field.textContent(),"");
    await page.locator(".docs-title").fill(title);
    await page.locator(".docs-title").press("Enter");
    assert.ok(await field.evaluate(el=>document.activeElement === el));
    proof.quickInsert = true;
    phase = "选区格式";
    await field.fill(body);
    await field.evaluate((element,text) => {
      element.focus();
      const at = element.textContent.indexOf(text);
      const range = document.createRange();
      range.setStart(element.firstChild,at);
      range.setEnd(element.firstChild,at + text.length);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    },phrase);
    await page.locator(".rt-styles [data-style=bold]").click();
    assert.equal(await field.locator("strong").textContent(),phrase);
    phase = "斜杠待办";
    const paper = await page.locator(".docs-paper").boundingBox();
    await page.mouse.click(paper.x+paper.width/2,paper.y+paper.height-30);
    assert.equal(await page.locator(".docs-block").count(),2);
    await page.mouse.click(paper.x+paper.width/2,paper.y+paper.height-30);
    assert.equal(await page.locator(".docs-block").count(),2);
    await page.keyboard.type("/");
    await page.locator(".rt-commands [data-command=todo]").click();
    await page.locator("[data-kind=todo] .docs-text").fill(task);
    assert.equal(await page.locator(".docs-check").isChecked(),false);
    phase = "画板模板与拖动";
    await field.click();
    await doc("drawing").click();
    await board.locator(".draw-template").selectOption("store");
    await board.locator(".draw-canvas svg").waitFor();
    const original = await node.getAttribute("transform");
    const box = await node.boundingBox();
    const cx = box.x + box.width/2, cy = box.y + box.height/2;
    await page.mouse.move(cx,cy);
    await page.mouse.down();
    await page.mouse.move(cx+12,cy-44,{steps:12});
    await page.mouse.up();
    const moved = await node.getAttribute("transform");
    assert.notEqual(moved,original);
    await draw("undo").click();
    assert.equal(await node.getAttribute("transform"),original);
    await draw("redo").click();
    assert.equal(await node.getAttribute("transform"),moved);
    await node.click();
    await board.locator(".draw-label").fill(label);
    await board.locator(".draw-label").press("Enter");
    await board.locator("[data-color=purple]").click();
    assert.equal(await node.locator("title").textContent(),label);
    await layout(1440,"native-drawing.png");
    await draw("apply").click();
    await board.waitFor({state:"detached"});
    await page.locator("textarea[aria-label=画板名称]").fill(caption);
    phase = "首次保存";
    const first = await saved(()=>doc("save").click());
    assert.equal(first.version,1);
    assert.equal(first.title,title);
    assert.equal(first.blocks.length,3);
    const paragraph = first.blocks.find(row=>row.type==="paragraph");
    assert.equal(paragraph.text,body);
    assert.deepEqual(paragraph.marks,[{kind:"bold",start:body.indexOf(phrase),end:body.indexOf(phrase)+phrase.length}]);
    assert.deepEqual(first.blocks.find(row=>row.type==="todo"),{type:"todo",text:task,checked:false});
    const graph = first.blocks.find(row=>row.type==="drawing");
    assert.equal(graph.text,caption);
    const changed = graph.drawing.nodes.find(row=>row.id==="n1");
    assert.equal(changed.label,label);
    assert.equal(changed.color,"purple");
    assert.equal(moved,"translate("+changed.x+" "+changed.y+")");
    proof.nodes = graph.drawing.nodes.length;
    proof.edges = graph.drawing.edges.length;
    assert.ok(proof.nodes >= 3 && proof.edges >= 2);
    phase = "刷新回读与预览";
    await page.reload();
    await page.locator(".docs-version").filter({hasText:"v1 · 已保存"}).waitFor();
    assert.equal(await page.locator(".docs-title").inputValue(),title);
    assert.equal(await field.locator("strong").textContent(),phrase);
    assert.equal(await preview.locator("[data-node=n1] title").textContent(),label);
    assert.equal(await preview.locator("[data-node=n1]").getAttribute("transform"),moved);
    assert.equal(await page.locator("[data-doc=feishu], a[href*='feishu.cn']").count(),0);
    assert.doesNotMatch(await page.locator(".docs").innerText(),/飞书/);
    await page.evaluate(()=>window.scrollTo(0,0));
    await layout(1440,"native-edit.png");
    await preview.click();
    assert.equal(await node.locator("title").textContent(),label);
    const [file] = await Promise.all([page.waitForEvent("download"),draw("download").click()]);
    assert.match(file.suggestedFilename(),/\.svg$/);
    const svg = fs.readFileSync(await file.path(),"utf8");
    assert.ok(svg.includes(label) && svg.includes(moved));
    await draw("close").click();
    phase = "待办自动保存与历史只读";
    assert.ok(await page.locator(".dc-auto").isChecked());
    const latest = await saved(()=>page.locator(".docs-check").check());
    assert.equal(latest.version,2);
    assert.equal(latest.blocks.find(b=>b.type==="todo").checked,true);
    assert.deepEqual(latest.blocks.find(b=>b.type==="drawing"),graph);
    assert.deepEqual(latest.blocks.find(b=>b.type==="paragraph"),paragraph);
    proof.versions = latest.history.length;
    phase = "自动保存后继续输入、分块粘贴和撤销";
    await doc("append").click();
    const tail = page.locator(".docs-text[contenteditable]").last();
    const third = await saved(()=>tail.pressSequentially("AC-03"));
    assert.equal(third.version,3);
    await page.locator(".docs-version").filter({hasText:"v3 · 已保存"}).waitFor();
    await page.keyboard.insertText(" 过期券");
    assert.equal(await tail.textContent(),"AC-03 过期券");
    await page.locator(".dc-auto").uncheck();
    await tail.press("Enter");
    await tail.evaluate(el => {
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain","## 核对依据\n- [ ] 首次受理\n- 库存");
      clipboardData.setData("text/html","<img src=invalid>");
      el.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
    });
    assert.deepEqual(await page.locator(".docs-block").evaluateAll(rows=>rows.slice(-3).map(r=>r.dataset.kind)),
      ["heading2","todo","bullet"]);
    await page.keyboard.press("Control+z");
    assert.equal(await tail.textContent(),"");
    await page.keyboard.press("Control+Shift+z");
    assert.equal(await tail.textContent(),"库存");
    const fourth = await saved(()=>doc("save").click());
    proof.versions = fourth.history.length;
    proof.pasteAndUndo = true;
    assert.equal(fourth.blocks.at(-3).type,"heading2");
    assert.equal(fourth.blocks.at(-2).checked,false);
    assert.equal(fourth.blocks.at(-1).type,"bullet");
    phase = "跨段连续选择与复制";
    await tail.click();
    await page.keyboard.press("Control+a");
    await page.keyboard.press("Control+a");
    const copied = await tail.evaluate(el => {
      const clipboardData = new DataTransfer();
      el.dispatchEvent(new ClipboardEvent("copy",{clipboardData,bubbles:true,cancelable:true}));
      return clipboardData.getData("text/plain");
    });
    assert.ok(copied.endsWith("AC-03 过期券\n核对依据\n首次受理\n库存"),JSON.stringify(copied));
    assert.equal(copied.includes(body),false);
    proof.crossBlockCopy = true;
    await page.keyboard.press("Escape");
    await layout(390);
    await page.goto(origin+"/#documents/"+first.id+"/v/1");
    await page.locator(".docs-version").filter({hasText:"只读"}).waitFor();
    assert.equal(await field.getAttribute("contenteditable"),"false");
    assert.equal(await page.locator(".docs-check").isChecked(),false);
    assert.ok(await page.locator(".docs-check").isDisabled());
    assert.equal(await doc("save").count(),0);
    await preview.click();
    await board.waitFor();
    assert.equal(await draw("apply").count(),0);
    assert.equal(await board.locator(".draw-label").count(),0);
    assert.equal(await node.locator("title").textContent(),label);
    await layout(390);
    await draw("close").click();
    await layout(320);
    assert.equal(proof.requests.filter(a=>a==="save_document").length,4);
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (err) {
    console.error(phase,err,proof.errors);
    if (page) console.error(await page.evaluate(()=>document.body.innerText.slice(-520)).catch(()=>null));
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
