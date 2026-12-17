// node tests/doc-soak-browser.cjs [--minutes=15] [--android]
// Real server, temporary store and three isolated users. Only --android can
// supply physical mobile clients. A device descriptor never counts as hardware.
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const {setTimeout:wait}=require("node:timers/promises");
const fs=require("node:fs"), path=require("node:path"), os=require("node:os");
const {chromium,devices}=require("playwright");
const minutes=Number(process.argv.find(a=>a.startsWith("--minutes="))?.slice(10) ?? 0);
assert.ok(Number.isFinite(minutes) && minutes>=0 && minutes<=60);
const mobile=process.argv.includes("--android");
for (const arg of process.argv.slice(2)) assert.ok(arg==="--android" || /^--minutes=[0-9]+(?:\.[0-9]+)?$/.test(arg),"未知选项 "+arg);
const names=["desktop","phone","tablet"];
const seed=String.raw`
import json,secrets,signal,tempfile
from rdplatform.domain import Actor,REPOS
from rdplatform.platform import Platform
from rdplatform.server import build_server
from tests.test_document_images import data,png

def stop(*args):
    raise SystemExit

signal.signal(signal.SIGTERM,stop)
with tempfile.TemporaryDirectory() as tmp:
    p=Platform(tmp,tracked_repos={})
    actors=[Actor(n,"store-demo","owner" if i==0 else "editor",n)
            for i,n in enumerate(["desktop","phone","tablet"])]
    tokens=[secrets.token_urlsafe(36) for _ in actors]
    http=build_server(p,0,dict(zip(tokens,actors)))
    for a in actors[1:]:
        p.apply(actors[0],"set_access_grant",dict(project="P-01",kind="member",subject=a.identity,repos=list(REPOS)))
    pixels=(b"\0"+b"\x33\x99\x99\xff"*260)*110
    image=p.apply(actors[0],"upload_document_image",dict(project="P-01",data=data(png(260,110,pixels))))
    image["text"]="退款凭证"
    graph=dict(version=2,nodes=[dict(id="n"+str(i+1),kind="rect",color="blue",x=200+250*i,y=220,label=t)
        for i,t in enumerate(["订单","库存","退款"])],edges=[{"from":"n1","to":"n2","label":"锁定"},{"from":"n2","to":"n3","label":"退款"}])
    doc=p.apply(actors[0],"save_document",dict(title="门店订单部分取消 · 多端恢复",project="P-01",expected_version=0,
        blocks=[dict(type="paragraph",text=t) for t in ["订单","库存","退款"]]+[
          dict(type="table",text="",rows=[["系统","进度"],["订单","待处理"],["库存","待处理"],["退款","待处理"]]),
          image,dict(type="drawing",text="取消流程",drawing=graph)]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}",tokens=tokens,doc=doc["id"])),flush=True)
    http.serve_forever()
`;
const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith("AI_RD_")));
const server=spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),"rd-soak-"));
const proof={passed:false,isolated:true,identities:"simulated",mobileMode:mobile?"usb":"emulation",
  physicalDevices:false,network:"simulated",minutes,clients:{},restarts:[0,0,0],
  rounds:[],replays:0,errors:[],versions:1};
