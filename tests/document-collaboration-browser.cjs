// Requires the platform's registered loopback Qwen. Run against a disposable service and two browser sessions.
const {chromium} = require("playwright");
const {once} = require("node:events");
const {spawn} = require("node:child_process");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const qa = process.env.RD_QA_DIR;
const catalog = process.argv.includes("--catalog") ? require("./domain-catalog-browser.cjs") : null;
const withOrderBoard = !!catalog || process.argv.includes("--order-board");
const withDiagram = withOrderBoard || process.argv.includes("--drawing");
const expiredNode=withOrderBoard?"n18":"n7";
const expiredLabel=withOrderBoard?"AC-03 过期解绑不返券":"过期只关闭绑定";
const script = `
import json, tempfile, signal, secrets
from rdplatform.domain import Actor, CASE_V2, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server
def stop(*args):
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p=Platform(tmp, tracked_repos={})
    product=Actor("产品 · 林岚", "store-demo", "owner", "product")
    developer=Actor("研发 · 方远", "store-demo", "editor", "developer")
    a,b=secrets.token_urlsafe(36),secrets.token_urlsafe(36)
    http=build_server(p,0,{a:product, b:developer})
    p.apply(product,"set_access_grant",dict(project="P-01",kind="member",subject=developer.identity,
            repos=list(REPOS),environments={"test":["read"]}))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",a=a,b=b,source=CASE_V2)),flush=True)
    http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([k]) =>
  !k.startsWith("AI_RD_") || ["AI_RD_QWEN_URL","AI_RD_QWEN_RUNTIME_DIR"].includes(k)));
env.AI_RD_QWEN_WORKSPACES="store-demo";
const server=spawn("python3",["-B","-c",script],{env,stdio:["ignore","pipe","inherit"]});
const proof={isolated:true,identities:"simulated",errors:[],unexpectedOrigins:[],steps:[]};
let browser, A, B, phase = "start";
const doc=(page,cmd)=>page.locator('[data-doc="'+cmd+'"]');
const dc=(page,cmd)=>page.locator('[data-dc="'+cmd+'"]');
const field=(page,i)=>page.locator(".docs-text").nth(i);
const click=(page,label)=>page.getByRole("button",{name:label,exact:true}).click();
const version=(page,n)=>page.locator(".docs-version").filter({hasText:"v"+n+" · 已保存"}).waitFor();
const call=async(page,action,trigger,expected=200)=>{
  const response=page.waitForResponse(r=>r.url().endsWith("/api/actions") && r.request().postDataJSON().action===action,
    {timeout:action==="analyze_document"?100000:12000});
  const [res]=await Promise.all([response,trigger()]);
  const body=await res.json();
  assert.equal(res.status(),expected,action+" "+(body.error || ""));
  proof.steps.push([action,res.status()]);
  return body.result;
};
async function shot(page,name) {
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1));
  if(qa) await page.screenshot({path:path.join(qa,(catalog?"domain-":withOrderBoard?"order-":withDiagram?"board-":"collab-")+name+".png"),animations:"disabled"});
}
async function checkOrderBoard(page,board) {
  const {orderBoard}=await import("../web/order-board.js");
  const expected=orderBoard();
  const updated=expected.nodes.find(n=>n.id===expiredNode);
  updated.label=expiredLabel;
  assert.deepEqual(board,expected);
  const scenarios=board.nodes.flatMap(n=>n.label.match(/AC-[0-9]{2}/g)||[]).sort();
  assert.deepEqual(scenarios,["AC-01","AC-02","AC-03","AC-04","AC-05","AC-06"]);
  // Compare renderer output in the same browser engine. Node and Chrome can
  // round the final bit of a diagonal arrow's atan2 differently.
  const svg=await page.evaluate(async graph=>(await import("/drawing.js")).drawingSVG(graph),board);
  assert.equal(await page.locator("[data-diagram] [data-node]").count(),board.nodes.length);
  assert.equal(await page.locator("[data-diagram] [data-edge]").count(),board.edges.length);
  return {scenarios,svg};
}
async function captureOrderBoard(page) {
  await page.locator("[data-draw=fit]").click();
  await shot(page,"complete");
  const [download]=await Promise.all([page.waitForEvent("download"),page.locator("[data-draw=download]").click()]);
  const svg=fs.readFileSync(await download.path(),"utf8");
  if(qa) fs.writeFileSync(path.join(qa,catalog?"domain-complete.svg":"order-complete.svg"),svg);
  return svg;
}
(async()=>{
 try {
  const bytes=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("服务启动失败")})]);
  const {origin,a,b,source}=JSON.parse(String(bytes[0]));
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  async function login(token) {
    const tab=await browser.newPage({viewport:{width:1480,height:970},locale:"zh-CN"});
    tab.setDefaultTimeout(12000);
    tab.on("pageerror",e=>proof.errors.push(e.message));
    await tab.route("**/*",route=>{
      if(new URL(route.request().url()).origin===origin)return route.continue();
      proof.unexpectedOrigins.push(new URL(route.request().url()).origin);
      return route.abort();
    });
    const res=await tab.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.equal(res.status(),200);
    return tab;
  }
  A=await login(a); B=await login(b);
  const world=async page=>(await page.request.get(origin+"/api/workspace")).json();
  let exported;
  phase="起草";
  await A.goto(origin+"/#requirements/REQ-042/1/overview");
  await A.getByRole("link",{name:"编写文档",exact:true}).click();
  if(withDiagram){
    await field(A,3).click();
    await doc(A,"drawing").click();
    await A.locator(".draw-template").selectOption(withOrderBoard?"storeV2":"store");
    await A.locator("[data-draw=apply]").click();
    await field(A,4).fill(withOrderBoard?"门店订单部分取消 v2 · 订单、库存与营销":"取消订单与返券");
  }
  const initial=await call(A,"save_document",()=>doc(A,"save").click());
  await version(A,1);
  assert.deepEqual(initial.source,{requirement:"REQ-042",version:1});
  if (catalog) {
    phase="业务域与文档归类";
    proof.catalog=await catalog.register(A,initial,{call,shot,doc,version});
  }
  await B.goto(origin+"/#documents/"+initial.id);
  await version(B,1);
  await A.locator(".dc-online").filter({hasText:"2 人在线"}).waitFor();
  phase="段落评论";
  const at = withDiagram ? 4 : 1;
  await field(B,at).click();
  await doc(B,"comments").click();
  await B.locator(".dc-anchor").selectOption(initial.block_ids[at]);
  await B.locator(".dc-compose").fill("最后一件取消时，过期券是否仍然返还？");
  const commented=await call(B,"add_document_comment",()=>dc(B,"post").click());
  assert.equal(commented.comments[0].block_id,initial.block_ids[at]);
  await dc(B,"close").click();
  phase="异块并发合并";
  // Deliberately create two edits from v1 before publishing v2 and v3 in order.
  // doc-stream-browser exercises default-on automatic saves and reconnects.
  for (const page of [A,B]) {
    const auto=page.locator(".dc-auto");
    assert.equal(await auto.isChecked(),true);
    await auto.uncheck();
  }
  const lines=source.split("\n");
  if(withDiagram) {
    assert.ok(commented.comments[0].quote.includes(withOrderBoard?"n16 → n18（等于或晚于）":"n5 → n7（否）"));
    await A.locator("[data-diagram]").click();
    assert.equal(await A.locator(".draw-dialog").evaluate(el=>el.liveEnabled()),false);
    await A.locator(".draw-dialog [data-node="+expiredNode+"]").click();
    await A.locator(".draw-label").fill(expiredLabel);
    if (withOrderBoard) {
      await A.locator(".draw-label").press("Enter");
      await A.locator(".draw-canvas").click({position:{x:15,y:35}});
      exported=await captureOrderBoard(A);
    }
    await A.locator("[data-draw=apply]").click();
  }
  await field(A,1).fill(lines.slice(1,3).join("\n"));
  await field(B,3).fill(lines.at(-1));
  await call(A,"save_document",()=>doc(A,"save").click());
  await version(A,2);
  const updated=await call(B,"save_document",()=>doc(B,"save").click());
  assert.equal(updated.version,3);
  if(withDiagram){
    const graph=updated.blocks[4].drawing;
    assert.equal(graph.nodes.find(node=>node.id===expiredNode).label,expiredLabel);
    proof.diagram={nodes:graph.nodes.length,edges:graph.edges.length,anchored:true};
    if (withOrderBoard) {
      const {scenarios,svg}=await checkOrderBoard(B,graph);
      assert.equal(exported,svg);
      proof.diagram.cases=scenarios;
      proof.diagram.svg=true;
    }
  }
  assert.deepEqual(updated.blocks.slice(0,4).map(row=>row.type),["heading1","paragraph","heading2","paragraph"]);
  assert.equal(updated.blocks.slice(0,4).map(row=>({heading1:"# ",heading2:"## "}[row.type]||"")+row.text).join("\n"),source);
  assert.equal(updated.comments[0].anchor,"changed");
  assert.equal(new Set(updated.history.map(v=>v.updated_by)).size,2);
  proof.writers=2;proof.version=updated.version;
  await version(A,3);
  for (const page of [A,B]) await page.locator(".dc-auto").check();
  await doc(A,"comments").click();
  await dc(A,"reply").click();
  await A.locator(".dc-compose").fill("按首次受理时间判断。过期只关闭绑定，AC-03 单独验收。");
  await call(A,"reply_document_comment",()=>dc(A,"post").click());
  await shot(A,"comment");
  phase="本机分析";
  await doc(A,"review").click();
  const before=Date.now();
  const item=await call(A,"analyze_document",()=>dc(A,"analyze").click());
  const report=item.review.analysis;
  proof.model=report.model;proof.tookMs=Date.now()-before;proof.usage=report.usage;
  assert.equal(proof.model,"local-qwen");
  if (withDiagram) {
    await A.locator(".dc-findings h3").filter({hasText:"图示依据"}).waitFor();
    proof.diagram.sources = report.rules.filter(r=>r.block===5).length;
    assert.ok(proof.diagram.sources>0);
  }
  assert.ok(report.usage.total_tokens>0);
  assert.equal(report.scenarios.length,6);
  const expired=report.scenarios.find(c=>c.id==="AC-03");
  assert.equal(expired.text,"过期券");
  assert.equal(expired.repo,"promotion-service");
  proof.scenario=expired;proof.rules=report.rules.length;proof.scenarios=report.scenarios.length;
  assert.ok(report.rules.some(r=>r.text.includes("首次受理时间")));
  assert.deepEqual(report.tasks.map(t=>t.repo),["store-order","stock-service","promotion-service"]);
  assert.ok(await dc(A,"approve").isDisabled());
  const denied=await A.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action:"approve_document",payload:{
      document:item.id,version:item.version,digest:item.review.digest,comment_revision:item.comment_revision}}});
  assert.equal(denied.status(),409);
  proof.unresolved=denied.status();
  phase="评审";
  await doc(B,"comments").click();
  await B.locator(".dc-reply").waitFor();
  await call(B,"resolve_document_comment",()=>dc(B,"resolve").click());
  await doc(B,"review").click();
  await dc(B,"approve").waitFor();
  assert.ok(await dc(B,"approve").isDisabled());
  await call(A,"approve_document",()=>dc(A,"approve").click());
  await dc(A,"convert").waitFor();
  await shot(A,"review");
  await A.setViewportSize({width:390,height:880});
  await dc(A,"convert").scrollIntoViewIfNeeded();
  await shot(A,"mobile");
  await A.setViewportSize({width:1480,height:970});
  phase="转入";
  const result=await call(A,"transfer_document",()=>dc(A,"convert").click());
  assert.deepEqual(result.review.target,{requirement:"REQ-042",version:2,status:"draft"});
  await A.waitForURL("**/#requirements/REQ-042/2/overview");
  await A.locator(".doc-origin").waitFor();
  const pending=await world(A);
  assert.equal(pending.requirements["REQ-042"].active,1);
  assert.equal(pending.requirements["REQ-042"].revisions[1].source,source);
  assert.equal(pending.document_links["REQ-042/2"].digest,item.review.digest);
  const originLink=pending.document_links["REQ-042/2"];
  assert.deepEqual(originLink.rules.map(r=>r.text),report.rules.map(r=>r.text));
  assert.deepEqual(originLink.questions.map(r=>r.text),report.questions.map(r=>r.text));
  for (const row of [...originLink.rules,...originLink.questions]) {
    if (!row.attachment) assert.ok(row.start_line>=1 && row.end_line>=row.start_line && row.end_line<=lines.length);
  }
  const analysis=A.locator('.doc-origin details[data-release-evidence^="analysis-"]');
  assert.equal(await analysis.evaluate(el=>el.open),false);
  await analysis.locator(":scope > summary").click();
  assert.equal(await analysis.locator("li").count(),report.rules.length+report.questions.length);
  assert.ok((await analysis.innerText()).includes("首次受理时间"));
  for (const row of originLink.questions) {
    assert.ok(row.excerpt && (await analysis.innerText()).includes(row.excerpt));
  }
  const attachments=originLink.rules.filter(r=>r.attachment).length;
  assert.equal(await analysis.locator("li:visible").count(),report.rules.length+report.questions.length-attachments);
  if (withDiagram) {
    assert.ok(attachments>0);
    const details=analysis.locator('[data-release-evidence^="attachments-"]');
    assert.equal(await details.evaluate(el=>el.open),false);
    await details.locator("summary").click();
    assert.equal(await details.locator("li:visible").count(),attachments);
    await details.locator("summary").click();
  }
  proof.analysis={rules:report.rules.length,questions:report.questions.length,attachments,matched:true};
  await analysis.scrollIntoViewIfNeeded();
  await shot(A,"source-analysis");
  await analysis.locator(":scope > summary").click();
  proof.digest=item.review.digest;
  await shot(A,"requirement");
  phase="确认和任务";
  await call(A,"confirm",()=>click(A,"确认 v2"));
  const run=await call(A,"start_delivery",()=>click(A,"启动 v2 交付"));
  await A.waitForURL("**/#delivery/req-042-v2/AC-03");
  assert.equal(run.document_origin.digest,proof.digest);
  const state=await world(A);
  assert.equal(state.requirements["REQ-042"].active,2);
  const cases=state.case_catalog.scenarios.find(row=>row.id==="AC-03");
  assert.deepEqual(cases.tasks,["T-01","T-02","T-03","T-04"]);
  proof.tasks=run.tasks.map(t=>({repo:t.repo,task:t.id,commit:t.change?.commit || null}));
  assert.deepEqual(proof.tasks.map(t=>t.repo),report.tasks.map(t=>t.repo));
  assert.equal(proof.tasks.filter(t=>t.commit).length,2);
  assert.equal(Object.keys(state.test_environments).length,0);
  if (!await A.locator(".doc-origin details").evaluate(e=>e.open)) await A.locator(".doc-origin summary").click();
  await shot(A,"delivery");
  await A.locator('.doc-origin a[href*="T-03"]').click();
  await A.waitForURL("**/#task/req-042-v2/T-03/AC-03");
  await A.locator(".doc-origin").getByText("promotion-service",{exact:true}).waitFor();
  await A.locator('.doc-origin a[href*="/v/3"]').click();
  await A.locator(".docs-version").filter({hasText:"只读"}).waitFor();
  assert.equal(await A.locator(".docs-text").count(),withDiagram ? 5 : 4);
  if(withDiagram)assert.equal(await A.locator("[data-diagram]").count(),1);
  if(withOrderBoard) {
    assert.equal(await A.locator("[data-diagram] [data-node="+expiredNode+"] title").textContent(),expiredLabel);
    assert.equal(await A.locator("[data-diagram] [data-edge]").count(),proof.diagram.edges);
    assert.equal(proof.tasks.find(row=>row.task==="T-03").repo,"promotion-service");
  }
  proof.backlink=true;
  if (catalog) {
    phase="需求快照、目录检索与版本差异";
    await catalog.verify(A,updated,proof.catalog,{call,shot,doc,version,world,expiredLabel,peer:B});
  }
  assert.deepEqual(proof.errors,[]);
  assert.deepEqual(proof.unexpectedOrigins,[]);
  proof.passed=true;
  console.log(JSON.stringify(proof));
 } catch (err) {
  console.error(phase,err,proof.errors);
  for(const page of [A,B])if(page)console.error(await page.evaluate(()=>document.body.innerText.slice(-440)).catch(()=>null));
  process.exitCode=1;
 } finally {
  if(browser)await browser.close();
  server.kill();
 }
})();
