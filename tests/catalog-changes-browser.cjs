// Run from the checkout with Playwright, Python 3.11+ and optionally RD_QA_DIR.
// Two independent browser sessions in a disposable local workspace. Viewports are emulated.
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
    app = Platform(tmp, tracked_repos={})
    owner = Actor("业务负责人", "store-demo", "owner", "owner")
    editor = Actor("产品经理", "store-demo", "editor", "editor")
    a, b = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    server = build_server(app, 0, {a:owner, b:editor})
    assert server.server_address[0] == "127.0.0.1" and not app.models
    def act(action, **payload):
        return app.apply(owner, action, payload)
    def proof():
        return act("get_document_catalog")["proof"]
    act("set_access_grant", project="P-01", kind="member", subject=editor.identity, repos=list(REPOS))
    domain = act("create_document_domain", name="门店交易", proof=proof())["domains"][0]["id"]
    def system(name, repo):
        view = act("create_document_system", name=name, domain=domain, project="P-01", repos=[repo], proof=proof())
        return next(row["id"] for row in view["systems"] if row["name"] == name)
    orders = system("订单履约", "store-order")
    target = system("交易中心", "stock-service")
    promo = system("营销权益", "promotion-service")
    def write(title, primary, related):
        return act("save_document", title=title, expected_version=0, project="P-01",
                   blocks=[dict(type="paragraph", text="核对门店订单行的可退金额。")],
                   catalog=dict(domain=domain, system=primary, related=related, type="requirement", proof=proof()))["id"]
    first = write("门店订单部分取消 v2", orders, [target])
    second = write("退款时的营销权益处理", promo, [orders, target])
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", owner=a, editor=b,
                          orders=orders, target=target, promo=promo, first=first, second=second)), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const server = spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true,identities:"simulated",emulated:true,errors:[],views:[],commits:[]};
const renamed = "订单履约与售后处理";
const edited = "退款时的营销权益处理 · 过期券不退回";
const dialog = p=>p.locator(".catalog-dialog");
const button = (p,action)=>p.locator('[data-doc="'+action+'"]');
const form = name=>dialog(owner).locator('[data-catalog-form="'+name+'"]');
const field = name=>form("change").locator('[name="'+name+'"]');
const submit = name=>form(name).locator("button[type=submit]").click();
let fixture, browser, owner, phase="临时目录";