const clients=[],requests=[];
// Finish in-flight launches before closing the isolated processes and undoing
// the temporary USB mappings. Do not mark an interrupted run as passed.
let interrupted=false;
function stop() {
  interrupted=true;
  proof.passed=false;
  process.exitCode=1;
}
process.on("SIGINT",stop);
process.on("SIGTERM",stop);
function running() {
  if (interrupted) throw Error("长测已中止，正在清理临时资源");
}
let origin,doc,tokens,initial,expected,stage="启动",android;
const url=()=>origin+"/#documents/"+doc;
// Always wait for sibling launches before cleanup, even if a device failed.
async function together(jobs) {
  const results=await Promise.allSettled(jobs);
  running();
  const failure=results.find(r=>r.status==="rejected");
  if (failure) throw failure.reason;
}
const all=fn=>together([0,1,2].map(fn));
const field=(p,i)=>p.locator('.docs-block[data-index="'+i+'"] .docs-text');
const cell=(p,i)=>p.locator('.dt-cell[data-row="'+(i+1)+'"][data-col="1"]');
const caption=p=>p.locator(".di-image textarea");
const online=p=>p.locator('.doc-stream[data-state="online"]').waitFor();
const ready=async(p,v)=>{
  await p.locator(".docs-version",{hasText:"v"+v+" · 已保存"}).waitFor();
  await online(p);
};
async function read(version) {
  const r=await clients[0].p.request.post(origin+"/api/actions",{headers:{Origin:origin},
    data:{action:"get_document",payload:{document:doc,version}}});
  assert.ok(r.ok(),"read "+r.status());
  return (await r.json()).result;
}
async function persisted(p) {
  await p.locator(".doc-stream",{hasText:"已存本机"}).waitFor();
  assert.ok(await p.evaluate(async()=> (await import("/doc-offline.js")).flushDrafts()));
}
async function launch(i,offline=false) {
  if (clients[i]) {
    await clients[i].close();
    proof.restarts[i]++;
  }
  const device=mobile && i>0;
  let c;
  if (device) {
    c=await android.open(i);
  } else {
    const profile=[null,"Pixel 5","iPad Mini"][i];
    const context=await chromium.launchPersistentContext(path.join(tmp,names[i]),{
      ...(profile ? devices[profile] : {viewport:{width:1440,height:960}}),
      executablePath:process.env.BROWSER_EXECUTABLE,locale:"zh-CN",headless:true,
      args:["--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
    c={context,p:context.pages()[0] || await context.newPage(),close:()=>context.close()};
    proof.clients[names[i]]=profile ? {emulated:profile} : {host:process.platform,engine:"Chrome",automation:"headless"};
  }
  clients[i]=c;
  const {context,p}=c;
  p.setDefaultTimeout(24000);
  p.on("dialog",d=>d.accept());
  p.on("pageerror",e=>proof.errors.push(e.message));
  await context.setOffline(offline);
  await p.route("**/*",async route=>{
    const req=route.request(),u=new URL(req.url());
    if (u.origin!==origin) return route.abort();
    if (u.pathname!=="/api/actions" || req.postDataJSON().action!=="save_document") return route.continue();
    const {payload}=req.postDataJSON(),n=requests.length;
    const item={i,id:payload.mutation_id,from:payload.expected_version,
      up:180+(n*127+i*71)%660,down:240+(n*257+i*23)%830};
    requests.push(item);
    try {
      await wait(item.up);
      const response=await route.fetch({maxRedirects:0});
      item.status=response.status();
      const value=(await response.json()).result;
      item.to=value?.version;
      item.replayed=!!value?.replayed;
      await wait(item.down);
      if (c.drop && item.status===200) {
        c.drop=false;
        item.lost=true;
        return await route.abort("connectionreset");
      }
      await route.fulfill({response});
    } catch (e) {
      proof.errors.push(e.message);
      await route.abort().catch(()=>{});
    }
  });
  if (!offline) {
    const r=await p.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token:tokens[i]}});
    assert.ok(r.ok());
  }
  await p.goto(url());
  if (offline) await p.locator(".doc-offline-bar",{hasText:"离线编辑"}).waitFor();
  else {
    await ready(p,1);
    await p.waitForFunction(()=>navigator.serviceWorker.controller);
  }
}
async function inspect(p,blocks) {
  await p.locator('.di-open:enabled canvas[width="260"]').waitFor();
  const actual=await p.evaluate(()=>{
    const q=s=>[...document.querySelectorAll(s)];
    const canvas=q(".di-open canvas")[0];
    const pixels=canvas.getContext("2d").getImageData(0,0,canvas.width,canvas.height).data;
    return {text:q(".docs-text[contenteditable]").map(el=>el.textContent),
      cells:q(".dt-cell").map(el=>el.value), image:q(".di-image")[0].dataset.image,
      caption:q(".di-image textarea")[0].value,
      width:q(".di-frame")[0].style.width,
      pixels:pixels.length===260*110*4 && pixels.every((b,i)=>b===[51,153,153,255][i%4]),
      labels:q("[data-diagram] [data-node] title").map(el=>el.textContent),
      edges:q("[data-diagram] [data-edge]").length};
  });
  assert.deepEqual(actual,{text:blocks.slice(0,3).map(b=>b.text),cells:blocks[3].rows.flat(),
    image:blocks[4].image,caption:blocks[4].text,width:blocks[4].width+"%",pixels:true,
    labels:blocks[5].drawing.nodes.map(n=>n.label),edges:2});
}
function modify(blocks,i,r,offline,image,tail=false) {
  const marker=minutes>20 ? String.fromCodePoint(0x4e00+r) : "【"+r+"】";
  blocks[i].text+=marker+(tail ? "续" : "");
  if (!offline) return;
  blocks[3].rows[i+1][1]+=marker;
  if (image) {
    blocks[4].text+=marker;
    blocks[4].width=[100,75,50,25][r%4];
  }
  blocks[5].drawing.nodes[i].label=["订单","库存","退款"][i]+"校验"+r;
}
async function disconnected(i,r,image) {
  let {context,p}=clients[i];
  await context.setOffline(true);
  await p.locator('.doc-stream[data-state="offline"]').waitFor();
  const local=structuredClone(expected);
  modify(local,i,r,true,image);
  await field(p,i).fill(local[i].text);
  await cell(p,i).fill(local[3].rows[i+1][1]);
  if (image) {
    await caption(p).fill(local[4].text);
    await p.locator('[data-image-width="'+local[4].width+'"]').click();
  }
  await p.locator("[data-diagram]").click();
  const board=p.locator(".draw-dialog[open]");
  await board.locator("[data-node=n"+(i+1)+"]").click();
  const label=board.locator(".draw-label");
  await label.fill(local[5].drawing.nodes[i].label);
  await label.press("Enter");
  await board.locator("[data-draw=apply]").click();
  await persisted(p);
  await inspect(p,local);
  await launch(i,true);
  p=clients[i].p;
  await inspect(p,local);
  await field(p,i).fill(await field(p,i).textContent()+"续");
  await persisted(p);
}
async function cycle(r) {
  const started=Date.now(),version=proof.versions,first=requests.length;
  const writer=(r-1)%3, a=(writer+1)%3,b=(writer+2)%3;
  stage="第 "+r+" 轮两端离线";
  await together([disconnected(a,r,true),disconnected(b,r,false)]);
  stage="第 "+r+" 轮在线端继续编辑";
  const p=clients[writer].p;
  const next=structuredClone(expected);
  modify(next,writer,r,false,false);
  await field(p,writer).fill(next[writer].text);
  await ready(p,version+1);
  stage="第 "+r+" 轮两端重连";
  const rejoin=Date.now();
  clients[a].drop=r%3===0;
  await Promise.all([a,b].map(i=>clients[i].context.setOffline(false)));
  await all(i=>ready(clients[i].p,version+3));
  const ms=Date.now()-rejoin;
  stage="第 "+r+" 轮核对变更";
  const authors=new Set();
  for (let v=version+1;v<=version+3;v++) {
    const rev=await read(v),i=names.indexOf(rev.author_id);
    assert.ok(i>=0 && !authors.has(i));
    if (v===version+1) assert.equal(i,writer);
    authors.add(i);
    modify(expected,i,r,i!==writer,i===a,i!==writer);
    assert.equal(rev.version,v);
    assert.deepEqual(rev.block_ids,initial.block_ids);
    assert.deepEqual(rev.blocks,expected,"版本 "+v+" 的内容与作者修改不符");
  }
  const head=await read();
  assert.equal(head.history.length,version+3);
  assert.deepEqual(head.blocks,expected);
  await all(i=>inspect(clients[i].p,expected));
  const saves=requests.slice(first);
  assert.equal(saves.length,r%3===0 ? 4 : 3);
  assert.ok(saves.every(s=>s.status===200 && s.id));
  assert.equal(new Set(saves.map(s=>s.id)).size,3);
  if (r%3===0) {
    const lost=saves.find(s=>s.lost);
    assert.ok(lost && saves.some(s=>s.replayed && s.id===lost.id && s.to===lost.to));
    proof.replays++;
  }
  assert.deepEqual(proof.errors,[]);
  proof.versions+=3;
  proof.rounds.push({r,writer:names[writer],version:proof.versions,reconnectedMs:ms,elapsedMs:Date.now()-started});
  console.error(JSON.stringify(proof.rounds.at(-1)));
}
(async()=>{
  try {
    const [bytes]=await Promise.race([once(server.stdout,"data"),once(server,"exit").then(()=>{throw Error("启动失败")})]);
    ({origin,doc,tokens}=JSON.parse(String(bytes)));
    if (mobile) {
      android=await require("./doc-android.cjs").prepare(origin,proof.clients);
    }
    running();
    await all(i=>launch(i));
    initial=await read();
    expected=structuredClone(initial.blocks);
    await all(i=>inspect(clients[i].p,expected));
    const start=Date.now();
    for (let r=1;r<=3 || Date.now()-start<minutes*60000;r++) await cycle(r);
    running();
    proof.elapsedMs=Date.now()-start;
    proof.attempts=requests.length;
    proof.uplinkMs=[Math.min(...requests.map(q=>q.up)),Math.max(...requests.map(q=>q.up))];
    proof.replyMs=[Math.min(...requests.map(q=>q.down)),Math.max(...requests.map(q=>q.down))];
    if (mobile) {
      for (const i of [1,2]) {
        const role=proof.clients[names[i]];
        assert.equal(role.transport,"USB");
        assert.equal(role.launches,1+proof.restarts[i]);
        assert.ok(proof.restarts[i]>=2);
      }
      proof.physicalDevices=true;
    }
    proof.passed=true;
  } catch (error) {
    console.error(stage,error);
    for (const c of clients) if (c && !mobile) console.error(await c.p.evaluate(()=>document.body.innerText.slice(-240)).catch(()=>null));
    process.exitCode=1;
  } finally {
    const cleanup=await Promise.allSettled(clients.map(c=>c.close()));
    try {
      await android?.dispose();
      assert.ok(cleanup.every(r=>r.status==="fulfilled"));
    } catch {
      proof.errors.push("无法确认浏览器或 USB 映射已清理");
      proof.passed=false;
      process.exitCode=1;
    }
    server.kill();
    fs.rmSync(tmp,{recursive:true,force:true});
    console.log(JSON.stringify(proof));
  }
})();
