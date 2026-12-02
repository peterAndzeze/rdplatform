const assert = require("node:assert/strict");
const {randomBytes} = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {chromium} = require("playwright");

const workspace = "store-demo";
const project = "P-01";
const runKey = "req-042-v2";
const repos = ["store-order", "stock-service", "promotion-service"];
const users = [
  {id: "access-owner", name: "权限管理验收员", role: "owner", token_env: "RD_QA_OWNER_TOKEN"},
  {id: "release-operator", name: "发布执行验收员", role: "editor", token_env: "RD_QA_OPERATOR_TOKEN"},
  {id: "release-approver", name: "发布审批验收员", role: "editor", token_env: "RD_QA_APPROVER_TOKEN"},
];

async function serverURL(server) {
  let output = "";
  for await (const chunk of server.stdout) {
    output += chunk;
    const match = output.match(/Local: (http[^\s]+)/);
    if (match) return match[1];
  }
  throw new Error("Local server did not start");
}

const button = (area, name) => area.getByRole("button", {name, exact: true});
const text = (area, value) => area.getByText(value, {exact: true}).first();
const dialog = (page) => page.getByRole("dialog");
const settings = (page) => page.locator("section").filter({
  has: page.getByRole("heading", {name: "项目访问权限", exact: true}),
});
const snapshots = async (page, url) => (await page.request.get(url + "api/workspace")).json();
const requestedApproval = (run) => run.test_approvals.at(-1);

async function login(browser, url, user, env, errors) {
  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(10000);
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(url);
  await page.getByLabel("访问令牌").fill(env[user.token_env]);
  await button(page, "进入工作台").click();
  await page.getByRole("heading", {name: "交付工作台", exact: true}).waitFor();
  return page;
}

async function selectAccess(page, kind, subject) {
  const panel = settings(page);
  await panel.getByLabel("授权项目").selectOption(project);
  await panel.getByLabel("主体类型").selectOption(kind);
  await panel.getByLabel("授权主体").selectOption(subject);
  return panel;
}

async function grantMember(page, subject, rights) {
  const panel = await selectAccess(page, "member", subject);
  for (const repo of repos) await panel.getByLabel(repo, {exact: true}).check();
  const test = panel.getByRole("group", {name: "测试环境", exact: true});
  for (const right of rights) await test.getByLabel(right, {exact: true}).check();
  await button(panel, "保存授权").click();
  await button(panel, "撤销授权").waitFor();
}

async function revoke(page, kind, subject) {
  const panel = await selectAccess(page, kind, subject);
  await button(panel, "撤销授权").click();
  await button(dialog(page), "确认撤销").click();
  await button(panel, "撤销授权").waitFor({state: "hidden"});
}

async function approve(page, note) {
  await button(page, "批准测试发布").click();
  await dialog(page).getByLabel("审批说明（可选）").fill(note);
  await button(dialog(page), "确认批准").click();
  await text(page, "已批准").waitFor();
}

