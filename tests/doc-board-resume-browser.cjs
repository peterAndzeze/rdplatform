// node tests/doc-board-resume-browser.cjs [--stress]
// Run from the repository root with Playwright and Python 3.11+.
// Three disposable Chrome profiles. Phone/tablet input and outages are simulated.
// All saves, conflicts and version reads use the real loopback application.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {setTimeout:delay} = require("node:timers/promises");
const {chromium, devices} = require("playwright");

const stress = process.argv.includes("--stress");
const rounds = stress ? 45 : 3;
const profiles = ["Desktop Chrome", "Pixel 5", "iPad Mini"];
const users = profiles.map((_, i) => "board-" + i);
const initial = {
  version:2,
  nodes:[
    {id:"n1", kind:"rect", label:"申请", x:160, y:240, width:188, height:92, color:"blue"},
    {id:"n2", kind:"diamond", label:"复核", x:510, y:240, color:"orange"},
    {id:"n3", kind:"ellipse", label:"退款", x:810, y:240, color:"teal", group:"g1"},
    {id:"n4", kind:"note", label:"留档", x:810, y:450, color:"purple", group:"g1"},
  ],
  edges:[
    {from:"n1", to:"n2", label:"提交", route:"straight", fromPort:"right", toPort:"left"},
    {from:"n2", to:"n3", label:"通过", route:"elbow"},
    {from:"n3", to:"n4", label:"完成", fromPort:"bottom", toPort:"top"},
  ],
};
const blocks = drawing => [{type:"drawing", text:"退款流程", drawing}];
const seed = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor, REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as tmp:
    p = Platform(tmp, tracked_repos={})
    actors = [Actor(name, "store-demo", "editor" if i else "owner", name)
              for i, name in enumerate(${JSON.stringify(users)})]
    tokens = [secrets.token_urlsafe(36) for _ in actors]
    http = build_server(p, 0, dict(zip(tokens, actors)))
    assert http.server_address[0] == "127.0.0.1" and not p.models
    for actor in actors[1:]:
        p.apply(actors[0], "set_access_grant",
                dict(project="P-01", kind="member", subject=actor.identity, repos=list(REPOS)))
    doc = p.apply(actors[0], "save_document", dict(
        project="P-01", title="画板弱网协作", expected_version=0, blocks=${JSON.stringify(blocks(initial))}))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}", tokens=tokens, doc=doc["id"])), flush=True)
    http.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("AI_RD_")));
const server = spawn("python3", ["-B", "-c", seed], {env, stdio:["ignore","pipe","inherit"]});
const root = fs.mkdtempSync(path.join(os.tmpdir(), "doc-board-resume-"));
const started = Date.now();
const proof = {passed:false, isolated:true, identities:"simulated", physicalDevices:false,
  emulatedProfiles:profiles, stress, restarts:[0,0,0], rounds:[], errors:[], blocked:[]};
const pages = [], pids = new Set(), writes = [], history = [{who:0, graph:initial}];
const board = i => pages[i].locator(".draw-dialog[open]");
const draw = (i, action) => board(i).locator("[data-draw=" + action + "]");
const mode = (i, state) => pages[i].locator(".doc-stream[data-state=" + state + "]").waitFor();
const saved = (i, v) => pages[i].locator(".docs-version", {hasText:"v" + v + " · 已保存"}).waitFor();
const preview = i => pages[i].locator("[data-diagram]");
const select = (i, target) => devices[profiles[i]].hasTouch ? target.tap() : target.click();
const node = i => board(i).locator("[data-node=n1]");
const edge = i => board(i).locator('[data-edge="0"] text');
let phase = "启动", setup, barrier;

function rendezvous() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve, writers:new Set()};
}

async function network(route, who) {
  const request = route.request(), url = new URL(request.url());
  if (url.origin !== setup.origin) {
    proof.blocked.push(url.origin);
    return route.abort();
  }
  if (url.pathname !== "/api/actions") return route.continue();
  const {action, payload} = request.postDataJSON();
  if (action === "sync_document") await delay(65 + who * 40);
  if (action !== "save_document") return route.continue();
  const scale = stress ? 2 : 1;
  const up = scale * (110 + (writes.length * 83 + who * 31) % 210);
  const down = scale * (160 + (writes.length * 117 + who * 53) % 380);
  const row = {who, from:payload.expected_version, up, down};
  writes.push(row);
  // Hold both real saves until each peer has sent a request from the same base.
  if (barrier) {
    barrier.writers.add(who);
    if (barrier.writers.size === 2) barrier.resolve();
    await barrier.promise;
  }
  await delay(up);
  const response = await route.fetch({maxRedirects:0});
  const {result} = await response.json();
  Object.assign(row, {status:response.status(), version:result?.version, merged:!!result?.merged});
  await delay(down);
  await route.fulfill({response});
}

