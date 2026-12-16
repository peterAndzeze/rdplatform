// Disposable loopback service, simulated identities, no model or external delivery.
const {chromium}=require("playwright");
const {once}=require("node:events");
const {spawn}=require("node:child_process");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const qa=process.env.RD_QA_DIR;
const seed=`
import json, tempfile, signal, secrets
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server
def stop(*args):
    raise SystemExit
signal.signal(signal.SIGTERM,stop)
with tempfile.TemporaryDirectory() as tmp:
    p=Platform(tmp,tracked_repos={})
    assert not p.models
    product=Actor("林岚","store-demo","owner","product")
    dev=Actor("方远","store-demo","editor","developer")
    restricted=Actor("陈晨","store-demo","editor","limited")
    a,b,c=[secrets.token_urlsafe(36) for _ in range(3)]
    server=build_server(p,0,{a:product,b:dev,c:restricted})
    for subject,repos in [(dev,list(REPOS)),(restricted,list(REPOS)[:1])]:
        p.apply(product,"set_access_grant",dict(project="P-01",kind="member",subject=subject.identity,repos=repos))
    def save(title,blocks):
        return p.apply(product,"save_document",dict(project="P-01",expected_version=0,title=title,blocks=blocks))
    prefix,quote="🧋 取消最后一件商品时，","过期券"
    paragraph=prefix+quote+"只解除绑定，不返还至顾客账户。"
    start=len(prefix.encode("utf-16-le"))//2
    doc=save("门店订单部分取消",[
        dict(type="heading1",text="适用范围"),
        dict(type="paragraph",text="顾客在门店下单后，可以取消尚未开始制作的商品。已出餐的商品将保留原状态。"),
        dict(type="heading1",text="优惠券处理"),
        dict(type="paragraph",text=paragraph,marks=[dict(kind="bold",start=start,end=start+2)]),
        dict(type="paragraph",text="若订单中仍有有效商品，保留优惠券与订单的关系，并在退款明细中展示折扣分摊。"),
        dict(type="heading1",text="异常恢复"),
        dict(type="paragraph",text="收到重复请求时沿用首次受理结果，避免重复退款或返券。")])
    other=save("门店库存核对",[dict(type="paragraph",text="本周盘点记录。")])
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}",a=a,b=b,doc=doc["id"],
        other=other["id"],prefix=prefix,quote=quote,paragraph=paragraph)),flush=True)
    server.serve_forever()
`;
const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
const server=spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const proof={isolated:true,identities:"simulated",models:false,errors:[],external:[],steps:[],screens:[]};
let browser,A,B,phase="启动";
const field=page=>page.locator('.docs-block[data-index="3"] .docs-text');
const compose=page=>page.locator(".dc-compose");
const post=page=>page.locator("[data-dc=post]").click();
const highlight=(page,name="doc-comment")=>page.evaluate(name=>
  Array.from(CSS.highlights.get(name)||[],range=>range.toString()),name);
