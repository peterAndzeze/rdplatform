// Browser integration with a real isolated API, disposable Git repos and fixed model responses.
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const {createInterface}=require("node:readline");
const fs=require("node:fs");
const path=require("node:path");
const {chromium}=require("playwright");

const fixture=String.raw`
import json, secrets, sys, threading
from unittest.mock import patch
from rdplatform import managed_qwen, models
from rdplatform.domain import Actor
from rdplatform.server import build_server
from tests import test_contract_journey as journey

rule = "BR-02 券状态以首次受理时间为准。"
proposal = "# 术语\n术语【计券时点】指支付回执时间。\n\n# 业务规则\nBR-02 券状态以计券时点为准。\n"
journey.SOURCE = "# 业务规则\n"+rule+"\n"+journey.SOURCE
journey.SOURCES["orders"] += '''
def cancel(request):
    action = "closed" if request["paid_at"] >= request["expires_at"] else "returned"
    return action
'''
journey.JOINT = journey.JOINT.replace("print(json.dumps", '''
assert modules["orders"]["cancel"]({"paid_at":120,"accepted_at":99,"expires_at":100})=="returned"
assert modules["orders"]["cancel"]({"paid_at":99,"accepted_at":100,"expires_at":100})=="closed"
print(json.dumps''')

def reply(model, request, *, authorize, timeout):
    with authorize():
        assert model["id"] == "local-qwen"
    return dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(dict(field="accepted_at"))))],
                usage=dict(total_tokens=72))

class Journey(journey.ContractJourneyTests):
    def propose(self, model, requirement, base, files):
        edits, receipt = super().propose(model, requirement, base, files)
        assert model["id"]=="local-qwen"
        if requirement["repository"]=="orders":
            repair, = requirement["rule_repairs"]
            assert repair["path"]=="api.py" and repair["actual"]=="paid_at" and repair["expected"]=="accepted_at"
            edits["edits"].append(dict(path=repair["path"], old=repair["original"], new=repair["replacement"]))
        else:
            assert "rule_repairs" not in requirement
        return edits, receipt

    def deliver(self,key):
        self.act("start_workflow", run=key, development_model="local-qwen", dependencies=journey.DEPS,
                 source_paths="orders:api.py\norders:openapi.json\nstock:api.py\nstore:api.py")
        for _ in range(15):
            if not self.platform.dispatch.tick():
                break
        return self.platform.view(self.owner)["runs"][key]

    def setup_rules(self):
        self.version=2
        old=dict(requirement=self.req, version=1)
        self.act("confirm", **old)
        for i,fields in enumerate([dict(scope="部分取消",changes="返券时点",questions="限到店"),
                                   dict(rules=rule,decisions="保留原判断",acceptance="库存只释放一次")]):
            row=self.act("preview_team_outputs", **old)["stages"][i]
            self.act("save_team_output", **old, role=row["role"], status="shared", fields=fields,
                     token=row["token"], expected_revision=row["revision"])
        self.act("revise", requirement=self.req, source=proposal+"# 验收"+journey.SOURCE.split("# 验收",1)[1])
        self.key=dict(requirement=self.req, version=self.version)
        self.act("confirm", **self.key)
        return self.act("preview_team_outputs", **self.key)["product"]

    def plan(self):
        view=self.act("preview_requirement_design", **self.key)
        for item in view["items"]:
            view=self.act("review_requirement_item", **self.key, expected_revision=view["revision"], item=item["id"],
                          catalog_sha256=view["catalog"]["sha256"], decision="adopted", repos=item["proposed_repos"] or ["orders"])
        draft=self.act("save_requirement_design", **self.key, expected_revision=view["revision"],
                       dependencies=journey.DEPS, compatibility="保留 409 约定", release="由外部流水线处理")
        digest=draft["plan"]["sha256"]
        self.act("approve_requirement_design", **self.key, expected_revision=draft["revision"], plan_sha256=digest)
        self.run_key=self.act("start_delivery", **self.key, design_sha256=digest)["key"]
        return self.run_key

def send(**kwargs):
    print(json.dumps(kwargs), flush=True)

case=Journey()
try:
    case.setUp()
    app=case.platform
    app.models.clear()
    app.models["local-qwen"]=dict(id="local-qwen", label="本机模型", provider="local", runtime=managed_qwen.RUNTIME,
        runtime_dir="/private/tmp/example", model=models.QWEN_MODEL, base_url="http://127.0.0.1:8795/v1", workspaces=["lab"])
    team=case.setup_rules()
    key,restricted=secrets.token_urlsafe(36),secrets.token_urlsafe(36)
    member=Actor("产品助理","lab","editor","limited")
    with patch("rdplatform.model_transport.chat", side_effect=reply), build_server(app,0,{key:case.owner,restricted:member}) as server:
        case.act("set_access_grant", project=case.project, kind="member", subject="limited", repos=list(journey.SOURCES), environments={})
        thread=threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            send(origin="http://127.0.0.1:%d" % server.server_port, key=key,restricted=restricted,team=team,**case.key)
            for line in sys.stdin:
                if line.strip()=="plan":
                    send(run=case.plan())
                elif line.strip()=="deliver":
                    run=case.deliver(case.run_key)
                    assert run["workflow"]["status"]=="completed" and run["release_evidence"]["passed"]
                    send(group=run["commit_group"]["id"])
                else:
                    break
        finally:
            server.shutdown()
            thread.join()
finally:
    case.doCleanups()
`;

