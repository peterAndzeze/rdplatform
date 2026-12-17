// Run against a throwaway workspace. These identities are isolated test fixtures.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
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
    assert not p.models
    writer = Actor("产品 · 林岚", "store-demo", "owner", "author")
    reader = Actor("业务 · 周琪", "store-demo", "viewer", "reader")
    a, b = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    server = build_server(p, 0, {a:writer, b:reader})
    p.apply(writer, "set_access_grant", dict(project="P-01", kind="member", subject=reader.identity,
                                             repos=list(REPOS), environments={}))
    other = p.apply(writer, "create_project", dict(name="财务结算",mode="existing",repos="other"))["id"]
    def create(title,body,project="P-01"):
        return p.apply(writer, "save_document", dict(project=project, expected_version=0, title=title,
            blocks=[dict(type="paragraph",text=line) for line in body]))
    parent = create("门店订单",["订单支持按行取消，已出餐的商品不能取消。","确认后分别提交库存回退和金额退款。"])
    child = create("支付验收",["当订单包含多笔支付时，按流水逐笔核对。","拒付校验未通过时，保留原支付流水，退款前逐笔核对交易状态。"])
    sibling = create("门店操作手册",["操作前核对单据和门店。异常信息里的 <img> 标签以纯文本展示。"])
    hidden = create("财务项目",["拒付校验不可跨项目。"],other)
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", writer=a, reader=b,
        parent=parent["id"], child=child["id"], sibling=sibling["id"], hidden=hidden["id"], other=other,
        block=child["block_ids"][1])), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const server = spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true,identities:"simulated",errors:[],blocked:[],moves:[],views:[],widths:[]};
let browser, page, fixture, phase = "创建临时文档库";
const opener = id=>page.locator(`.docs-list [data-open="${id}"]`);
const manage = id=>page.locator(`[data-manage-page="${id}"]`);
const star = id=>page.locator(`[data-favorite-page="${id}"]`);
const view = key=>page.locator(`[data-library-view="${key}"]`).click();
const list = ()=>page.locator(".docs-list");

async function login(token,id) {
  page = await browser.newPage({locale:"zh-CN",viewport:{width:1440,height:930},reducedMotion:"reduce"});
  page.setDefaultTimeout(8000);
  const {origin} = fixture;
  page.on("pageerror",e=>proof.errors.push(e.message));
  await page.route("**/*",route=>{
    const request = route.request(), url = new URL(request.url());
    const action = url.pathname==="/api/actions" && request.postDataJSON().action;
    if (url.origin!==origin || (action && !["get_document","sync_document","move_document","favorite_document",
          "trash_document","get_document_library","restore_document","search_documents"].includes(action))) {
      proof.blocked.push(action || url.origin);
      return route.abort();
    }
    return route.continue();
  });
  const auth = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.equal(auth.status(),200);
  await page.goto(origin+"/#documents/"+id);
  await opener(id).and(page.locator("[aria-current=true]")).waitFor();
}

async function action(name,trigger) {
  const [response] = await Promise.all([
    page.waitForResponse(r=>r.url().endsWith("/api/actions") && r.request().postDataJSON().action===name),
    trigger(),
  ]);
  const {result,error} = await response.json();
  assert.equal(response.status(),200,error);
  return result;
}

async function layout(name) {
  const overflow = await page.evaluate(()=>[...document.querySelectorAll(
    "html,.docs,.docs-library,.doc-pages-side,.docs-group,.docs-list,.library-dialog[open]")]
    .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>[el.className,el.scrollWidth,el.clientWidth]));
  assert.deepEqual(overflow,[]);
  proof.widths.push(page.viewportSize().width);
  if (qa && name) await page.screenshot({path:path.join(qa,"library-"+name+".png"),animations:"disabled"});
}

async function expectRows(ids) {
  await page.waitForFunction(ids=>JSON.stringify([...document.querySelectorAll(".docs-list [data-open]")]
    .map(el=>el.dataset.open))===JSON.stringify(ids),ids);
}

async function drag(id,target,position) {
  const start = await opener(id).boundingBox();
  await page.mouse.move(start.x+start.width/2,start.y+start.height/2);
  await page.mouse.down();
  await page.mouse.move(start.x+start.width/2+18,start.y+start.height/2,{steps:6});
  const end = target ? page.locator(`[data-page-id="${target}"]`) : page.locator("[data-drop-root]");
  await end.waitFor();
  const box = await end.boundingBox();
  const y = position==="before" ? 4 : position==="after" ? box.height-4 : box.height/2;
  await page.mouse.move(box.x+box.width/2,box.y+y,{steps:10});
  // Fire dragover after the final dragenter, even on a nested element.
  await page.mouse.move(box.x+box.width/2+1,box.y+y);
  await end.and(page.locator(`[data-placement="${position}"]`)).waitFor();
  const result = await action("move_document",()=>page.mouse.up());
  proof.moves.push(position);
  return result.documents.find(d=>d.id===id);
}