async function login(token,id) {
  const {origin} = fixture;
  const page = await browser.newPage({locale:"zh-CN",viewport:{width:1440,height:940},reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",error=>proof.errors.push(error.message));
  await page.route("**/*",route=>{
    if (new URL(route.request().url()).origin===origin) return route.continue();
    proof.errors.push("unexpected external request");
    return route.abort();
  });
  const auth = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.ok(auth.ok());
  await page.goto(origin+"/#documents/"+id);
  await page.locator('.doc-stream[data-state="online"]').waitFor();
  await page.locator(".doc-filing").filter({hasText:"订单履约"}).waitFor();
  return page;
}

async function action(page,name,trigger,expected=200) {
  const [response] = await Promise.all([
    page.waitForResponse(r=>r.url().endsWith("/api/actions") && r.request().postDataJSON().action===name),
    trigger()
  ]);
  const {result,error} = await response.json();
  assert.equal(response.status(),expected,error);
  return result;
}

async function layout(mode) {
  for (const [width,height] of [[320,568],[390,844],[1440,940]]) {
    await owner.setViewportSize({width,height});
    const overflow = await dialog(owner).evaluate(async box=>{
      await document.fonts.ready;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      return [document.documentElement,box,...box.querySelectorAll("form,.cat-head,.cat-head button,.cat-fields,.cat-impact,footer")]
        .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>[el.className,el.scrollWidth,el.clientWidth]);
    });
    assert.deepEqual(overflow,[],mode+" at "+width+"px");
    if (mode==="merge") {
      const warning=await dialog(owner).locator(".cat-warning").boundingBox();
      assert.ok(warning && warning.y>=0 && warning.y+warning.height<=height,"合并提醒首屏可见");
    }
    proof.views.push({mode,width,height});
    if (qa) await owner.screenshot({path:path.join(qa,mode+"-"+width+".png")});
  }
}

async function prepare(kind) {
  await dialog(owner).locator("[data-catalog-manage]").click();
  await field("system").selectOption(fixture.orders);
  await field("kind").selectOption(kind);
  if (kind==="rename") await field("name").fill(renamed);
  else await field("target").selectOption(fixture.target);
}

async function preview(kind) {
  const result=await action(owner,"preview_document_system_change",()=>submit("change"));
  const impact=form("confirm").locator(".cat-impact");
  await impact.first().waitFor();
  assert.equal(result.kind,kind);
  assert.equal(result.system,fixture.orders);
  assert.deepEqual(result.documents.map(d=>d.id).sort(),[fixture.first,fixture.second].sort());
  const text=(await impact.allTextContents()).join(" ");
  for (const row of result.documents) {
    assert.ok(text.includes(row.title),row.title);
    const line=impact.locator("li").filter({hasText:row.title});
    for (const [i,names] of [row.before,row.after].entries()) {
      const description=await line.locator("p").nth(i).textContent();
      for (const name of names) assert.ok(description.includes(name),description);
    }
  }
  return result;
}

async function confirm(kind,id,label) {
  const view=await action(owner,"apply_document_system_change",()=>submit("confirm"));
  const filter=dialog(owner).locator('[data-catalog-filter-system="'+id+'"][aria-pressed="true"]');
  await filter.waitFor();
  assert.ok((await filter.innerText()).includes(label));
  for (const key of [fixture.first,fixture.second])
    await dialog(owner).locator('[data-catalog-open="'+key+'"]').waitFor();
  proof.commits.push(kind);
  return view;
}

async function history(page,labels) {
  await button(page,"more").click();
  await button(page,"history").click();
  const log=page.locator(".docs-dialog[open] .doc-filing-log");
  await log.locator("summary").click();
  const rows=await log.locator("p").allTextContents();
  assert.equal(rows.length,3);
  rows.forEach((row,i)=>{
    assert.ok(row.includes("归类 #"+(3-i)),row);
    assert.ok(row.includes(labels[i]),row);
  });
  assert.ok(!rows[0].includes("订单履约") && !rows[2].includes(renamed));
  await button(page,"close").click();
}

(async()=>{
  try {
    const [bytes] = await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{
      throw Error("临时平台启动失败");
    })]);
    fixture=JSON.parse(String(bytes));
    const {first,second,orders,target,promo}=fixture;
    if (qa) fs.mkdirSync(qa,{recursive:true});
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    owner=await login(fixture.owner,first);
    const peer=await login(fixture.editor,second);
    phase="编辑只能查看目录";
    await button(peer,"domain").click();
    await dialog(peer).locator("[data-catalog-close]").waitFor();
    assert.equal(await dialog(peer).locator("[data-catalog-manage]").count(),0);
    await dialog(peer).locator("[data-catalog-close]").click();

    phase="改名预览后返回";
    await button(owner,"domain").click();
    await dialog(owner).locator("[data-catalog-manage]").waitFor();
    await layout("directory");
    await prepare("rename");
    await layout("change");
    const initial=await preview("rename");
    assert.ok(initial.documents.every(d=>d.version===1 && d.revision===1));
    await form("confirm").locator("[data-catalog-back]").click();
    assert.equal(await field("name").inputValue(),renamed);
    assert.equal(await field("system").inputValue(),orders);
    assert.ok(!(await owner.locator(".doc-filing").textContent()).includes(renamed));
    await preview("rename");

    phase="并发保存使旧预览失效";
    await peer.locator(".docs-title").fill(edited);
    const saved=await action(peer,"save_document",()=>button(peer,"save").click());
    assert.equal(saved.version,2);
    await action(owner,"apply_document_system_change",()=>submit("confirm"),409);
    await dialog(owner).waitFor({state:"hidden"});
    const afterConflict=await action(owner,"get_document_catalog",()=>button(owner,"domain").click());
    assert.equal(afterConflict.systems.find(s=>s.id===orders).name,"订单履约");
    assert.ok(afterConflict.documents.every(d=>d.catalog.revision===1));
    proof.conflict=409;

    phase="按新版本改名";
    await prepare("rename");
    const revised=await preview("rename");
    assert.notEqual(initial.preview,revised.preview);
    assert.equal(revised.documents.find(d=>d.id===second).title,edited);
    const renamedView=await confirm("rename",orders,renamed);
    assert.equal(renamedView.documents.find(d=>d.id===first).catalog.system_name,renamed);
    await peer.locator(".doc-filing").filter({hasText:renamed}).waitFor();

    phase="合并关联去重";
    await prepare("merge");
    const merge=await preview("merge");
    assert.deepEqual(merge.documents.find(d=>d.id===first).after,["交易中心"]);
    assert.deepEqual(merge.documents.find(d=>d.id===second).after,["营销权益","交易中心"]);
    await layout("merge");
    const view=await confirm("merge",target,"交易中心");
    assert.ok(!view.systems.some(s=>s.id===orders));
    assert.deepEqual(view.systems.find(s=>s.id===target).repos.slice().sort(),["stock-service","store-order"]);
    for (const [id,version,system,related] of [[first,1,target,[]],[second,2,promo,[target]]]) {
      const row=view.documents.find(d=>d.id===id);
      assert.equal(row.version,version);
      assert.equal(row.catalog.revision,3);
      assert.equal(row.catalog.system,system);
      assert.deepEqual(row.catalog.related,related);
    }
    await dialog(owner).locator("[data-catalog-close]").click();
    phase="两端在线刷新和历史名称";
    for (const page of [owner,peer]) {
      await page.locator(".doc-filing").filter({hasText:"交易中心",hasNotText:"订单履约"}).waitFor();
      assert.equal((await page.locator(".doc-filing").textContent()).split("交易中心").length,2);
      assert.equal(await page.locator(".docs-text").first().textContent(),"核对门店订单行的可退金额。");
    }
    assert.equal(await peer.locator(".docs-title").inputValue(),edited);
    await history(owner,["交易中心",renamed,"订单履约"]);
    await history(peer,["交易中心",renamed,"订单履约"]);
    proof.history=[3,2,1];
    assert.deepEqual(proof.errors,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch(error) {
    console.error(phase,error,proof);
    if (qa && owner && !owner.isClosed()) await owner.screenshot({path:path.join(qa,"failure.png")});
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