const qa=process.env.RD_QA_DIR;
const proof={isolated:true,identities:"simulated",models:"fixed",git:true,emulated:true,views:[],errors:[],unexpectedOrigins:[],overflow:[]};
let browser,origin,primary;
async function login(key) {
  const page=await browser.newPage({locale:"zh-CN",viewport:{width:1440,height:960},reducedMotion:"reduce"});
  page.setDefaultTimeout(10000);
  page.on("pageerror",e=>proof.errors.push(e.message));
  await page.route("**/*",r=>{
    const site=new URL(r.request().url()).origin;
    if(site===origin) return r.continue();
    proof.unexpectedOrigins.push(site);
    return r.abort();
  });
  const response=await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token:key}});
  assert.equal(response.status(),200);
  return page;
}

async function submit(action,selector) {
  const [response]=await Promise.all([
    primary.waitForResponse(r=>r.url()===origin+"/api/actions" && r.request().postDataJSON().action===action),
    primary.locator(selector).click()
  ]);
  const body=await response.json();
  assert.equal(response.status(),200,action+" "+(body.error||""));
  return {...body.result,requested:response.request().postDataJSON()};
}

async function layouts(label,selector) {
  for (const width of [320,390,1440]) {
    await primary.setViewportSize({width,height:width===320?690:width===390?844:960});
    const target=primary.locator(selector);
    await target.waitFor();
    await target.evaluate(node=>node.scrollIntoView({block:"center"}));
    const errors=await primary.evaluate(async()=>{
      await document.fonts.ready;
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      const nodes=[document.documentElement,...document.querySelectorAll(".tm-code,.tm-code *,[data-rule],.tm-rule-source,dialog[open]")];
      return nodes.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1)
        .map(el=>[el.tagName,el.className,el.clientWidth,el.scrollWidth]);
    });
    proof.views.push({label,width});
    if (errors.length) proof.overflow.push({label,width,errors});
    if (qa) await primary.screenshot({path:path.join(qa,label+"-"+width+".png"),animations:"disabled"});
  }
}

