// Two independent sessions, isolated temporary platform. No model, Git remote or live data.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const fixture = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server
from tests.workspace_cleanup import cleanup_workspace

def stop(*_):
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
tmp = tempfile.TemporaryDirectory()
try:
    app = Platform(tmp.name, tracked_repos={})
    owner, peer = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
    actors = {owner: Actor("产品负责人", "team-memory", "owner", "owner"),
              peer: Actor("研发与测试", "team-memory", "editor", "peer")}
    with build_server(app, 0, actors) as server:
        assert not app.models and server.server_address[0] == "127.0.0.1"
        print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", owner=owner, peer=peer)), flush=True)
        server.serve_forever()
finally:
    cleanup_workspace(tmp)
`;

const qa = process.env.RD_QA_DIR;
const proof = {isolated:true, identities:"simulated", emulated:true, errors:[], unexpectedOrigins:[], views:[], overflow:[]};
const title = "门店订单部分取消";
const oldRule = "未取商品按行实付上限退款，每笔取消仅退一次。";
const draft = "未发布的定价草稿不得作为共享决策。";
const decision = "储值卡原路退回，保留退款流水。";
const newRule = "扣除已收包装费后按未取商品行实付上限退款，每笔取消仅退一次。";
const original = {
  intake:{scope:"支持门店订单未取商品的部分取消。", changes:"新增分行退款。", questions:"已核对已取货行的限制。"},
  product:{rules:oldRule, decisions:decision, acceptance:"AC-01 已取货行不允许取消。"},
  engineering:{tasks:"orders 验证履约状态，refund 接收退款明细。", compatibility:"整单接口保留。", commits:"尚未提交，等待联调。"},
  qa:{scenarios:"按同一请求号并发取消。", checks:"待实测。", risks:"回归退款失败重试。"},
};
const followup = {
  intake:{scope:"追加取消后的门店订单流水核对。", changes:"按退款流水查余额。", questions:"已核对更新时点。"},
  product:{rules:"取消后展示本次实际可退金额。", decisions:"拒绝重复入账。", acceptance:"AC-01 对账明细包含每次退款。"},
  engineering:{tasks:"orders 记录取消状态，refund 汇总退款。", compatibility:"兼容原流水查询。", commits:"等待研发提交。"},
  qa:{scenarios:"核对并发退款后的完整账单。", checks:"待实测。", risks:"整单和分行混合退款。"},
};
const roles = Object.keys(original);
let browser, origin, owner, peer, product, project, source, target, phase="启动隔离服务";
const route=(req,role)=>"#teams/"+[product,req,1,role].join("/");
const preview=(page,req)=>post(page,"preview_team_outputs",{requirement:req,version:1});
const stage=(view,role)=>view.stages.find(s=>s.role===role);
const dialog=()=>peer.locator("#dialog[open]");
const notice=role=>peer.locator('[data-memory=notice][href="'+route(target,role)+'"]');
const edit=()=>peer.locator('.content [data-action="ui:team_edit"]');

async function login(token) {
  const page=await browser.newPage({locale:"zh-CN",viewport:{width:1440,height:960},reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",error=>proof.errors.push(error.message));
  await page.route("**/*",route=>{
    const destination=new URL(route.request().url()).origin;
    if (destination===origin) return route.continue();
    proof.unexpectedOrigins.push(destination);
    return route.abort();
  });
  const response=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.equal(response.status(),200);
  return page;
}

async function post(page,action,payload,status=200) {
  const response=await page.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action,payload}});
  const body=await response.json();
  assert.equal(response.status(),status,action+" "+(body.error||""));
  return body.result;
}

async function create(name,text) {
  const row=await post(owner,"create_requirement",{project,title:name,source:"# 业务规则\n- "+text+"\n# 验收\n- AC-01 已取货行不允许取消。"});
  await post(owner,"confirm",{requirement:row.id,version:1});
  return row.id;
}

async function share(page,req,role,fields,status="shared") {
  const current=stage(await preview(page,req),role);
  return post(page,"save_team_output",{requirement:req,version:1,role,status,fields,
    expected_revision:current.revision,token:current.token});
}

async function layouts(label,anchor) {
  for (const width of [320,390,1440]) {
    await peer.setViewportSize({width,height:width===320?690:width===390?844:960});
    if (width===1440) await peer.evaluate(()=>window.scrollTo(0,0));
    await anchor.scrollIntoViewIfNeeded();
    const errors=await peer.evaluate(async()=>{
      await document.fonts.ready;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      const nodes=[document.documentElement,...document.querySelectorAll(
        ".content, #dialog[open], #dialog[open] form, [data-memory], [data-team-share]")];
      return nodes.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1)
        .map(el=>[el.tagName,el.dataset.memory||el.className,el.clientWidth,el.scrollWidth]);
    });
    proof.views.push({label,width});
    if (errors.length) proof.overflow.push({label,width,errors});
    if (qa) await peer.screenshot({path:path.join(qa,label+"-"+width+".png"),animations:"disabled"});
  }
}

async function setup() {
  phase="登记同一业务线的两个独立需求，先共享原需求四岗交付物";
  product=(await post(owner,"register_product",{name:"门店售后",purpose:"订单取消与退款",projects:[]})).id;
  project=(await post(owner,"create_project",{product,name:"自提订单",mode:"existing",repos:"orders,refund"})).id;
  await post(owner,"set_access_grant",{project,kind:"member",subject:"peer",
    repos:["orders","refund"],environments:{test:["read"]}});
  source=await create(title,"门店订单部分取消后按商品行退款。");
  await share(owner,source,"intake",{...original.intake,questions:draft},"draft");
  for (const role of roles) await share(owner,source,role,original[role]);
  target=await create(title+"回归","门店订单部分取消后按商品行退款，追加对账明细。");
  proof.requirements=[source,target];
  await peer.goto(origin+"/"+route(target,"product"));
  await edit().waitFor();
}

async function search() {
  phase="搜索业务决策并从知识库跳到精确来源";
  await peer.locator("[data-memory=open]").click();
  const input=dialog().locator("input[data-memory=search]");
  const items=dialog().locator("[data-memory=item]:visible");
  await items.first().waitFor();
  assert.equal(await items.count(),4);
  assert.ok(!(await dialog().textContent()).includes(draft));
  await input.fill("未发布的定价草稿");
  await items.first().waitFor({state:"hidden"});
  await input.fill("储值卡原路退回");
  const item=items.filter({hasText:decision});
  await item.waitFor();
  assert.equal(await items.count(),1);
  if (!await item.evaluate(node=>node.open)) await item.locator("summary").first().click();
  await item.locator("dd").filter({hasText:decision}).waitFor();
  await layouts("library",item);
  await item.locator("[data-memory=source]").click();
  await peer.waitForURL(origin+"/"+route(source,"product"));
  await dialog().waitFor({state:"hidden"});
  await peer.locator(".tm-document").getByText(decision,{exact:true}).waitFor();
  proof.search=true;
}

async function references() {
  phase="后续产品岗可主动查阅来源，旧规则不覆盖新规格";
  await peer.locator("#team-requirement").selectOption(target);
  await peer.waitForURL(origin+"/"+route(target,"product"));
  const list=peer.locator(".content [data-memory=references]");
  const reference=list.locator("[data-memory=reference]").filter({hasText:oldRule});
  await reference.waitFor();
  if (!await reference.evaluate(node=>node.open)) await reference.locator("summary").first().click();
  await reference.locator("dd").filter({hasText:oldRule}).waitFor();
  await layouts("reference",reference);
  await edit().click();
  await dialog().locator("[data-memory=references]").waitFor();
  assert.equal(await dialog().locator("[data-team-field=rules]").inputValue(),"");
  await peer.keyboard.press("Escape");
  await dialog().waitFor({state:"hidden"});
  for (const role of roles) await share(peer,target,role,followup[role]);
  await peer.reload();
  await peer.locator(".tm-document").getByText(followup.product.rules,{exact:true}).waitFor();
  assert.equal(await notice("product").count(),0);
  const report=await preview(peer,target);
  const productStage=stage(report,"product");
  const ref=productStage.references.find(r=>r.requirement===source && r.role==="product");
  assert.equal(ref.revision,1);
  assert.ok(Object.values(ref.fields).includes(oldRule));
  proof.reference={requirement:ref.requirement,version:ref.version,revision:ref.revision,role:ref.role};
  return {requirement:target,version:1,role:"product",fields:followup.product,
    status:"shared",expected_revision:productStage.revision,token:productStage.token};
}

async function review(role) {
  phase="通过通知重新复核 "+role;
  await notice(role).click();
  await peer.waitForURL(origin+"/"+route(target,role));
  await peer.locator(".tm-document [data-team-stale]").waitFor();
  await edit().click();
  const panel=dialog(), confirm=panel.locator("[data-memory=review]"), button=panel.locator("[data-team-share]");
  if (role==="product") {
    assert.ok((await panel.locator("[data-memory=references]").textContent()).includes(newRule));
    await button.click();
    await panel.locator("[role=alert]").waitFor();
    assert.equal(stage(await preview(peer,target),role).revision,1);
    await panel.locator("[data-team-field=rules]").fill("取消后展示扣除已收包装费的可退金额。");
    await layouts("review",confirm);
  }
  if (await confirm.count()) await confirm.check();
  const [res]=await Promise.all([
    peer.waitForResponse(r=>r.url()===origin+"/api/actions" && r.request().postDataJSON().action==="save_team_output"),
    button.click(),
  ]);
  assert.equal(res.status(),200);
  await panel.waitFor({state:"hidden"});
  const current=stage((await res.json()).result,role);
  assert.equal(current.history.at(-1).reviewed,true);
  assert.equal(current.status,"shared");
  assert.equal(current.revision,2);
  await notice(role).waitFor({state:"hidden"});
  if (role==="product") assert.ok(current.references.some(r=>r.requirement===source && r.role==="product" && r.revision===2));
}

async function change(oldForm) {
  phase="原规则变化时提醒相关岗位并阻止旧表单共享";
  await peer.goto(origin+"/#home");
  await peer.locator('.nav [href="#home"][aria-current=page]').waitFor();
  assert.equal(await notice("product").count(),0);
  await share(owner,source,"product",{...original.product,rules:newRule});
  await post(peer,"save_team_output",oldForm,409);
  // The workbench must notify an already open reviewer session without a reload.
  await notice("product").waitFor();
  await layouts("workbench",peer.locator(".tm-reviews"));
  await peer.reload();
  proof.affected=[];
  for (const role of roles.slice(1)) {
    await notice(role).waitFor();
    assert.equal(await notice(role).count(),1);
    proof.affected.push(role);
  }
  assert.equal(await notice("intake").count(),0);
  await peer.goto(origin+"/"+route(source,"product"));
  await peer.locator(".tm-document").getByText(newRule,{exact:true}).waitFor();
  await layouts("notices",peer.locator(".tm-reviews"));
  for (const role of roles.slice(1)) await review(role);
  await peer.reload();
  await edit().waitFor();
  for (const role of roles) assert.equal(await notice(role).count(),0);
  const state=await preview(peer,target);
  assert.deepEqual(state.stages.map(s=>s.status),["shared","shared","shared","shared"]);
  assert.deepEqual(state.stages.map(s=>s.revision),[1,2,2,2]);
  assert.equal(state.memory.reviews.some(r=>r.requirement===target),false);
  proof.reviewed=true;
}

async function revoke() {
  phase="知识库已打开时撤权，清空旧会话";
  await peer.locator("[data-memory=open]").click();
  await dialog().locator("[data-memory=item]").first().waitFor();
  const search=dialog().locator("[data-memory=search]");
  const entries=dialog().locator("[data-memory=item]:visible");
  await search.fill("储值卡原路退回");
  assert.equal(await entries.count(),2);
  const old=entries.filter({hasText:oldRule});
  assert.match(await old.textContent(),/历史/);
  await dialog().getByRole("checkbox",{name:"仅有效来源"}).check();
  assert.equal(await entries.count(),1);
  assert.ok((await entries.textContent()).includes(newRule));
  assert.equal(await old.count(),0);
  proof.history=true;
  await search.clear();
  assert.ok((await dialog().textContent()).includes(followup.qa.scenarios));
  await post(owner,"set_access_grant",{project,kind:"member",subject:"peer",repos:["orders","refund"],environments:{}});
  await dialog().waitFor({state:"hidden"});
  await peer.locator(".tm-document .tm-restricted").waitFor();
  await peer.locator("[data-memory=open]").click();
  await dialog().locator("[data-memory=item]").first().waitFor();
  const limited=await dialog().textContent();
  assert.ok(limited.includes(newRule));
  for (const text of [original.qa.scenarios,followup.qa.scenarios,original.engineering.tasks,followup.engineering.tasks]) {
    assert.equal(limited.includes(text),false);
  }
  proof.testAccessRevoked=true;
  await post(owner,"revoke_access_grant",{project,kind:"member",subject:"peer"});
  await post(peer,"preview_team_outputs",{requirement:target,version:1},404);
  await dialog().waitFor({state:"hidden"});
  await peer.locator(".content").getByText(/超出当前授权/).waitFor();
  const text=await peer.locator("body").textContent();
  for (const value of [oldRule,newRule,decision,title]) assert.equal(text.includes(value),false);
  proof.revoked=true;
}

(async()=>{
  if (qa) fs.mkdirSync(qa,{recursive:true});
  const env=Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
  const service=spawn("python3",["-B","-c",fixture],{env,stdio:["ignore","pipe","inherit"]});
  try {
    const [message]=await Promise.race([
      once(service.stdout,"data"),once(service,"exit").then(()=>{throw Error("隔离服务启动失败")}),
    ]);
    const seed=JSON.parse(String(message));
    origin=seed.origin;
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    owner=await login(seed.owner);
    peer=await login(seed.peer);
    await setup();
    await search();
    await change(await references());
    await revoke();
    assert.deepEqual(proof.overflow,[]);
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    proof.passed=true;
    if (qa) fs.writeFileSync(path.join(qa,"proof.json"),JSON.stringify(proof,null,2)+"\n");
    console.log(JSON.stringify(proof));
  } catch (error) {
    console.error(phase,error,proof);
    if (qa && peer && !peer.isClosed()) await peer.screenshot({path:path.join(qa,"failure.png")});
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    if (service.exitCode===null && service.signalCode===null) {
      const end=once(service,"exit");
      service.kill();
      await end;
    }
  }
})();
