// Exercise workspace tools through the public document UI in a temporary, loopback-only project.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const path = require("node:path");
const {chromium} = require("playwright");

const script = `
import json, secrets, signal, tempfile
from rdplatform.domain import Actor
from rdplatform.platform import Platform
from rdplatform.server import build_server

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
with tempfile.TemporaryDirectory() as temp:
    platform = Platform(temp, tracked_repos={})
    assert not platform.models
    token = secrets.token_urlsafe(36)
    actor = Actor("产品 · 林岚", "store-demo", "owner", "product")
    server = build_server(platform, 0, {token: actor})
    print(json.dumps(dict(origin=f"http://127.0.0.1:{server.server_port}", token=token)), flush=True)
    server.serve_forever()
`;
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("AI_RD_")));
const server = spawn("python3", ["-B","-c",script], {env, stdio:["ignore","pipe","inherit"]});
const qa = process.env.RD_QA_DIR;
const proof = {isolated:true, requests:[], errors:[], unexpectedOrigins:[]};
let browser, page, phase = "启动临时平台";

async function documentAction(action, trigger) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith("/api/actions") && r.request().postDataJSON().action===action),
    trigger(),
  ]);
  const body = await response.json();
  assert.equal(response.status(),200,body.error);
  const item = body.result;
  await page.locator(".docs-version").filter({hasText:"v"+item.version+" · "}).waitFor();
  assert.equal(item.blocks.length,1);
  assert.equal(item.blocks[0].type,"drawing");
  return item;
}

async function shot(name) {
  if (qa) await page.screenshot({path:path.join(qa,"workspace-"+name+".png"),animations:"disabled"});
}

