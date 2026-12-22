// Disposable HTTP workspace. The browser speech source alone is simulated.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const path = require("node:path");
const {chromium} = require("playwright");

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
    author = Actor("产品 · 林岚", "store-demo", "owner", "author")
    editor = Actor("研发 · 方远", "store-demo", "editor", "editor")
    viewer = Actor("审阅 · 宋初", "store-demo", "viewer", "viewer")
    tokens = [secrets.token_urlsafe(36) for _ in range(3)]
    http = build_server(p, 0, dict(zip(tokens, [author, editor, viewer])))
    for who in (editor, viewer):
        p.apply(author, "set_access_grant", dict(project="P-01", kind="member",
            subject=who.identity, repos=list(REPOS), environments={}))
    doc = p.apply(author, "save_document", dict(project="P-01", title="门店订单部分取消 · 退款与返券",
        expected_version=0, blocks=[
            dict(type="paragraph", text="门店退款，核对库存。", marks=[dict(kind="bold", start=0, end=2)]),
            dict(type="paragraph", text="返券待确认。"),
            dict(type="table", text="", rows=[["编号","动作"],["AC-03","复核券"]])]))
    print(json.dumps(dict(origin=f"http://127.0.0.1:{http.server_port}", tokens=tokens, doc=doc["id"])), flush=True)
    http.serve_forever()
