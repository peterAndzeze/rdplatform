// Isolated sessions and local HTTP only. No external model, Git remote or live workspace.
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
    members = {"owner": ("业务线负责人","owner"), "reviewer": ("独立复核人","owner"),
               "author": ("规则申请人","editor"), "recipient": ("门店客服产品岗","editor"), "other": ("独立项目成员","editor")}
    tokens = {k: secrets.token_urlsafe(36) for k in members}
    actors = {tokens[k]: Actor(name, "team-rules", role, k) for k,(name,role) in members.items()}
    with build_server(app, 0, actors) as server:
        assert not app.models and server.server_address[0] == "127.0.0.1"
        print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", **tokens)), flush=True)
        server.serve_forever()
finally:
    cleanup_workspace(tmp)
`;

const qa=process.env.RD_QA_DIR;
const proof={isolated:true,identities:"simulated",emulated:true,errors:[],unexpectedOrigins:[],views:[],overflow:[]};
let browser,origin,owner,reviewer,author,recipient,other,active,product,phase="启动隔离服务";

const dialog=page=>page.locator("#dialog[open]");
const rule=(page,key)=>page.locator('[data-rule="'+key+'"]');
const edit=page=>page.locator('.content [data-action="ui:team_edit"]');
const route=({requirement,version},role="product")=>"#teams/"+[product,requirement,version,role].join("/");
const preview=(page,req)=>post(page,"preview_team_outputs",req);
const stage=(board,role)=>board.stages.find(t=>t.role===role);

async function login(token) {
  const page=await browser.newPage({locale:"zh-CN",viewport:{width:1440,height:960},reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",error=>proof.errors.push(error.message));
  await page.route("**/*",r=>{
    const destination=new URL(r.request().url()).origin;
    if (destination===origin) return r.continue();
    proof.unexpectedOrigins.push(destination);
    return r.abort();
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

async function submit(page,action,button=rule(page,"submit")) {
  const [response]=await Promise.all([
    page.waitForResponse(r=>r.url()===origin+"/api/actions" && r.request().postDataJSON().action===action),
    button.click()
  ]);
  const body=await response.json();
  assert.equal(response.status(),200,action+" "+(body.error||""));
  await dialog(page).waitFor({state:"hidden"});
  return body.result;
}

async function layouts(page,label,anchor) {
  for (const width of [320,390,1440]) {
    await page.setViewportSize({width,height:width===320?690:width===390?844:960});
    if (width===1440) await page.evaluate(()=>window.scrollTo(0,0));
    await anchor.scrollIntoViewIfNeeded();
    const errors=await page.evaluate(async()=>{
      await document.fonts.ready;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      const nodes=[document.documentElement,...document.querySelectorAll(
        ".content, #dialog[open], #dialog[open] form, [data-rule], [data-memory], [data-team-share]")];
      return nodes.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1)
        .map(el=>[el.tagName,el.dataset.rule||el.dataset.memory||el.className,el.clientWidth,el.scrollWidth]);
    });
    proof.views.push({label,width});
    if (errors.length) proof.overflow.push({label,width,errors});
    if (qa) await page.screenshot({path:path.join(qa,label+"-"+width+".png"),animations:"disabled"});
  }
}

async function create(project,title,source) {
  const row=await post(owner,"create_requirement",{project,title,source});
  const base={requirement:row.id,version:1};
  await post(owner,"confirm",base);
  return base;
}

async function form(page,req,role,fields) {
  const s=stage(await preview(page,req),role);
  return {...req,role,status:"shared",fields,expected_revision:s.revision,token:s.token};
}

async function share(page,req,role,fields) {
  return post(page,"save_team_output",await form(page,req,role,fields));
}

async function open(page,req) {
  active=page;
  await page.goto(origin+"/"+route(req));
  await page.locator('.content [data-memory=open]').waitFor();
}

const previousRule="BR-02 券状态以首次受理时间为准。";
const currentRule="BR-02 券状态以支付回执时间为准。";
const reason="结算按支付回执时间锁定券状态，避免跨日口径不一致。";
const scope="仅适用于门店自提最后一件取消时的优惠券判定。";
const keyword="优惠券";
const sourceTitle="门店订单部分取消";
const confidential="来源项目内评审说明";
const intake={scope:"取消最后一件商品时核实券状态。",changes:"核对返券判定时点。",questions:"不涉及已取货订单。"};
const decisions="同一请求仅返一次券。";
const acceptance="AC-03 跨日重试沿用首次处理结果。";
const targetFields={rules:"展示优惠券的可用状态。",decisions:"沿用团队规则核对状态。",acceptance:"AC-01 按订单号查询优惠券。"};
let sourceProject,targetProject,current,target,unrelated,excluded,independent;

async function setup() {
  phase="隔离业务线，登记三个项目和五个账号";
  product=(await post(owner,"register_product",{name:"门店售后",purpose:"门店订单取消与返券",projects:[]})).id;
  async function project(name,subjects) {
    const id=(await post(owner,"create_project",{product,name,mode:"existing",repos:"orders,coupons"})).id;
    for (const subject of subjects) await post(owner,"set_access_grant",
      {project:id,kind:"member",subject,repos:["orders","coupons"],environments:{test:["read"]}});
    return id;
  }
  sourceProject=await project("自提售后源项目",["author"]);
  targetProject=await project("门店客服",["author","recipient"]);
  independent=await project("会员商城",["other"]);

  phase="同一项目同名后续需求，产品规则时点冲突";
  const base=await create(sourceProject,sourceTitle,"# 业务规则\n"+previousRule);
  await share(owner,base,"intake",intake);
  await share(owner,base,"product",{rules:previousRule,decisions,acceptance});
  current=await create(sourceProject,sourceTitle+"时间口径调整","# 业务规则\n"+currentRule);
  await share(author,current,"intake",intake);
  const title="门店优惠券查询", body="支持售后客服按订单号查询优惠券。";
  target=await create(targetProject,title,body);
  unrelated=await create(targetProject,"退款通知","给顾客发送退款进度提醒。");
  excluded=await create(independent,title,body);
  await share(recipient,target,"intake",intake);
  await open(author,current);
}

async function resolve() {
  phase="两条原文并排核对，裁决前不能共享冲突产品规则";
  const board=await preview(author,current);
  assert.equal(board.governance?.conflicts?.length,1,"应识别相同编号下的规则冲突");
  const conflict=board.governance.conflicts[0];
  assert.equal(conflict.decision,null);
  assert.equal(stage(board,"product").can_share,false);
  await post(author,"save_team_output",await form(author,current,"product",{rules:currentRule,decisions,acceptance}),409);
  const panel=rule(author,"conflict");
  await panel.waitFor();
  for (const text of ["首次受理时间","支付回执时间"]) assert.ok((await panel.innerText()).includes(text));
  assert.equal(await rule(author,"promote").count(),0);
  await layouts(author,"conflict",panel);
  await rule(author,"resolve").click();
  const modal=dialog(author);
  await modal.locator('input[name=choice][value=new]').check();
  await modal.locator('[name=reason]').fill(reason);
  await layouts(author,"decision",modal.locator("[data-form=team-rule]"));
  const result=await submit(author,"resolve_team_rule");
  const row=result.governance.conflicts[0].decision;
  assert.equal(row.choice,"new");
  assert.equal(row.reason,reason);
  assert.match(row.rule,/支付回执时间/);
  await edit(author).click();
  await rule(author,"insert").click();
  assert.equal((await modal.locator("[data-team-field=rules]").inputValue()).trim(),row.rule);
  await modal.locator("[data-team-field=decisions]").fill(confidential);
  await modal.locator("[data-team-field=acceptance]").fill(acceptance);
  await submit(author,"save_team_output",modal.locator("[data-team-share]"));
  proof.conflict=true;
  proof.decision={choice:row.choice,rule:row.rule,revision:row.revision};
}

function released(board) {
  return stage(board,"product").references.filter(x=>x.kind==="promotion");
}

function verifyIsolation(board) {
  const text=JSON.stringify(board);
  for (const hidden of [sourceProject,current.requirement,sourceTitle,confidential,previousRule,reason])
    assert.equal(text.includes(hidden),false,"目标项目不应包含来源详情");
}

async function promote() {
  phase="仅授权产品项目可申请，待审不可引用且禁止申请人自批";
  await rule(author,"promote").click();
  const modal=dialog(author);
  await modal.locator("select[name=target]").selectOption(targetProject);
  await modal.locator("[name=scope]").fill(scope);
  await modal.locator("[name=keyword]").fill(keyword);
  await layouts(author,"proposal",modal.locator("[data-form=team-rule]"));
  const result=await submit(author,"propose_team_rule");
  const pending=result.governance.promotions.find(p=>p.target===targetProject);
  assert.equal(pending.status,"pending");
  assert.equal(pending.can_review,false);
  await author.locator('.content [data-rule=promotion][data-status=pending]').waitFor();
  assert.equal(await rule(author,"promote").count(),0);
  await post(author,"propose_team_rule",{...current,token:result.governance.token,
    conflict:result.governance.conflicts[0].id,target:targetProject,scope,keyword},409);
  proof.duplicateBlocked=true;
  await post(author,"review_team_rule",{...current,token:result.governance.token,
    promotion:pending.id,action:"approve",note:"申请人不能复核自己的申请。"},403);
  const limited=await preview(recipient,target);
  verifyIsolation(limited);
  assert.ok(!JSON.stringify(limited).includes(scope));
  assert.deepEqual(released(limited),[]);
  proof.pendingBlocked=proof.editorApprovalBlocked=true;

  phase="独立负责人核对并批准";
  await open(reviewer,current);
  const pendingCard=reviewer.locator('.content [data-rule=promotion][data-status=pending]');
  await pendingCard.waitFor();
  assert.ok((await pendingCard.textContent()).includes(scope));
  await pendingCard.locator("[data-rule=approve]").click();
  await dialog(reviewer).locator("[name=note]").fill("已对照门店自提订单口径，仅批准上述适用范围。");
  await layouts(reviewer,"approval",dialog(reviewer).locator("[data-form=team-rule]"));
  const decision=await submit(reviewer,"review_team_rule");
  const approved=decision.governance.promotions.find(p=>p.id===pending.id);
  assert.equal(approved.status,"active");
  assert.notDeepEqual(approved.applicant,approved.reviewer);
  proof.approved=true;
}

async function verifyTarget() {
  phase="目标项目按关键词引用，不暴露来源元数据";
  await post(recipient,"preview_team_outputs",current,404);
  const nonmatch=await preview(recipient,unrelated);
  assert.deepEqual(released(nonmatch),[]);
  const independent=await preview(other,excluded);
  assert.deepEqual(released(independent),[]);
  assert.ok(!JSON.stringify(independent).includes(scope));
  await open(recipient,target);
  const panel=recipient.locator('.content [data-memory=reference][data-kind=promotion]');
  await panel.waitFor();
  if (!await panel.evaluate(node=>node.open)) await panel.locator("summary").first().click();
  assert.equal(await panel.locator("[data-memory=source]").count(),0);
  assert.ok((await panel.textContent()).includes(scope));
  await layouts(recipient,"reference",panel);
  const board=await preview(recipient,target);
  verifyIsolation(board);
  const refs=released(board);
  assert.equal(refs.length,1);
  assert.equal(refs[0].fields["业务规则"],proof.decision.rule);
  assert.equal(refs[0].fields["适用范围"],scope);
  const saved=await share(recipient,target,"product",targetFields);
  assert.ok(stage(saved,"product").history.at(-1).references.some(ref=>ref.digest===refs[0].digest));
  proof.keywordScoped=proof.projectScoped=proof.redacted=proof.cited=true;
}

async function revoke() {
  phase="撤销查看权限，收回已打开的跨项目知识及旧表单";
  await post(owner,"set_access_grant",{project:targetProject,kind:"member",subject:"other",
    repos:["orders","coupons"],environments:{test:["read"]}});
  await open(other,target);
  const old=await form(other,target,"product",targetFields);
  await other.locator(".content [data-memory=open]").click();
  const library=dialog(other);
  const entry=library.locator('[data-memory=item][data-kind=promotion]');
  await entry.waitFor();
  assert.equal(await entry.locator("[data-memory=source]").count(),0);
  assert.ok((await entry.textContent()).includes(scope));
  await post(owner,"revoke_access_grant",{project:targetProject,kind:"member",subject:"other"});
  await post(other,"preview_team_outputs",target,404);
  await post(other,"save_team_output",old,404);
  await library.waitFor({state:"hidden"});
  await other.locator(".content").getByText(/超出当前授权/).waitFor();
  const text=await other.locator("body").textContent();
  assert.ok(!text.includes(scope));
  assert.ok(!text.includes(proof.decision.rule));
  proof.revoked=true;
}

async function review() {
  active=recipient;
  phase="来源变化引起自动失效和目标复核，旧表单不可提交";
  const pending=await form(recipient,target,"product",targetFields);
  await recipient.goto(origin+"/#home");
  const notice=recipient.locator('[data-memory=notice][href="'+route(target)+'"]');
  await recipient.locator('.nav [href="#home"][aria-current=page]').waitFor();
  assert.equal(await notice.count(),0);
  await share(author,current,"product",{rules:proof.decision.rule,decisions:"重新核定适用范围。",acceptance});
  await post(recipient,"save_team_output",pending,409);
  const board=await preview(recipient,target);
  verifyIsolation(board);
  assert.deepEqual(released(board),[]);
  assert.ok(!JSON.stringify(board).includes(proof.decision.rule));
  assert.equal(stage(board,"product").status,"stale");
  await notice.waitFor();
  await notice.click();
  await recipient.waitForURL(origin+"/"+route(target));
  await recipient.locator(".tm-document [data-team-stale]").waitFor();
  await edit(recipient).click();
  const modal=dialog(recipient);
  const check=modal.locator("[data-memory=review]");
  await modal.locator("[data-team-share]").click();
  await modal.locator("[role=alert]").waitFor();
  await layouts(recipient,"recheck",check);
  await check.check();
  await modal.locator("[data-team-field=decisions]").fill("原引用已失效，须另行确认券状态。");
  const result=await submit(recipient,"save_team_output",modal.locator("[data-team-share]"));
  const latest=stage(result,"product").history.at(-1);
  assert.equal(latest.reviewed,true);
  assert.deepEqual(latest.references,[]);
  await recipient.reload();
  await edit(recipient).waitFor();
  assert.equal(await notice.count(),0);
  proof.oldFormBlocked=proof.stale=proof.reviewed=true;
}

async function independentReview() {
  phase="项目管理员也不可批准自己的申请，其他负责人可驳回";
  const {governance}=await preview(owner,current);
  const conflict=governance.conflicts[0];
  assert.equal(governance.promotions.find(p=>p.target===targetProject).status,"stale");
  const proposed=await post(owner,"propose_team_rule",{...current,token:governance.token,
    conflict:conflict.id,target:independent,scope,keyword});
  const row=proposed.governance.promotions.find(p=>p.target===independent);
  assert.equal(row.status,"pending");
  assert.equal(row.can_review,false);
  await post(owner,"review_team_rule",{...current,token:proposed.governance.token,
    promotion:row.id,action:"approve",note:"负责人也不能自批。"},403);
  active=reviewer;
  await reviewer.reload();
  await reviewer.locator('.content [data-rule=promotion][data-status=pending] [data-rule=reject]').click();
  await dialog(reviewer).locator("[name=note]").fill("会员商城售后规则独立，不沿用门店自提时点。");
  const result=await submit(reviewer,"review_team_rule");
  assert.equal(result.governance.promotions.find(p=>p.id===row.id).status,"rejected");
  assert.deepEqual(released(await preview(other,excluded)),[]);
  proof.selfApprovalBlocked=proof.rejected=true;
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
    reviewer=await login(seed.reviewer);
    author=await login(seed.author);
    recipient=await login(seed.recipient);
    other=await login(seed.other);
    await setup();
    await resolve();
    await promote();
    await verifyTarget();
    await revoke();
    await review();
    await independentReview();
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
