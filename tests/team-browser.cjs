// Run with Playwright from the checkout. Each role uses local test data only.
// Pass --qwen with the local AI_RD_QWEN_URL and AI_RD_QWEN_RUNTIME_DIR to check private drafting too.
// Two separate browser sessions simulate the people reviewing the team's outputs.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const withQwen = process.argv.includes("--qwen");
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
    actors = {owner: Actor("业务线负责人", "store-demo", "owner", "owner"),
              peer: Actor("产品和测试", "store-demo", "editor", "peer")}
    with build_server(app, 0, actors) as server:
        assert server.server_address[0] == "127.0.0.1"
        assert ${withQwen ? '"local-qwen" in app.models' : "not app.models"}
        print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", owner=owner, peer=peer)), flush=True)
        server.serve_forever()
finally:
    cleanup_workspace(tmp)
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
if (withQwen) {
  assert.match(process.env.AI_RD_QWEN_URL ?? "",/^http:\/\/127\.0\.0\.1:\d+\/v1$/);
  assert.ok(process.env.AI_RD_QWEN_RUNTIME_DIR);
  env.AI_RD_QWEN_URL=process.env.AI_RD_QWEN_URL;
  env.AI_RD_QWEN_RUNTIME_DIR=process.env.AI_RD_QWEN_RUNTIME_DIR;
  env.AI_RD_QWEN_WORKSPACES="store-demo";
}
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true, identities:"simulated", emulated:true, errors:[], unexpectedOrigins:[], steps:[], views:[], overflow:[], drafts:[]};
const name = "门店售后";
const purpose = "让门店按实际未取数量退款，会员可以核对每一笔售后。";
const title = "门店自提 · 分行退款";
const repos = ["pickup", "refund"];
const source = [
  "# 业务规则",
  "- 只允许对尚未取货的商品行申请退款。退款金额按该行实付金额计算。",
  "- 重复提交同一退款请求，只生成一笔退款。",
  "# 验收",
  "- AC-01 已取货的商品行拒绝退款。",
  "- AC-02 重复请求返回首次退款编号。",
].join("\n");
const outputs = {
  intake: {
    scope:"仅处理门店自提订单的未取商品行，不改变已签收商品的售后流程。",
    changes:"新增分行退款，保留整单退款入口。",
    questions:"按行核对支付金额。跨支付渠道的退款暂不在本期处理。",
  },
  product: {
    rules:"同一退款请求只生成一笔退款，金额不得超过该行实付。",
    decisions:"超过可退金额时拒绝本次申请，并保留原支付记录。",
    acceptance:"AC-01 拒绝已取商品，AC-02 重复请求复用原编号。",
  },
  engineering: {
    tasks:"pickup 核对取货状态，refund 校验实付金额并按请求号去重。",
    compatibility:"已有整单接口保持兼容，新增的商品行编号仅用于分行退款。",
    commits:"待提交后固定两仓版本，在同一组版本上联调。",
  },
  qa: {
    scenarios:"AC-01 构造已取行申请，AC-02 用相同请求号并发提交两次。",
    checks:"尚未执行，等待研发提供同组提交。",
    risks:"重点回归支付回调乱序及整单退入口。",
  },
};
const roles = Object.keys(outputs);
const dialog = page=>page.locator("#dialog[open]");
const action = (page,verb)=>page.locator('[data-action="'+verb+'"]');
const submit = page=>dialog(page).locator("[type=submit]");
const stage = (view,role)=>view.stages.find(row=>row.role===role);
let browser, origin, owner, peer, active, phase = "启动临时服务";