`;

// Deliberately defer end() so results arriving between stop and end exercise the real editor.
function device() {
  const calls = window.speechCalls = [];
  class LocalSpeech extends EventTarget {
    static async available(options) {
      if (!options.processLocally || !options.langs.includes("zh-CN")) throw Error("非本地中文识别");
      return "available";
    }
    emit(type, fields={}) {
      const event = Object.assign(new Event(type),fields);
      this.dispatchEvent(event);
      this["on"+type]?.(event);
    }
    start() {
      if (!this.processLocally || this.lang!=="zh-CN") throw Error("拒绝非本地识别");
      calls.push(this);
      queueMicrotask(()=>this.emit("start"));
    }
    stop() { this.stopped = true; }
    abort() { this.aborted = true; this.emit("end"); }
    result(text,final) {
      const row = Object.assign([{transcript:text,confidence:.97}],{isFinal:final});
      this.emit("result",{resultIndex:0,results:[row]});
    }
  }
  LocalSpeech.prototype.processLocally = false;
  window.SpeechRecognition = window.webkitSpeechRecognition = LocalSpeech;
  if (navigator.mediaDevices) navigator.mediaDevices.getUserMedia = async()=>{
    window.rawRequested = true;
    throw Error("此测试禁止真实录音");
  };
}

const env = Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("AI_RD_")));
const server = spawn("python3",["-B","-c",seed],{env,stdio:["ignore","pipe","inherit"]});
const proof = {isolated:true,identities:"simulated",recognition:"simulated",widths:[],errors:[],unexpectedOrigins:[]};
const qa = process.env.RD_QA_DIR;
const field = (p,i)=>p.locator('.docs-block[data-index="'+i+'"] .docs-text');
const tool = p=>p.locator("[data-doc=voice]");
const panel = p=>p.locator(".dv-panel");
const button = (p,action)=>panel(p).locator("[data-voice="+action+"]");
const preview = p=>panel(p).locator("textarea");
const saved = (p,n)=>p.locator(".docs-version",{hasText:"v"+n+" · 已保存"}).waitFor();
const online = p=>p.locator('.doc-stream[data-state="online"]').waitFor();
const activate = (p,item)=>p.viewportSize().width<600 ? item.tap() : item.click();
let browser,phase="准备",writes=0;

// Use independent DOM selection rather than the editor's own offset calculation.
async function select(p,i,start,end=start) {
  await field(p,i).evaluate((el,[a,b])=>{
    el.focus();
    const text = el.lastChild;
    const range = document.createRange();
    range.setStart(text,a);
    range.setEnd(text,b);
    const s = getSelection();
    s.removeAllRanges();
    s.addRange(range);
    return new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
  },[start,end]);
}
async function listen(p) {
  const n = await p.evaluate(()=>speechCalls.length);
  assert.equal(await tool(p).count(),1,"可编辑文档缺少语音录入入口");
  await activate(p,tool(p));
  const choice=panel(p).locator("select");
  assert.equal(await choice.inputValue(),"qwen","离线也不自动切换模型");
  assert.equal(await p.evaluate(()=>speechCalls.length),n,"点开面板不能自动启动听写");
  assert.equal(await p.evaluate(()=>!!window.rawRequested),false);
  assert.equal(await button(p,"start").isEnabled(),true);
  await choice.selectOption("zh-CN");
  await activate(p,button(p,"start"));
  await button(p,"stop").waitFor();
  await p.waitForFunction(n=>speechCalls.length===n+1,n);
  assert.equal(await p.evaluate(()=>!!window.rawRequested),false);
}
async function view(p,mode) {
  const width = p.viewportSize().width;
  const bounds = await panel(p).evaluate(async el=>{
    await document.fonts.ready;
    await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
    const r=el.getBoundingClientRect();
    return {left:r.left,right:r.right,overflow:Math.max(document.documentElement.scrollWidth-innerWidth,el.scrollWidth-el.clientWidth)};
  });
  assert.ok(bounds.left>=-1 && bounds.right<=width+1 && bounds.overflow<=1,JSON.stringify(bounds));
  if (qa) await p.screenshot({path:path.join(qa,"voice-"+mode+"-"+width+".png"),animations:"disabled"});
}
async function dictate(p,final,capture=true) {
  await listen(p);
  await p.evaluate(()=>speechCalls.at(-1).result("临时识别片段",false));
  await p.waitForFunction(()=>{
    const el=document.querySelector(".dv-panel");
    return (el.innerText+(el.querySelector("textarea")?.value || "")).includes("临时识别片段");
  });
  if (capture && p.viewportSize().width===390) {
    await select(p,1,1);
    await p.evaluate(()=>speechCalls.at(-1).result("临时识别片段更新",false));
    assert.ok(await field(p,1).evaluate(el=>document.activeElement===el &&
      getSelection().focusOffset===1 && el.contains(getSelection().focusNode)),"临时片段刷新抢走了文档编辑焦点");
    proof.focusPreserved=true;
  }
  if (capture && p.viewportSize().width===320) {
    const fold=button(p,"fold");
    assert.equal(await fold.count(),1,"窄屏未提供语音面板收起按钮");
    await activate(p,fold);
    await preview(p).waitFor({state:"hidden"});
    assert.ok(await fold.isVisible() && await button(p,"stop").isVisible() && await button(p,"stop").isEnabled());
    if (qa) await p.screenshot({path:path.join(qa,"voice-fold-320.png"),animations:"disabled"});
    await activate(p,fold);
    await preview(p).waitFor();
    assert.equal(await preview(p).inputValue(),"临时识别片段");
    proof.folded=true;
  }
  if (capture) await view(p,"listen");
  await activate(p,button(p,"stop"));
  await p.waitForFunction(()=>speechCalls.at(-1).stopped);
  await p.evaluate(text=>{
    const s=speechCalls.at(-1);
    s.result(text,true);
    s.result(text,true);
    s.emit("end");
  },final);
  await preview(p).waitFor();
  assert.ok(await preview(p).isEditable());
  assert.equal(await preview(p).inputValue(),final,"重复定稿必须去重并替换临时片段");
  if (capture) {
    await view(p,"review");
    proof.widths.push(p.viewportSize().width);
  }
}
async function insert(p) {
  await activate(p,button(p,"insert"));
  await panel(p).waitFor({state:"hidden"});
}

(async()=>{
  try {
    const [raw] = await Promise.race([once(server.stdout,"data"),
      once(server,"exit").then(()=>{throw Error("测试平台未启动");})]);
    const {origin,tokens,doc} = JSON.parse(String(raw));
    const url = origin+"/#documents/"+doc;
    browser = await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
    async function login(token,width,height) {
      const p = await browser.newPage({viewport:{width,height},locale:"zh-CN",hasTouch:width<600,isMobile:width<600});
      p.setDefaultTimeout(14000);
      await p.addInitScript(device);
      p.on("pageerror",e=>proof.errors.push(e.message));
      await p.route("**/*",route=>{
        const r=route.request(),u=new URL(r.url());
        if (u.origin!==origin) { proof.unexpectedOrigins.push(u.origin);return route.abort(); }
        if (u.pathname==="/api/actions" && r.postDataJSON().action==="save_document") writes++;
        if ((r.postData() || "").includes("临时识别片段")) proof.errors.push("临时片段外发");
        return route.continue();
      });
      const session=await p.request.post(origin+"/api/session",{headers:{Origin:origin},data:{token}});
      assert.ok(session.ok());
      await p.goto(url);
      return p;
    }
    phase="预览、选区与撤销重做";
    const a=await login(tokens[0],1440,930);
    const read=async()=>{
      const r=await a.request.post(origin+"/api/actions",{headers:{Origin:origin},
        data:{action:"get_document",payload:{document:doc}}});
      assert.ok(r.ok());
      return (await r.json()).result;
    };
    await saved(a,1);
    await a.locator(".dc-auto").uncheck();
    await select(a,0,0,2); // Select 退款 after the bold 门店.
    assert.equal(await a.evaluate(()=>getSelection().toString()),"退款");
    await dictate(a,"按原路退会");
    assert.equal(await field(a,0).textContent(),"门店退款，核对库存。");
    await preview(a).fill("按原路退回");
    assert.equal(writes,0);
    assert.equal((await read()).version,1);
    proof.previewOnly=true;
    await insert(a);
    const confirmed="门店退款按原路退回，核对库存。";
    assert.equal(await field(a,0).textContent(),confirmed);
    assert.equal(await field(a,0).locator("strong").textContent(),"门店");
    proof.selectionPreserved=true;
    await a.locator("[data-doc=undo]").click();
    assert.equal(await field(a,0).textContent(),"门店退款，核对库存。");
    await a.locator("[data-doc=redo]").click();
    assert.equal(await field(a,0).textContent(),confirmed);
    proof.undoRedo=true;
    await a.locator("[data-doc=save]").click();
    await saved(a,2);
    await a.reload();
    await saved(a,2);
    assert.equal(await field(a,0).textContent(),confirmed);
    assert.equal((await read()).blocks[0].text,confirmed);
    proof.reopened=true;

    phase="只读成员与历史版本";
    const c=await login(tokens[2],1440,930);
    await c.locator(".docs-version",{hasText:"v2 · 只读"}).waitFor();
    assert.equal(await tool(c).count(),0);
    await c.close();
    await a.goto(url+"/v/1");
    await a.locator(".docs-version",{hasText:"v1 · 只读"}).waitFor();
    assert.equal(await tool(a).count(),0);
    await a.goto(url);
    await saved(a,2);
    proof.readonly=true;

    phase="手机取消与过期事件";
    const b=await login(tokens[1],390,844);
    await Promise.all([online(a),online(b)]);
    await select(b,1,2);
    await listen(b);
    await activate(b,button(b,"cancel"));
    await panel(b).waitFor({state:"hidden"});
    await b.evaluate(()=>{
      const s=speechCalls[0];
      s.result("迟到的错误内容",true);
      s.emit("end");
    });
    assert.ok(await b.evaluate(()=>speechCalls[0].aborted || speechCalls[0].stopped));
    assert.equal(await field(b,1).textContent(),"返券待确认。");
    proof.cancelled=true;

    phase="远端同段修改，重新指定插入点";
    await select(b,1,2);
    await dictate(b,"以受理时间为准。");
    await field(a,1).fill("返券先核对状态。");
    await Promise.all([saved(a,3),saved(b,3)]);
    await activate(b,button(b,"insert"));
    assert.equal(await field(b,1).textContent(),"返券先核对状态。");
    assert.equal(await preview(b).inputValue(),"以受理时间为准。");
    await select(b,1,8);
    await activate(b,button(b,"retarget"));
    await insert(b);
    await Promise.all([saved(a,4),saved(b,4)]);
    const merged="返券先核对状态。以受理时间为准。";
    assert.equal((await read()).blocks[1].text,merged);
    proof.concurrent=true;

    phase="窄屏离线续写与重连";
    await b.waitForFunction(()=>navigator.serviceWorker.controller);
    await b.setViewportSize({width:320,height:568});
    await b.context().setOffline(true);
    await b.locator('.doc-stream[data-state="offline"]').waitFor();
    await select(b,1,merged.length);
    await dictate(b,"补发不重复。");
    await insert(b);
    await b.locator(".doc-stream",{hasText:"已存本机"}).waitFor();
    await b.reload();
    await b.locator(".doc-offline-bar",{hasText:"离线编辑"}).waitFor();
    assert.equal(await field(b,1).textContent(),merged+"补发不重复。");
    await b.context().setOffline(false);
    await Promise.all([saved(a,5),saved(b,5)]);
    const result=await read();
    assert.equal(result.blocks[0].text,confirmed);
    assert.equal(result.blocks[1].text,merged+"补发不重复。");
    assert.equal(result.history.length,5);
    assert.equal(writes,4);
    proof.offline=true;

    phase="标题与表格单元格，撤销后重做并保存";
    await a.locator(".dc-auto").uncheck();
    const title=a.locator(".docs-title"),cell=a.locator('.dt-cell[data-row="1"][data-col="1"]');
    await title.evaluate(el=>{el.focus();el.setSelectionRange(0,0);});
    await dictate(a,"【评审稿】",false);
    await insert(a);
    assert.equal(await title.inputValue(),"【评审稿】门店订单部分取消 · 退款与返券");
    await cell.evaluate(el=>{el.focus();el.setSelectionRange(2,2);});
    await dictate(a,"优惠",false);
    await insert(a);
    assert.equal(await cell.inputValue(),"复核优惠券");
    await a.locator("[data-doc=undo]").click();
    assert.equal(await cell.inputValue(),"复核券");
    await a.locator("[data-doc=redo]").click();
    await a.locator("[data-doc=save]").click();
    await Promise.all([saved(a,6),saved(b,6)]);
    const last=await read();
    assert.equal(last.title,await title.inputValue());
    assert.equal(last.blocks[2].rows[1][1],"复核优惠券");
    proof.titleAndCell=true;

    phase="用户主动选择本机 Qwen，录制合成音轨，转写结果只进入校对区";
    const transfers=[];
    await a.route("**/api/documents/voice",route=>{
      const body=route.request().postDataJSON();
      transfers.push(body);
      const terms=["门店订单"];
      if(body.mode==="outline"){
        assert.equal(body.text,"门店订单。不得重复退款。");
        return route.fulfill({json:{model:"local-qwen",title:"门店订单",sections:[
          {heading:"背景与目标",items:["门店订单。"]},{heading:"业务规则",items:["不得重复退款。"]}]}});
      }
      assert.equal(body.mode,"continuous");
      if(!body.pcm)return route.fulfill({json:{available:true,terms,can_organize:true}});
      const n=transfers.filter(t=>t.pcm).length;
      return route.fulfill({json:n===1 ? {text:"语音校对",terms} : n===2 ?
        {text:"零件订单。",terms,suggestions:[{original:"零件订单",suggested:"门店订单",start:0,end:4}]} :
        {text:"不得重复退款。",terms}});
    });
    await a.evaluate(()=>{
      SpeechRecognition.available=async()=>"unavailable";
      navigator.mediaDevices.getUserMedia=async()=>{
        const context=window.voiceContext=new AudioContext();
        const source=context.createOscillator(),out=context.createMediaStreamDestination();
        source.connect(out);
        source.start();
        await context.resume();
        return window.voiceStream=out.stream;
      };
    });
    await select(a,1,2);
    await tool(a).click();
    assert.equal(await panel(a).locator("select").inputValue(),"qwen");
    assert.equal(await a.evaluate(()=>!!window.voiceStream),false);
    await panel(a).locator("select").selectOption("zh-CN");
    await button(a,"start").click();
    await button(a,"local").waitFor();
    await button(a,"local").click();
    assert.equal(transfers.length,0);
    await button(a,"start").click();
    await button(a,"stop").waitFor();
    await a.waitForFunction(()=>window.voiceContext?.currentTime>.7);
    await button(a,"stop").click();
    await a.waitForFunction(()=>document.querySelector(".dv-panel textarea").value==="语音校对");
    assert.ok(await a.evaluate(()=>voiceStream.getTracks().every(t=>t.readyState==="ended")));
    assert.equal(transfers.length,2);
    assert.equal(transfers[0].project,"P-01");
    assert.equal(transfers[0].document,doc);
    assert.deepEqual(Object.keys(transfers[0]).sort(),["document","edit_token","mode","project"]);
    assert.ok(transfers[0].edit_token && transfers[1].edit_token===transfers[0].edit_token);
    assert.ok(Buffer.from(transfers[1].pcm,"base64").length>=9600);
    await button(a,"cancel").click();
    await a.evaluate(()=>voiceContext.close());
    await a.locator("[data-doc=more]").click();
    assert.equal(await a.locator("[data-doc=voice-qwen]").count(),1);
    await a.locator("[data-doc=voice-qwen]").click();
    assert.equal(await panel(a).locator("select").inputValue(),"qwen");
    assert.equal(transfers.length,2,"入口本身不得直接传音频或申请麦克风");
    await button(a,"cancel").click();
    assert.equal((await read()).version,6);
    proof.explicitStart=true;
    proof.qwenCapture=true;

    phase="连续听写，暂停和恢复，术语校对，AI 草稿与整组撤销";
    await select(a,1,1);
    await tool(a).click();
    await panel(a).locator("details summary").click();
    await panel(a).locator(".dv-custom").fill("银联、货到付款");
    await button(a,"start").click();
    await button(a,"pause").waitFor();
    await a.waitForFunction(()=>window.voiceContext?.currentTime>.95);
    await button(a,"pause").click();
    await a.waitForFunction(()=>document.querySelector(".dv-panel textarea").value==="零件订单。");
    assert.equal(await panel(a).getAttribute("data-phase"),"paused");
    assert.ok(await a.evaluate(()=>voiceStream.getTracks().every(t=>t.readyState==="ended")));
    await a.evaluate(()=>voiceContext.close());
    await button(a,"resume").click();
    await button(a,"pause").waitFor();
    await a.waitForFunction(()=>window.voiceContext?.currentTime>.95);
    await button(a,"stop").click();
    await a.waitForFunction(()=>document.querySelector(".dv-panel textarea").value==="零件订单。不得重复退款。");
    await a.evaluate(()=>voiceContext.close());
    const chunks=transfers.filter(t=>t.pcm);
    assert.equal(chunks.length,3);
    for(const chunk of chunks.slice(1))assert.deepEqual(chunk.custom_terms,["银联","货到付款"]);
    assert.equal((await read()).version,6);
    proof.continuous=true;
    await button(a,"use-term").click();
    assert.equal(await preview(a).inputValue(),"门店订单。不得重复退款。");
    await button(a,"organize").click();
    await button(a,"raw").waitFor();
    assert.match(await panel(a).locator(".dv-preview").innerText(),/业务规则/);
    const draftBox=panel(a).locator(".dv-preview");
    await draftBox.locator("select").last().selectOption("验收标准");
    assert.equal(await draftBox.locator("h4").last().textContent(),"验收标准");
    assert.equal(await draftBox.locator("p").last().textContent(),"不得重复退款。");
    await draftBox.locator(".dv-title").fill("自提订单");
    assert.equal((await read()).version,6);
    await button(a,"raw").click();
    assert.equal(await preview(a).inputValue(),"门店订单。不得重复退款。");
    await button(a,"organize").click();
    await button(a,"raw").waitFor();
    assert.equal(await panel(a).locator(".dv-title").inputValue(),"门店订单");
    await draftBox.locator("select").last().selectOption("验收标准");
    const previous=await a.locator(".docs-body").innerText();
    const name=await a.locator(".docs-title").inputValue();
    await insert(a);
    assert.match(await a.locator(".docs-body").innerText(),/验收标准[\s\S]*不得重复退款/);
    assert.equal(await a.locator(".docs-title").inputValue(),name);
    await a.locator("[data-doc=undo]").click();
    assert.equal(await a.locator(".docs-body").innerText(),previous);
    proof.outline=true;

    phase="录入期间撤权";
    await select(b,1,2);
    await listen(b);
    await b.evaluate(()=>speechCalls.at(-1).result("撤权前的片段",false));
    const revoked=await a.request.post(origin+"/api/actions",{headers:{Origin:origin},
      data:{action:"set_access_grant",payload:{project:"P-01",kind:"member",subject:"editor",repos:[]}}});
    assert.ok(revoked.ok());
    await tool(b).waitFor({state:"hidden"});
    await panel(b).waitFor({state:"hidden"});
    assert.ok(await b.evaluate(()=>speechCalls.at(-1).aborted || speechCalls.at(-1).stopped));
    await b.evaluate(()=>speechCalls.at(-1).result("撤权后不得插入",true));
    assert.equal((await read()).version,6);
    assert.equal(writes,5);
    proof.revoked=true;
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedOrigins,[]);
    proof.localOnly=true;
    proof.passed=true;
    console.log(JSON.stringify(proof));
  } catch (error) {
    console.error(phase,error,proof);
    process.exitCode=1;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
})();
