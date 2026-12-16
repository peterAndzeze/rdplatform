// From a new drawing to immutable SVGs. Only the temporary loopback platform is reachable.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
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
  if (qa) await page.screenshot({path:path.join(qa,"workflow-"+name+".png"),animations:"disabled"});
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
    const palette = board.locator(".draw-palette");
    const node = board.locator("[data-node=n2]");
    const preview = page.locator("[data-diagram]");
    const label = board.locator(".draw-label");
    const title = "门店订单部分取消 · 受理流程";

    const rename = async text => {
      const input = board.locator(".draw-inline");
      await input.fill(text);
      await input.press("Enter");
      await input.waitFor({state:"hidden"});
    };
    const selectEdge = async () => {
      // Edges may bend. Click a point on the path rather than the center of its bounding box.
      const point = await board.locator('[data-edge="0"] path[stroke=transparent]').evaluate(path => {
        const p = path.getPointAtLength(path.getTotalLength()/2).matrixTransform(path.getScreenCTM());
        return [p.x,p.y];
      });
      await page.mouse.click(...point);
      await board.locator("[data-route=curve]").waitFor();
    };
    const apply = async () => {
      await draw("apply").click();
      await board.waitFor({state:"detached"});
    };
    const save = () => documentAction("save_document",()=>page.locator("[data-doc=save]").click());
    const previewPath = () => preview.locator('[data-edge="0"] path').first().getAttribute("d");
    const exportSVG = async expectedPath => {
      const [file] = await Promise.all([page.waitForEvent("download"),draw("download").click()]);
      assert.match(file.suggestedFilename(),/\.svg$/);
      const svg = fs.readFileSync(await file.path(),"utf8");
      const summary = await page.evaluate(xml=>{
        const doc = new DOMParser().parseFromString(xml,"image/svg+xml");
        return {
          root:doc.documentElement.localName,
          path:doc.querySelector('[data-edge="0"] path')?.getAttribute("d"),
          label:doc.querySelector('[data-edge="0"] text')?.textContent,
          titles:Array.from(doc.querySelectorAll("[data-node] title"),el=>el.textContent),
          editorControls:doc.querySelectorAll("[data-port], [stroke=transparent]").length,
        };
      },svg);
      assert.deepEqual(summary,{root:"svg",path:expectedPath,label:"受理成功",titles:["受理","订单台账"],editorControls:0});
      return svg;
    };

    phase = "直达画板并从右侧连接点选择数据库";
    await page.goto(origin+"/#documents/board");
    await draw("rect").click();
    await rename("受理");
    await board.locator("[data-port=right]").click();
    await palette.waitFor();
    proof.shapes = await palette.locator("[data-shape]").count();
    assert.ok(proof.shapes>=20);
    await shot("next");
    await palette.locator("[data-shape=database]").click();
    await rename("订单台账");
    assert.equal(await board.locator("[data-edge]").count(),1);
    assert.equal(await node.locator("title").textContent(),"订单台账");
    const original = await node.getAttribute("transform");
    const outline = () => node.locator("path").first().getAttribute("d");
    const database = await outline();
    phase = "修改为服务器并保留图形文字、位置和现有连线";
    await draw("change").click();
    await palette.locator("[data-shape=server]").click();
    assert.equal(await node.locator("title").textContent(),"订单台账");
    assert.equal(await node.getAttribute("transform"),original);
    assert.notEqual(await outline(),database);
    phase = "调整节点位置并设置带条件的折线";
    // Offset the two steps so the selected elbow must actually turn.
    const box = await node.boundingBox();
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2+140,{steps:12});
    await page.mouse.up();
    assert.notEqual(await node.getAttribute("transform"),original);
    await selectEdge();
    await board.locator("[data-route=elbow]").click();
    await label.fill("受理成功");
    await label.press("Enter");
    await apply();
    await page.locator(".docs-title").fill(title);
    const first = await save();
    assert.equal(first.version,1);
    const graph = first.blocks[0].drawing;
    assert.deepEqual(graph.nodes.map(n=>[n.id,n.kind,n.label]),[["n1","rect","受理"],["n2","server","订单台账"]]);
    assert.equal(graph.edges.length,1);
    const edge = graph.edges[0];
    assert.deepEqual([edge.from,edge.to,edge.label,edge.route],["n1","n2","受理成功","elbow"]);
    const elbow = await previewPath();
    assert.match(elbow,/^M.+L.+L/);
    proof.changedShape = true;

    phase = "重新加载后导出折线版并修改为曲线";
    const loaded = await documentAction("get_document",()=>page.reload());
    assert.deepEqual(loaded.blocks,first.blocks);
    assert.equal(await previewPath(),elbow);
    await page.locator(".dc-auto").uncheck();
    await preview.click();
    const originalSVG = await exportSVG(elbow);
    await selectEdge();
    assert.equal(await board.locator("[data-route=elbow]").getAttribute("aria-pressed"),"true");
    await board.locator("[data-route=curve]").click();
    assert.equal(await label.inputValue(),"受理成功");
    await shot("curve");
    await apply();
    const latest = await save();
    assert.equal(latest.id,first.id);
    assert.equal(latest.version,2);
    assert.deepEqual(latest.block_ids,first.block_ids);
    assert.deepEqual(latest.blocks[0].drawing,{nodes:graph.nodes,edges:[{...edge,route:"curve"}]});
    proof.versions = latest.history.length;
    assert.equal(proof.versions,2);
    const curve = await previewPath();
    assert.match(curve,/^M.+[CQ]/);
    await preview.click();
    await exportSVG(curve);
    await draw("close").click();
    proof.routes = [edge.route,latest.blocks[0].drawing.edges[0].route];

    phase = "回看第一版仅可查看，导出内容与原文件完全相同";
    const archive = await documentAction("get_document",()=>page.goto(origin+"/#documents/"+first.id+"/v/1"));
    assert.deepEqual(archive.blocks,first.blocks);
    await page.locator(".docs-version").filter({hasText:"只读"}).waitFor();
    assert.equal(await page.locator("[data-doc=save]").count(),0);
    assert.equal(await previewPath(),elbow);
    await preview.click();
    await board.waitFor();
    assert.equal(await board.locator("[data-draw=apply],[data-port],[data-route],[data-draw=change],.draw-label,.draw-inline").count(),0);
    await node.dblclick();
    await page.keyboard.press("Delete");
    assert.equal(await node.locator("title").textContent(),"订单台账");
    assert.equal(await exportSVG(elbow),originalSVG);
    await draw("close").click();
    proof.history = proof.readonly = proof.svg = true;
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
