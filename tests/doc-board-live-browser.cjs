// Two default-on boards on one temporary document. Pause actual HTTP saves at
// deterministic boundaries, never replace a server response with a fixture.
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const {chromium}=require("playwright");
const path=require("node:path");
const qa=process.env.RD_QA_DIR;
const seed=`
import json, secrets, signal, tempfile
from rdplatform.domain import Actor,REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM,stop)
with tempfile.TemporaryDirectory() as tmp:
    p=Platform(tmp,tracked_repos={})
    a=Actor("产品 · 林岚","store-demo","owner","product")
    b=Actor("研发 · 方远","store-demo","editor","developer")
    tokens=[secrets.token_urlsafe(36) for i in range(2)]
    http=build_server(p,0,dict(zip(tokens,[a,b])))
    p.apply(a,"set_access_grant",dict(project="P-01",kind="member",subject=b.identity,repos=list(REPOS)))
    graph=dict(version=2,nodes=[dict(id="n"+str(i+1),label=label,x=180+i*300,y=290,
        kind="rect",color="blue") for i,label in enumerate(["提交订单","审批","退款"])],
        edges=[{"from":"n1","to":"n2","label":""},{"from":"n2","to":"n3","label":"通过"}])
    doc=p.apply(a,"save_document",dict(project="P-01",title="退款流程 · 画板协作",
        expected_version=0,blocks=[dict(type="drawing",drawing=graph,text="订单退款")]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",tokens=tokens,doc=doc["id"])),flush=True)
    http.serve_forever()
`;
const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
const server=spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const proof={isolated:true,identities:"simulated",saves:[],errors:[],blocked:[]};
const board=page=>page.locator(".draw-dialog[open]");
const button=(page,name)=>board(page).locator("[data-draw="+name+"]");
const node=(page,n)=>board(page).locator("[data-node=n"+n+"]");
const label=page=>board(page).locator(".draw-label");
let browser,a,b,phase="启动",before,after;
function gate(){
  let resolve;
  const wait=new Promise(ok=>resolve=ok);
  return {wait,resolve};
}
async function edit(page,n,text){
  await node(page,n).click();
  await label(page).fill(text);
  await label(page).press("Enter");
}
async function matching(page,text,color="blue") {
  await page.waitForFunction(([expected,tint])=>{
    const g=document.querySelector(".draw-dialog[open]")?.snapshot();
    return g && g.nodes.map(n=>n.label).join("/")===expected && g.nodes[2].color===tint;
  },[text,color]);
  await button(page,"live").filter({hasText:"已同步"}).waitFor();
}
async function shot(page,name){
  assert.equal(await board(page).evaluate(el=>el.scrollWidth<=el.clientWidth+1 &&
    el.querySelector("header").scrollWidth<=el.clientWidth+1),true);
  if(qa) await page.screenshot({path:path.join(qa,"board-live-"+name+".png"),animations:"disabled"});
}
async function reopen(page){
  assert.equal(await page.evaluate(async()=> (await import("/doc-offline.js")).flushDrafts()),true);
  const unload=dialog=>dialog.type()==="beforeunload" ? dialog.accept() : dialog.dismiss();
  page.on("dialog",unload);
  try {await page.reload();} finally {page.off("dialog",unload);}
}
(async()=>{
 try{
  const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("服务未启动")})]);
  const {tokens,doc,origin}=JSON.parse(String(bytes));
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  async function read(){
    const res=await a.request.post(origin+"/api/actions",{headers:{Origin:origin},
      data:{action:"get_document",payload:{document:doc}}});
    assert.equal(res.status(),200);
    return (await res.json()).result;
  }
  browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  async function open(token,who){
    const page=await browser.newPage({viewport:{width:1440,height:930},locale:"zh-CN"});
    page.setDefaultTimeout(12500);
    page.on("pageerror",e=>proof.errors.push(e.message));
    await page.route("**/*",async route=>{
      const req=route.request(), url=new URL(req.url());
      if(url.origin!==origin) {proof.blocked.push(url.origin);return route.abort();}
      if(url.pathname!=="/api/actions" || req.postDataJSON().action!=="save_document") return route.continue();
      const payload=req.postDataJSON().payload;
      if(before) await before(who);
      const response=await route.fetch(), data=await response.json();
      proof.saves.push({who,from:payload.expected_version,to:data.result?.version,
        status:response.status(),merged:!!data.result?.merged});
      if(after) await after(who);
      await route.fulfill({response});
    });
    const session=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.ok(session.ok());
    await page.goto(origin+"/#documents/"+doc);
    await page.locator("[data-diagram]").click();
    await button(page,"live").waitFor();
    assert.equal(await button(page,"live").getAttribute("aria-pressed"),"true");
    assert.equal(await board(page).evaluate(el=>el.liveEnabled()),true);
    assert.equal(await button(page,"apply").innerText(),"完成");
    return page;
  }
  [a,b]=await Promise.all(tokens.map(open));
  phase="已保存的画板默认协作，关闭自动保存后保留手动应用";
  for(const page of [a,b]) await matching(page,"提交订单/审批/退款");
  await button(a,"close").click();
  await a.locator(".dc-auto").uncheck();
  await a.locator("[data-diagram]").click();
  assert.equal(await board(a).evaluate(el=>el.liveEnabled()),false);
  assert.equal(await button(a,"live").count(),0);
  assert.equal(await button(a,"apply").innerText(),"应用到文档");
  await edit(a,2,"本地试写");
  await button(a,"draft").filter({hasText:/已存本机/}).waitFor();
  await button(a,"undo").click();
  assert.equal(await node(a,2).locator("title").textContent(),"审批");
  await edit(a,2,"本地放弃");
  a.once("dialog",dialog=>dialog.accept());
  await button(a,"close").click();
  await a.locator(".dc-auto").check();
  await a.locator("[data-diagram]").click();
  assert.equal((await read()).version,1);
  assert.equal(proof.saves.length,0);
  for(const page of [a,b]) await matching(page,"提交订单/审批/退款");
  proof.defaultOn=proof.manualDraft=true;

  phase="同一底稿并发改图，后到回执与后续输入";
  const aDone=gate(),bSent=gate(),bDone=gate(),continueB=gate();
  before=async who=>{if(who===1){bSent.resolve();await aDone.wait;} else await bSent.wait;};
  after=async who=>{if(who===0)aDone.resolve();else{bDone.resolve();await continueB.wait;}};
  const cdp=await a.context().newCDPSession(a);
  await node(a,1).click();
  await label(a).focus();
  await label(a).selectText();
  await cdp.send("Input.imeSetComposition",{text:"tijiao",selectionStart:6,selectionEnd:6});
  assert.equal(await board(a).evaluate(el=>el.liveBusy()),true);
  assert.equal(await board(a).evaluate(el=>el.snapshot().nodes[0].label),"提交订单");
  assert.equal(await label(a).inputValue(),"tijiao");
  await Promise.all([cdp.send("Input.insertText",{text:"提交退款申请"}),edit(b,3,"退回原账户")]);
  await label(a).press("Enter");
  await cdp.detach();
  proof.ime=true;
  await Promise.race([bDone.wait,b.waitForTimeout(11500).then(()=>{throw Error("没有收到两个并发版本")})]);
  await board(b).locator('[data-color="teal"]').click();
  before=after=null;
  continueB.resolve();
  const together="提交退款申请/审批/退回原账户";
  for(const page of [a,b]) await matching(page,together,"teal");
  assert.ok(proof.saves.some(r=>r.from===1 && r.merged));
  assert.equal((await read()).version,4);
  proof.concurrentAndTail=true;
  await shot(b,"desktop");

  phase="只撤销自己的操作，保留另一端更新";
  await button(a,"undo").click();
  for(const page of [a,b]) await matching(page,"提交订单/审批/退回原账户","teal");
  await button(a,"redo").click();
  for(const page of [a,b]) await matching(page,together,"teal");
  assert.equal((await read()).version,6);
  proof.localHistory=true;

  phase="画板保持打开时，离线修改在重连后合并";
  await b.context().setOffline(true);
  await edit(b,2,"财务复核");
  await button(b,"live").filter({hasText:/离线/}).waitFor();
  await edit(a,1,"订单退款申请");
  await matching(a,"订单退款申请/审批/退回原账户","teal");
  assert.equal((await read()).version,7);
  await b.context().setOffline(false);
  const recovered="订单退款申请/财务复核/退回原账户";
  for(const page of [a,b]) await matching(page,recovered,"teal");
  assert.equal((await read()).version,8);
  proof.reconnected=true;
  await b.setViewportSize({width:360,height:810});
  await shot(b,"mobile");
  await b.setViewportSize({width:1440,height:930});

  phase="同一属性冲突时保留双方内容";
  const both=gate(), received=gate(), authors=new Set(), start=proof.saves.length;
  // Response order is independent of the server's commit order.
  after=async()=>{if(proof.saves.length===start+2) received.resolve();};
  before=async who=>{authors.add(who);if(authors.size===2)both.resolve();await both.wait;};
  await Promise.all([edit(a,2,"财务确认"),edit(b,2,"风控审查")]);
  const conflict=await Promise.race([a,b].map(async(page,i)=>{
    await button(page,"live").filter({hasText:/冲突/}).waitFor();
    return i;
  }));
  await Promise.race([received.wait,a.waitForTimeout(11500).then(()=>{throw Error("未收到两端的保存回执")})]);
  before=after=null;
  const draft=[a,b][conflict],serverDoc=await read();
  assert.equal(serverDoc.version,9);
  const saves=proof.saves.slice(start).sort((x,y)=>x.who-y.who);
  assert.deepEqual(saves.map(r=>[r.who,r.from,r.status]),[
    [0,8,conflict===0?409:200],[1,8,conflict===1?409:200]]);
  assert.equal(saves[1-conflict].to,9);
  assert.equal(await node(draft,2).locator("title").textContent(),["财务确认","风控审查"][conflict]);
  assert.equal(serverDoc.blocks[0].drawing.nodes[1].label,["风控审查","财务确认"][conflict]);
  await shot(draft,"conflict");
  draft.once("dialog",dialog=>dialog.accept());
  await button(draft,"apply").click();
  await draft.locator(".dc-notice").filter({hasText:"对照合并"}).waitFor();
  proof.conflict=409;
  await draft.locator("[data-doc=compare]").click();
  await draft.locator(".dc-compare legend",{hasText:/图形.*文字/}).waitFor();
  assert.equal(await draft.locator(".dc-picture svg").count(),2);
  await draft.locator('.dc-compare input[value="local"]').check();
  assert.equal(await draft.locator(".docs-dialog[open]").evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
  if (qa) await draft.screenshot({path:path.join(qa,"board-live-choices.png"),animations:"disabled"});
  await draft.locator("[data-doc=apply-merge]").click();
  await draft.locator("[data-doc=save]").click();
  await draft.locator(".docs-version").filter({hasText:"v10 · 已保存"}).waitFor();
  assert.equal((await read()).blocks[0].drawing.nodes[1].label,["财务确认","风控审查"][conflict]);
  proof.propertyChoice=true;

  phase="输入法选字期间收到同一属性的更新，保留双方供对照";
  const composing=[b,a][conflict];
  await matching(composing,"订单退款申请/"+["财务确认","风控审查"][conflict]+"/退回原账户","teal");
  await draft.locator(".dc-auto").check();
  await draft.locator("[data-diagram]").click();
  const ime=await composing.context().newCDPSession(composing);
  await node(composing,1).click();
  await label(composing).focus();
  await label(composing).selectText();
  await ime.send("Input.imeSetComposition",{text:"shenqing",selectionStart:8,selectionEnd:8});
  await edit(draft,1,"线上申请");
  await composing.locator(".docs-version").filter({hasText:"v11 · 已保存"}).waitFor();
  assert.equal(await label(composing).inputValue(),"shenqing");
  assert.equal(await board(composing).evaluate(el=>el.snapshot().nodes[0].label),"订单退款申请");
  await ime.send("Input.insertText",{text:"本地申请"});
  await ime.detach();
  await button(composing,"live").filter({hasText:"冲突"}).waitFor();
  assert.equal(await label(composing).inputValue(),"本地申请");
  composing.once("dialog",dialog=>dialog.accept());
  await button(composing,"apply").click();
  await composing.locator("[data-doc=compare]").click();
  const alternatives=composing.locator(".dc-compare pre");
  await alternatives.first().waitFor();
  assert.deepEqual(await alternatives.allTextContents(),["本地申请","线上申请"]);
  const unchanged=await read();
  assert.equal(unchanged.version,11);
  assert.equal(unchanged.blocks[0].drawing.nodes[0].label,"线上申请");
  proof.compositionConflict=true;

  phase="重开后同版本的冲突仍须人工对照";
  await reopen(composing);
  await composing.locator("[data-doc=compare]").click();
  await alternatives.first().waitFor();
  assert.deepEqual(await alternatives.allTextContents(),["本地申请","线上申请"]);
  assert.equal((await read()).version,11);
  proof.conflictSurvivesReload=true;

  phase="已保存文档中的独立画板草稿离线重开，再次编辑后恢复并主动放弃";
  await button(draft,"close").click();
  await draft.locator(".dc-auto").uncheck();
  await draft.locator("[data-diagram]").click();
  await draft.waitForFunction(()=>navigator.serviceWorker.controller);
  await draft.context().setOffline(true);
  await edit(draft,1,"离线画板草稿");
  await button(draft,"draft").filter({hasText:"已存本机"}).waitFor();
  await reopen(draft);
  await draft.locator(".doc-offline-bar").filter({hasText:"离线编辑"}).waitFor();
  assert.equal(await node(draft,1).locator("title").textContent(),"离线画板草稿");
  assert.equal(await board(draft).evaluate(el=>el.liveEnabled()),false);
  await edit(draft,1,"离线画板续写");
  await button(draft,"draft").filter({hasText:"已存本机"}).waitFor();
  await draft.context().setOffline(false);
  await reopen(draft);
  assert.equal(await node(draft,1).locator("title").textContent(),"离线画板续写");
  assert.equal(await board(draft).evaluate(el=>el.liveEnabled()),false);
  draft.once("dialog",dialog=>dialog.accept());
  await button(draft,"close").click();
  await reopen(draft);
  await draft.locator("[data-diagram]").waitFor();
  assert.equal(await board(draft).count(),0);
  assert.equal(await draft.locator("[data-diagram] [data-node=n1] title").textContent(),"线上申请");
  assert.equal((await read()).version,11);
  proof.privateOfflineRecovery=true;
  assert.deepEqual(proof.errors,[]);
  assert.deepEqual(proof.blocked,[]);
  proof.passed=true;
  console.log(JSON.stringify(proof));
 }catch(e){
  console.error(phase,e,proof);
  for(const page of [a,b]) if(page) console.error(await page.evaluate(()=>[
    document.querySelector(".docs-version")?.innerText,document.querySelector(".draw-live")?.title,
    document.querySelector(".draw-dialog")?.snapshot()]).catch(()=>null));
  process.exitCode=1;
 }finally{
  if(browser)await browser.close();
  server.kill();
 }
})();
