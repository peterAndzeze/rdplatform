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
        dict(type="paragraph",text="${initial}"),dict(type="heading2",text="验收规则"),
        dict(type="bullet",text="按首次受理时间判定优惠券有效期。")]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",tokens=tokens,doc=d["id"])),flush=True)
    http.serve_forever()
`;
const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
const server=spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
let browser,a,b,phase="启动",gate=null;
const proof={isolated:true,identities:"simulated",saves:[],errors:[],blocked:[]};
const text=page=>page.locator('.docs-block[data-index="1"] .docs-text');
const saved=(page,n)=>page.locator(".docs-version").filter({hasText:"v"+n+" · 已保存"}).waitFor();
function deferred(){
  let resolve;
  const wait=new Promise(ok=>resolve=ok);
  return {wait,resolve};
}
async function snapshot(page,name) {
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  if(qa) await page.screenshot({path:path.join(qa,"coedit-"+name+".png"),animations:"disabled"});
}
async function select(page,start,end=start){
  await text(page).evaluate((el,[start,end])=>{
    el.focus();
    const range=document.createRange();
    range.setStart(el.firstChild,start);
    range.setEnd(el.firstChild,end);
    const sel=getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  },[start,end]);
}
async function matching(n,value) {
  for(const page of [a,b]) {
    await saved(page,n);
    assert.equal(await text(page).textContent(),value);
  }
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
    await page.route("**/*",async route=>{
      const request=route.request(), url=new URL(request.url());
      if(url.origin!==origin) {proof.blocked.push(url.origin);return route.abort();}
      if(url.pathname!=="/api/actions" || request.postDataJSON().action!=="save_document") return route.continue();
      const args=request.postDataJSON().payload;
      const current=gate;
      if(current?.before) await current.before(who);
      const response=await route.fetch();
      const data=await response.json();
      proof.saves.push({who,from:args.expected_version,to:data.result?.version,status:response.status(),merged:!!data.result?.merged});
      if(current?.after) await current.after(who);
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
  phase="协作光标";
  await select(b,7);
  await a.locator('.lc-caret[data-writer="研发 · 方远"]').waitFor();
  await snapshot(a,"desktop");
  proof.caret=true;
  phase="从同一版本同时编辑同一段";
  const barrier=deferred(), authors=new Set();
  gate={before:async who=>{
    authors.add(who);
    if(authors.size===2) barrier.resolve();
    await barrier.wait;
  }};
  const combined="门店"+initial+"保留流水。";
  const start=Date.now();
  await Promise.all([text(a).fill("门店"+initial),text(b).fill(initial+"保留流水。")]);
  await matching(3,combined);
  proof.convergenceMs=Date.now()-start;
  assert.ok(proof.saves.length===2 && proof.saves.every(s=>s.from===1));
  assert.equal(proof.saves.filter(s=>s.merged).length,1);
  phase="响应延迟时继续输入";
  const accepted=deferred(), release=deferred();
  gate={after:async()=>{accepted.resolve();await release.wait;}};
  await text(a).fill(combined+"退款");
  await accepted.wait;
  assert.equal(await text(a).getAttribute("contenteditable"),"true");
  const next=combined+"退款到账后通知顾客。";
  await text(a).fill(next);
  gate=null;
  release.resolve();
  await matching(5,next);
  proof.continued=true;
  phase="中文输入法选词期间接收另一方修改";
  await select(b,3);
  await text(b).dispatchEvent("compositionstart");
  const prefix="核对：";
  await text(a).fill(prefix+next);
  await saved(a,6);
  assert.equal(await text(b).textContent(),next);
  await text(b).dispatchEvent("compositionend");
  await matching(6,prefix+next);
  assert.equal(await b.evaluate(()=>getSelection().anchorOffset),3+prefix.length);
  proof.composition=true;
  phase="冲突保留人工选择";
  for(const page of [a,b])await page.locator(".dc-auto").uncheck();
  const left=next.replace("过期券解绑","过期券作废");
  const right=next.replace("过期券解绑","过期券拒退");
  await Promise.all([text(a).fill(left),text(b).fill(right)]);
  await a.locator('[data-doc="save"]').click();
  await saved(a,7);
  await b.locator('[data-doc="save"]').click();
  await b.locator(".docs-message").filter({hasText:"重叠"}).waitFor();
  assert.equal(await text(b).textContent(),right);
  assert.equal((await api(a,"get_document",{document:doc})).blocks[1].text,left);
  assert.equal((await api(a,"get_document",{document:doc,version:1})).blocks[1].text,initial);
  await b.locator('[data-doc="compare"]').click();
  await b.locator('.dc-compare input[value="local"]').check();
  await b.locator('[data-doc="apply-merge"]').click();
  await b.locator('[data-doc="save"]').click();
  await matching(8,right);
  proof.conflict=409;
  phase="撤权使在途保存失效";
  const waiting=deferred(), proceed=deferred();
  gate={before:async()=>{waiting.resolve();await proceed.wait;}};
  await text(b).fill(right+"旧会话不能提交");
  await b.locator('[data-doc="save"]').click();
  await waiting.wait;
  const grant={project:"P-01",kind:"member",subject:"developer",repos:[]};
  await api(a,"set_access_grant",grant);
  proceed.resolve();
  await b.locator(".docs-message, .docs-blank").filter({hasText:/授权|权限|文档|项目/}).first().waitFor();
  const latest=await api(a,"get_document",{document:doc});
  assert.equal(latest.version,8);
  assert.equal(latest.blocks[1].text,right);
  assert.ok([403,404,409].includes(proof.saves.at(-1).status));
  proof.revoked=proof.saves.at(-1).status;
  await a.locator(".dc-online").filter({hasText:"1 人在线"}).waitFor();
  assert.equal(await a.locator(".lc-caret").count(),0);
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