async function login(token) {
  const page = await browser.newPage({locale:"zh-CN", viewport:{width:1440,height:960}, reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",error=>proof.errors.push(error.message));
  await page.route("**/*",route=>{
    const destination = new URL(route.request().url()).origin;
    if (destination===origin) return route.continue();
    proof.unexpectedOrigins.push(destination);
    return route.abort();
  });
  const res = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.equal(res.status(),200);
  return page;
}

async function verify(response,verb,status=200) {
  const body = await response.json();
  proof.steps.push([verb,response.status()]);
  assert.equal(response.status(),status,verb+" "+(body.error||""));
  return body.result;
}

async function click(page,verb,control,status=200) {
  const [res] = await Promise.all([
    page.waitForResponse(r=>r.url()===origin+"/api/actions" && r.request().postDataJSON().action===verb,
      {timeout:verb==="draft_team_output"?120000:15000}),
    control.click(),
  ]);
  return verify(res,verb,status);
}

async function post(page,verb,payload,status) {
  const response = await page.request.post(origin+"/api/actions",{
    headers:{Origin:origin},data:{action:verb,payload},
  });
  return verify(response,verb,status);
}

async function workspace(page) {
  const res = await page.request.get(origin+"/api/workspace");
  assert.equal(res.status(),200);
  return res.json();
}

async function layouts(page,label,widths=[320,390,1440]) {
  for (const width of widths) {
    await page.setViewportSize({width,height:width===320?690:width===390?844:960});
    const errors = await page.evaluate(async()=>{
      await document.fonts.ready;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      const nodes = [document.documentElement,...document.querySelectorAll(
        ".content, #dialog[open], #dialog[open] form, [data-team-inputs], [data-team-role], [data-team-save], [data-team-share]")];
      return nodes.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1)
        .map(el=>[el.tagName,el.className,el.clientWidth,el.scrollWidth]);
    });
    proof.views.push({label,width});
    if (qa) await page.screenshot({path:path.join(qa,label+"-"+width+".png"),animations:"disabled"});
    if (errors.length) proof.overflow.push({label,width,errors});
  }
}

async function createBusiness() {
  phase="登记业务线产品并接入存量项目";
  active=owner;
  await owner.goto(origin+"/#teams");
  await action(owner,"ui:team_register").click();
  await dialog(owner).locator("[name=name]").fill(name);
  await dialog(owner).locator("[name=purpose]").fill(purpose);
  await layouts(owner,"register");
  const product = await click(owner,"register_product",submit(owner));
  proof.product=product.id;
  assert.deepEqual(product.projects,[]);
  const line = (await workspace(owner)).product_teams.find(p=>p.id===product.id);
  assert.equal(line.purpose,purpose);
  assert.deepEqual(line.positions.map(p=>p.id),roles);
  assert.ok(line.positions.every(p=>p.fields.length===3 && p.employees.length));
  await action(owner,"ui:team_link").click();
  await dialog(owner).locator("[name=project]").selectOption("P-01");
  await click(owner,"link_product_project",submit(owner));
  await dialog(owner).waitFor({state:"hidden"});

  phase="同一产品下创建双仓项目";
  await owner.goto(origin+"/#projects");
  await owner.getByRole("button",{name:"从模板创建",exact:true}).click();
  await dialog(owner).locator("[name=name]").fill("自提订单退款");
  await dialog(owner).locator("[name=repos]").fill(repos.join(","));
  await dialog(owner).locator("[name=product]").selectOption(product.id);
  await click(owner,"preview_project",submit(owner));
  const project = await click(owner,"create_project",dialog(owner).locator("[data-verb=create_project] [type=submit]"));
  await dialog(owner).waitFor({state:"hidden"});
  proof.project=project.id;
  const current = await workspace(owner);
  const team = current.product_teams.find(p=>p.id===product.id);
  assert.deepEqual(team.projects.slice().sort(),["P-01",project.id].sort());
  assert.ok(team.positions.every(p=>!p.ready.includes(project.id)),"关联业务线不可代替仓库授权");
  if (withQwen) {
    for (const person of current.access.employees) {
      const environments=person.role==="测试"?{test:["read"]}:{};
      await post(owner,"set_access_grant",{project:project.id,kind:"employee",subject:person.id,repos,environments});
    }
  }
  await post(owner,"set_access_grant",{project:project.id,kind:"member",subject:"peer",repos,environments:{test:["read"]}});
  const visible = (await workspace(peer)).product_teams.find(p=>p.id===product.id);
  assert.deepEqual(visible.projects,[project.id]);
  assert.ok(!visible.positions.some(p=>p.ready.includes("P-01")));

  phase="录入并确认自提退款需求";
  await owner.locator('.top [data-action="ui:create"]').click();
  await dialog(owner).locator("[name=project]").selectOption(project.id);
  await dialog(owner).locator("[name=title]").fill(title);
  await dialog(owner).locator("[name=source]").fill(source);
  await click(owner,"preview_requirement_intake",submit(owner));
  const intake = await click(owner,"apply_requirement_intake",action(owner,"ui:apply_requirement_intake"));
  proof.requirement=intake.requirement;
  assert.equal(intake.version,1);
  await owner.waitForURL("**/#requirements/"+intake.requirement+"/1/overview");
  const revision = await click(owner,"confirm",action(owner,"confirm"));
  assert.equal(revision.source,source);
  assert.equal(revision.status,"confirmed");
  await action(owner,"ui:revise").waitFor();
  return {requirement:intake.requirement,version:1};
}

async function openRole(page,role) {
  active=page;
  // Load a fresh workspace in this session, independent of the last writer's tab.
  await page.goto("about:blank");
  const address = [proof.product,proof.requirement,1,role].join("/");
  await page.goto(origin+"/#teams/"+address);
  await page.locator('.content [data-action="ui:team_edit"]').waitFor();
  assert.equal(await page.locator("#team-requirement").inputValue(),proof.requirement);
}

async function editor(page) {
  await page.locator('.content [data-action="ui:team_edit"]').click();
  const form=dialog(page).locator("form[data-form=team-output]");
  await form.waitFor();
  return form;
}

function input(form,id) {
  return form.locator('textarea[data-team-field="'+id+'"]');
}

async function draft(page,role,form) {
  // Neither a local edit nor the candidate has entered the shared record.
  const base={requirement:proof.requirement,version:1};
  const before=stage(await post(page,"preview_team_outputs",base),role);
  const manual={intake:"questions",product:"decisions",engineering:"commits",qa:"checks"}[role];
  const marker="仅在当前页面编辑，待人工复核。";
  await input(form,manual).fill(marker);
  const result=await click(page,"draft_team_output",form.locator("[data-team-draft]"));
  assert.equal(result.model,"local-qwen");
  assert.equal(result.role,role);
  if (role==="qa" || role==="engineering") assert.equal(result.fields[manual],"");
  assert.equal(result.token,before.token);
  assert.ok(result.usage.total_tokens>0);
  assert.equal(JSON.stringify(result).includes(marker),false);
  await form.locator("[role=status]").filter({hasText:"本机已填入"}).waitFor();
  assert.equal(await input(form,manual).inputValue(),marker);
  const populated=Object.keys(outputs[role]).filter(k=>k!==manual && result.fields[k]?.trim());
  assert.ok(populated.length>0);
  for (const k of populated) assert.equal(await input(form,k).inputValue(),result.fields[k]);
  const after=stage(await post(page,"preview_team_outputs",base),role);
  assert.deepEqual(after.history,before.history);
  assert.equal(after.revision,before.revision);
  proof.drafts.push({role,model:result.model,usage:result.usage,populated,preserved:manual});
  if (role==="product") await layouts(page,"product-draft",[390,1440]);
  // The simulated reviewer applies the same independently authored text in both modes.
  for (const id of Object.keys(outputs[role])) await input(form,id).clear();
}

async function save(page,role,fields,status,upstream) {
  phase = role+" · "+status;
  await openRole(page,role);
  if (upstream) {
    const visible = page.locator(".content [data-team-inputs]");
    const text = Object.values(outputs[upstream])[0];
    await visible.getByText(text,{exact:false}).first().waitFor();
  }
  const form=await editor(page);
  if (withQwen && (upstream || status==="draft")) await draft(page,role,form);
  if (!withQwen) assert.equal(await form.locator("[data-team-draft]").count(),0);
  if (role==="intake" && status==="draft") {
    await form.locator("[data-team-fill]").click();
    const values=await form.locator("textarea[data-team-field]").evaluateAll(nodes=>nodes.map(n=>n.value));
    assert.ok(values.some(Boolean));
    for (const id of ["changes","questions"]) await input(form,id).clear();
  }
  if (role==="intake" && status==="shared" && Object.keys(fields).length===3) {
    assert.equal(await input(form,"scope").inputValue(),outputs.intake.scope);
  }
  for (const [id,value] of Object.entries(fields)) await input(form,id).fill(value);
  if (role==="intake" && status==="draft") {
    await form.locator("[data-team-share]").click();
    await form.locator("[role=alert]").waitFor();
    assert.ok(await input(form,"changes").evaluate(node=>document.activeElement===node));
    proof.incompleteBlocked=true;
  }
  if (role==="product") await layouts(page,"product-editor");
  if (role==="qa") await page.setViewportSize({width:390,height:844});
  const button=form.locator(status==="draft"?"[data-team-save]":"[data-team-share]");
  const view=await click(page,"save_team_output",button);
  await dialog(page).waitFor({state:"hidden"});
  const current = stage(view,role);
  assert.equal(current.status,status);
  const saved=current.history.at(-1);
  for (const [field,value] of Object.entries(fields)) assert.equal(saved.fields[field],value);
  assert.equal(saved.author.id,page===owner?"owner":"peer");
  if (upstream) {
    const previous=stage(view,upstream);
    assert.ok(saved.upstream.some(row=>row.role===upstream && row.revision===previous.revision));
  }
  return view;
}

function payload(base,row,fields) {
  return {...base,role:row.role,expected_revision:row.revision,token:row.token,fields,status:"shared"};
}

async function journey(base) {
  phase="未共享时不能将下游内容作为正式依据";
  const draft=await save(owner,"intake",{scope:outputs.intake.scope},"draft");
  const product=stage(draft,"product");
  assert.equal(stage(draft,"intake").history[0].fields.changes,"");
  assert.equal(product.can_share,false);
  await post(owner,"save_team_output",payload(base,product,outputs.product),409);

  await save(owner,"intake",outputs.intake,"shared");
  await save(peer,"product",outputs.product,"shared","intake");
  await save(owner,"engineering",outputs.engineering,"shared","product");
  const report=await save(peer,"qa",outputs.qa,"shared","engineering");
  assert.equal(report.requirement,base.requirement);
  assert.equal(report.version,1);
  assert.deepEqual(report.stages.map(r=>r.status),roles.map(()=>"shared"));
  assert.deepEqual(report.stages.map(r=>r.revision),[2,1,1,1]);
  proof.shared=report.stages.map(s=>({role:s.role,revision:s.revision,
    author:s.history.at(-1).author.id,upstream:s.history.at(-1).upstream}));
  await openRole(owner,"qa");
  await owner.locator(".content").getByText(outputs.qa.checks,{exact:false}).first().waitFor();
  await layouts(owner,"shared");
  await owner.locator("[data-team-role=engineering]").click();
  await owner.locator('.tm-document').getByText(outputs.engineering.tasks,{exact:true}).waitFor();
  await owner.locator("[data-team-role=qa]").click();
  await owner.locator('.tm-document').getByText(outputs.qa.checks,{exact:true}).waitFor();
  const state=await workspace(owner);
  assert.equal(state.requirements[base.requirement].revisions[0].source,source);
  assert.equal(Object.values(state.runs).some(r=>r.requirement===base.requirement),false);

  phase="上游重新共享后，旧内容及旧表单均不可直接覆写";
  const oldForm=await editor(peer);
  const unsaved="等待联调后追加支付回执。";
  await input(oldForm,"checks").fill(unsaved);
  const changed="增加线下现金订单例外，须另建人工工单。";
  const revised=await save(owner,"intake",{...outputs.intake,scope:changed},"shared");
  assert.equal(stage(revised,"intake").revision,3);
  assert.deepEqual(revised.stages.map(s=>s.status),["shared","stale","stale","stale"]);
  active=peer;
  await click(peer,"save_team_output",oldForm.locator("[data-team-share]"),409);
  await oldForm.locator("[role=alert]").waitFor();
  assert.equal(await input(oldForm,"checks").inputValue(),unsaved);
  assert.ok(await oldForm.locator("[data-team-share]").isDisabled());
  await layouts(peer,"stale-editor",[390]);
  peer.once("dialog",message=>message.accept());
  await peer.keyboard.press("Escape");
  await dialog(peer).waitFor({state:"hidden"});
  proof.oldFormBlocked=true;
  const reviewed=await post(owner,"preview_team_outputs",base);
  assert.equal(stage(reviewed,"qa").revision,1);
  assert.equal(stage(reviewed,"intake").history[1].fields.scope,outputs.intake.scope);
  await openRole(peer,"product");
  await peer.locator("[data-team-stale]").first().waitFor();
  const panel=peer.locator(".content [data-team-inputs]");
  await panel.getByText(changed,{exact:false}).first().waitFor();
  await panel.getByText(/上次引用/).click();
  await panel.getByText(outputs.intake.scope,{exact:true}).waitFor();
  await layouts(peer,"stale");
  proof.stale=reviewed.stages.filter(s=>s.status==="stale").map(s=>s.role);

  phase="撤权后的旧会话无法继续访问或写入";
  const peerBefore=await post(peer,"preview_team_outputs",base);
  const pending=payload(base,stage(peerBefore,"product"),outputs.product);
  const revokedForm=await editor(peer);
  // Keep the stale editor open until the server receives the share. A background
  // workspace refresh can otherwise discard it before the negative check runs.
  // APIRequestContext still reads the real, already revoked scope throughout.
  let resume;
  const held = new Promise(resolve=>{ resume=resolve; });
  const waitForShare = async route=>{ await held; await route.continue(); };
  await peer.route(origin+"/api/workspace",waitForShare);
  try {
    await post(owner,"revoke_access_grant",{project:proof.project,kind:"member",subject:"peer"});
    const scoped=await workspace(peer);
    assert.ok(!scoped.product_teams.some(p=>p.id===proof.product));
    assert.ok(!scoped.requirements[proof.requirement]);
    await post(peer,"preview_team_outputs",base,404);
    await post(peer,"save_team_output",pending,404);
    await click(peer,"save_team_output",revokedForm.locator("[data-team-share]"),404);
  } finally {
    resume();
    await peer.unroute(origin+"/api/workspace",waitForShare);
  }
  await dialog(peer).waitFor({state:"hidden"});
  await peer.locator(".content").getByText(/超出当前授权/).waitFor();
  assert.equal((await peer.locator(".content").innerText()).includes(purpose),false);
  assert.equal((await peer.locator(".content").textContent()).includes(title),false);
  assert.equal(await peer.getByText(changed,{exact:true}).count(),0);
  proof.revoked=true;
}

(async()=>{
  if (qa) fs.mkdirSync(qa,{recursive:true});
  const service=spawn("python3",["-B","-c",fixture],{env,stdio:["ignore","pipe","inherit"]});
  try {
    const [message]=await Promise.race([
      once(service.stdout,"data"),once(service,"exit").then(()=>{throw Error("临时服务启动失败")}),
    ]);
    const seed=JSON.parse(String(message));
    origin=seed.origin;
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    owner=await login(seed.owner);
    peer=await login(seed.peer);
    const base=await createBusiness();
    await journey(base);
    phase="检查布局、请求范围和错误";
    assert.deepEqual(proof.drafts.map(entry=>entry.role),withQwen?roles:[]);
    assert.deepEqual(proof.overflow,[]);
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    proof.passed=true;
    if (qa) fs.writeFileSync(path.join(qa,"proof.json"),JSON.stringify(proof,null,2)+"\n");
    console.log(JSON.stringify(proof));
  } catch (error) {
    console.error(phase,error,proof);
    if (qa && active && !active.isClosed()) await active.screenshot({path:path.join(qa,"failure.png")});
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
