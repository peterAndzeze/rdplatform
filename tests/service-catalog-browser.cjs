// Local three-repository, two-version browser acceptance. Uses disposable Git fixtures and a simulated owner.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {once} = require("node:events");
const {spawn} = require("node:child_process");
const {chromium} = require("playwright");

const fixture = String.raw`
import secrets,sys
from pathlib import Path
from rdplatform.domain import Actor
from rdplatform.git_workspace import GitWorkspace
from rdplatform.platform import Platform
from rdplatform.server import build_server
from rdplatform.tracked import RepoBinding

base=Path(sys.argv[1]).resolve()
repos={}
files={
    "order-api": ("routes.py", '@router.post("/orders/cancel")\ndef cancel():\n    bus.publish("order.cancelled", event)\n'),
    "stock": ("Inventory.java", '@RequestMapping("/inventory")\nclass Inventory {\n  @PostMapping("/return")\n  @KafkaListener(topics = "order.cancelled")\n}\n'),
    "audit": ("client.ts", 'axios.post("/inventory/return", receipt);\n')
}
for name,(file,body) in files.items():
    repo=base/name
    repo.mkdir()
    GitWorkspace.git(repo, "init", "--initial-branch=main")
    (repo/file).write_text(body)
    (repo/"CODEOWNERS").write_text("* @retail/"+name+"\n")
    (repo/"schema.sql").write_text("CREATE TABLE "+name.replace("-","_")+"_history (id bigint);\n")
    GitWorkspace.git(repo,"add",".")
    GitWorkspace.git(repo,"commit","-m","initial")
    repos["acceptance",name]=RepoBinding(repo, ())
platform=Platform(base/"state",tracked_repos=repos)
token=secrets.token_urlsafe(32)
server=build_server(platform,0,{token:Actor("验收负责人","acceptance","owner","acceptance-owner")},token)
print("http://127.0.0.1:%s/"%server.server_port,flush=True)
server.serve_forever()
`;

