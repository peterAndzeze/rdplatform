// Run with Playwright and Python 3.11+ from the repository root.
// Four ephemeral Chromium processes on one host. Device profiles and network
// faults are simulated. All edits, retries, conflicts and reads use the real app.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {setTimeout: delay} = require("node:timers/promises");
const {chromium, devices} = require("playwright");

// --stress exercises a longer history at higher latency using the same checks.
const stress = process.argv.includes("--stress");
const cycles = stress ? 24 : 6;
const latency = stress ? 2 : 1;
const profiles = ["Desktop Chrome", "iPad Mini", "Pixel 5", "iPhone 13"];
const users = profiles.map((_, i) => "writer-" + i);
const initial = [
  ...users.map(name => ({type:"paragraph", text:name})),
  {type:"table", text:"", rows:[["编辑", "进度"], ...users.map(name => [name, "开始"])]},
];
const seed = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    platform = Platform(tmp, tracked_repos={})
    actors = [Actor(name, "store-demo", "editor" if i else "owner", name)
              for i, name in enumerate(${JSON.stringify(users)})]
    tokens = [secrets.token_urlsafe(36) for _ in actors]
    http = build_server(platform, 0, dict(zip(tokens, actors)))
    assert http.server_address[0] == "127.0.0.1"
    for actor in actors[1:]:
        platform.apply(actors[0], "set_access_grant",
                       dict(project="P-01", kind="member", subject=actor.identity, repos=list(REPOS)))
    doc = platform.apply(actors[0], "save_document", dict(
        project="P-01", title="弱网多人验收", expected_version=0, blocks=${JSON.stringify(initial)}))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}", tokens=tokens, doc=doc["id"])), flush=True)
    http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("AI_RD_")));
const server = spawn("python3", ["-B", "-c", seed], {env, stdio:["ignore", "pipe", "inherit"]});
const started = Date.now();
const proof = {passed:false, isolated:true, identities:"simulated", physicalDevices:false,
  emulatedProfiles:profiles, rounds:[], errors:[], blocked:[]};
const browsers = [], processes = new Set(), directories = new Set(), writes = [];
const expected = structuredClone(initial), edits = [];
let phase = "启动", barrier, timeout, loss, pages = [];

function gate() {
  let release;
  const promise = new Promise(resolve => { release = resolve; });
  return {release, async wait() {
    let timer;
    try {
      await Promise.race([promise, new Promise((_, reject) => {
        timer = setTimeout(() => reject(Error("等待同步点超时")), 15000);
      })]);
    } finally { clearTimeout(timer); }
  }};
}

async function network(route, who, origin) {
  const request = route.request(), url = new URL(request.url());
  if (url.origin !== origin) {
    proof.blocked.push(url.origin);
    return route.abort();
  }
  if (url.pathname !== "/api/actions") return route.continue();
  const {action, payload} = request.postDataJSON();
  if (action === "sync_document") await delay(50 + who * 25);
  if (action !== "save_document") return route.continue();

  // Vary the delay deterministically. On alternate rounds, align the end of
  // the uplink delay to put simultaneous requests on the HTTP server.
  const start = Date.now(), current = barrier;
  const attempt = writes.length;
  const up = latency * (80 + (attempt * 73 + who * 39) % 260);
  const down = latency * (120 + (attempt * 113 + who * 41) % 390);
  const row = {who, from:payload.expected_version, id:payload.mutation_id, up, down};
  writes.push(row);
  if (current?.align) await delay(up);
  if (current) {
    current.writers.add(who);
    if (current.writers.size === users.length) current.release();
    await current.wait();
  }
  if (!current?.align) await delay(up);
  if (timeout?.who === who) {
    const fault = timeout;
    timeout = null;
    row.timedOut = true;
    await route.abort("timedout");
    fault.dropped.release();
    return;
  }
  const response = await route.fetch({maxRedirects:0});
  const {result} = await response.json();
  Object.assign(row, {status:response.status(), version:result?.version,
    merged:!!result?.merged, replayed:!!result?.replayed});
  await delay(down);
  row.ms = Date.now() - start;
  if (loss?.who === who) {
    const currentLoss = loss;
    loss = null;
    currentLoss.accepted.release();
    await currentLoss.cut.wait();
    await route.abort("connectionreset");
    currentLoss.dropped.release();
  } else await route.fulfill({response});
}

