// Disposable two-repository product, real team workflow, Git commits and checks.
// Simulated reviewers and fixed code proposals. --qwen runs the document analysis locally.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

const fixture = String.raw`
import json, runpy, secrets, sys, tempfile, threading
from contextlib import nullcontext
from unittest.mock import patch
from rdplatform import managed_template
from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server
from tests.workspace_cleanup import cleanup_workspace

# Deterministic edits to this temporary product's service.py, never the protected checks.
features = {
    "orders": '''
def cancel(reference, total, units, accepted_at, expires_at):
    if not 0 < units <= total:
        raise ValueError("invalid cancellation")
    return {**build_record(reference, units), "remaining": total - units,
            "coupon": "bound" if units < total else ("closed" if accepted_at >= expires_at else "returned")}
''',
    "stock": '''
def release(order, seen):
    if order["reference"] in seen:
        return 0
    seen.add(order["reference"])
    return order["quantity"]
'''
}
def propose(model, requirement, base, files):
    repo = requirement["repository"]
    assert model["id"] == "fixture" and set(files) == {"service.py"}
    marker = 'return {"reference": reference, "quantity": quantity}'
    edit = dict(path="service.py", old=marker, new=marker + "\n" + features[repo])
    return {"edits": [edit]}, {"request": "fixture-" + repo}

def selection(model, request, *, authorize, timeout):
    with authorize():
        assert model["id"] == "local-qwen"
        assert request["response_format"]["json_schema"]["name"] == "document_review"
    result = dict(rules=[1,2,3], tasks={"orders":1, "stock":2}, questions=[],
                  tests={"AC-01":"orders","AC-02":"stock","AC-03":"orders"})
    return {"choices":[{"finish_reason":"stop", "message":{"content":json.dumps(result)}}]}

# The protected managed check verifies basic service compatibility. Run additional
# business assertions separately on the exact change group, without writing receipts.
def check_group(app, actor, key):
    for _ in range(15):
        if not app.dispatch.tick():
            break
    run = app.view(actor)["runs"][key]
    assert run["workflow"]["status"] == "completed", [(s["id"],s["status"],s.get("error")) for s in run["workflow"]["stages"]]
    group = run["commit_group"]
    commits = {row["repo"]:row["commit"] for row in group["commits"]}
    with app.tracked.group_snapshot(actor.workspace, commits, group=group["id"], tasks=run["tasks"]) as root:
        modules = {}
        for repo in features:
            file = root / repo / "service.py"
            assert file.read_text().rstrip() == (managed_template.STARTER_FILES["service.py"] + features[repo]).rstrip()
            modules[repo] = runpy.run_path(str(file))
        cancel, release = modules["orders"]["cancel"], modules["stock"]["release"]
        order = cancel("门店-17", 5, 3, 100, 100)
        seen = set()
        assert order["remaining"] == 2 and order["coupon"] == "bound"
        assert [release(order, seen), release(order, seen)] == [3, 0]
        assert cancel("A", 2, 2, 100, 100)["coupon"] == "closed"
        assert cancel("B", 2, 2, 99, 100)["coupon"] == "returned"
    return dict(group=group["id"], scenarios=["AC-01","AC-02","AC-03"])

temp = tempfile.TemporaryDirectory()
try:
    app = Platform(temp.name, tracked_repos={}, development_proposal=propose)
    app.models["fixture"] = dict(id="fixture", model="fixture", label="固定代码提案", provider="local",
                                 base_url="http://127.0.0.1:12345/v1", workspaces=["product-flow"])
    owner = Actor("业务负责人","product-flow","owner","owner")
    reviewer = Actor("产品评审","product-flow","editor","peer")
    a, b = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    transport = nullcontext() if sys.argv[1]=="qwen" else patch("rdplatform.model_transport.chat", side_effect=selection)
    with transport, build_server(app, 0, {a:owner,b:reviewer}) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", owner=a, peer=b)),flush=True)
            for line in sys.stdin:
                print(json.dumps(check_group(app, owner, line.strip())), flush=True)
        finally:
            server.shutdown()
            thread.join()
finally:
    cleanup_workspace(temp)
`;

const withQwen = process.argv.includes("--qwen");
const capture = process.env.PRODUCT_CAPTURE_DIR;
const proof = {isolated:true, identities:"simulated", manualConfirmation:"simulated", codeProposals:"fixtures",
  externalRelease:false, errors:[], unexpectedOrigins:[], views:[]};
