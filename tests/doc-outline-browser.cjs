// Browser acceptance for the native document outline. Temporary platform, no model or live data.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const seed = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    assert not p.models
    token = secrets.token_urlsafe(36)
    owner = Actor("产品 · 林岚", "store-demo", "owner", "product")
    server = build_server(p, 0, {token: owner})
    sections = [
        (1, "用户场景", "顾客在门店下单后，可能只想取消尚未制作的单品。店员需要保留已开始制作的商品，在确认退款前核对本次取消明细、退款金额和优惠券处理结果。"),
        (2, "可取消范围", "进入订单详情后，以商品行展示可取消数量。已出餐的商品保留原状态，取消按钮置灰并显示原因。同一款商品存在不同规格时，按实际下单的规格分别处理。"),
        (3, "数量与状态校验", "用户修改数量时，页面同步更新退款预览。确认时服务端重新读取订单状态与可取消数量。若门店已开始制作，刷新可用数量并保留其他商品的选择，提示店员再次确认。"),
        (2, "确认与反馈", "确认弹窗列出商品、数量和退款去向。提交成功后，订单详情保留取消记录，展示实际退回金额和状态。若支付渠道仍在处理中，页面提示稍后查看，避免重复提交。"),
        (1, "跨系统协作", "订单系统受理本次取消，记录商品数量与订单剩余金额。库存系统只释放被取消商品的占用量。营销系统根据剩余商品和优惠券状态判断是否需要解除绑定。"),
        (2, "订单与库存", "库存变更需要关联订单号、商品行和取消流水号。接收方按流水号幂等处理。消息延迟时，订单详情应显示处理中，待收到库存确认后再更新对应明细。"),
        (2, "营销权益", "仅当最后一件商品取消时判断优惠券是否可退回。部分取消后仍有有效商品的，保留优惠券与订单的关系，并在退款明细中说明折扣如何分摊。"),
        (3, "过期券处理", "按首次受理时间判断优惠券有效期。优惠券已过期时只解除绑定，不返券。若因网络中断再次收到相同请求，沿用首次处理结果，不重复发起返券。"),
        (1, "验收与追溯", "分别覆盖全部未制作、部分制作和全部出餐的订单。记录操作前后的商品明细、订单金额、库存流水及营销处理结果，核对各系统提交的回执是否对应同一笔取消。"),
        (2, "重复请求", "连续提交同一笔取消操作，验证退款只发生一次，库存只释放一次。重复请求需返回原取消流水和处理状态，便于门店客服向顾客说明处理进度。"),
        (2, "异常恢复", "模拟确认后客户端断线，重新进入详情时展示原流水及最新服务端状态。若退款失败，保留失败原因、处理时间和可重试入口，便于客服跟进。"),
    ]
    blocks = []
    for level, label, description in sections:
        blocks.extend([dict(type=f"heading{level}", text=label), dict(type="paragraph", text=description)])
    doc = p.apply(owner, "save_document", dict(project="P-01", expected_version=0, title="门店订单部分取消 v2", blocks=blocks))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", token=token, doc=doc["id"],
                          title=doc["title"], headings=[s[1] for s in sections], blockId=doc["block_ids"][4])), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const server = spawn("python3", ["-B","-c",seed], {env,stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true,errors:[],blocked:[],widths:[],jumps:[]};
let browser, page, phase = "临时文档";
const doc = key => page.locator("[data-doc="+key+"]");
const item = i => page.locator('.doc-outline [data-outline-index="'+i+'"]');

async function layout(name) {
  const overflow = await page.evaluate(()=>[...document.querySelectorAll("html,.docs,.docs-library,.doc-outline")]
    .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>[el.className,el.scrollWidth,el.clientWidth]));
  assert.deepEqual(overflow,[]);
  proof.widths.push(page.viewportSize().width);
  if (qa && name) await page.screenshot({path:path.join(qa,"outline-"+name+".png"),animations:"disabled"});
}
async function reached(i, narrow = false) {
  // Both the active outline item and the visible text must follow navigation.
  if (!narrow) {
    await item(i).and(page.locator('[aria-current="location"]')).waitFor();
    assert.equal(await page.locator('.doc-outline [aria-current="location"]').count(),1);
  } else {
    await page.locator(".docs-library").waitFor({state:"hidden"});
  }
  const selector = i<0 ? ".docs-title" : '.docs-block[data-index="'+i+'"] .docs-text';
  await page.waitForFunction(selector=>{
    const text=document.querySelector(selector).getBoundingClientRect();
    const head=document.querySelector(".docs-head").getBoundingClientRect();
    return text.top>=head.bottom-1 && text.bottom<=innerHeight;
  },selector);
  proof.jumps.push(i);
}
(async()=>{
  try {
    const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{
      throw Error("临时平台启动失败");
    })]);
    const {origin,token,doc:id,title,headings,blockId}=JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    if (qa) fs.mkdirSync(qa,{recursive:true});
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    page=await browser.newPage({locale:"zh-CN",viewport:{width:1440,height:960},reducedMotion:"reduce"});
    page.setDefaultTimeout(8000);
    page.on("pageerror",e=>proof.errors.push(e.message));
    let saves=0;
    await page.route("**/*",r=>{
      const url=new URL(r.request().url());
      const action=url.pathname==="/api/actions" && r.request().postDataJSON().action;
      if (url.origin!==origin || (action && !["get_document","sync_document","save_document"].includes(action))) {
        proof.blocked.push(action || url.origin);
        return r.abort();
      }
      if (action==="save_document") saves++;
      return r.continue();
    });
    const auth=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.equal(auth.status(),200);
    await page.goto(origin+"/#documents/"+id);
    await page.locator(".docs-title").waitFor();
    phase="打开文档后大纲高亮文档标题";
    await item(-1).and(page.locator('[aria-current="location"]')).waitFor();
    await page.locator(".dc-online .dc-peers").waitFor();
    if (qa) await page.screenshot({path:path.join(qa,"outline-title.png"),animations:"disabled"});
    phase="切换文档列表和本文大纲";
    await doc("pages-tab").click();
    await page.locator(".docs-list").waitFor();
    await doc("outline-tab").click();
    await item(0).waitFor();
    assert.ok(await page.locator(".docs-list").isHidden());
    proof.background=await page.locator('.doc-outline').evaluate(nav=>getComputedStyle(nav).backgroundColor);
    assert.equal(proof.background,'rgb(255, 255, 255)');
    const items=page.locator(".doc-outline [data-outline-index]");
    assert.deepEqual(await items.evaluateAll(links=>links.map(el=>[Number(el.dataset.outlineIndex),el.innerText.trim()])),
      [[-1,title],...headings.map((label,i)=>[i*2,label])]);
    phase="标题缩进及分支折叠";
    proof.indents=await items.evaluateAll(links=>links.slice(1,4).map(el=>{
      const range=document.createRange();
      range.selectNodeContents(el);
      return range.getBoundingClientRect().left;
    }));
    const [h1,h2,h3]=proof.indents;
    assert.ok(h1<h2 && h2<h3,JSON.stringify(proof.indents));
    const fold=page.locator('.doc-outline [data-outline-fold="0"]');
    assert.equal(await fold.getAttribute("aria-expanded"),"true");
    await fold.click();
    assert.equal(await fold.getAttribute("aria-expanded"),"false");
    for (const i of [2,4,6]) assert.ok(await item(i).isHidden());
    for (const i of [-1,0,8,10]) assert.ok(await item(i).isVisible());
    await fold.click();
    assert.equal(await fold.getAttribute("aria-expanded"),"true");
    await item(4).waitFor();
    phase="标题定位与滚轮高亮";
    await item(8).click();
    await reached(8);
    await layout("desktop");
    const offset=await page.evaluate(()=>{
      const y=i=>document.querySelector('.docs-block[data-index="'+i+'"]').getBoundingClientRect().top;
      return Math.ceil(y(10)-y(8))+2;
    });
    await page.mouse.move(960,620);
    await page.mouse.wheel(0,offset);
    await reached(10);
    await item(-1).click();
    await reached(-1);
    phase="收起与恢复文档侧栏";
    await doc("outline-close").click();
    await page.locator(".docs-library").waitFor({state:"hidden"});
    await doc("sidebar").click();
    await page.locator(".docs-library").waitFor();
    await doc("pages-tab").click();
    await page.locator(".docs-list").waitFor();
    assert.ok(await item(0).isHidden());
    for (const width of [390,320]) {
      phase=width+"px 侧栏与正文定位";
      await page.setViewportSize({width,height:844});
      await page.reload();
      await page.locator(".docs-title").waitFor();
      await page.locator(".docs-library").waitFor({state:"hidden"});
      await doc("sidebar").click();
      await doc("outline-tab").click();
      await item(4).waitFor();
      await layout(width===390?"mobile":null);
      await item(4).click();
      await reached(4,true);
    }
    phase="在当前文档下新建子文档";
    await page.setViewportSize({width:1440,height:960});
    await doc("more").click();
    await doc("child").click();
    await page.locator(".docs-version").filter({hasText:"草稿"}).waitFor();
    const childTitle="门店取消 · 营销权益验收";
    await page.locator(".docs-title").fill(childTitle);
    const body="核对最后一件商品取消时的优惠券有效期和解绑流水。";
    await page.locator(".docs-text[contenteditable]").first().fill(body);
    const [saved]=await Promise.all([
      page.waitForResponse(r=>r.url().endsWith("/api/actions") && r.request().postDataJSON().action==="save_document"),
      doc("save").click(),
    ]);
    const {result:child,error}=await saved.json();
    assert.equal(saved.status(),200,error);
    assert.deepEqual(saved.request().postDataJSON().payload.parent,{document:id,version:1,filing:0});
    assert.notEqual(child.id,id);
    assert.equal(child.parent,id);
    assert.equal(child.title,childTitle);
    assert.equal(child.blocks[0].text,body);
    assert.equal(child.project,"P-01");
    assert.equal(child.version,1);
    await page.waitForURL("**/#documents/"+child.id);
    phase="文档树收起与展开";
    await doc("pages-tab").click();
    const branch=page.locator('[data-fold-page="'+id+'"]');
    const childRow=page.locator('.docs-list [data-open="'+child.id+'"]');
    const parentRow=page.locator('.docs-list [data-open="'+id+'"]');
    await childRow.waitFor();
    assert.ok((await childRow.innerText()).includes(childTitle));
    assert.equal(await branch.getAttribute("aria-expanded"),"true");
    await branch.click();
    await childRow.waitFor({state:"hidden"});
    assert.ok(await parentRow.isVisible());
    assert.equal(await branch.getAttribute("aria-expanded"),"false");
    await branch.click();
    await childRow.waitFor();
    assert.equal(await branch.getAttribute("aria-expanded"),"true");
    phase="刷新子文档并沿面包屑返回上级";
    await page.reload();
    const back=page.locator('.doc-filing [data-open="'+id+'"]');
    await back.waitFor();
    assert.ok((await back.innerText()).includes(title));
    assert.equal(await page.locator(".docs-title").inputValue(),childTitle);
    await back.click();
    await page.waitForURL("**/#documents/"+id);
    assert.equal(await page.locator(".docs-title").inputValue(),title);
    await page.locator(".docs-version").filter({hasText:"v1 · 已保存"}).waitFor();
    proof.tree={parent:id,child:child.id,collapsed:true,returned:true};
    phase="复制数量与状态校验标题的段落链接";
    assert.match(blockId,/^[0-9a-f]{32}$/);
    await page.context().grantPermissions(["clipboard-read","clipboard-write"],{origin});
    const block=page.locator('.docs-block[data-index="4"]');
    await block.hover();
    await block.locator("[data-grip]").click();
    await page.locator("[data-block-op=link]").click();
    const prefix=origin+"/#documents/"+id+"/block/";
    const link=prefix+blockId;
    await page.waitForFunction(async expected=>(await navigator.clipboard.readText())===expected,link);
    await page.context().clearPermissions();
    phase="通过链接打开原文且定位到已保存的标题";
    await page.evaluate(()=>window.scrollTo({top:0,behavior:"instant"}));
    await page.goto(link);
    await page.waitForFunction(()=>{
      const text=document.querySelector('.doc-linked-block[data-index="4"] .docs-text');
      const head=document.querySelector(".docs-head");
      if (!text || !head || window.scrollY<=0) return false;
      const box=text.getBoundingClientRect();
      return box.top>=head.getBoundingClientRect().bottom-1 && box.bottom<=innerHeight;
    });
    assert.equal(await block.locator(".docs-text").innerText(),headings[2]);
    await page.locator(".docs-version").filter({hasText:"v1 · 已保存"}).waitFor();
    phase="失效段落链接明确提示已移除";
    await page.goto(prefix+"0".repeat(32));
    await page.locator(".docs-message").filter({hasText:"已移除"}).waitFor();
    assert.equal(await page.locator(".doc-linked-block").count(),0);
    assert.equal(await page.locator(".docs-title").inputValue(),title);
    await page.locator(".docs-version").filter({hasText:"v1 · 已保存"}).waitFor();
    assert.equal(saves,1,"仅新建子文档可写入版本");
    proof.links={located:true,missing:true};
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.blocked,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (err) {
    console.error(phase,err,proof);
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
