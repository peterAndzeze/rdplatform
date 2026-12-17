// End-to-end on a disposable project. Only the registered loopback Qwen may analyze it.
// Playwright sessions act as the author and peer. They do not represent human adoption.
const assert = require("node:assert/strict");
const {spawn,execFileSync} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const booking = "booking-service", notify = "notification-service";
const title = "会议室改期通知";
const source = [
  "# 业务规则",
  "- 预约改期前必须核对会议室空档，冲突时保留原预约。",
  "- 改期生效后应尽快通知所有参会人。",
  "# 验收",
  "- AC-07 会议室冲突时保留原预约",
  "- AC-16 改期通知送达所有参会人",
].join("\n");
const answer = "改期生效后五分钟内通知所有参会人。";
// Project governance includes the publisher in the consumer's acceptance check.
// Human selections below are independent of which repositories Qwen suggests.
const dismissed="与首条规则重复，无需单独派工。";
const expected = new Map([[2,[booking]],[3,[notify]],[5,[]],[6,[booking,notify]]]);

const fixture = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server
def stop(*_):
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    platform = Platform(tmp, tracked_repos={})
    author=Actor("会议室产品", "store-demo", "owner", "author")
    peer=Actor("项目评审", "store-demo", "editor", "peer")
    a,b=secrets.token_urlsafe(36),secrets.token_urlsafe(36)
    server=build_server(platform,0,{a:author,b:peer})
    names=["booking-service","billing-service","notification-service"]
    project=platform.apply(author,"create_project",dict(name="协作空间",repos=",".join(names),mode="new"))
    platform.apply(author,"set_access_grant",dict(project=project["id"],kind="member",subject=peer.identity,repos=names))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}",a=a,b=b,project=project["id"])),flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>
  !key.startsWith("AI_RD_") || ["AI_RD_QWEN_URL","AI_RD_QWEN_RUNTIME_DIR"].includes(key)));
env.AI_RD_QWEN_WORKSPACES="store-demo";
const qa=process.env.RD_QA_DIR;
const proof={isolated:true,identities:"simulated",widths:[],steps:[],errors:[],unexpectedOrigins:[]};
let browser,origin,page,phase="准备项目";

