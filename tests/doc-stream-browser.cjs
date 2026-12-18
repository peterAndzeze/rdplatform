// Two real browser contexts, disposable identities and a loopback-only test server.
// Only the timing of the HTTP responses is controlled. All saves go to the platform.
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const {chromium}=require("playwright");
const path=require("node:path");
const qa=process.env.RD_QA_DIR;
const initial="订单受理取消，过期券解绑，库存释放。";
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
    d=p.apply(a,"save_document",dict(project="P-01",title="门店订单部分取消 · 协作评审",
        expected_version=0,blocks=[dict(type="heading1",text="取消与权益处理"),
        dict(type="paragraph",text="${initial}"),dict(type="table",text="",rows=[["验收场景","处理结果","复核"],["AC-03","待确认","待分配"],["AC-04","待确认","待分配"]]),
        dict(type="bullet",text="按首次受理时间判定优惠券有效期。")]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",tokens=tokens,doc=d["id"])),flush=True)
    http.serve_forever()
`;
const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
const server=spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
let browser,a,b,phase="启动",gate=null;
const calls=[],writes=[];
const proof={isolated:true,identities:"simulated",saves:[],errors:[],blocked:[]};
const cell=(page,r,c)=>page.locator('.dt-cell[data-row="'+r+'"][data-col="'+c+'"]');
const text=page=>page.locator('.docs-block[data-index="1"] .docs-text');
const saved=(page,n)=>page.locator(".docs-version").filter({hasText:"v"+n+" · 已保存"}).waitFor();
function deferred(){
  let resolve;
  const wait=new Promise(ok=>resolve=ok);
  return {wait,resolve};
}
async function snapshot(page,name) {
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  if(qa) await page.screenshot({path:path.join(qa,"stream-"+name+".png"),animations:"disabled"});
}
(async()=>{
 try{
  const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("测试平台未启动")})]);
  const {tokens,doc,origin}=JSON.parse(String(bytes));
  async function api(page,action,payload) {
    const r=await page.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action,payload}});
    assert.ok(r.ok(),action);
    return (await r.json()).result;
  }
  browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  async function login(token,who){
    const page=await browser.newPage({viewport:{width:1440,height:930},locale:"zh-CN"});
    page.setDefaultTimeout(12000);
    page.on("pageerror",e=>proof.errors.push(e.message));
    page.on("request",r=>{
      const url=new URL(r.url());
      if(url.pathname.startsWith("/api/"))
        calls.push(url.pathname==="/api/actions" ? r.postDataJSON().action : url.pathname);
    });
    await page.route("**/*",async route=>{
      const request=route.request(), url=new URL(request.url());
      if(url.origin!==origin) {proof.blocked.push(url.origin);return route.abort();}
      if(url.pathname!=="/api/actions" || request.postDataJSON().action!=="save_document") return route.continue();
      const args=request.postDataJSON().payload;
      writes.push(args.mutation_id);
      const current=gate;
      if(current?.before) await current.before(who);
      const response=await route.fetch();
      const data=await response.json();
      proof.saves.push({who,from:args.expected_version,to:data.result?.version,status:response.status(),merged:!!data.result?.merged});
      if(current?.after) await current.after(who);
      if(current?.lose) return route.abort("connectionreset");
      if(data.result?.replayed) proof.replayed=true;
      await route.fulfill({response});
    });
    const session=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.ok(session.ok());
    await page.goto(origin+"/#documents/"+doc);
    await saved(page,1);
    return page;
  }
  [a,b]=await Promise.all(tokens.map(login));
  for(const page of [a,b]) await page.locator(".dc-online").filter({hasText:"2 人在线"}).waitFor();
  const waitMode=(page,mode)=>page.locator('.doc-stream[data-state="'+mode+'"]').waitFor();
  const get=()=>api(a,"get_document",{document:doc});
  const both=async n=>Promise.all([saved(a,n),saved(b,n)]);
  phase="实时订阅与空闲流量";
  await Promise.all([a,b].map(page=>waitMode(page,"online")));
  // A fresh profile can connect to the stream before the offline editor takes control.
  await b.waitForFunction(()=>!!navigator.serviceWorker.controller);
  assert.equal(calls.filter(path=>path==="/api/document-events").length,2);
  await a.waitForTimeout(550);
  const last=calls.length;
  await a.waitForTimeout(2300);
  assert.deepEqual(calls.slice(last),[]);
  proof.idleReads=0;

  phase="同一表格同时修改，起点 v1";
  await cell(b,1,1).focus();
  await a.locator('.lc-cell[data-writer="研发 · 方远"]').waitFor();
  await snapshot(a,"table");
  const barrier=deferred(),writers=new Set();
  gate={before:async who=>{
    writers.add(who);
    if (writers.size===2) barrier.resolve();
    await barrier.wait;
  }};
  await Promise.all([cell(a,1,1).fill("保留记录"),cell(b,1,2).fill("方远")]);
  await both(3);
  gate=null;
  assert.deepEqual(proof.saves.map(s=>s.from),[1,1]);
  assert.equal(proof.saves.filter(s=>s.merged).length,1);
  assert.deepEqual((await get()).blocks[2].rows[1],["AC-03","保留记录","方远"]);
  proof.simultaneous=true;

  phase="断线期间同表续写与异地更改";
  await b.context().setOffline(true);
  await waitMode(b,"offline");
  await cell(b,2,2).fill("林岚");
  await b.locator(".doc-stream",{hasText:"已存本机"}).waitFor();
  await snapshot(b,"offline");
  await cell(a,2,1).fill("自动退款");
  await saved(a,4);
  await b.context().setOffline(false);
  await waitMode(b,"online");
  await both(5);
  assert.deepEqual((await get()).blocks[2].rows[2],["AC-04","自动退款","林岚"]);
  for(const page of [a,b]) assert.equal(await cell(page,2,2).inputValue(),"林岚");
  proof.reconnected=true;

  phase="提交成功但回执丢失，继续输入后重连";
  const accepted=deferred(),drop=deferred();
  gate={lose:true,after:async()=>{accepted.resolve();await drop.wait;}};
  const first=initial+"对账一次。",next=first+"次日复核。";
  await text(b).fill(first);
  await accepted.wait;
  await b.context().setOffline(true);
  gate=null;
  drop.resolve();
  await waitMode(b,"offline");
  await saved(a,6);
  await text(b).fill(next);
  await b.locator(".doc-stream",{hasText:"已存本机"}).waitFor();
  await b.reload();
  await b.locator(".doc-offline-bar",{hasText:"离线编辑"}).waitFor();
  assert.equal(await text(b).textContent(),next);
  proof.pendingRestored=true;
  await cell(a,1,2).fill("方远已确认");
  await saved(a,7);
  await b.context().setOffline(false);
  await both(8);
  assert.ok(proof.replayed);
  assert.ok(writes.every(id=>id) && new Set(writes).size===writes.length-1);
  const head=await get();
  assert.equal(head.history.length,8);
  assert.equal(head.blocks[1].text,next);
  assert.equal(head.blocks[2].rows[1][2],"方远已确认");
  assert.equal((await api(a,"get_document",{document:doc,version:6})).blocks[1].text,first);

  phase="断网改动重叠时仅对比冲突单元格";
  await b.context().setOffline(true);
  await waitMode(b,"offline");
  await cell(b,2,1).fill("人工退款");
  await cell(b,2,2).fill("本机复核");
  await cell(a,2,1).fill("退款完成");
  await saved(a,9);
  await b.context().setOffline(false);
  await waitMode(b,"conflict");
  assert.equal((await get()).blocks[2].rows[2][1],"退款完成");
  assert.equal(await cell(b,2,1).inputValue(),"人工退款");
  await b.locator("[data-doc=compare]").click();
  await b.locator(".dc-compare legend",{hasText:"第 3 行第 2 列"}).waitFor();
  await snapshot(b,"resolve");
  await b.locator('.dc-compare input[value="saved"]').check();
  await b.locator("[data-doc=apply-merge]").click();
  await b.locator("[data-doc=save]").click();
  await both(10);
  assert.deepEqual((await get()).blocks[2].rows[2],["AC-04","退款完成","本机复核"]);
  assert.equal((await api(a,"get_document",{document:doc,version:1})).blocks[2].rows[2][2],"待分配");
  proof.cellConflict=409;
  await a.setViewportSize({width:390,height:844});
  await snapshot(a,"mobile");
  assert.deepEqual(proof.errors,[]);
  assert.deepEqual(proof.blocked,[]);
  proof.passed=true;
  console.log(JSON.stringify(proof));
 }catch(e){
  console.error(phase,e,proof);
  for (const tab of [a,b]) if(tab) console.error(await tab.evaluate(()=>document.body.innerText.slice(-345)).catch(()=>null));
  process.exitCode=1;
 }finally{
  if(browser)await browser.close();
  server.kill();
 }
})();