const saved = (page, version) => page.locator(".docs-version", {hasText:"v"+version+" · 已保存"}).waitFor();
const mode = (page, state) => page.locator('.doc-stream[data-state="'+state+'"]').waitFor();
const field = (page, who, table) => page.locator(table
  ? '.dt-cell[data-row="'+(who+1)+'"][data-col="1"]'
  : '.docs-block[data-index="'+who+'"] .docs-text');

async function login({origin, tokens, doc}, who) {
  const browser = await chromium.launch({headless:true, executablePath:process.env.BROWSER_EXECUTABLE,
    args:["--enable-automation", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  browsers.push(browser);
  const cdp = await browser.newBrowserCDPSession();
  const {processInfo} = await cdp.send("SystemInfo.getProcessInfo");
  processes.add(processInfo.find(p => p.type === "browser").id);
  const command = await cdp.send("Browser.getBrowserCommandLine");
  const profile = command.arguments.find(arg => arg.startsWith("--user-data-dir="));
  assert.ok(profile);
  directories.add(profile);
  await cdp.detach();
  const page = await browser.newPage({...devices[profiles[who]], locale:"zh-CN"});
  page.setDefaultTimeout(15000);
  page.on("pageerror", error => proof.errors.push(error.message));
  page.on("dialog", dialog => dialog.type() === "beforeunload" ? dialog.accept() : dialog.dismiss());
  await page.route("**/*", route => network(route, who, origin).catch(async error => {
    proof.errors.push(error.message);
    await route.abort().catch(() => {});
  }));
  const session = await page.request.post(origin+"/api/session", {headers:{Origin:origin}, data:{token:tokens[who]}});
  assert.ok(session.ok());
  await page.goto(origin+"/#documents/"+doc);
  await saved(page, 1);
  await mode(page, "online");
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
  await page.locator(".dc-online", {hasText:users.length+" 人在线"}).waitFor({state:"attached"});
  return page;
}

function apply(blocks, {who, table, marker}) {
  if (table) return blocks.at(-1).rows[who+1][1] += marker;
  return blocks[who].text += marker;
}

// Only append to the content actually visible in the editor. Never restore a
// missing prefix by filling from the test's expected value.
async function append(who, table, label) {
  const edit = {who, table, marker:"【"+label+"-"+who+"】"};
  const target = field(pages[who], who, table);
  const before = table ? await target.inputValue() : await target.textContent();
  const next = before + edit.marker;
  assert.equal(next, apply(expected, edit));
  edits.push(edit);
  await target.fill(next);
}

async function converged(read) {
  const version = edits.length + 1;
  await Promise.all(pages.map(async page => {
    await saved(page, version);
    await mode(page, "online");
    assert.deepEqual(await page.locator(".docs-block .docs-text").allTextContents(),
      expected.slice(0, -1).map(block => block.text));
    assert.deepEqual(await page.locator(".dt-cell").evaluateAll(cells => cells.map(cell => cell.value)),
      expected.at(-1).rows.flat());
  }));
  const head = await read();
  assert.equal(head.version, version);
  assert.deepEqual(head.blocks, expected);
}

// The order of concurrent commits is intentionally unknown. Reconstruct each
// revision independently using the next planned edit by its recorded author.
async function verifyHistory(read) {
  const head = await read();
  const queues = users.map((_, i) => edits.filter(edit => edit.who === i));
  const blocks = structuredClone(initial);
  assert.equal(head.history.length, edits.length + 1);
  for (const [i, entry] of head.history.reverse().entries()) {
    assert.equal(entry.version, i + 1);
    const item = await read(i + 1);
    assert.equal(item.version, i + 1);
    assert.equal(item.author_id, entry.updated_by);
    if (i) {
      const edit = queues[users.indexOf(item.author_id)]?.shift();
      assert.ok(edit, "意外版本 v"+(i+1));
      apply(blocks, edit);
    }
    assert.deepEqual(item.blocks, blocks, "v"+(i+1));
    assert.deepEqual(item.block_ids, head.block_ids);
  }
  assert.ok(queues.every(queue => !queue.length));
  proof.verifiedVersions = head.history.length;
  proof.verifiedMarkers = edits.length;
}

(async () => {
  try {
    const [bytes] = await Promise.race([once(server.stdout, "data"),
      once(server, "exit").then(() => { throw Error("测试服务启动失败"); })]);
    const setup = JSON.parse(String(bytes));
    const {origin, doc} = setup;
    const read = async version => {
      const r = await pages[0].request.post(origin+"/api/actions", {headers:{Origin:origin},
        data:{action:"get_document", payload:{document:doc, version}}});
      assert.ok(r.ok());
      return (await r.json()).result;
    };
    const sessions = await Promise.allSettled(users.map((_, i) => login(setup, i)));
    for (const session of sessions) if (session.status === "rejected") throw session.reason;
    pages = sessions.map(session => session.value);
    proof.processes = processes.size;
    proof.profiles = directories.size;
    assert.equal(proof.processes, users.length);
    assert.equal(proof.profiles, users.length);
    await converged(read);

    for (let round = 1; round <= cycles; round++) {
      phase = "并发写入第 "+round+" 轮";
      const start = Date.now(), from = edits.length + 1, offset = writes.length;
      barrier = {...gate(), writers:new Set(), align:round % 2 === 0};
      await Promise.all(pages.map((_, i) => append(i, barrier.align, "轮"+round)));
      await converged(read);
      const batch = writes.slice(offset);
      assert.equal(batch.length, users.length);
      assert.ok(batch.every(w => w.status === 200 && w.from === from));
      assert.equal(batch.filter(w => w.merged).length, users.length - 1);
      proof.rounds.push({round, from, to:edits.length + 1, simultaneous:barrier.writers.size,
        field:barrier.align ? "table" : "paragraph", convergenceMs:Date.now() - start,
        commitOrder:batch.sort((a,b) => a.version - b.version).map(w => w.who)});
      barrier = null;
    }

    phase = "两端断网，各自刷新后同时重连";
    const outageStart = Date.now(), offline = [1, 2], before = edits.length + 1;
    const disconnect = async page => {
      await page.context().setOffline(true);
      await mode(page, "offline");
    };
    const stored = page => page.locator(".doc-stream", {hasText:"已存本机"}).waitFor();
    await Promise.all(offline.map(async i => {
      const page = pages[i];
      await disconnect(page);
      await append(i, false, "离线");
      await stored(page);
      await page.reload();
      await page.locator(".doc-offline-bar", {hasText:"离线编辑"}).waitFor();
      assert.equal(await field(page, i).textContent(), expected[i].text);
    }));
    await Promise.all([0, 3].map(i => append(i, true, "留在线上")));
    await saved(pages[0], before + 2);
    await saved(pages[3], before + 2);
    const interim = await read();
    assert.equal(interim.version, before + 2);
    assert.ok(!JSON.stringify(interim.blocks).includes("【离线"));
    const rejoin = Date.now();
    await Promise.all(offline.map(i => pages[i].context().setOffline(false)));
    await converged(read);
    proof.outage = {offlineReloads:offline.length, offlineMs:rejoin - outageStart, reconnectMs:Date.now() - rejoin};

    phase = "已提交回执丢失，续写并重连";
    const phone = pages[3], acceptedVersion = edits.length + 2;
    const fault = {who:3, accepted:gate(), cut:gate(), dropped:gate()};
    loss = fault;
    await append(3, false, "回执丢失");
    await fault.accepted.wait();
    const original = writes.at(-1);
    assert.equal(original.version, acceptedVersion);
    await disconnect(phone);
    fault.cut.release();
    await fault.dropped.wait();
    await append(3, false, "续写");
    await stored(phone);
    await append(0, false, "异端");
    await saved(pages[0], acceptedVersion + 1);
    const retry = Date.now();
    await phone.context().setOffline(false);
    await converged(read);
    const replies = writes.filter(w => w.id === original.id);
    assert.equal(replies.length, 2);
    assert.ok(replies[1].replayed && replies[1].version === acceptedVersion);
    proof.lostResponse = {acceptedVersion, replayVersion:replies[1].version, reconnectMs:Date.now() - retry};

    phase = "网络仍在线，单次上行超时后继续编辑";
    const uplink = {who:2, dropped:gate()};
    timeout = uplink;
    const pendingVersion = edits.length + 1;
    await append(2, true, "请求丢失");
    await uplink.dropped.wait();
    const lostRequest = writes.at(-1);
    assert.equal((await read()).version, pendingVersion);
    assert.ok(await pages[2].evaluate(() => navigator.onLine));
    const retryStart = Date.now();
    await Promise.all([append(2, true, "超时后续写"), append(1, false, "同事续写")]);
    await converged(read);
    const retries = writes.filter(w => w.id === lostRequest.id);
    assert.equal(retries.length, 2);
    assert.ok(retries[0].timedOut && retries[1].status === 200 && !retries[1].replayed);
    proof.uplinkTimeout = {automaticRetry:true, convergenceMs:Date.now() - retryStart};

    phase = "冲突必须保留草稿，由用户选择";
    const tablet = pages[1];
    await disconnect(tablet);
    const contested = field(tablet, 0, true);
    const draft = (await contested.inputValue())+"【离线争议】";
    await contested.fill(draft);
    await append(1, false, "非冲突");
    await stored(tablet);
    await append(0, true, "在线决定");
    await saved(pages[0], edits.length);
    await tablet.context().setOffline(false);
    await mode(tablet, "conflict");
    assert.equal(writes.at(-1).status, 409);
    assert.equal(await contested.inputValue(), draft);
    assert.equal((await read()).blocks.at(-1).rows[1][1], expected.at(-1).rows[1][1]);
    await tablet.locator("[data-doc=compare]").click();
    const compare = tablet.locator(".dc-compare");
    await compare.locator("legend", {hasText:"第 2 行第 2 列"}).waitFor();
    assert.equal(await compare.count(), 1);
    assert.deepEqual(await compare.locator("pre").allTextContents(), [draft, expected.at(-1).rows[1][1]]);
    await compare.locator('input[value="saved"]').check();
    await tablet.locator("[data-doc=apply-merge]").click();
    await tablet.locator("[data-doc=save]").click();
    await converged(read);
    proof.conflict = {status:409, retainedDraft:true, resolvedManually:true};

    phase = "逐版回读";
    await verifyHistory(read);
    assert.ok(writes.every(w => w.id && (w.timedOut || [200, 409].includes(w.status))));
    assert.equal(writes.length, edits.length + 3);
    assert.equal(new Set(writes.map(w => w.id)).size, writes.length - 2);
    const ms = writes.filter(w => !w.timedOut).map(w => w.ms).sort((a,b) => a - b);
    const range = (rows, field) => {
      const times = rows.map(w => w[field]);
      return [Math.min(...times), Math.max(...times)];
    };
    proof.saves = {attempts:writes.length, commits:edits.length, merged:writes.filter(w => w.merged).length,
      replayed:writes.filter(w => w.replayed).length, conflicts:writes.filter(w => w.status === 409).length,
      timedOut:writes.filter(w => w.timedOut).length,
      injectedUploadMs:range(writes, "up"), injectedReplyMs:range(writes.filter(w => !w.timedOut), "down"),
      p95UntilReplyReadyMs:ms[Math.ceil(ms.length * 0.95) - 1]};
    assert.deepEqual(proof.errors, []);
    assert.deepEqual(proof.blocked, []);
    proof.passed = true;
  } catch (error) {
    process.exitCode = 1;
    proof.errors.push(phase+" "+error.message);
    console.error(phase, error, writes.slice(-6));
    for (const page of pages) console.error(await page.evaluate(() => document.body.innerText.slice(-400)).catch(() => null));
  } finally {
    await Promise.allSettled(browsers.map(browser => browser.close()));
    server.kill();
    console.log(JSON.stringify({...proof, elapsedMs:Date.now() - started}));
  }
})();