(async()=>{
  if (qa) fs.mkdirSync(qa,{recursive:true});
  const env=Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
  const proc=spawn("python3",["-B","-c",fixture],{env,stdio:["pipe","pipe","inherit"]});
  const timer=setTimeout(()=>proc.kill(),90000);
  const messages=createInterface({input:proc.stdout})[Symbol.asyncIterator]();
  async function next(command) {
    if(command) proc.stdin.write(command+"\n");
    const message=await messages.next();
    assert.ok(!message.done,"fixture exited during "+(command||"initial setup"));
    return JSON.parse(message.value);
  }
  try {
    const seed=await next();
    origin=seed.origin;
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    primary=await login(seed.key);
    const url=origin+"/#teams/"+[seed.team,seed.requirement,seed.version,"product"].join("/");
    await primary.goto(url);
    const source=primary.locator("[data-rule=conflict] .tm-rule-source");
    await source.locator("summary").click();
    assert.match(await source.innerText(),/第 2、5 行/);
    assert.match(await source.innerText(),/计券时点.*支付回执时间/);
    await layouts("source","[data-rule=conflict]");
    await primary.locator("[data-rule=resolve]").click();
    await primary.locator("#dialog .tm-rule-source summary").click();
    await primary.locator("#dialog [value=old]").check();
    await primary.locator("#dialog [name=reason]").fill("回执可能延迟，仍以首次受理时点判断。");
    await layouts("decide","#dialog[open]");
    const result=await submit("resolve_team_rule","[data-rule=submit]");
    assert.equal(result.governance.conflicts[0].decision.choice,"old");
    proof.source=true;
    const {run}=await next("plan");
    await primary.reload();
    await primary.locator("[data-code=scan]").waitFor();
    const check=await submit("audit_rule_code","[data-code=scan]");
    const {implementation:impl}=check;
    const replay=await primary.request.post(origin+"/api/actions",{headers:{Origin:origin},data:check.requested});
    assert.equal(replay.status(),409);
    proof.replayBlocked=true;
    assert.equal(impl.status,"repair");
    assert.equal(impl.findings.length,1);
    const [row]=impl.findings;
    const panel=primary.locator("[data-code=panel]");
    await panel.locator(".tm-code-finding summary").click();
    const text=await panel.innerText();
    for (const part of ["orders","api.py:"+row.line,row.commit,"accepted_at","paid_at","研发","测试"]) assert.ok(text.includes(part),part);
    assert.equal(await panel.locator("a").getAttribute("href"),"#delivery/"+run);
    assert.equal(await panel.locator("[data-code=retest]").count(),0);
    await layouts("repair","[data-code=panel]");
    proof.repair=true;
    const limited=await login(seed.restricted);
    await limited.goto(url);
    await limited.locator(".tm-document").waitFor();
    assert.equal(await limited.locator("[data-code=panel]").count(),0);
    assert.ok(!(await limited.locator(".content").innerText()).includes(row.commit));
    proof.restricted=true;
    const {group}=await next("deliver");
    await primary.reload();
    const retested=await submit("retest_rule_code","[data-code=retest]");
    assert.equal(retested.implementation.status,"verified");
    assert.equal(retested.implementation.group,group);
    assert.equal(retested.implementation.commits.length,3);
    await panel.locator(".tm-code-group summary").click();
    assert.ok((await panel.innerText()).includes(group));
    assert.match(await panel.innerText(),/复验位置 · api.py:\d+/);
    await layouts("verified","[data-code=panel]");
    proof.retested=true;
    for(const key of ["errors","overflow","unexpectedOrigins"]) assert.deepEqual(proof[key],[]);
    proof.passed=true;
    if(qa) fs.writeFileSync(path.join(qa,"proof.json"),JSON.stringify(proof,null,2)+"\n");
    console.log(JSON.stringify(proof));
  } catch(e) {
    console.error(e,proof);
    if (qa && primary && !primary.isClosed()) await primary.screenshot({path:path.join(qa,"failure.png")});
    process.exitCode=1;
  } finally {
    if(browser) await browser.close();
    if(proc.exitCode===null && proc.signalCode===null) {
      const done=once(proc,"exit");
      proc.stdin.end();
      await done;
    }
    clearTimeout(timer);
  }
})();