(async () => {
  try {
    const [bytes] = await Promise.race([once(server.stdout,"data"), once(server,"exit").then(() => {
      throw Error("临时服务启动失败");
    })]);
    const {origin,token} = JSON.parse(String(bytes));
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    page = await browser.newPage({viewport:{width:1440,height:1080},locale:"zh-CN",acceptDownloads:true});
    page.setDefaultTimeout(10000);
    page.on("pageerror",e=>proof.errors.push(e.message));
    await page.route("**/*",route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin) {
        proof.unexpectedOrigins.push(url.origin);
        return route.abort();
      }
      if (url.pathname === "/api/actions") {
        const action = req.postDataJSON().action;
        proof.requests.push(action);
        if (!["get_document","sync_document","save_document"].includes(action)) return route.abort();
      }
      return route.continue();
    });
    const auth = await page.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
    assert.equal(auth.status(),200);
    const board = page.locator(".draw-dialog[open]");
    const draw = name => board.locator("[data-draw="+name+"]");
    const preview = page.locator("[data-diagram]");
    const node = id => board.locator("[data-node="+id+"]");
    const frame = async () => page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    // Convert model coordinates through the browser's current transform, including zoom and pan.
    const screen = (x,y) => node("n1").evaluate((el,point)=>{
      const p = new DOMPoint(...point).matrixTransform(el.ownerSVGElement.getScreenCTM());
      return [p.x,p.y];
    },[x,y]);
    const positions = () => board.locator("[data-node]").evaluateAll(nodes=>Object.fromEntries(nodes.map(el=>{
      const matrix = el.ownerSVGElement.getScreenCTM().inverse().multiply(el.getScreenCTM());
      return [el.dataset.node,[Math.round(matrix.e),Math.round(matrix.f)]];
    })));
    const drag = async ([x,y],target) => {
      await page.mouse.move(x,y);
      await page.mouse.down();
      await page.mouse.move(...target,{steps:10});
      await page.mouse.up();
      await frame();
    };
    const translate = async (id,dx,dy) => {
      const [x,y] = (await positions())[id];
      await drag(await screen(x,y),await screen(x+dx,y+dy));
    };
    const movedTogether = (before,after) => {
      const delta = id => after[id].map((n,i)=>n-before[id][i]);
      assert.ok(delta("n1").every(n=>Math.abs(n)>10));
      assert.deepEqual(delta("n1"),delta("n2"));
      for (const id of ["n3","n4","n5"]) assert.deepEqual(after[id],before[id]);
    };
    const checkPositions = (graph,coords) => {
      assert.equal(graph.nodes.length,Object.keys(coords).length);
      for (const n of graph.nodes) assert.deepEqual([n.x,n.y],coords[n.id]);
    };
    const apply = async () => {
      await draw("apply").click();
      await board.waitFor({state:"detached"});
    };
    const save = () => documentAction("save_document",()=>page.locator("[data-doc=save]").click());

    phase = "空白画板加载流程图，框选两个相邻节点";
    await page.goto(origin+"/#documents/board/storeV2");
    await node("n27").waitFor();
    assert.equal(await board.locator("[data-node]").count(),27);
    assert.equal(await board.locator("[data-edge]").count(),32);
    await draw("close").click();
    await board.waitFor({state:"detached"});
    assert.match(await page.locator(".docs-title").inputValue(),/取消 v2/);
    proof.directLink=true;
    await page.goto(origin+"/#documents/board");
    await board.locator("select.draw-template").selectOption("flow");
    await node("n5").waitFor();
    await frame();
    const original = await positions();
    const [[ax,ay],[bx,by]] = [original.n1,original.n2];
    await drag(await screen(ax-95,ay-64),await screen(bx+95,by+64));
    await draw("group").click();
    await draw("ungroup").waitFor();
    proof.marquee = true;

    phase = "组合拖拽、撤销重做和保存";
    await translate("n1",33,96);
    const moved = await positions();
    movedTogether(original,moved);
    await shot("group");
    await draw("undo").click();
    assert.deepEqual(await positions(),original);
    await draw("redo").click();
    assert.deepEqual(await positions(),moved);
    await apply();
    await page.locator(".docs-title").fill("需求评审 · 组合与缩放");
    const first = await save();
    assert.equal(first.version,1);
    const grouped = first.blocks[0].drawing;
    assert.equal(grouped.version,2);
    checkPositions(grouped,moved);
    const [a,b,...other] = grouped.nodes;
    assert.match(a.group,/^g[0-9]{1,8}$/);
    assert.equal(a.group,b.group);
    assert.ok(other.every(n=>!Object.hasOwn(n,"group")));
    proof.group = true;

    phase = "刷新后点击任意组成员，确认整组移动";
    const loaded = await documentAction("get_document",()=>page.reload());
    assert.deepEqual(loaded.blocks,first.blocks);
    await page.locator(".dc-auto").uncheck();
    await preview.click();
    await node("n2").waitFor();
    await frame();
    assert.deepEqual(await positions(),moved);
    await node("n2").click();
    await draw("ungroup").waitFor();
    await translate("n1",-27,-44);
    const restored = await positions();
    movedTogether(moved,restored);
    proof.regroupedOnOpen = true;

    phase = "解组，再用 Shift 点选两个节点";
    await draw("ungroup").click();
    const clear = async () => page.mouse.click(...await screen(830,365));
    await clear();
    await node("n1").click();
    await node("n2").click({modifiers:["Shift"]});
    await draw("group").waitFor();
    await clear();
    proof.shift = true;

    phase = "拖动右下角调整单个图形大小，验证撤销重做";
    await node("n2").click();
    const handle = board.locator("[data-resize=se]");
    await handle.waitFor();
    const box = await handle.boundingBox();
    const start = [box.x+box.width/2,box.y+box.height/2];
    const size = () => node("n2").locator("path").first().evaluate(el=>{
      const {width,height} = el.getBoundingClientRect();
      return [Math.round(width),Math.round(height)];
    });
    const before = await size();
    await drag(start,[start[0]+75,start[1]+48]);
    const after = await size();
    const resized = await positions();
    assert.ok(after.every((n,i)=>n>before[i]+20));
    assert.deepEqual(resized.n1,restored.n1);
    assert.ok(resized.n2.every((n,i)=>n>restored.n2[i]));
    await shot("resize");
    await draw("undo").click();
    assert.deepEqual(await positions(),restored);
    assert.deepEqual(await size(),before);
    await draw("redo").click();
    assert.deepEqual(await positions(),resized);
    assert.deepEqual(await size(),after);
    proof.undoRedo = true;
    await apply();
    const second = await save();
    assert.equal(second.id,first.id);
    assert.equal(second.version,2);
    assert.deepEqual(second.block_ids,first.block_ids);
    const changed = second.blocks[0].drawing;
    assert.equal(changed.version,2);
    assert.deepEqual(changed.edges,grouped.edges);
    checkPositions(changed,resized);
    assert.ok(changed.nodes.every(n=>!Object.hasOwn(n,"group")));
    assert.deepEqual(changed.nodes.slice(2),other);
    const {x,y,width,height} = changed.nodes[1];
    assert.ok(Number.isInteger(width) && width>160);
    assert.ok(Number.isInteger(height) && height>90);
    proof.resize = {x,y,width,height};
    proof.versions = second.history.length;
    assert.equal(proof.versions,2);
    const latest = await documentAction("get_document",()=>page.reload());
    assert.deepEqual(latest.blocks,second.blocks);
    await preview.click();
    await node("n2").waitFor();
    assert.deepEqual(await positions(),resized);
    await draw("close").click();

    phase = "回看旧版，确认组合仍在、图形未缩放且历史不可编辑";
    const archive = await documentAction("get_document",()=>page.goto(origin+"/#documents/"+first.id+"/v/1"));
    assert.deepEqual(archive.blocks,first.blocks);
    await page.locator(".docs-version").filter({hasText:"只读"}).waitFor();
    assert.equal(await page.locator("[data-doc=save]").count(),0);
    await preview.click();
    await node("n1").waitFor();
    assert.deepEqual(await positions(),moved);
    await node("n1").click();
    await page.keyboard.press("Delete");
    assert.equal(await board.locator("[data-draw=apply],[data-draw=group],[data-draw=ungroup],[data-resize],[data-port]").count(),0);
    assert.deepEqual(await positions(),moved);
    await draw("close").click();
    proof.history = proof.readonly = true;
    assert.equal(proof.requests.filter(action=>action==="save_document").length,2);
    assert.ok(proof.requests.every(action=>["get_document","sync_document","save_document"].includes(action)));
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } catch (err) {
    console.error(phase,err,proof.errors);
    if (page) console.error(await page.evaluate(()=>document.body.innerText.slice(-520)).catch(()=>null));
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