const title = "门店订单部分取消";
const repos = ["orders", "stock"];
const rules = [
  "未履约商品可以按件取消，部分取消保留优惠券绑定。",
  "按请求编号去重，仅释放本次取消数量的库存。",
  "取消最后一件时，按首次受理时间判定，未过期券返还，已到期券关闭绑定。",
];
const scenarios = [
  "AC-01 门店订单五件取消三件，剩余两件并保留优惠券绑定",
  "AC-02 重复投递同一请求只释放三件库存",
  "AC-03 最后一件取消，券在首次受理时刻到期则关闭绑定，尚未到期则返还",
];
const source = ["# 业务规则",...rules.map(r=>"- "+r),"# 验收",...scenarios.map(s=>"- "+s)].join("\n");
const allocations = new Map([[2,["orders"]],[3,repos],[4,["orders"]],[6,["orders"]],[7,repos],[8,["orders"]]]);
const env = Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
env.AI_RD_QWEN_WORKSPACES = "product-flow";
env.AI_RD_QWEN_URL = withQwen ? process.env.AI_RD_QWEN_URL : "http://127.0.0.1:8795/v1";
if (withQwen) {
  assert.match(env.AI_RD_QWEN_URL, /^http:\/\/127\.0\.0\.1:\d+\/v1$/);
  if (process.env.AI_RD_QWEN_RUNTIME_DIR) env.AI_RD_QWEN_RUNTIME_DIR = process.env.AI_RD_QWEN_RUNTIME_DIR;
}
let browser, origin, owner, peer, phase="启动隔离平台";