const desktop={width:1480,height:930},mobile={width:390,height:844};
async function shot(page,name) {
  const overflow=await page.evaluate(()=>[...document.querySelectorAll("html,.docs,.dc-rail,.dm-inbox[open]")]
    .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>[el.className,el.scrollWidth,el.clientWidth]));
  assert.deepEqual(overflow,[]);
  if (qa) await page.screenshot({path:path.join(qa,"mentions-"+name+".png"),animations:"disabled"});
  proof.screens.push([name,page.viewportSize().width]);
}
async function call(page,action,run) {
  const [response]=await Promise.all([page.waitForResponse(r=>r.url().endsWith("/api/actions") &&
    r.request().postDataJSON().action===action),run()]);
  const body=await response.json();
  assert.equal(response.status(),200,action+" "+body.error);
  proof.steps.push(action);
  return body.result;
}
(async()=>{
  try {
    const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("启动失败");})]);
    const {origin,a,b,doc,other,prefix,quote,paragraph}=JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    if (qa) fs.mkdirSync(qa,{recursive:true});
    browser=await chromium.launch({headless:true,executablePath:env.BROWSER_EXECUTABLE,env});
    async function login(token,id) {
      const page=await browser.newPage({viewport:desktop,reducedMotion:"reduce",locale:"zh-CN"});
      page.setDefaultTimeout(10000);
      page.on("pageerror",e=>proof.errors.push(e.message));
      await page.route("**/*",route=>{
        const target=new URL(route.request().url());
        if (target.origin===origin) return route.continue();
        proof.external.push(target.origin);
        return route.abort();
      });
      const response=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
      assert.equal(response.status(),200);
      await page.goto(origin+"/#documents/"+id);
      await page.locator(".docs-title").waitFor();
      return page;
    }
    const request=async(page,action,payload,expected=200)=>{
      const response=await page.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action,payload}});
      assert.equal(response.status(),expected,action);
      return (await response.json()).result;
    };
    [A,B]=await Promise.all([login(a,doc),login(b,other)]);
    phase="原生选区跨粗体与普通文本";
    await field(A).focus();
    await A.keyboard.press("Home");
    for (const char of prefix) await A.keyboard.press("ArrowRight");
    for (const char of quote) await A.keyboard.press("Shift+ArrowRight");
    assert.equal(await A.evaluate(()=>getSelection().toString()),quote);
    await A.locator("[data-comment-selection]").click();
    assert.equal(await A.locator(".dm-selection .dc-quote").textContent(),quote);
    phase="输入 @ 和成员筛选";
    const members=await call(A,"document_mention_members",()=>compose(A).fill("@"));
    assert.deepEqual(members.members,[{id:"developer",name:"方远"}]);
    await A.locator(".dm-member").waitFor();
    await shot(A,"picker");
    await A.locator(".dm-member").click();
    await A.keyboard.insertText("请确认优惠券有效期是按哪个时间点判断的？");
    assert.equal(await A.locator(".dm-recipients .dm-mention").count(),1);
    const first=await call(A,"add_document_comment",()=>post(A));
    const [thread]=first.comments;
    assert.deepEqual(thread.selection,{start:prefix.length,end:prefix.length+quote.length,quote});
    assert.deepEqual(thread.mentions,members.members);
    assert.equal(first.blocks[3].text,paragraph);
    await A.locator(".dc-thread .dm-mention").waitFor();
    assert.deepEqual(await highlight(A),[quote]);
    await shot(A,"desktop");
    phase="跨文档提醒与本人已读";
    await B.locator(".dm-bell span").filter({hasText:"1"}).waitFor();
    const inbox=await call(B,"document_notifications",()=>B.locator(".dm-bell").click());
    assert.equal(inbox.notifications[0].thread,thread.id);
    const notification=inbox.notifications[0].id;
    await request(A,"read_document_notification",{notification},404);
    await B.locator(".dm-notification.is-unread").waitFor();
    await shot(B,"inbox");
    const visited=await call(B,"read_document_notification",()=>B.locator(".dm-notification").click());
    assert.equal(visited.document_unread,0);
    await B.waitForURL("**/#documents/"+doc);
    await B.locator('.dc-thread.dm-current[data-thread="'+thread.id+'"]').waitFor();
    assert.deepEqual(await highlight(B,"doc-comment-active"),[quote]);
    await B.locator(".dm-bell").click();
    await B.locator(".dm-notification:not(.is-unread)").waitFor();
    await B.keyboard.press("Escape");
    phase="回复中点击 @ 与键盘选人";
    await B.locator("[data-dc=reply]").click();
    await B.locator("[data-dm=mention]").click();
    await B.locator(".dm-member").filter({hasText:"林岚"}).waitFor();
    await B.keyboard.press("Enter");
    await B.keyboard.insertText("建议按订单首次受理时间判断，重复请求沿用原结果。");
    const reply=await call(B,"reply_document_comment",()=>post(B));
    assert.deepEqual(reply.comments[0].replies[0].mentions,[{id:"product",name:"林岚"}]);
    await A.locator(".dc-reply .dm-mention").waitFor();
    await A.locator(".dm-bell span").waitFor();
    phase="手机宽度下从提醒定位到原文";
    await A.setViewportSize(mobile);
    await A.locator("[data-dc=close]").click();
    await A.locator("[data-doc=sidebar]").click();
    await A.locator(".dm-bell").click();
    await A.locator(".dm-notification.is-unread").waitFor();
    await shot(A,"mobile-inbox");
    await call(A,"read_document_notification",()=>A.locator(".dm-notification").click());
    await A.locator(".dm-current .dc-reply").waitFor();
    await shot(A,"mobile-thread");
    await A.locator("[data-dm=locate]").click();
    await A.locator(".dc-rail").waitFor({state:"hidden"});
    assert.deepEqual(await highlight(A,"doc-comment-active"),[quote]);
    await shot(A,"mobile-quote");
    phase="直接点击原文高亮回到评论";
    const point=await A.evaluate(()=>{
      const [range]=CSS.highlights.get("doc-comment-active");
      const rect=range.getClientRects()[0];
      return [rect.left+rect.width/2,rect.top+rect.height/2];
    });
    await A.mouse.click(...point);
    await A.locator(".dc-thread.dm-current").waitFor();
    await A.locator("[data-dc=close]").click();
    phase="正文改动后唯一引用重定位";
    await A.setViewportSize(desktop);
    const prefix2="补充说明。";
    const relocated=await call(B,"save_document",()=>field(B).fill(prefix2+paragraph));
    assert.equal(relocated.comments[0].anchor,"relocated");
    assert.equal(relocated.comments[0].selection.start,prefix.length+prefix2.length);
    await A.locator("[data-doc=comments]").click();
    await A.locator(".dm-quote").filter({hasText:"已重新定位"}).waitFor();
    assert.deepEqual(await highlight(A,"doc-comment-active"),[quote]);
    await shot(A,"relocated");
    phase="解决后隐藏标记，重开后恢复";
    await call(A,"resolve_document_comment",()=>A.locator("[data-dc=resolve]").click());
    await A.locator("[data-dc=reopen]").waitFor();
    assert.deepEqual(await highlight(A,"doc-comment-active"),[]);
    await call(A,"resolve_document_comment",()=>A.locator("[data-dc=reopen]").click());
    await A.locator("[data-dc=resolve]").waitFor();
    assert.deepEqual(await highlight(A,"doc-comment-active"),[quote]);
    phase="重复文本不猜测定位";
    const ambiguous=await call(B,"save_document",()=>field(B).fill(paragraph+"其他"+quote+"另行核对。"));
    assert.equal(ambiguous.comments[0].anchor,"orphan");
    await A.locator(".dc-quote").filter({hasText:"无法定位"}).waitFor();
    assert.equal(await A.locator("[data-dm=locate]").count(),0);
    assert.deepEqual(await highlight(A,"doc-comment-active"),[]);
    phase="撤销后收件箱和成员列表不可见";
    await request(A,"revoke_access_grant",{project:"P-01",kind:"member",subject:"developer"});
    assert.deepEqual(await request(B,"document_notifications",{}),{notifications:[],document_unread:0});
    await request(B,"read_document_notification",{notification},404);
    assert.deepEqual(await request(A,"document_mention_members",{document:doc}),{members:[]});
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.external,[]);
    proof.passed=true;
    if (qa) fs.writeFileSync(path.join(qa,"mentions-browser.json"),JSON.stringify(proof,null,2));
    console.log(JSON.stringify(proof));
  } catch (error) {
    console.error(phase,error,proof.errors);
    for (const tab of [A,B]) if (tab) {
      console.error(await tab.evaluate(()=>document.body.innerText.slice(-560)).catch(()=>null));
      if (qa) await tab.screenshot({path:path.join(qa,tab===A?"failed-a.png":"failed-b.png")}).catch(()=>{});
    }
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