(async()=>{
  try {
    const [bytes] = await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{
      throw Error("临时平台启动失败");
    })]);
    fixture = JSON.parse(String(bytes));
    const {origin,parent,child,sibling,hidden,block} = fixture;
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    if (qa) fs.mkdirSync(qa,{recursive:true});
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    // Project IDs sort before sibling positions. A generated P-00… comes before P-01.
    const tree = (...rows)=>expectRows(fixture.other.localeCompare("P-01")<0 ? [hidden,...rows] : [...rows,hidden]);
    await login(fixture.writer,parent);
    phase = "拖到同级前后、子级和项目顶层";
    await tree(parent,child,sibling);
    assert.equal((await drag(sibling,parent,"before")).position,0);
    await tree(sibling,parent,child);
    assert.equal((await drag(sibling,child,"after")).position,2);
    await tree(parent,child,sibling);
    assert.equal((await drag(child,parent,"inside")).parent,parent);
    await page.locator(`.depth-1 [data-open="${child}"]`).waitFor();
    assert.equal((await drag(child,null,"root")).parent,null);
    await tree(parent,sibling,child);
    phase = "键盘移动与目录持久化";
    await manage(child).press("Enter");
    await page.locator("[data-move-target]").selectOption(parent);
    await page.locator("[data-library-move]").press("Enter");
    await page.locator(`.depth-1 [data-open="${child}"]`).waitFor();
    await page.reload();
    await opener(parent).waitFor();
    await manage(parent).click();
    const options = await page.locator("[data-move-target] option").evaluateAll(opts=>opts.map(o=>o.value));
    assert.deepEqual(options,["",sibling],"不可移入自身、子孙页或其他项目");
    await page.keyboard.press("Escape");
    phase = "个人收藏与最近访问";
    await action("favorite_document",()=>star(child).click());
    await star(child).and(page.locator("[aria-pressed=true]")).waitFor();
    await layout("tree");
    await view("favorites");
    await expectRows([child]);
    await opener(child).click();
    await page.waitForURL("**/#documents/"+child);
    await view("recent");
    await expectRows([child,parent]);
    proof.views.push("favorites","recent");
    phase = "全文搜索、项目范围与命中块跳转";
    const search = page.locator(".docs-search");
    await search.fill("<img>");
    await expectRows([sibling]);
    assert.equal(await list().locator("img").count(),0);
    assert.match(await list().innerText(),/<img>/);
    await search.fill("拒付校验");
    await list().locator("mark").first().waitFor();
    assert.equal(await list().locator("[data-open]").count(),2);
    await page.locator(".docs-project").selectOption("P-01");
    await expectRows([child]);
    await layout("search");
    await opener(child).click();
    await page.waitForURL(`**/#documents/${child}/block/${block}`);
    await page.locator('.doc-linked-block[data-index="1"]').waitFor();
    proof.blockLink = true;
    phase = "删除打开文档的父页、取消确认，恢复完整子树";
    await view("tree");
    await manage(parent).click();
    await page.locator("[data-library-trash]").click();
    assert.match(await page.locator(".library-dialog").innerText(),/1 篇子文档/);
    await page.locator("[data-library-cancel]").click();
    await opener(child).waitFor();
    await manage(parent).click();
    await page.locator("[data-library-trash]").click();
    await action("trash_document",()=>page.locator("[data-confirm-trash]").click());
    await expectRows([sibling]);
    assert.ok(await page.locator(".docs-title").isHidden());
    await view("trash");
    const restore = page.locator(`[data-restore-page="${parent}"]`);
    await restore.waitFor();
    assert.equal(await list().locator("[data-restore-page]").count(),1);
    assert.match(await list().innerText(),/1 篇子文档/);
    await layout("trash");
    await action("restore_document",()=>restore.click());
    await restore.waitFor({state:"hidden"});
    await view("tree");
    await expectRows([parent,child,sibling]);
    await opener(child).click();
    await page.locator(`.doc-filing [data-open="${parent}"]`).waitFor();
    await star(child).and(page.locator("[aria-pressed=true]")).waitFor();
    proof.views.push("trash","restored");
    phase = "父页移入回收站时保护未保存的子页";
    await page.locator(".dc-auto").uncheck();
    await page.locator(".docs-title").fill("支付验收 · 未保存的细节");
    await manage(parent).click();
    await page.locator("[data-library-trash]").click();
    await page.locator("[data-confirm-trash]").click();
    await page.locator("#notification").filter({hasText:"请先保存"}).waitFor();
    assert.equal(await page.locator(".docs-title").inputValue(),"支付验收 · 未保存的细节");
    await expectRows([parent,child,sibling]);
    proof.draftProtected = true;
    page.once("dialog",dialog=>dialog.accept());
    await action("get_document",()=>opener(child).click());
    await page.waitForFunction(()=>document.querySelector(".docs-title").value==="支付验收");
    phase = "窄屏操作与移动菜单";
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:844});
      await page.reload();
      await page.locator("[data-doc=sidebar]").click();
      await opener(child).waitFor();
      await layout("mobile-"+width);
      await manage(child).click();
      await page.locator("[data-move-target]").selectOption(sibling);
      await page.locator("[data-move-position]").selectOption("before");
      await layout("menu-"+width);
      if (width===390) await page.locator("[data-library-cancel]").click();
      else {
        const result = await action("move_document",()=>page.locator("[data-library-move]").click());
        const moved = result.documents.find(d=>d.id===child);
        assert.equal(moved.position,1);
        assert.equal(moved.parent,null);
        proof.moves.push("mobile-before");
      }
    }
    phase = "只读访问与个人收藏隔离";
    await page.close();
    await login(fixture.reader,parent);
    assert.equal(await page.locator("[data-manage-page],[draggable=true][data-open]").count(),0);
    await view("favorites");
    assert.ok(await opener(child).isHidden());
    await view("recent");
    await expectRows([parent]);
    await view("tree");
    await action("favorite_document",()=>star(parent).click());
    await view("favorites");
    await expectRows([parent]);
    await page.locator(".docs-search").fill("拒付校验");
    await expectRows([child]);
    assert.ok(await opener(hidden).isHidden());
    proof.scope = true;
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.blocked,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (error) {
    console.error(phase,error,proof);
    if (qa && page && !page.isClosed()) await page.screenshot({path:path.join(qa,"failure.png")});
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