async function checkAccess(browser, url, env) {
  const errors = [];
  const [owner, operator, approver] = await Promise.all(users.map((user) => login(browser, url, user, env, errors)));
  const releaseURL = url + "#release/" + runKey + "/AC-03";

  await owner.goto(url + "#settings");
  await grantMember(owner, users[1].id, ["申请发布", "执行部署", "执行恢复"]);
  await grantMember(owner, users[2].id, ["审批发布"]);
  const employee = (await snapshots(owner, url)).access.employees.find((item) => item.role === "产品");
  const employeePanel = await selectAccess(owner, "employee", employee.id);
  const testGroup = employeePanel.getByRole("group", {name: "测试环境", exact: true});
  const preproductionGroup = employeePanel.getByRole("group", {name: "预发布环境", exact: true});
  assert.equal(await testGroup.getByLabel("审批发布", {exact: true}).count(), 0);
  assert.equal(await testGroup.getByLabel("申请发布", {exact: true}).count(), 0);
  assert.equal(await preproductionGroup.getByLabel("执行部署", {exact: true}).count(), 0);
  await employeePanel.getByLabel("promotion-service", {exact: true}).uncheck();
  await employeePanel.getByLabel("store-order 允许改动 Git", {exact: true}).check();
  await button(employeePanel, "保存授权").click();
  await text(owner, "项目授权已保存").waitFor();
  const employeeGrant = (await snapshots(owner, url)).access.grants[project].employee[employee.id];
  assert.deepEqual(employeeGrant.repos, ["stock-service", "store-order"]);
  assert.deepEqual(employeeGrant.write_repos, ["store-order"]);
  await revoke(owner, "employee", employee.id);

  await button(settings(owner), "开启测试发布审批").click();
  await button(dialog(owner), "确认开启").click();
  await text(settings(owner), "需要审批").waitFor();
  await owner.goto(url + "#home");
  for (const name of ["启动 v1 交付", "添加过期券规则", "确认 v2", "启动 v2 交付",
    "运行模型 A", "切换模型 B", "运行 6 项验收"]) {
    await button(owner, name).click();
  }
  await button(owner, "申请测试发布").waitFor();
  const verified = (await snapshots(owner, url)).runs[runKey];
  assert.equal(verified.tests.filter((check) => check.passed).length, 6);
  await owner.goto(url + "#settings");

  await operator.goto(releaseURL);
  await button(operator, "申请测试发布").waitFor();
  assert.equal(await button(operator, "演练部分部署").count(), 0);
  await button(operator, "申请测试发布").click();
  await text(operator, "待审批").waitFor();
  const first = requestedApproval((await snapshots(operator, url)).runs[runKey]);
  assert.equal(first.requested.id, users[1].id);
  assert.deepEqual(first.commits, verified.test_commits);
  assert.equal(await button(operator, "批准测试发布").count(), 0);

  await approver.goto(releaseURL);
  await approve(approver, "核对需求版本与三个固定提交");
  await button(operator, "演练部分部署").click();
  await text(operator, "关闭").waitFor();
  const partial = (await snapshots(operator, url)).runs[runKey];
  assert.equal(partial.release.status, "partial");
  assert.equal(partial.release.approval, first.id);
  assert.equal(partial.release.flag_open, false);
  assert.equal(partial.test_approvals[0].decision.id, users[2].id);

  await revoke(owner, "member", users[2].id);
  await text(operator, "授权已失效").waitFor();
  assert.equal(await button(operator, "恢复营销部署").count(), 0);
  const oldProof = await operator.request.post(url + "api/actions", {
    headers: {Origin: new URL(url).origin},
    data: {action: "retry_release", payload: {run: runKey, approval: first.id}},
  });
  assert.equal(oldProof.status(), 403);
  await approver.getByText("交付证据不存在或超出当前范围").waitFor();
  assert.equal(await approver.getByText(first.id, {exact: true}).count(), 0);

  await grantMember(owner, users[2].id, ["审批发布"]);
  await button(operator, "重新申请测试发布").click();
  await text(operator, "待审批").waitFor();
  const retry = requestedApproval((await snapshots(operator, url)).runs[runKey]);
  assert.notEqual(retry.id, first.id);
  assert.deepEqual(retry.commits, first.commits);
  await approve(approver, "重新授权后复核同一提交组");
  await button(operator, "恢复营销部署").click();
  await text(operator, "已开启").waitFor();
  const recovered = (await snapshots(operator, url)).runs[runKey];
  assert.equal(recovered.release.approval, retry.id);
  assert.equal(recovered.release.recovery_tests.filter((check) => check.passed).length, 6);
  assert.deepEqual(Object.fromEntries(Object.entries(recovered.release.services).map(
    ([repo, service]) => [repo, service.commit])), verified.test_commits);

  const operatorPanel = await selectAccess(owner, "member", users[1].id);
  const operatorTest = operatorPanel.getByRole("group", {name: "测试环境", exact: true});
  for (const right of ["查看证据", "申请发布", "执行部署", "执行恢复"]) {
    await operatorTest.getByLabel(right, {exact: true}).uncheck();
  }
  await button(operatorPanel, "保存授权").click();
  await operator.getByText("交付证据不存在或超出当前范围").waitFor();
  await operator.goto(url + "#delivery/" + runKey);
  await text(operator, "仅仓库证据可见").waitFor();
  assert.equal(await operator.getByRole("heading", {name: "联调验收", exact: true}).count(), 0);
  assert.equal(await operator.getByRole("heading", {name: "跨仓库任务与 Git 证据", exact: true}).count(), 1);
  assert.equal((await snapshots(operator, url)).runs[runKey].release, null);

  await revoke(owner, "member", users[1].id);
  await operator.getByText("交付证据不存在或超出当前范围").waitFor();
  assert.deepEqual((await snapshots(operator, url)).runs, {});
  assert.equal(await operator.getByText(retry.id, {exact: true}).count(), 0);
  await operator.goto(url + "#settings");
  await operator.getByRole("heading", {name: "我的项目权限", exact: true}).waitFor();
  assert.equal(await settings(operator).count(), 0);
  assert.equal(await operator.getByText(employee.name, {exact: true}).count(), 0);

  await owner.setViewportSize({width: 390, height: 844});
  assert.ok(await owner.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.deepEqual(errors, []);
}

async function main() {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "ai-rd-scoped-access-"));
  const env = {...process.env, AI_RD_MODELS_JSON: "[]",
    AI_RD_USERS_JSON: JSON.stringify(users.map((user) => ({...user, workspace}))),
    ...Object.fromEntries(users.map(({token_env}) => [token_env, randomBytes(32).toString("hex")]))};
  const cwd = path.join(__dirname, "..");
  const server = spawn("python3", ["-m", "rdplatform.server", "--port", "0", "--no-demo-login", "--data-dir", temporary],
    {cwd, env, stdio: ["ignore", "pipe", "inherit"]});
  const timer = setTimeout(() => server.kill(), 10000);
  let browser;
  try {
    const url = await serverURL(server);
    clearTimeout(timer);
    browser = await chromium.launch({headless: true,
      ...(process.env.BROWSER_EXECUTABLE ? {executablePath: process.env.BROWSER_EXECUTABLE} : {})});
    await checkAccess(browser, url, env);
    console.log("Browser acceptance passed: independent members, AI grants, frozen release approval, live revocation, recovery and mobile settings.");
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

main().catch((error) => {console.error(error); process.exitCode = 1;});
