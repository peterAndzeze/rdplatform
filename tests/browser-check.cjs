const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");

const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "ai-rd-browser-"));
const env = {...process.env, AI_RD_USERS_JSON: "[]", AI_RD_MODELS_JSON: "[]"};
const server = spawn("python3", ["-m", "rdplatform.server", "--port", "0", "--data-dir", temporary],
  {cwd: path.join(__dirname, ".."), env, stdio: ["ignore", "pipe", "inherit"]});

async function urlReady() {
  let buffer = "";
  for await (const chunk of server.stdout) {
    buffer += chunk;
    const match = buffer.match(/Local: (http[^\s]+)/);
    if (match) return match[1];
  }
  throw new Error("Local server did not start");
}

async function main() {
  const ready = urlReady();
  const timer = setTimeout(() => server.kill(), 10000);
  let browser;
  try {
    const url = await ready;
    clearTimeout(timer);
    browser = await chromium.launch({headless: true,
      ...(process.env.BROWSER_EXECUTABLE ? {executablePath: process.env.BROWSER_EXECUTABLE} : {})});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.setDefaultTimeout(9000);
    const button = (name) => page.getByRole("button", {name, exact: true});
    const nav = (name) => page.getByRole("navigation").getByRole("link", {name, exact: true});
    const check = (text) => page.getByText(text, {exact: true}).first().waitFor();
    await page.goto(url);
    const [pendingConversation, reviewedConversation] = await page.evaluate(async () => {
      const {conversationTurnsCard} = await import("/improvement-events.js");
      const run = {
        conversation_turns: Array.from({length: 30}, (_, id) => ({source: "fixture", id, status: "evidence_only"})),
        conversation_turn_summary: {
          total: 38, classified: {neutral: 30, correction: 2, context: 1, progress: 3},
          collecting: 1, awaiting_analysis: 0, running: 0, retry: 1, structured: 0, inactive: 0,
        },
        improvement: {conversation_outcomes: {measured: 0}},
      };
      const ui = {esc: String, card: (_title, body) => body, table: () => ""};
      return [0, 2].map(reviewed => {
        run.improvement.conversation_review = {
          pending: 2 - reviewed, reviewed, adopted: reviewed ? 1 : 0, dismissed: reviewed ? 1 : 0, withdrawn: 0,
        };
        const container = document.createElement("div");
        container.innerHTML = conversationTurnsCard(run, ui);
        return container.textContent;
      });
    });
    assert.match(pendingConversation, /共 38 轮/);
    assert.match(pendingConversation, /显示最近 30 轮/);
    assert.match(pendingConversation, /已完成研判 36/);
    assert.match(pendingConversation, /判为催办 3/);
    assert.match(pendingConversation, /待重试 1/);
    assert.match(pendingConversation, /尚无复核结果/);
    assert.doesNotMatch(pendingConversation, /采纳率|NaN/);
    assert.match(reviewedConversation, /采纳率 50%/);
    assert.match(reviewedConversation, /已验证返工 0/);
    for (const name of ["启动 v1 交付", "添加过期券规则", "确认 v2", "启动 v2 交付",
      "运行模型 A", "切换模型 B", "运行 6 项验收", "演练部分部署", "恢复营销部署"]) {
      await button(name).click();
    }
    await page.getByRole("link", {name: "查看能力候选", exact: true}).waitFor();
    if (process.env.RD_QA_DIR) {
      await page.screenshot({path: path.join(process.env.RD_QA_DIR, "workbench.png"), fullPage: true});
    }

    await nav("交付中心").click();
    await check("发布已验证");
    await check("已开启");
    const diff = page.locator("details.details").filter({hasText: "promotion-service · Git 差异"});
    await diff.locator("summary").click();
    assert.match(await diff.locator("pre.code").innerText(), /service\.py/);

    await nav("能力中心").click();
    await button("执行独立评测").click();
    await check("基线 2/5 · 候选 5/5");
    await button("批准并启用").click();
    await check("已启用");
    await button("运行对账样例").click();
    await check("最近运行 · 自动对账 · cancel-1024/coupon:missing");
    await button("回退至基线").click();
    await check("已回退");
    await button("运行对账样例").click();
    await check("最近运行 · 人工基线 · 转人工核对");

    await button("编辑项目覆盖").click();
    await page.getByLabel("联调检查要求").fill("项目附加优惠券核对");
    await button("保存").click();
    await check("项目附加优惠券核对");
    await button("更新全局节点").click();
    await page.getByLabel("联调检查要求").fill("全局新版联调规则");
    await button("保存").click();
    await check("冲突待处理");
    await button("采用全局值").click();
    await check("全局新版联调规则");

    await nav("需求中心").click();
    await nav("需求中心").waitFor();
    const newRequirement = page.locator(".top").getByRole("button", {name: "新建需求"});
    await newRequirement.click();
    await page.getByLabel("需求标题").fill("门店交班记录");
    await page.getByLabel("需求文档").setInputFiles({
      name: "要求.md", mimeType: "text/markdown", buffer: Buffer.from("# 业务规则\n记录交班时间。\n## 验收\n店长可查询。"),
    });
    await button("核对需求").click();
    await page.getByRole("dialog").getByText("记录交班时间。", {exact: true}).waitFor();
    await button("确认新建需求").click();
    await page.waitForURL(/#requirements\/REQ-[^/]+\/1\/overview$/);
    const requirement = new URL(page.url()).hash.split("/")[1];
    await check("记录交班时间。");
    await button("确认 v1").click();
    await page.getByRole("link", {name: "v1 · 已确认", exact: true}).waitFor();

    await newRequirement.click();
    await page.getByLabel("需求标题").fill("门店交班记录");
    await page.getByLabel("需求原文").fill("# 业务规则\n记录交班时间。\n## 验收\n店长可查询并导出交班记录。");
    await button("核对需求").click();
    await page.getByRole("dialog").locator("pre").filter({hasText: /\+店长可查询并导出交班记录。/}).waitFor();
    await page.getByRole("dialog").getByRole("button", {name: "创建修订", exact: true}).click();
    await page.waitForURL(`**/#requirements/${requirement}/2/overview`);
    await button("确认 v2").waitFor();
    const savedWorkspace = await page.request.get(new URL("/api/workspace", url).href);
    assert.ok(savedWorkspace.ok());
    const current = (await savedWorkspace.json()).requirements[requirement];
    assert.equal(current.active, 1);
    assert.deepEqual(current.revisions.map(({number, status}) => [number, status]), [[1, "confirmed"], [2, "draft"]]);

    await nav("业务知识").click();
    await page.getByLabel("搜索业务或代码").fill("交班时间");
    await button("搜索").click();
    await check("记录交班时间。");
    await page.getByLabel("搜索业务或代码").fill("coupon_expires_at");
    await button("搜索").click();
    await page.getByText(/promotion-service · [a-f0-9]+ · service\.py:/).first().waitFor();
    await nav("AI 员工").click();
    await check("测试工程师");
    await nav("平台设置").click();
    await check("模型连接");

    await page.setViewportSize({width: 390, height: 844});
    await nav("交付工作台").click();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      "Mobile page overflows viewport");
    if (process.env.RD_QA_DIR) {
      await page.screenshot({path: path.join(process.env.RD_QA_DIR, "mobile.png"), fullPage: true});
    }
    assert.deepEqual(errors, []);
    console.log("Browser acceptance passed: requirements, Git evidence, model handoff, deployment recovery, evolution, template conflict, and mobile layout.");
  } finally {
    clearTimeout(timer);
    if (browser) await browser.close();
    if (server.exitCode === null && server.signalCode === null) {
      const stopped = once(server, "exit");
      server.kill();
      await stopped;
    }
    fs.rmSync(temporary, {recursive: true, force: true, maxRetries: 3});
  }
}

main().catch(error => {console.error(error); process.exitCode = 1;});
