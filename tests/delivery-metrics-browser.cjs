// Exercise real authenticated demo APIs in an isolated workspace. No cloud connections.
const assert = require("node:assert/strict");
const {once} = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {chromium} = require("playwright");

async function main() {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "delivery-metrics-"));
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("AI_RD_")));
  const server = spawn("python3", ["-m", "rdplatform.server", "--port", "0", "--data-dir", temporary],
    {env, cwd:path.join(__dirname, ".."), stdio:["ignore","pipe","inherit"]});
  let browser;
  const timeout = setTimeout(() => server.kill(), 12000);
  try {
    let message = "", url;
    for await (const chunk of server.stdout) {
      message += chunk;
      url = message.match(/Local: (http[^\s]+)/)?.[1];
      if (url) break;
    }
    clearTimeout(timeout);
    assert.ok(url);
    browser = await chromium.launch({headless:true, executablePath:process.env.BROWSER_EXECUTABLE});
    const page = await browser.newPage({viewport:{width:1410,height:1000}});
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("console", m => { if (m.type() === "error") errors.push([m.text(), m.location().url]); });
    const action = async (action,payload) => {
      const response = await page.request.post(url+"api/actions", {headers:{Origin:new URL(url).origin},data:{action,payload}});
      assert.ok(response.ok(), await response.text());
      return (await response.json()).result;
    };
    const nav = name => page.locator(".nav").getByRole("link", {name,exact:true});
    await page.goto(url);
    await nav("需求中心").waitFor();
    const project = await action("create_project", {name:"门店经营中心",mode:"new",repos:"orders,stock"});
    const create = title => action("create_requirement",{project:project.id,title,source:"# 核对\n按照订单行复核优惠。\n## 验收\n已退款明细可追踪。"});
    const first = await create("整单退款对账");
    const second = await create("库存编码规范化");
    await page.reload();
    const search = page.locator("#queue-query");
    await search.fill(first.id);
    assert.equal(await page.locator(".real-workbench-items li:visible").count(),1);
    await search.fill("不存在的事项");
    await page.locator("[data-no-match]").waitFor();
    await search.fill("");
    await page.locator(".real-workbench-items").getByText(first.title).click();
    await page.locator("#confirm-type").selectOption("fix");
    await page.getByRole("button",{name:"确认 v1"}).click();
    await page.getByRole("link",{name:"v1 · 已确认"}).waitFor();
    await page.locator("#requirements-query").fill(second.title);
    assert.equal(await page.locator("[data-list-row]:visible").count(),1);
    await page.getByRole("button",{name:"启动真实交付"}).click();
    const jump = page.getByRole("navigation",{name:"交付详情定位"});
    await jump.getByRole("link",{name:"执行与联调"}).click();
    await page.locator('.delivery-block[id$="/section/workflow"]:focus').waitFor();
    await jump.getByRole("link",{name:"代码与测试"}).click();
    await page.getByText("实际代码差异",{exact:true}).waitFor();
    await nav("交付效能").click();
    await page.locator("#metrics-type").selectOption("fix");
    await page.locator("#metrics-project").selectOption(project.id);
    await page.getByRole("link",{name:"全部时间",exact:true}).click();
    await page.waitForURL("**/#metrics/"+project.id+"/fix/all/all");
    await page.reload();
    await page.locator(".dm-record a.dm-open").waitFor();
    assert.equal(await page.locator("#metrics-type").inputValue(),"fix");
    assert.equal(await page.locator(".dm-record a.dm-open").count(),1);
    assert.equal(await page.locator(".dm-stat strong").first().innerText(),"—");
    await page.locator("#metrics-focus").selectOption("failed");
    await page.getByText("没有符合筛选条件的明细").waitFor();
    await page.goBack();
    await page.locator(".dm-open").click();
    await jump.waitFor();
    await page.goBack();
    await page.locator(".dm-open").waitFor();
    for (const width of [1280, 820, 581, 390, 330]) {
      await page.setViewportSize({width,height:920});
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "overflow at "+width);
    }
    await page.locator(".dm-help summary").click();
    await page.getByText(/按北京时间的确认日期/).waitFor();
    await page.locator(".dm-open").click();
    await jump.waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),"mobile delivery");
    assert.deepEqual(errors,[]);
    console.log("PASS workbench search, confirmation type, links, filters, reload, browser history, responsive layout");
  } finally {
    clearTimeout(timeout);
    if (browser) await browser.close();
    if (server.exitCode === null && server.signalCode === null) {
      const end = once(server,"exit");
      server.kill();
      await end;
    }
    fs.rmSync(temporary,{recursive:true,force:true});
  }
}
main().catch(e=>{ console.error(e); process.exitCode=1; });