async function main(){
  const temp = fs.mkdtempSync(path.join(os.tmpdir(),"catalog-ui-"));
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("AI_RD_")));
  const server = spawn("python3",["-B","-c",fixture,temp],{env,cwd:path.join(__dirname,".."),stdio:["ignore","pipe","inherit"]});
  const timeout = setTimeout(()=>server.kill(),15000);
  let browser;
  try {
    let url="";
    for await (const chunk of server.stdout) {url+=chunk; if (url.includes("\n")) break;}
    clearTimeout(timeout);
    url=url.trim();
    assert.match(url,/^http:\/\/127\.0\.0\.1:\d+\/$/);
    browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    const page=await browser.newPage({viewport:{width:1330,height:980}});
    page.setDefaultTimeout(7500);
    const errors=[];
    page.on("pageerror",e=>errors.push(e.message));
    page.on("console",m=>{if(m.type()==="error")errors.push(m.text())});
    const dialog=page.locator("dialog[open]");
    const button=(label,scope=page)=>scope.getByRole("button",{name:label,exact:true});
    const take=async name=>{
      if(process.env.RD_QA_DIR)await page.screenshot({path:path.join(process.env.RD_QA_DIR,name+".png")});
    };
    const width=async width=>{
      await page.setViewportSize({width,height:width===390?900:980});
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
      assert.ok(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1 && document.documentElement.scrollWidth<=innerWidth),
        "dialog overflow at "+width);
    };
    await page.goto(url+"#projects");
    await button("接入已有业务").click();
    await dialog.getByLabel("项目名称").fill("门店履约与对账");
    await dialog.getByLabel("仓库名称").fill("order-api,stock,audit");
    await button("预览基线").click();
    await button("确认接入").click();
    await button("服务核对 · 0/3").click();
    for(const [repo,scope] of [["order-api","订单行、取消申请"],["stock","门店库存和冲回流水"],["audit","售后核对记录"]]){
      if(repo!=="order-api")await button(repo,dialog).click();
      await dialog.getByText("@retail/"+repo,{exact:true}).waitFor();
      await button("填入负责人").click();
      if(repo==="order-api"){
        await button("stock",dialog).click();
        await button("放弃修改并切换到 stock").waitFor();
      }
      assert.equal(await dialog.getByLabel("服务负责人").inputValue(),"@retail/"+repo);
      await dialog.getByLabel("部署环境").fill("门店测试环境");
      await dialog.getByLabel("数据范围").fill(scope);
      const choices=dialog.getByRole("checkbox");
      assert.equal(await dialog.locator("input:checked").count(),0);
      for(const choice of await choices.all())await choice.check();
      await dialog.locator("#catalog-query").fill("数据表");
      assert.equal(await dialog.locator(".sc-fact:visible").count(),1);
      await dialog.locator("#catalog-query").clear();
      await button("保存服务核对").click();
      await dialog.locator(".sc-ok").waitFor();
      assert.equal(await dialog.locator("input:checked").count(),repo==="audit"?2:3);
    }
    assert.equal(await dialog.locator(".sc-edge").count(),2);
    await button("stock",dialog).click();
    await dialog.getByText("@retail/stock",{exact:true}).waitFor();
    await take("catalog-desktop");
    await width(330);
    await width(390);
    assert.ok(await button("保存服务核对").evaluate(btn=>{
      const b=btn.getBoundingClientRect();
      return btn===document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);
    }));
    await take("catalog-mobile");
    await width(1330);
    await button("关闭",dialog).click();
    await button("服务核对 · 3/3").waitFor();
    await button("新建需求",page.getByRole("row").filter({hasText:"order-api"})).click();
    await dialog.getByLabel("需求标题").fill("部分取消后按行冲回可用库存");
    const source="# 业务规则\n- BR-01 收到 order.cancelled 后，按行核对数量。\n# 验收\n- AC-03 调用 POST /inventory/return 返还库存。\n# 待确认\n- 重复通知是否再次冲回？";
    await dialog.getByLabel("需求原文").fill(source);
    await button("核对需求").click();
    await button("确认新建需求").click();
    let previousRun;
    for (const version of [1,2]) {
      if (version===2){
        await button("创建修订").click();
        await dialog.getByLabel("需求原文").fill(source.replace("返还库存","仅返还未核销行的库存"));
        await button("保存",dialog).click();
        await button("确认 v2").waitFor();
        const draftURL=page.url();
        await button("需求核对与设计").click();
        const prior=dialog.locator("[data-migration-preview]");
        await prior.getByText(/确认新版会归档上版交付/).waitFor();
        await prior.getByRole("link",{name:"查看 v1 交付任务"}).click();
        await page.getByRole("heading",{name:"交付中心",exact:true}).waitFor();
        assert.equal(page.url(),url+"#delivery/"+previousRun);
        await page.goto(draftURL);
      }
      await button("确认 v"+version).click();
      await page.getByText("当前已确认版本 v"+version,{exact:false}).first().waitFor();
      await button("需求核对与设计").click();
      const rows=dialog.locator("[data-design-row]");
      const migration=dialog.locator("[data-migration-preview]");
      if (version===2) {
        await migration.waitFor();
        assert.equal(await migration.locator('[data-migration-action="pending"]').count(),3);
        assert.equal(await migration.locator("a").getAttribute("href"),"#delivery/"+previousRun);
        assert.match(await migration.innerText(),/上版交付已归档/);
      }
      await button("技术设计",dialog).click();
      await dialog.locator("#design-notes-title:focus").waitFor();
      await button("需求条目 · 3",dialog).click();
      await dialog.locator("#clause-search:focus").waitFor();
      const search=dialog.getByLabel("搜索需求条目");
      await search.fill("AC-03");
      assert.equal(await dialog.locator("[data-design-row]:visible").count(),1);
      await search.clear();
      await dialog.getByLabel("仅待处理").check();
      const design=dialog.locator("[data-verb=save_requirement_design]");
      await design.getByLabel("兼容性说明").fill("保留原有通知字段");
      for(let index=0;index<3;index++){
        const row=rows.nth(index);
        const choice=row.getByLabel("核对结论");
        await choice.waitFor();
        assert.equal(await row.locator("input:checked").count(),index===2?0:2);
        if(index<2)assert.equal(await row.locator(".sc-refs div").count(),2);
        await choice.selectOption("adopted");
        if(index===2)await row.getByLabel(/核对说明/).fill("重复通知只冲回一次");
        await button("保存条目",row).click();
        await dialog.getByText(new RegExp("核对版本 "+(index+1)+"$")).waitFor();
        assert.equal(await dialog.locator("[data-design-row]:visible").count(),2-index);
      }
      assert.equal(await design.getByLabel("兼容性说明").inputValue(),"保留原有通知字段");
      await button("填入依赖建议").click();
      assert.equal(await design.getByLabel("仓库依赖").inputValue(),"audit:stock\nstock:order-api");
      await design.getByLabel("发布说明").fill("先上线兼容逻辑，验证后切换事件");
      await button("保存设计草稿").click();
      await button("批准需求设计").click();
      await button("按设计启动真实交付").waitFor();
      if(version===2){
        assert.equal(await migration.locator('[data-migration-state="pending"]').count(),3);
        assert.equal(await migration.locator('[data-migration-action="change"]').count(),2);
        assert.equal(await migration.locator('[data-migration-repo="order-api"]').getAttribute("data-migration-action"),"review");
        await width(390);
        await button("版本影响",dialog).click();
        await take("migration-mobile");
        await button("核对新版设计",migration).click();
        await dialog.locator("#design-notes-title:focus").waitFor();
        await width(1330);
        await button("版本影响",dialog).click();
        await take("migration-desktop");
        await dialog.locator("summary").filter({hasText:"场景与 PR 追溯"}).click();
        assert.equal(await dialog.locator(".sc-trace").count(),2);
        assert.equal(await dialog.locator(".sc-trace a").count(),0);
        await width(390);
        await width(1330);
        await dialog.locator(".sc-trace").first().evaluate(el=>el.scrollIntoView({block:"center"}));
        await take("scenario-trace");
      }
      await button("按设计启动真实交付").click();
      await page.getByRole("heading",{name:"交付中心",exact:true}).waitFor();
      const data=await (await page.request.get(url+"api/workspace")).json();
      const run=Object.values(data.runs).find(r=>r.version===version);
      assert.equal(run.requirement_design.catalog_sha256.length,64);
      assert.deepEqual(run.tasks.map(t=>t.repo),["order-api","stock","audit"]);
      previousRun=run.key;
      if(version===1)await page.goto(url+"#requirements/"+run.requirement+"/1/overview");
    }
    assert.deepEqual(errors,[]);
    console.log("PASS service evidence, review, dependency suggestions, two approved versions, design-bound tasks and scenario trace");
  } finally {
    clearTimeout(timeout);
    if(browser)await browser.close();
    if(server.exitCode===null&&server.signalCode===null){const end=once(server,"exit");server.kill();await end}
    fs.rmSync(temp,{recursive:true,force:true,maxRetries:3});
  }
}
main().catch(e=>{console.error(e);process.exitCode=1});