async function login(token) {
  const tab=await browser.newPage({viewport:{width:1440,height:960},locale:"zh-CN"});
  tab.setDefaultTimeout(12000);
  tab.on("pageerror",e=>proof.errors.push(e.message));
  await tab.route("**/*",route=>{
    const host=new URL(route.request().url()).origin;
    if (host===origin) return route.continue();
    proof.unexpectedOrigins.push(host);
    return route.abort();
  });
  const res=await tab.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.equal(res.status(),200);
  return tab;
}
async function act(action,button,tab=page) {
  const wait=tab.waitForResponse(r=>r.url()===origin+"/api/actions" && r.request().postDataJSON().action===action,
    {timeout:action==="analyze_document" ? 120000 : 15000});
  const [res]=await Promise.all([wait,button.click()]);
  const body=await res.json();
  proof.steps.push([action,res.status()]);
  assert.equal(res.status(),200,action+" "+(body.error || ""));
  return body.result;
}
async function reject(action,payload) {
  const res=await page.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action,payload}});
  proof.steps.push([action,res.status()]);
  assert.equal(res.status(),409,action);
}
async function world() {
  const response=await page.request.get(origin+"/api/workspace");
  assert.equal(response.status(),200);
  return response.json();
}
async function shot(name) {
  const overflow=await page.evaluate(async()=>{
    await document.fonts.ready;
    await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
    return [document.documentElement,...document.querySelectorAll("#dialog[open], [data-form=document-check]")]
      .filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>[e.tagName,e.scrollWidth,e.clientWidth]);
  });
  assert.deepEqual(overflow,[],name);
  if (qa) await page.screenshot({path:path.join(qa,name+".png"),animations:"disabled"});
}
async function showConclusions() {
  const summary=page.locator("[data-document-check]");
  await summary.locator("summary").waitFor();
  if (!await summary.locator("details[open]").count()) await summary.locator("summary").click();
  await summary.getByText(answer,{exact:true}).waitFor();
  await summary.getByText(booking+"、"+notify,{exact:true}).waitFor();
  await summary.getByText(dismissed,{exact:true}).waitFor();
}
async function run(seed) {
  ({origin}=seed);
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  if (qa) fs.mkdirSync(qa,{recursive:true});
  browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  page=await login(seed.a);
  const peer=await login(seed.b);
  const control=name=>page.locator('[data-action="'+name+'"]');
  phase="录入需求文档";
  await page.goto(origin+"/#documents/new");
  await page.locator(".doc-owner").selectOption(seed.project);
  await page.locator(".docs-title").fill(title);
  const field=page.locator(".docs-text[contenteditable]").first();
  await field.click();
  await field.evaluate((el,body)=>{
    const clipboardData=new DataTransfer();
    clipboardData.setData("text/plain",body);
    el.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
  },source);
  const doc=await act("save_document",page.locator("[data-doc=save]"));
  assert.equal(doc.project,seed.project);
  assert.equal(doc.blocks.length,6);
  await page.locator(".docs-version").filter({hasText:"v1 · 已保存"}).waitFor();

  phase="本机分析及双人评审";
  await page.locator("[data-doc=review]").click();
  const analyzed=await act("analyze_document",page.locator("[data-dc=analyze]"));
  const analysis=analyzed.review.analysis;
  assert.equal(analysis.model,"local-qwen");
  assert.ok(analysis.usage.total_tokens>0);
  proof.model=analysis.model;
  proof.usage=analysis.usage;
  proof.recommendations=analysis.scenarios.map(s=>[s.id,s.repo]);
  proof.questions=analysis.questions.map(q=>q.text);
  assert.deepEqual(proof.recommendations,[["AC-07",booking],["AC-16",notify]]);
  assert.ok(analysis.questions.some(q=>q.excerpt.includes("尽快") && /时间|时限|多久|多少|分钟|最迟|期限|几时|多快/.test(q.text)));
  assert.ok(await page.locator("[data-dc=approve]").isDisabled());
  await peer.goto(origin+"/#documents/"+doc.id);
  await peer.locator("[data-doc=review]").click();
  await act("approve_document",peer.locator("[data-dc=approve]"),peer);
  const transfer=await act("transfer_document",page.locator("[data-dc=convert]"));
  const {requirement,version,status}=transfer.review.target;
  assert.equal(status,"draft");
  assert.equal(version,1);
  const key=requirement+"/1";
  await page.waitForURL("**/#requirements/"+key+"/overview");
  const initial=await world(), link=initial.document_links[key];
  assert.equal(initial.requirements[requirement].sample,false);
  assert.equal(initial.requirements[requirement].revisions[0].source,source);
  assert.equal(link.digest,analyzed.review.digest);
  const auth={requirement,version,document_digest:link.confirmation};
  phase="未核对拦截";
  const open=control("ui:review_document_suggestions");
  await open.waitFor();
  assert.equal(await page.locator('[data-action="confirm"]:enabled').count(),0);
  await reject("confirm",auth);
  assert.equal((await world()).requirements[requirement].revisions[0].status,"draft");

  phase="改选仓库与澄清";
  await open.click();
  const dialog=page.locator("#dialog[open]");
  const form=dialog.locator("[data-form=document-check]");
  await form.waitFor();
  for (const width of [320,390,1440]) {
    await page.setViewportSize({width,height:width<600?850:960});
    await shot("check-"+width);
    proof.widths.push(width);
  }
  assert.deepEqual(link.facts.map(f=>f.start_line).sort((a,b)=>a-b),[2,3,5,6]);
  const factAt=line=>form.locator('[data-check-fact="'+link.facts.findIndex(f=>f.start_line===line)+'"]');
  for (const line of expected.keys()) {
    assert.equal(await factAt(line).locator("[name=decision]").inputValue(),"");
  }
  await page.setViewportSize({width:320,height:700});
  await form.locator("[type=submit]").click();
  await form.locator("[data-check-error]").waitFor();
  assert.equal(await form.locator("[data-check-question] textarea:focus").count(),1);
  assert.equal((await world()).document_links[key].check,undefined);
  await shot("missing-320");
  // Bulk acceptance should leave intentionally changed and explicitly dismissed rows alone.
  const duplicate=factAt(5), amended=factAt(6);
  await duplicate.locator("[name=decision]").selectOption("dismissed");
  await duplicate.locator("[name=note]").fill(dismissed);
  const publisher=amended.locator('input[name=repos][value="'+booking+'"]');
  assert.equal(await publisher.isChecked(),false);
  await publisher.check();
  await form.locator("[data-check-suggested]").click();
  for (const line of [2,3]) assert.equal(await factAt(line).locator("[name=decision]").inputValue(),"adopted");
  assert.equal(await duplicate.locator("[name=decision]").inputValue(),"dismissed");
  assert.equal(await amended.locator("[name=decision]").inputValue(),"");
  assert.ok(await publisher.isChecked());
  await amended.locator("[name=decision]").selectOption("adopted");
  await amended.locator("[name=note]").fill("由预约和通知两仓联合验收。");
  await shot("amended-320");
  await form.locator("[data-check-next]").click();
  assert.equal(await form.locator("[data-check-question] textarea:focus").count(),1);
  for (const [i,q] of link.questions.entries()) {
    const row=form.locator('[data-check-question="'+i+'"]');
    const deadline=q.excerpt.includes("尽快");
    await row.locator("[name=decision]").selectOption(deadline?"answered":"dismissed");
    await row.locator("[name=note]").fill(deadline?answer:"本次只调整改期通知，其余行为保持原样。");
  }
  await page.setViewportSize({width:1440,height:960});
  await shot("decisions");
  await act("review_document_suggestions",form.locator("[type=submit]"));
  await control("confirm").waitFor();
  const check=(await world()).document_links[key].check;
  assert.equal(check.revision,1);
  assert.ok(check.answers.some(a=>a.decision==="answered" && a.note===answer));
  for (const [i,fact] of link.facts.entries()) {
    assert.deepEqual(check.decisions[i].repos,expected.get(fact.start_line));
  }
  await showConclusions();
  await shot("checked");
  proof.checks={changedLine:6,dismissedLine:5,preservedByBulk:true,missingAnswerBlocked:true};
  await reject("confirm",{...auth,check_revision:0});
  await act("confirm",control("confirm"));
  await page.getByText("当前已确认版本 v1",{exact:false}).first().waitFor();
  assert.equal((await world()).requirements[requirement].revisions[0].source,source);

  phase="按人工决定拆分两仓";
  const view=await act("preview_requirement_design",control("preview_requirement_design"));
  assert.deepEqual(view.items.map(r=>r.start_line),[2,3,5,6]);
  assert.ok(view.items.every(i=>i.decision==="pending"));
  for (const [i,item] of view.items.entries()) {
    assert.deepEqual(item.proposed_repos,expected.get(item.start_line));
    const row=dialog.locator("[data-design-row]").nth(i);
    const selection=row.locator("[name=decision]");
    await selection.waitFor();
    const selected=await row.locator("input[name=repos]:checked").evaluateAll(boxes=>boxes.map(el=>el.value));
    assert.deepEqual(selected,expected.get(item.start_line));
    await selection.selectOption(item.start_line===5?"dismissed":"adopted");
    if (item.start_line===5) await row.locator("[name=note]").fill(dismissed);
    await act("review_requirement_item",row.locator("[type=submit]"));
    await dialog.getByText(new RegExp("核对版本 "+(i+1)+"$")).waitFor();
  }
  const plan=dialog.locator("[data-verb=save_requirement_design]");
  await plan.locator("[name=dependencies]").fill(notify+":"+booking);
  await plan.locator("[name=compatibility]").fill("保留已有预约编号，改期事件沿用原字段。");
  await plan.locator("[name=release]").fill("由现有流水线先更新预约，再更新通知。");
  await act("save_requirement_design",plan.locator("[type=submit]"));
  const approved=await act("approve_requirement_design",control("approve_requirement_design"));
  assert.equal(approved.plan.status,"approved");
  assert.deepEqual(approved.plan.tasks.map(t=>[t.repo,t.requires]),[[booking,[]],[notify,[booking]]]);
  assert.ok(approved.plan.clauses.some(c=>c.start_line===3 && c.document_notes.some(n=>n.includes(answer))));
  await dialog.locator("[data-action=start_delivery]").waitFor();
  await shot("design");
  const delivery=await act("start_delivery",dialog.locator("[data-action=start_delivery]"));
  await page.getByRole("heading",{name:"交付中心",exact:true}).waitFor();
  assert.equal(delivery.requirement_design.sha256,approved.plan.sha256);
  assert.deepEqual(delivery.tasks.map(t=>t.repo),[booking,notify]);
  assert.equal(delivery.document_origin.digest,link.digest);
  const final=await world(), run=final.runs[delivery.key];
  assert.deepEqual(run.requirement_design,approved.plan);
  // Build the actual development input from the frozen run without starting any code generation.
  const input=execFileSync("python3",["-B","-c",`
import json, sys
from rdplatform.requirement_design import delivery_requirement
state,run=json.load(sys.stdin)
print(delivery_requirement(state,run)["source"])
`],{env,input:JSON.stringify([{requirements:final.requirements},run]),encoding:"utf8"});
  const [producer,consumer]=input.split("## "+notify);
  assert.ok(producer.includes("## "+booking) && !producer.includes(answer));
  assert.ok(consumer.includes(answer));
  assert.ok(!input.includes("AC-07") && !input.includes(dismissed));
  proof.taskInput={answerIn:notify,missingFrom:booking,dismissedExcluded:true};
  await showConclusions();
  assert.equal(await control("ui:review_document_suggestions").count(),0);
  await shot("delivery");
  await page.setViewportSize({width:390,height:850});
  await page.locator("[data-document-check]").scrollIntoViewIfNeeded();
  await shot("delivery-390");
  assert.deepEqual(proof.errors,[]);
  assert.deepEqual(proof.unexpectedOrigins,[]);
  const result={...proof,passed:true,requirement,design:approved.plan.sha256,run:delivery.key,
    tasks:approved.plan.tasks.map(t=>({repo:t.repo,requires:t.requires,baseline:t.baseline})),
    originalPreserved:true,checkRevision:check.revision,answer,changed:true};
  if (qa) fs.writeFileSync(path.join(qa,"proof.json"),JSON.stringify(result,null,2)+"\n");
  console.log(JSON.stringify(result));
}

(async()=>{
  const server=spawn("python3",["-B","-c",fixture],{env,stdio:["ignore","pipe","inherit"]});
  try {
    const [message]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("临时服务启动失败")})]);
    await run(JSON.parse(String(message)));
  } catch (error) {
    console.error(phase,error,proof);
    if (qa && page && !page.isClosed()) await page.screenshot({path:path.join(qa,"failure.png")});
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    if (server.exitCode===null && server.signalCode===null) {
      const end=once(server,"exit");
      server.kill();
      await end;
    }
  }
})();
