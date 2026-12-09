const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn, spawnSync} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");

const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "ai-rd-product-"));
const env = {...process.env, AI_RD_USERS_JSON: "[]", AI_RD_MODELS_JSON: "[]"};
const cwd = path.join(__dirname, "..");
const port = process.env.RD_QA_PORT ?? "0";
const seed = spawnSync("python3", ["-c", [
  "import sys",
  "from rdplatform.domain import REPOS",
  "from rdplatform.platform import Platform",
  "platform = Platform(sys.argv[1])",
  "for repo in REPOS: platform.git.ensure('store-demo', repo)",
].join("\n"), temporary], {cwd, env, encoding: "utf-8"});
assert.equal(seed.status, 0, seed.stderr);
const server = spawn("python3", ["-m", "rdplatform.server", "--port", port, "--data-dir", temporary],
  {cwd, env, stdio: ["ignore", "pipe", "inherit"]});

async function serverURL() {
  let buffer = "";
  for await (const chunk of server.stdout) {
    buffer += chunk;
    const match = buffer.match(/Local: (http[^\s]+)/);
    if (match) return match[1];
  }
  throw new Error("Local server did not start");
}

async function verify(page, url) {
  const results = {};
  const button = (name, area = page) => area.getByRole("button", {name, exact: true});
  const heading = (name) => page.getByRole("heading", {name, exact: true}).first();
  const link = (name, area = page) => area.getByRole("link", {name, exact: true}).first();
  const text = (value, area = page) => area.getByText(value, {exact: true}).first();
  const dialog = page.getByRole("dialog");
  const read = async () => (await page.request.get(url + "api/workspace")).json();
  const go = async (hash, title) => {
    await page.goto(url + "#" + hash);
    await heading(title).waitFor();
  };
  const check = async (value, area = page) => text(value, area).waitFor();
  const take = async (name) => {
    if (process.env.RD_QA_DIR) await page.screenshot({path: path.join(process.env.RD_QA_DIR, name + ".png"), fullPage: true});
  };
  const action = (action, payload = {}) => page.request.post(url + "api/actions",
    {headers: {Origin: new URL(url).origin}, data: {action, payload}});
  const reviewProject = async (mode, name, repos, confirm) => {
    await button(mode, page.locator(".content")).click();
    await dialog.getByLabel("项目名称").fill(name);
    await dialog.getByLabel("仓库名称").fill(repos);
    await button("预览基线", dialog).click();
    await dialog.getByRole("heading", {name: "核对业务基线"}).waitFor();
    await button(confirm, dialog).click();
    await check(name);
  };

  await go("projects", "业务项目");
  await reviewProject("从模板创建", "新业务模板验收", "new-store-api,new-stock-api", "确认创建");
  await reviewProject("接入已有业务", "三仓旧业务验收", "store-order,stock-service,promotion-service", "确认接入");
  const projects = Object.values((await read()).projects);
  const fresh = projects.find((item) => item.name === "新业务模板验收");
  const legacy = projects.find((item) => item.name === "三仓旧业务验收");
  assert.equal(fresh.onboarding.repos.length, 2);
  assert.ok(fresh.onboarding.repos.every((repo) => /^[a-f0-9]{40}$/.test(repo.baseline)));
  assert.equal(fresh.onboarding.template.id, "G-03");
  assert.equal(legacy.onboarding.repos.length, 3);
  assert.ok(legacy.onboarding.repos.every((repo) => /^[a-f0-9]{40}$/.test(repo.baseline) && repo.gaps.length));
  const firstTitle = "模板项目首轮真实交付";
  const row = page.getByRole("row").filter({hasText: "新业务模板验收"}).filter({hasText: "new-store-api"});
  await button("新建需求", row).click();
  await dialog.getByLabel("需求标题").fill(firstTitle);
  assert.equal(await dialog.getByLabel("业务项目").inputValue(), fresh.id);
  await dialog.getByLabel("需求原文").fill("# 验收\n按新建的两仓基线启动真实交付。");
  await button("核对需求", dialog).click();
  await button("确认新建需求", dialog).click();
  await heading(firstTitle).waitFor();
  const firstReq = Object.values((await read()).requirements).find(item => item.title === firstTitle && item.project === fresh.id);
  await button("确认 v1").click();
  await check("当前已确认版本 v1");
  await button("启动真实交付").click();
  await heading("交付中心").waitFor();
  const freshRun = Object.values((await read()).runs).find(run => run.requirement === firstReq.id);
  assert.equal(freshRun.kind, "tracked");
  assert.deepEqual(Object.fromEntries(freshRun.tasks.map(task => [task.repo, task.base])),
    Object.fromEntries(fresh.onboarding.repos.map(repo => [repo.name, repo.baseline])));
  results["AT-01"] = {template: fresh.onboarding.template.version, existing: legacy.onboarding.repos,
    firstTrackedDelivery: freshRun.key, templateRepoCount: freshRun.tasks.length};

  await go("requirements/REQ-042/1", "门店订单部分取消");
  let releaseWorkspaceRefresh;
  const heldWorkspaceRefresh = new Promise(resolve => { releaseWorkspaceRefresh = resolve; });
  const workspaceEndpoint = url + "api/workspace";
  await page.route(workspaceEndpoint, async (route) => {
    await heldWorkspaceRefresh;
    await route.continue();
  }, {times: 1});
  const workspaceRefresh = page.waitForRequest(workspaceEndpoint);
  try {
    await button("启动 v1 交付").click();
    await workspaceRefresh;
    assert.equal(new URL(page.url()).hash, "#requirements/REQ-042/1");
  } finally {
    releaseWorkspaceRefresh();
  }
  await heading("交付中心").waitFor();
  await go("requirements/REQ-042/1", "门店订单部分取消");
  await button("添加过期券规则").click();
  await heading("v1 → v2").waitFor();
  await button("查看影响").click();
  await dialog.getByText("PR-101", {exact: true}).waitFor();
  await dialog.getByText("PR-102", {exact: true}).waitFor();
  await dialog.getByText("计划登记 PR-103", {exact: true}).waitFor();
  await button("关闭", dialog).click();
  await button("确认 v2").click();
  await check("当前已确认版本 v2");
  await link("查看 AC-03").click();
  await heading("AC-03 · 过期券关闭绑定").waitFor();
  await link("查看原文第 3 行").click();
  await heading("需求原文").waitFor();
  assert.match(await page.locator(".source-highlight").innerText(), /首次受理时间判断券有效期/);
  results["AT-02"] = {requirement: "REQ-042", transition: "v1 → v2", case: "AC-03", source_line: 3};
  await take("需求原文");

  await button("启动 v2 交付").click();
  await heading("跨仓依赖图").waitFor();
  await page.locator('a[href="#task/req-042-v2/T-03/AC-03"]').first().click();
  await heading("T-03 · 营销券处理").waitFor();
  await button("运行模型 A").click();
  await button("查看模型 B 上下文").click();
  await dialog.getByText(/前序窗口已使用 95%/).waitFor();
  await dialog.getByText(/固定提交 · [a-f0-9]{40}/).waitFor();
  await button("关闭", dialog).click();
  await button("切换模型 B").click();
  await page.getByText("已续跑", {exact: true}).first().waitFor();
  const handoff = (await read()).runs["req-042-v2"];
  assert.equal(handoff.model_history[1].model, "B");
  assert.equal(handoff.model_history[1].commit, handoff.checkpoint.commit);
  assert.equal(handoff.model_history[1].review, "PR-103");
  assert.ok(handoff.model_history[1].context.excluded.length);
  results["AT-04"] = {history: handoff.model_history.map(({model, state}) => ({model, state})),
    commit: handoff.checkpoint.commit, review: handoff.checkpoint.review};
  await take("任务接棒");

  await go("requirements/REQ-042/2/scenarios/AC-03", "AC-03 · 过期券关闭绑定");
  await button("试跑当前场景").click();
  await heading("试跑实测").waitFor();
  await link("查看跨仓任务").click();
  await button("运行 6 项验收").click();
  await check("6/6 通过");
  await page.locator('a[href="#task/req-042-v2/T-04/AC-03"]').first().click();
  await heading("T-04 · 跨仓集成验证").waitFor();
  let run = (await read()).runs["req-042-v2"];
  assert.equal(run.tests.length, 6);
  assert.ok(run.tests.every((test) => test.passed));
  assert.deepEqual(run.test_commits, Object.fromEntries(run.tasks.map((task) => [task.repo, task.change.commit])));
  results["AT-03"] = {commits: run.test_commits, verified: run.tests.map((test) => test.id)};
  await take("跨仓联调");

  await go("release/req-042-v2/AC-03", "发布详情");
  await button("演练部分部署").click();
  await check("关闭");
  await page.getByText(/营销部署未确认/).first().waitFor();
  run = (await read()).runs["req-042-v2"];
  assert.equal(run.release.history.at(-1).status, "partial");
  assert.equal(run.release.services["promotion-service"].state, "failed");
  assert.ok(!run.release.flag_open);
  await take("部分部署");
  await button("恢复营销部署").click();
  await check("已开启");
  run = (await read()).runs["req-042-v2"];
  assert.equal(run.release.status, "verified");
  assert.equal(run.release.recovery_tests.filter((test) => test.passed).length, 6);
  assert.deepEqual(Object.fromEntries(Object.entries(run.release.services).map(
    ([name, receipt]) => [name, receipt.commit])), run.test_commits);
  results["AT-05"] = {release: run.release.id, history: run.release.history.map((entry) => ({
    status: entry.status, flag: entry.flag, services: Object.fromEntries(Object.entries(entry.services)
      .map(([repo, receipt]) => [repo, receipt.state])),
  }))};
  await take("发布恢复");

  await go("skill/SK-017", "SK-017 · 跨服务状态对账");
  await link("查看触发场景 AC-06").waitFor();
  await button("执行独立评测").click();
  await check("基线 2/5 · 候选 5/5");
  await button("批准并启用").click();
  await check("已启用");
  await go("capability", "能力中心");
  await button("编辑项目覆盖").click();
  await dialog.getByLabel("联调检查要求").fill("项目联调需核对券结果");
  await button("保存", dialog).click();
  await check("项目联调需核对券结果");
  await button("更新全局节点").click();
  await dialog.getByLabel("联调检查要求").fill("全局联调规则 v2");
  await button("保存", dialog).click();
  await check("冲突待处理");
  await button("保留项目值").click();
  await button("保留项目值").waitFor({state: "hidden"});
  await check("项目联调需核对券结果");
  await go("settings", "平台设置");
  await page.locator("#skill-policy-project").selectOption("P-01");
  const policySet = page.waitForResponse(response => response.url() === url + "api/actions" &&
    response.request().postDataJSON()?.action === "set_policy");
  await button("允许自动启用").click();
  const policy = await policySet;
  assert.equal(policy.status(), 200, await policy.text());
  assert.deepEqual((await policy.json()).result, {auto_promote: true, project: "P-01"});
  await button("切换为人工审批").waitFor();
  const state = await read();
  assert.equal(state.skill_policies["P-01"], true);
  assert.equal(state.skill_policies[fresh.id], false);
  assert.equal(state.evolution.evaluation.candidate_passed, 5);
  assert.equal(state.project_templates["P-01"].nodes.integration_review.effective, "项目联调需核对券结果");
  results["AT-06"] = {id: state.evolution.id, evaluation: "2/5 → 5/5", mode: "manual then per-project automatic",
    inherited_version: state.project_templates["P-01"].inherited_version};

  await go("knowledge", "业务知识");
  await page.locator('[name="requirement"]').selectOption("REQ-042");
  await page.locator('[name="version"]').selectOption("2");
  await page.locator('[name="environment"]').selectOption("local_verified");
  await page.getByLabel("搜索业务或代码").fill("过期券");
  await button("搜索").click();
  await heading("AC-03 验收证据").waitFor();
  const downloadLink = link("下载图文（HTML）");
  await downloadLink.waitFor();
  const [download] = await Promise.all([page.waitForEvent("download"), downloadLink.click()]);
  const report = fs.readFileSync(await download.path(), "utf-8");
  assert.match(report, /AC-03/);
  assert.match(report, /<ol class="sequence">/);
  assert.ok(report.includes(run.test_commits["promotion-service"]));
  assert.equal((await action("handoff", {run: run.key, model: "outside-workspace"})).status(), 403);
  const denied = await page.request.get(url + "api/knowledge/export?project=other-project&version=2");
  assert.equal(denied.status(), 404);
  results["AT-07"] = {export: download.suggestedFilename(), forbidden_model: 403, out_of_scope_export: denied.status()};
  await take("知识证据");

  await go("settings", "平台设置");
  await button("邀请成员").click();
  await dialog.getByLabel("成员姓名").fill("验收查看员");
  await dialog.getByLabel("空间角色").selectOption("viewer");
  await button("生成访问令牌", dialog).click();
  await dialog.getByLabel("访问令牌").waitFor();
  const access = await dialog.getByLabel("访问令牌").inputValue();
  await button("关闭", dialog).click();
  const member = page.getByRole("row").filter({hasText: "验收查看员"});
  const observer = await page.context().browser().newContext();
  try {
    const bearer = {Authorization: "Bearer " + access};
    assert.equal((await observer.request.get(url + "api/workspace", {headers: bearer})).status(), 200);
    assert.equal((await observer.request.post(url + "api/actions",
      {headers: bearer, data: {action: "rename_workspace", payload: {name: "越权修改"}}})).status(), 403);
    await button("禁用", member).click();
    await button("确认禁用", dialog).click();
    await check("已禁用", member);
    assert.equal((await observer.request.get(url + "api/workspace", {headers: bearer})).status(), 401);
  } finally {
    await observer.close();
  }
  await page.setViewportSize({width: 390, height: 844});
  for (const [hash, title] of [["requirements/REQ-042/2/scenarios/AC-03", "AC-03 · 过期券关闭绑定"],
    ["task/req-042-v2/T-03/AC-03", "T-03 · 营销券处理"], ["release/req-042-v2/AC-03", "发布详情"],
    ["settings", "平台设置"]]) {
    await go(hash, title);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), hash);
  }
  return results;
}

async function main() {
  const timeout = setTimeout(() => server.kill(), 10000);
  let browser;
  try {
    const url = await serverURL();
    clearTimeout(timeout);
    browser = await chromium.launch({headless: true,
      ...(process.env.BROWSER_EXECUTABLE ? {executablePath: process.env.BROWSER_EXECUTABLE} : {})});
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}, acceptDownloads: true});
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.setDefaultTimeout(6500);
    const results = await verify(page, url);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify(results, null, 2));
  } finally {
    clearTimeout(timeout);
    if (browser) await browser.close();
    if (server.exitCode === null && server.signalCode === null) {
      const exited = once(server, "exit");
      server.kill();
      await exited;
    }
    fs.rmSync(temporary, {recursive: true, force: true, maxRetries: 3});
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