async function launch(i, offline = false) {
  const {origin, tokens, doc} = setup;
  const first = !pages[i];
  if (!first) {
    // Wait for actual IndexedDB writes, without copying browser state or credentials.
    assert.ok(await pages[i].evaluate(async () => (await import("/doc-offline.js")).flushDrafts()));
    await pages[i].context().close();
    proof.restarts[i]++;
  }
  const ctx = await chromium.launchPersistentContext(path.join(root, users[i]), {
    ...devices[profiles[i]], locale:"zh-CN", headless:true, executablePath:process.env.BROWSER_EXECUTABLE,
    args:["--enable-automation", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  });
  const page = pages[i] = ctx.pages()[0] || await ctx.newPage();
  const cdp = await ctx.browser().newBrowserCDPSession();
  const {processInfo} = await cdp.send("SystemInfo.getProcessInfo");
  const pid = processInfo.find(p => p.type === "browser").id;
  assert.ok(pid && !pids.has(pid));
  pids.add(pid);
  proof.browser = ctx.browser().version();
  await cdp.detach();
  page.setDefaultTimeout(18000);
  page.on("pageerror", e => proof.errors.push(e.message));
  await page.route("**/*", route => network(route, i).catch(async error => {
    proof.errors.push(error.message);
    await route.abort().catch(() => {});
  }));
  await ctx.setOffline(offline);
  if (first) {
    const auth = await ctx.request.post(origin + "/api/session", {headers:{Origin:origin}, data:{token:tokens[i]}});
    assert.ok(auth.ok());
  }
  await page.goto(origin + "/#documents/" + doc);
  if (offline) await page.locator(".doc-offline-bar", {hasText:"离线编辑"}).waitFor();
  await page.waitForFunction(() => !!navigator.serviceWorker.controller);
}

async function read(i, version) {
  const {origin, doc} = setup;
  const res = await pages[i].request.post(origin + "/api/actions", {headers:{Origin:origin},
    data:{action:"get_document", payload:{document:doc, version}}});
  assert.ok(res.ok());
  return (await res.json()).result;
}

async function head(i) {
  const doc = await read(i);
  assert.equal(doc.version, history.length);
  assert.deepEqual(doc.blocks, blocks(history.at(-1).graph));
  assert.equal(doc.history.length, history.length);
  return doc;
}

async function checkGraph(i, graph, live) {
  await board(i).waitFor();
  assert.equal(await board(i).evaluate(el => el.liveEnabled()), live);
  assert.deepEqual(await board(i).evaluate(el => el.snapshot()), graph, profiles[i]);
  assert.deepEqual(await board(i).locator("[data-node] title").allTextContents(), graph.nodes.map(n => n.label));
  assert.deepEqual(await board(i).locator("[data-edge] text").allTextContents(), graph.edges.map(e => e.label));
}

async function synced(i) {
  await saved(i, history.length);
  await mode(i, "online");
  if (!await board(i).count()) await select(i, preview(i));
  await draw(i, "live").filter({hasText:"已同步"}).waitFor();
  await checkGraph(i, history.at(-1).graph, true);
}

async function rename(i, target, before, after) {
  await select(i, target);
  const label = board(i).locator(".draw-label");
  await label.waitFor();
  assert.equal(await label.inputValue(), before);
  await label.fill(after);
  await label.press("Enter");
  await pages[i].keyboard.press("Escape");
}

function commit(who, change) {
  const graph = structuredClone(history.at(-1).graph);
  change(graph);
  history.push({who, graph});
}

async function cycle(r) {
  const a = (r - 1) % 3, b = r % 3, c = (r + 1) % 3;
  const from = history.length, start = Date.now(), offset = writes.length;
  const base = history.at(-1).graph;
  const color = r % 2 ? "teal" : "purple", route = r % 2 ? "curve" : "elbow";
  const local = structuredClone(base);
  local.nodes[0].label = "申请单" + r;
  local.edges[0].label = "第" + r + "次提交";
  phase = "第 " + r + " 轮断网修改节点和连线";
  await pages[a].context().setOffline(true);
  await mode(a, "offline");
  await rename(a, node(a), base.nodes[0].label, local.nodes[0].label);
  await rename(a, edge(a), base.edges[0].label, local.edges[0].label);
  await draw(a, "live").filter({hasText:"已存本机"}).waitFor();
  await checkGraph(a, local, true);
  await head(b);

  phase = "第 " + r + " 轮离线重启及两端并发修改";
  barrier = rendezvous();
  await Promise.all([
    launch(a, true),
    select(b, node(b)).then(() => select(b, board(b).locator("[data-color=" + color + "]"))),
    select(c, edge(c)).then(() => select(c, board(c).locator("[data-route=" + route + "]"))),
  ]);
  await Promise.all([saved(b, from + 2), saved(c, from + 2)]);
  barrier = null;
  const pair = writes.slice(offset).sort((x, y) => x.version - y.version);
  assert.deepEqual(new Set(pair.map(row => row.who)), new Set([b,c]));
  assert.equal(pair.length, 2);
  for (const [j, row] of pair.entries()) {
    assert.deepEqual([row.status, row.from, row.version, row.merged], [200, from, from + j + 1, !!j]);
    commit(row.who, graph => {
      if (row.who === b) graph.nodes[0].color = color;
      else graph.edges[0].route = route;
    });
  }
  await Promise.all([synced(b), synced(c), head(b)]);
  // A dirty live document reopens as a document draft. Reopen the board
  // to inspect its full, still-offline graph before allowing any server read.
  await select(a, preview(a));
  await checkGraph(a, local, false);
  await select(a, draw(a, "close"));
  assert.equal(writes.length, offset + 2);

  phase = "第 " + r + " 轮重连核对三端及服务端";
  const reconnect = Date.now();
  commit(a, graph => {
    graph.nodes[0].label = local.nodes[0].label;
    graph.edges[0].label = local.edges[0].label;
  });
  await pages[a].context().setOffline(false);
  await Promise.all([synced(a), synced(b), synced(c)]);
  await head(b);
  assert.equal(writes.length, offset + 3);
  const last = writes.at(-1);
  assert.deepEqual([last.who, last.status, last.from, last.version, last.merged], [a, 200, from, from + 3, true]);
  proof.rounds.push({round:r, offlineProfile:profiles[a], from, to:history.length, peerOrder:pair.map(w => w.who),
    offlineMs:reconnect - start, reconnectMs:Date.now() - reconnect});
  console.error(phase, "v" + history.length, "OK");
}

// Two local branches from the same revision. The tablet's unapplied board
// must stay private. The phone's live edit must stop at a real HTTP conflict.
async function conflicts() {
  phase = "平板私有画板与手机实时画板同时离线";
  const [desktop, phone, tablet] = [0,1,2];
  const from = history.length, offset = writes.length;
  const base = history.at(-1).graph;
  await select(tablet, draw(tablet, "close"));
  await pages[tablet].locator(".dc-auto").uncheck();
  await select(tablet, preview(tablet));
  await checkGraph(tablet, base, false);
  async function branch(i, label, text) {
    const local = structuredClone(base);
    local.nodes[0].label = label;
    local.edges[0].label = text;
    await pages[i].context().setOffline(true);
    await mode(i, "offline");
    await rename(i, node(i), base.nodes[0].label, label);
    await rename(i, edge(i), base.edges[0].label, text);
    await draw(i, i === phone ? "live" : "draft").filter({hasText:"已存本机"}).waitFor();
    await checkGraph(i, local, i === phone);
    return local;
  }
  const [draft, mine] = await Promise.all([
    branch(tablet, "未应用的申请", "仅本机"), branch(phone, "手机申请", "手机提交"),
  ]);
  await head(desktop);
  assert.equal(writes.length, offset);

  phase = "同伴更新同一节点文字和连线说明，离线草稿重启";
  await Promise.all([launch(phone, true), launch(tablet, true), (async () => {
    await rename(desktop, node(desktop), base.nodes[0].label, "线上申请");
    commit(desktop, g => { g.nodes[0].label = "线上申请"; });
    await synced(desktop);
    await rename(desktop, edge(desktop), base.edges[0].label, "线上提交");
    commit(desktop, g => { g.edges[0].label = "线上提交"; });
    await synced(desktop);
  })()]);
  await checkGraph(tablet, draft, false);
  await select(phone, preview(phone));
  await checkGraph(phone, mine, false);
  await select(phone, draw(phone, "close"));
  await head(desktop);
  assert.equal(writes.length, offset + 2);

  phase = "平板续写并联网重启，不自动提交未应用画板";
  await rename(tablet, edge(tablet), draft.edges[0].label, "私有续写");
  draft.edges[0].label = "私有续写";
  await draw(tablet, "draft").filter({hasText:"已存本机"}).waitFor();
  await launch(tablet);
  await mode(tablet, "online");
  await checkGraph(tablet, draft, false);
  await head(desktop);
  assert.equal(writes.length, offset + 2);
  proof.privateBoard = {offlineRestart:true, onlineRestart:true, unpublished:true};

  phase = "手机重连冲突，关闭重启后逐项核对双方";
  const alternatives = async () => {
    await mode(phone, "conflict");
    const page = pages[phone];
    await page.locator("[data-doc=compare]").click();
    await page.locator(".dc-compare pre").first().waitFor();
    assert.deepEqual(await page.locator(".dc-compare pre").allTextContents(),
      [mine.nodes[0].label, "线上申请", mine.edges[0].label, "线上提交"]);
    assert.equal(await page.locator(".dc-picture svg").count(), 4);
    assert.ok(await page.locator("[data-doc=apply-merge]").isDisabled());
    await head(desktop);
  };
  await pages[phone].context().setOffline(false);
  await alternatives();
  assert.equal(writes.at(-1).status, 409);
  assert.equal(writes.at(-1).who, phone);
  assert.equal(writes.at(-1).from, from);
  await launch(phone);
  await alternatives();
  await checkGraph(tablet, draft, false);
  assert.equal(writes.length, offset + 3);
  proof.conflict = {status:409, from, serverVersion:history.length, fields:["node.label","edge.label"],
    afterRestart:true, autoOverwrite:false};
}

(async () => {
  try {
    const [bytes] = await Promise.race([once(server.stdout, "data"),
      once(server, "exit").then(() => { throw Error("测试服务启动失败"); })]);
    setup = JSON.parse(String(bytes));
    assert.match(setup.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    const sessions = await Promise.allSettled(users.map(async (_, i) => {
      await launch(i);
      await synced(i);
    }));
    for (const session of sessions) if (session.status === "rejected") throw session.reason;
    await head(0);
    for (let r = 1; r <= rounds; r++) await cycle(r);
    await conflicts();

    phase = "逐个版本回读作者、块标识和完整画板";
    const latest = await head(0);
    for (const [i, {who, graph}] of history.entries()) {
      const version = i + 1;
      const doc = await read(0, version);
      assert.equal(doc.version, version);
      assert.equal(doc.author_id, users[who]);
      assert.deepEqual(doc.block_ids, latest.block_ids);
      assert.deepEqual(doc.blocks, blocks(graph), "v" + version);
    }
    assert.equal(pids.size, profiles.length + proof.restarts.reduce((sum, n) => sum + n, 0));
    assert.equal(writes.length, history.length);
    assert.equal(writes.filter(w => w.status === 200).length, history.length - 1);
    assert.equal(writes.filter(w => w.merged).length, 2 * rounds);
    assert.deepEqual(proof.errors, []);
    assert.deepEqual(proof.blocked, []);
    const range = key => {
      const values = writes.map(w => w[key]);
      return [Math.min(...values), Math.max(...values)];
    };
    proof.saves = {attempts:writes.length, commits:history.length - 1, merged:writes.filter(w => w.merged).length,
      conflicts:writes.filter(w => w.status === 409).length, injectedUploadMs:range("up"), injectedReplyMs:range("down")};
    proof.verifiedVersions = history.length;
    proof.finalGraph = latest.blocks[0].drawing;
    proof.passed = true;
  } catch (error) {
    process.exitCode = 1;
    proof.errors.push(phase + " " + error.message);
    console.error(phase, error, writes.slice(-5));
    for (const page of pages) if (page) console.error(await page.evaluate(() => [
      document.querySelector(".docs-version")?.textContent, document.querySelector(".doc-stream")?.textContent,
      document.querySelector(".draw-dialog[open]")?.snapshot(), document.body.innerText.slice(-320),
    ]).catch(() => null));
  } finally {
    barrier?.resolve();
    await Promise.allSettled(pages.map(page => page.context().close()));
    server.kill();
    fs.rmSync(root, {recursive:true, force:true});
    console.log(JSON.stringify({...proof, processes:pids.size, writes, elapsedMs:Date.now() - started}));
  }
})();