async function login(token) {
  const page = await browser.newPage({viewport:{width:1440,height:960},locale:"zh-CN",reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",e=>proof.errors.push(e.message));
  await page.route("**/*", route=>{
    const destination = new URL(route.request().url()).origin;
    if (destination===origin) return route.continue();
    proof.unexpectedOrigins.push(destination);
    return route.abort();
  });
  const res = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
  assert.equal(res.status(),200);
  return page;
}
async function post(action,payload,page=owner,status=200) {
  const res = await page.request.post(origin+"/api/actions",{headers:{Origin:origin},data:{action,payload},timeout:120000});
  const body = await res.json();
  assert.equal(res.status(),status,action+" "+(body.error||""));
  return body.result;
}
async function click(action,target) {
  const [res] = await Promise.all([owner.waitForResponse(r=>r.url()===origin+"/api/actions" &&
    r.request().postDataJSON().action===action),target.click()]);
  const body = await res.json();
  assert.equal(res.status(),200,action+" "+(body.error||""));
  return body.result;
}
async function workspace(page=owner) {
  const res = await page.request.get(origin+"/api/workspace");
  assert.equal(res.status(),200);
  return res.json();
}

async function register() {
  phase = "登记业务线和双仓项目";
  await owner.goto(origin+"/#teams");
  const dialog = owner.locator("#dialog[open]");
  const submit = dialog.locator('[type=submit]');
  await owner.locator('[data-action="ui:team_register"]').first().click();
  await dialog.locator("[name=name]").fill("门店订单");
  await dialog.locator("[name=purpose]").fill("服务门店与顾客，覆盖订单履约、部分取消与库存核对。");
  const product = await click("register_product",submit);
  assert.deepEqual(product.positions.map(p=>p.id),["intake","product","engineering","qa"]);
  assert.ok(product.positions.every(p=>p.employees.length));
  await dialog.waitFor({state:"hidden"});
  await owner.getByRole("button",{name:"从模板创建",exact:true}).first().click();
  assert.equal(await dialog.locator("[name=product]").inputValue(),product.id);
  await dialog.locator("[name=name]").fill("门店履约");
  await dialog.locator("[name=repos]").fill(repos.join(","));
  await click("preview_project",submit);
  const project = await click("create_project",dialog.locator("[data-verb=create_project] [type=submit]"));
  await dialog.waitFor({state:"hidden"});
  assert.equal(project.onboarding.repos.length,2);
  const current = await workspace();
  const team = current.product_teams.find(t=>t.id===product.id);
  assert.deepEqual(team.projects,[project.id]);
  assert.ok(team.positions.every(p=>!p.ready.includes(project.id)));
  assert.ok(!(await workspace(peer)).product_teams.some(t=>t.id===product.id));
  for (const person of current.access.employees) {
    if (!["产品","业务系统开发","研发","测试"].includes(person.role)) continue;
    await post("set_access_grant",{project:project.id,kind:"employee",subject:person.id,repos,
      write_repos:person.role==="业务系统开发"?repos:[],environments:person.role==="测试"?{test:["test"]}:{}});
  }
  await post("set_access_grant",{project:project.id,kind:"member",subject:"peer",repos,environments:{}});
  const assigned = (await workspace()).product_teams.find(t=>t.id===product.id);
  assert.ok(assigned.positions.every(p=>p.projects[project.id].draft_ready && p.projects[project.id].execution_ready));
  proof.product = product.id;
  proof.project = project.id;
  return project;
}

async function documentToRequirement() {
  phase = "撰写门店订单部分取消文档";
  await owner.locator('.ps-space a[href="#documents/project/'+proof.project+'/new"]').first().click();
  await owner.locator(".docs-title").fill(title);
  const field = owner.locator(".docs-text[contenteditable]").first();
  await field.click();
  await field.evaluate((el,body)=>{
    const clipboardData = new DataTransfer();
    clipboardData.setData("text/plain",body);
    el.dispatchEvent(new ClipboardEvent("paste",{clipboardData,bubbles:true,cancelable:true}));
  },source);
  const doc = await click("save_document",owner.locator("[data-doc=save]"));
  assert.equal(doc.project,proof.project);
  await owner.locator(".docs-version").filter({hasText:"v1 · 已保存"}).waitFor();

  phase = "双人评审、核对分仓与需求确认";
  const key = {document:doc.id,version:doc.version};
  const {review} = await post("analyze_document",key);
  if (withQwen) {
    assert.equal(review.analysis.model,"local-qwen");
    assert.ok(review.analysis.usage.total_tokens>0);
    proof.documentAnalysis = {model:review.analysis.model,usage:review.analysis.usage};
  } else proof.documentAnalysis = "fixture";
  assert.deepEqual(review.analysis.scenarios.map(s=>s.id),["AC-01","AC-02","AC-03"]);
  const guard = {...key,digest:review.digest,comment_revision:doc.comment_revision};
  await post("approve_document",guard,peer);
  const transfer = await post("transfer_document",guard);
  const {requirement, version} = transfer.review.target;
  const req = {requirement,version};
  const state = await workspace();
  assert.equal(state.requirements[requirement].project,proof.project);
  assert.equal(state.requirements[requirement].sample,false);
  assert.equal(state.requirements[requirement].revisions[0].source,source);
  const link = state.document_links[requirement+"/"+version];
  assert.equal(link.document,doc.id);
  assert.equal(link.digest,review.digest);
  const auth = {...req,document_digest:link.confirmation};
  await post("confirm",auth,owner,409);
  const decisions = link.facts.map(f=>{
    assert.ok(allocations.has(f.start_line));
    return {decision:"adopted",repos:allocations.get(f.start_line),note:""};
  });
  const answers = link.questions.map(()=>({decision:"answered",
    note:"按请求号去重，首次受理时刻与到期时刻相同时按过期处理，部分取消不返券。"}));
  const check = await post("review_document_suggestions",{...auth,expected_revision:0,decisions,answers});
  const confirmed = await post("confirm",{...auth,check_revision:check.revision});
  assert.equal(confirmed.status,"confirmed");
  Object.assign(proof,{document:doc.id,digest:link.digest,requirement,version});
  return req;
}

async function design(req) {
  phase = "评审需求条款并批准双仓依赖";
  let view = await post("preview_requirement_design",req);
  assert.deepEqual(view.items.map(i=>i.start_line),Array.from(allocations.keys()));
  for (const row of view.items) {
    view = await post("review_requirement_item",{...req,item:row.id,decision:"adopted",
      repos:allocations.get(row.start_line), expected_revision:view.revision});
  }
  const draft = await post("save_requirement_design",{...req,expected_revision:view.revision,
    dependencies:"stock:orders",compatibility:"保留原有请求编号和数量字段",release:"外部流水线完成后由负责人核对。"});
  const approved = await post("approve_requirement_design",{...req,expected_revision:draft.revision,
    plan_sha256:draft.plan.sha256});
  assert.equal(approved.plan.status,"approved");
  assert.deepEqual(approved.plan.tasks.map(t=>[t.repo,t.requires]),[["orders",[]],["stock",["orders"]]]);
  proof.design = approved.plan.sha256;
}

async function publish(req, role, fields) {
  const board = await post("preview_team_outputs",req);
  const current = board.stages.find(row=>row.role===role);
  assert.ok(current.can_share,current.blocked);
  const next = await post("save_team_output",{...req,role,status:"shared",fields,
    expected_revision:current.revision,token:current.token});
  assert.equal(next.stages.find(row=>row.role===role).status,"shared");
  return next;
}

async function deliver(req,project,proc,read) {
  phase = "需求与产品标准产出";
  await publish(req,"intake",{scope:"仅限未履约商品行的部分取消。",changes:"补充库存和券的处理边界。",questions:"已核对首次受理时点。"});
  await publish(req,"product",{rules:rules.join("\n"),decisions:"取消最后一件时核对券到期时刻。",acceptance:scenarios.join("\n")});
  phase = "启动真实工作流和双仓 Git 检查";
  const run = await post("start_delivery",{...req,design_sha256:proof.design});
  assert.equal(run.requirement_design.sha256,proof.design);
  assert.equal(run.document_origin.digest,proof.digest);
  assert.deepEqual(run.tasks.map(t=>t.repo),repos);
  const initial = await workspace();
  const plan = initial.requirements[req.requirement].revisions[0].business_plan;
  assert.deepEqual(plan.cases.map(c=>c.id),["AC-01","AC-02","AC-03"]);
  assert.ok(!plan.blocked,plan.blocked);
  assert.equal(initial.runs[run.key].business_gate.status,"pending");
  assert.equal(initial.runs[run.key].completion.confirmation,null);
  await post("start_workflow",{run:run.key,development_model:"fixture",
    dependencies:"stock:orders",source_paths:"orders:service.py\nstock:service.py"});
  proc.stdin.write(run.key+"\n");
  const extra = await read();
  const result = (await workspace()).runs[run.key];
  const group = result.commit_group;
  assert.equal(result.workflow.status,"completed");
  assert.deepEqual(result.workflow.stages.map(s=>s.id),["product","development","review","test"]);
  assert.ok(result.workflow.stages.every(s=>s.assignee && s.accepted_at));
  assert.equal(group.id,extra.group);
  assert.deepEqual(extra.scenarios,["AC-01","AC-02","AC-03"]);
  assert.equal(group.commits.length,2);
  const gate = result.business_gate;
  assert.equal(gate.status,"passed",gate.reason);
  assert.equal(gate.group,group.id);
  assert.equal(gate.history.length,1);
  const receipt = gate.history[0];
  assert.equal(receipt.group,group.id);
  assert.deepEqual(receipt.commits,group.commits);
  assert.ok(receipt.passed);
  assert.deepEqual(receipt.results.map(c=>c.id),extra.scenarios);
  assert.ok(receipt.results.every(c=>c.passed));
  for (const item of [receipt.template.review,receipt.template.test]) {
    assert.equal(item.group,group.id);
    assert.equal(item.script_sha256,result.workflow.development.integration.sha256);
    assert.ok(item.passed);
  }
  assert.equal((await workspace(peer)).runs[run.key]?.business_gate,undefined);
  proof.businessGate = {group:gate.group,passed:receipt.results.map(c=>c.id)};
  for (const {repo,base,commit} of group.commits) {
    assert.equal(base,project.onboarding.repos.find(r=>r.name===repo).baseline);
    assert.match(commit,/^[0-9a-f]{40}$/);
    assert.notEqual(base,commit);
    assert.equal(result.tasks.find(t=>t.repo===repo).change.commit,commit);
    const check = result.validation.find(r=>r.repo===repo);
    assert.equal(check.commit,commit);
    assert.ok(check.passed);
  }
  for (const receipt of [result.integration_review,result.integration_validation]) {
    assert.ok(receipt.passed);
    assert.equal(receipt.group,group.id);
    assert.deepEqual(receipt.commits,group.commits);
    assert.equal(receipt.script_sha256,result.workflow.development.integration.sha256);
  }
  Object.assign(proof,{run:run.key,group,independentChecks:extra.scenarios,managedCheck:result.integration_review.script_sha256});
  phase = "共享研发与测试结果，复查知识权限";
  await publish(req,"engineering",{tasks:"orders 处理取消和券，stock 对释放请求去重。",
    compatibility:"原服务契约兼容。",commits:"双仓联调通过，提交组 "+group.id});
  const board = await publish(req,"qa",{scenarios:scenarios.join("\n"),
    checks:"双仓测试及独立业务断言通过，提交组 "+group.id,risks:"未连接真实门店、库存和券接口。"});
  assert.ok(board.stages.every(s=>s.status==="shared"));
  const memory = board.memory.items.filter(i=>i.current && i.requirement===req.requirement);
  assert.equal(memory.filter(i=>i.kind==="output").length,4);
  assert.ok(memory.some(i=>i.kind==="decision"));
  const receipts = memory.filter(i=>i.kind==="receipt");
  assert.deepEqual(receipts.map(r=>r.role).sort(),["engineering","qa"]);
  const verified = receipts.find(r=>r.role==="qa").fields["验证明细"];
  for (const c of receipt.results) assert.ok(verified.includes(c.id+" · "+c.repo+" 业务验收通过"));
  for (const entry of receipts) {
    assert.equal(entry.fields["提交组"],group.id);
    for (const row of group.commits) assert.ok(entry.fields["各仓提交"].includes(row.commit));
  }
  proof.memory = memory.map(i=>i.label);
  const limited = await post("preview_team_outputs",req,peer);
  assert.ok(limited.stages.filter(s=>["engineering","qa"].includes(s.role)).every(s=>s.status==="restricted"));
  assert.ok(!limited.memory.items.some(i=>i.kind==="receipt"));
  assert.ok(!JSON.stringify(limited.memory).includes(group.id));

  const scope = {product:proof.product,project:proof.project};
  const library = await post("read_product_library",scope,peer);
  assert.ok(library.items.some(row=>row.kind==="output"));
  assert.ok(!JSON.stringify(library.items).includes(group.id));
  await post("revoke_access_grant",{project:proof.project,kind:"member",subject:"peer"});
  await post("read_product_library",scope,peer,404);
  await post("set_access_grant",{project:proof.project,kind:"member",subject:"peer",repos,environments:{}});

  phase = "模拟外部上线后的人工确认";
  assert.ok(result.completion.confirmation,result.completion.reason);
  // The workflow advanced through authenticated API calls while the author was in the editor.
  await owner.goto(origin+"/?receipt=1#delivery/"+run.key);
  await owner.locator('.mc-card [data-action="ui:complete_delivery"]').click();
  const dialog = owner.locator("#dialog[open]");
  await dialog.locator("[name=note]").fill("隔离验收模拟确认，未执行外部发布。");
  const record = await click("complete_delivery",dialog.locator('[type=submit]'));
  assert.deepEqual(record.group,group);
  await owner.locator(".mc-done").waitFor();
  const done = (await workspace()).runs[run.key];
  assert.deepEqual(done.completion.current.group,group);
  assert.deepEqual(done.integration_validation,result.integration_validation);
  assert.equal(done.business_gate.status,"passed");
  assert.equal(done.business_gate.group,group.id);
  assert.equal(done.completion.confirmation,null);
  assert.equal(done.completion.current.actor.id,"owner");
}

async function inspectProduct() {
  phase = "验证已完成的产品工作空间";
  if(capture) fs.mkdirSync(capture,{recursive:true});
  const base = "#teams/"+proof.product+"/space/"+proof.project;
  const group = proof.group.id;
  for (const width of [1440,390]) {
    await owner.setViewportSize({width,height:width===390?844:960});
    for (const tab of ["overview","documents","requirements","development","tests","knowledge","delivery"]) {
      const hash = base+(tab==="overview"?"":"/"+tab);
      if (tab==="overview") await owner.goto(origin+"/"+hash);
      else await owner.locator('[data-ps-tab="'+tab+'"]').click();
      const space = owner.locator('.ps-space[data-ps-view="'+tab+'"]');
      await space.waitFor();
      if (tab==="knowledge") {
        const receipt = space.locator('[data-memory=item][data-kind=receipt]');
        await receipt.first().waitFor();
        assert.equal(await receipt.count(),2);
        assert.ok((await receipt.allTextContents()).every(text=>text.includes(group)));
      }
      if (tab==="overview") assert.equal(await space.locator("a[data-ps-role]").count(),4);
      if (tab==="documents") await space.locator('a[href="#documents/'+proof.document+'"]').waitFor();
      if (tab==="requirements") assert.ok((await space.innerText()).includes(proof.requirement));
      if (tab==="development") {
        for (const {repo,commit} of proof.group.commits) {
          const task = space.locator(".ps-task").filter({hasText:repo});
          assert.ok((await task.innerText()).includes(commit.slice(0,10)));
        }
      }
      if (tab==="tests" || tab==="delivery") {
        const run = space.locator(".ps-run");
        assert.ok((await run.innerText()).includes(tab==="tests"?"测试通过":"已上线"));
        assert.equal(await run.locator('code[title="'+group+'"]').count(),1);
        assert.equal(await run.locator('.bg-summary[data-bg-status="passed"]').count(),1);
      }
      await owner.evaluate(async()=>{
        await document.fonts.ready;
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      });
      const file = tab+"-"+width+".png";
      if(capture) await owner.screenshot({path:path.join(capture,file),animations:"disabled"});
      const size = await owner.evaluate(()=>document.documentElement.scrollWidth);
      assert.ok(size<=width,hash+" width "+size+" > "+width);
      proof.views.push({tab,width});
    }
  }
  phase = "从交付回查同版本的岗位、文档和团队知识";
  await owner.locator(".ps-run .ps-name").click();
  await owner.locator(".ps-trail a").first().click();
  await owner.locator(".ps-pin").waitFor();
  const pinned = suffix=>base+"/"+suffix+"/"+proof.requirement+"/1";
  assert.equal(new URL(owner.url()).hash,pinned("overview"));
  await owner.locator('[data-ps-role="qa"]').click();
  await owner.locator('[data-team-role="qa"][aria-current]').waitFor();
  const qaGate = owner.locator('.bg-panel[data-bg-status="passed"]');
  await qaGate.waitFor();
  assert.equal(await qaGate.locator('[data-bg-case][data-result="passed"]').count(),3);
  await owner.locator('.ps-trail a').filter({hasText:"关联文档"}).click();
  await owner.locator('.ps-doc a[href="#documents/'+proof.document+'"]').waitFor();
  assert.equal(new URL(owner.url()).hash,pinned("documents"));
  await owner.locator('[data-ps-tab="knowledge"]').click();
  const search=owner.locator("[data-ps-search]");
  await search.fill(group);
  await owner.locator('[data-memory=item][data-kind=receipt]').first().waitFor();
  assert.equal(new URL(owner.url()).hash,pinned("knowledge"));
  assert.equal(await owner.locator('[data-memory=item][data-kind=receipt]').count(),2);
  await owner.locator(".ps-pin a").click();
  await owner.locator(".ps-bar").waitFor();
  assert.equal(new URL(owner.url()).hash,base+"/knowledge");
  proof.versionTrace = true;
  await peer.goto(origin+"/"+base+"/tests");
  const limited = peer.locator('.ps-space[data-ps-view="tests"]');
  await limited.waitFor();
  assert.equal(await limited.locator(".ps-run").count(),0);
  assert.ok(!(await limited.innerHTML()).includes(group));
}

async function main() {
  const proc = spawn("python3",["-B","-c",fixture,withQwen?"qwen":"fixture"],{
    cwd:path.join(__dirname,".."),env,stdio:["pipe","pipe","inherit"]});
  const lines = createInterface({input:proc.stdout})[Symbol.asyncIterator]();
  const timeout = setTimeout(()=>proc.kill(),180000);
  const read = async()=>{
    const row = await lines.next();
    assert.ok(!row.done,"隔离平台中止");
    return JSON.parse(row.value);
  };
  try {
    const seed = await read();
    origin = seed.origin;
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    owner = await login(seed.owner);
    peer = await login(seed.peer);
    const project = await register();
    const req = await documentToRequirement();
    await design(req);
    await deliver(req,project,proc,read);
    await inspectProduct();
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
  } finally {
    if (browser) await browser.close();
    const exited = proc.exitCode===null && proc.signalCode===null ? once(proc,"exit") : null;
    proc.stdin.end();
    if (exited) await exited;
    clearTimeout(timeout);
  }
  assert.equal(proc.exitCode,0,"清理隔离平台失败");
  console.log(JSON.stringify({...proof,passed:true},null,2));
}
main().catch(error=>{ console.error(phase,error); process.exitCode=1; });
