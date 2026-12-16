// Interactive drawing checks, served exclusively from the local source tree.
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const path=require("node:path");

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE});
  const proof={widths:[],errors:[],unexpectedRequests:[]};
  try {
    const page=await browser.newPage({viewport:{width:1440,height:940},locale:"zh-CN",hasTouch:true});
    page.setDefaultTimeout(5000);
    page.on("pageerror",e=>proof.errors.push(e.message));
    let confirmDiscard=false;
    page.on("dialog",dialog=>{
      if (confirmDiscard && dialog.message()==="放弃这次画板修改？") {
        confirmDiscard=false;
        return void dialog.accept();
      }
      proof.errors.push(dialog.message());
      void dialog.dismiss();
    });
    const origin="http://127.0.0.1:8031";
    await page.route("**/*",route=>{
      const url=route.request().url();
      if (url===origin+"/") return route.fulfill({contentType:"text/html; charset=utf-8",body:`<!doctype html>
        <meta charset="utf-8"><meta name="viewport" content="width=device-width">
        <link rel="stylesheet" href="/styles.css"><link rel="stylesheet" href="/drawing.css">
        <main id="root"></main><script type="module">
        import {openDrawing} from "/drawing.js";
        window.board=(template,read=false)=>openDrawing(document.getElementById("root"),read?window.saved:null,
          {template,readonly:read,onApply:value=>window.saved=value});
        window.privateBoard=(template,resume)=>{
          window.drafts=[];
          openDrawing(document.getElementById("root"),null,{
            template,resume,onDraft:g=>window.drafts.push(g),
            onApply:g=>window.applied=g,onClose:result=>window.closedBoard=result,
          });
        };
        window.board();
        </script>`});
      for(const asset of ["styles.css","drawing.css","drawing.js","drawing-live.js","drawing-shapes.js","drawing-routes.js","drawing-workspace.js","order-board.js"]) {
        if(url===origin+"/"+asset) return route.fulfill({path:path.join(__dirname,"../web",asset)});
      }
      proof.unexpectedRequests.push(url);
      return route.abort();
    });
    const board=page.locator(".draw-dialog");
    const canvas=board.locator(".draw-canvas"), inline=board.locator(".draw-inline");
    const btn=name=>board.locator("[data-draw="+name+"]");
    const node=id=>board.locator("[data-node="+id+"]");
    const port=name=>board.locator("[data-port="+name+"]");
    const edges=board.locator("[data-edge]");
    const open=(template,read=false)=>page.evaluate(([type,read])=>{window.board(type,read);},[template,read]);
    const shot=async name=>{
      if(process.env.RD_QA_DIR) await page.screenshot({path:path.join(process.env.RD_QA_DIR,"board-"+name+".png")});
    };
    const edit=async text=>{
      await inline.fill(text);
      await inline.press("Enter");
      assert.equal(await inline.isVisible(),false);
    };
    const center=async el=>{
      const b=await el.boundingBox();
      return [b.x+b.width/2,b.y+b.height/2];
    };
    const drag=async (from,to)=>{
      await page.mouse.move(...from);
      await page.mouse.down();
      await page.mouse.move(...to,{steps:9});
      await page.mouse.up();
    };
    const cdp=await page.context().newCDPSession(page);
    const compose=async (field,pinyin,text)=>{
      await field.focus();
      await field.selectText();
      await cdp.send("Input.imeSetComposition",{text:pinyin,selectionStart:pinyin.length,selectionEnd:pinyin.length});
      await cdp.send("Input.insertText",{text});
    };
    await page.goto(origin+"/");
    await board.waitFor();
    assert.equal(await btn("apply").isDisabled(),true);
    await shot("start");
    await page.mouse.dblclick(...await center(canvas));
    await compose(inline,"tuikuan","退款");
    await inline.press("Enter");
    assert.equal(await node("n1").locator("title").textContent(),"退款");
    await node("n1").dblclick();
    await edit("受理订单");
    assert.equal(await node("n1").locator("title").textContent(),"受理订单");
    const shape=kind=>board.locator('[data-shape="'+kind+'"]');
    const palette=board.locator(".draw-palette");
    await port("right").click();
    assert.equal(await palette.locator("button[data-shape]").count(),20);
    assert.equal(await edges.count(),0);
    await shape("rect").click();
    await edit("释放库存");
    assert.equal(await edges.count(),1);
    await drag(await center(port("left")),await center(node("n1")));
    assert.equal(await edges.count(),2);
    await compose(board.locator(".draw-label"),"fanhui","返回");
    await board.locator(".draw-label").press("Enter");
    await node("n2").click();
    await page.keyboard.press("Control+d");
    assert.equal(await node("n3").count(),1);
    await page.keyboard.press("Control+c");
    await page.keyboard.press("Control+v");
    assert.equal(await node("n4").count(),1);
    await btn("undo").click();
    assert.equal(await node("n4").count(),0);
    await btn("redo").click();
    assert.equal(await node("n4").count(),1);
    const initial=await center(node("n2"));
    const zoom=await btn("zoom").innerText();
    await btn("zoomIn").click();
    assert.notEqual(await btn("zoom").innerText(),zoom);
    await btn("pan").click();
    await drag(initial,[initial[0]-68,initial[1]-72]);
    const moved=await center(node("n2"));
    assert.ok(Math.abs(moved[1]-initial[1])>60);
    await btn("fit").click();
    assert.deepEqual(await center(node("n2")),initial);
    await btn("apply").click();
    const result=await page.evaluate(()=>window.saved);
    assert.equal(result.nodes.length,4);
    assert.deepEqual(result.edges,[{from:"n1",to:"n2",label:""},{from:"n2",to:"n1",label:"返回",fromPort:"left"}]);
    proof.edited=true;
    await open("blank",true);
    assert.equal(await board.locator("[data-port], .draw-inline, .draw-label").count(),0);
    await btn("zoomOut").click();
    await btn("close").click();
    await open("blank");
    await btn("library").click();
    await shape("terminator").click();
    await edit("收到退款申请");
    const {x:ax,y:ay}=await canvas.boundingBox();
    const empty=[ax+255,ay+224];
    await drag(await center(port("left")),empty);
    await palette.waitFor();
    await shape("diamond").hover();
    assert.equal(await board.locator(".draw-proposal").count(),1);
    assert.equal(await node("n2").count(),0);
    await page.keyboard.press("Escape");
    assert.equal(await palette.isVisible(),false);
    assert.equal(await edges.count(),0);
    assert.equal(await board.locator(".draw-proposal").count(),0);
    await drag(await center(port("left")),empty);
    await shape("diamond").click();
    await edit("需要复核？");
    const point=await center(node("n2"));
    assert.ok(Math.hypot(point[0]-empty[0],point[1]-empty[1])<3);
    await port("bottom").click();
    await shape("manual").click();
    await edit("主管复核");
    assert.equal(await edges.count(),2);
    const selectEdge=async i=>{
      const point=await edges.nth(i).locator("path[stroke=transparent]").evaluate(path=>{
        const p=path.getPointAtLength(path.getTotalLength()/2).matrixTransform(path.getScreenCTM());
        return [p.x,p.y];
      });
      await page.mouse.click(...point);
      await btn("reverse").waitFor();
    };
    const end=key=>board.locator("[data-end="+key+"]");
    const line=key=>board.locator("[data-route="+key+"]");
    await selectEdge(0);
    const label=board.locator(".draw-label");
    await label.fill("提交");
    await label.press("Enter");
    await line("elbow").click();
    await drag(await center(end("to")),await center(node("n3")));
    assert.equal(await edges.first().locator("title").textContent(),"收到退款申请 → 主管复核");
    await drag(await center(end("from")),await center(node("n2")));
    assert.match(await board.locator("[role=status]").textContent(),/已有相同方向/);
    assert.equal(await edges.first().locator("title").textContent(),"收到退款申请 → 主管复核");
    await btn("reverse").click();
    assert.equal(await edges.first().locator("title").textContent(),"主管复核 → 收到退款申请");
    await end("from").click();
    await node("n2").click();
    assert.equal(await edges.first().locator("title").textContent(),"需要复核？ → 收到退款申请");
    assert.equal(await label.inputValue(),"提交");
    await line("curve").click();
    await shot("reconnect");
    await btn("insert").click();
    await shape("database").click();
    await edit("写入记录");
    assert.equal(await edges.count(),3);
    await btn("undo").click();
    await btn("undo").click();
    assert.equal(await edges.count(),2);
    assert.equal(await node("n4").count(),0);
    await btn("redo").click();
    await btn("redo").click();
    await btn("apply").click();
    const graph=await page.evaluate(()=>window.saved);
    assert.equal(graph.nodes[3].kind,"database");
    assert.deepEqual(graph.edges.slice(0,2),[
      {from:"n2",to:"n4",label:"提交",route:"curve"},
      {from:"n4",to:"n1",label:"",route:"curve"},
    ]);
    proof.reconnected=proof.branchInsert=proof.dropAndCancel=true;
    await open("blank");
    await btn("rect").click();
    await edit("受理");
    await port("right").focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("Enter");
    await edit("确认");
    // Aim for the bottom port, not just the center of the target.
    {
      const target=await node("n1").boundingBox();
      const dest=[target.x+target.width/2,target.y+target.height];
      await page.mouse.move(...await center(port("bottom")));
      await page.mouse.down();
      await page.mouse.move(...dest,{steps:12});
      assert.equal(await board.locator(".draw-preview circle").count(),4);
      await page.mouse.up();
      assert.equal(await edges.count(),2);
      await btn("apply").click();
      const saved=await page.evaluate(()=>window.saved);
      assert.equal(saved.nodes[1].kind,"ellipse");
      assert.deepEqual(saved.edges[1],{from:"n2",to:"n1",label:"",fromPort:"bottom",toPort:"bottom"});
      proof.snapped=true;
    }
    // Place objects several viewports beyond both edges of the old 1000x600 page.
    await open("blank");
    const pan=async dx=>{
      const [x,y]=await center(canvas);
      await page.keyboard.down("Space");
      for (let i=0;i<3;i++) await drag([x,y],[x+dx,y]);
      await page.keyboard.up("Space");
    };
    await pan(490);
    await btn("rect").click();
    await edit("在原点左侧");
    const leftNode=await center(node("n1"));
    assert.ok(Math.abs(leftNode[0]-(await center(canvas))[0])<4);
    await node("n1").dblclick();
    await edit("申请取消");
    await pan(-490);
    await pan(-490);
    await btn("diamond").click();
    await edit("履约校验");
    await btn("fit").click();
    const [lx,ly]=await center(node("n1")), [rx,ry]=await center(node("n2"));
    assert.ok(rx-lx>680 && Math.abs(ly-ry)<2);
    await node("n1").click();
    await btn("connect").click();
    await node("n2").click();
    assert.equal(await edges.count(),1);
    await btn("apply").click();
    const wide=await page.evaluate(()=>window.saved);
    assert.equal(wide.version,2);
    assert.ok(wide.nodes[0].x<0 && wide.nodes[1].x>1000);
    await open("blank",true);
    // The initial observer notification must not replace the just-rendered SVG.
    assert.ok(await page.evaluate(async()=>{
      const first=document.querySelector(".draw-scene [data-node=n1]");
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      return first?.isConnected;
    }));
    for (const name of ["n1","n2"]) {
      const [cx,cy]=await center(node(name));
      assert.ok(cx>0 && cy>0 && cx<1440 && cy<940);
    }
    await btn("close").click();
    proof.infinite=true;
    await open("blank");
    await btn("rect").click();
    await edit("跨屏移动");
    const bounds=await canvas.boundingBox();
    await page.mouse.move(...await center(node("n1")));
    await page.mouse.down();
    await page.mouse.move(bounds.x+bounds.width-6,bounds.y+bounds.height/2,{steps:6});
    await page.waitForFunction(()=>{
      const g=document.querySelector(".draw-scene [data-node=n1]");
      return g.transform.baseVal.getItem(0).matrix.e>1150;
    });
    await page.mouse.up();
    await btn("fit").click();
    assert.ok(Math.abs((await center(node("n1")))[0]-(await center(canvas))[0])<2);
    await btn("undo").click();
    await btn("apply").click();
    assert.equal(await page.evaluate(()=>window.saved.nodes[0].x),500);
    proof.edgePan=true;

    await open("flow");
    const [nx,ny]=await center(node("n5"));
    const [tx,ty]=await center(node("n2"));
    const [px]=await center(node("n3"));
    await page.mouse.move(nx,ny);
    await page.mouse.down();
    await page.mouse.move(tx+3,ny-25,{steps:10});
    assert.equal(await board.locator("[data-guide=x]").count(),1);
    await shot("alignment");
    await page.mouse.up();
    assert.ok(Math.abs((await center(node("n5")))[0]-tx)<1);
    assert.equal(await board.locator("[data-guide]").count(),0);
    await btn("undo").click();
    assert.ok(Math.abs((await center(node("n5")))[0]-px)<1);
    await page.keyboard.down("Alt");
    await drag([nx,ny],[tx+4,ny-25]);
    await page.keyboard.up("Alt");
    assert.ok(Math.abs((await center(node("n5")))[0]-tx)>2);
    await btn("undo").click();
    await node("n2").click();
    const handle=board.locator("[data-resize=se]");
    const size=async()=>board.locator(".draw-frame").boundingBox();
    const before=await size();
    const [hx,hy]=await center(handle);
    await page.keyboard.down("Shift");
    await drag([hx,hy],[hx+64,hy+15]);
    await page.keyboard.up("Shift");
    const after=await size();
    assert.ok(after.width>before.width && Math.abs(after.width/after.height-before.width/before.height)<.02);
    await btn("undo").click();
    await btn("apply").click();
    proof.guides=proof.proportional=true;

    await open("store");
    assert.equal(await node("n8").count(),1);
    await node("n5").click();
    await shot("context");
    for(const width of [1440,768,390,320]) {
      await page.setViewportSize({width,height:850});
      await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
      await btn("fit").click();
      assert.ok(await board.evaluate(el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1));
      if(width===390) {
        await node("n3").tap();
        await shot("mobile");
      }
      proof.widths.push(width);
    }
    const [x,y]=await center(canvas);
    const beforePinch=await btn("zoom").innerText();
    const touch=(type,d)=>cdp.send("Input.dispatchTouchEvent",{type,touchPoints:d?[{x:x-d,y,id:0},{x:x+d,y,id:1}]:[]});
    await touch("touchStart",30);
    await touch("touchMove",60);
    await touch("touchEnd",0);
    await page.waitForFunction(original=>document.querySelector("[data-draw=zoom]").textContent!==original,beforePinch);
    assert.ok(parseInt(await btn("zoom").innerText())>parseInt(beforePinch));
    proof.pinch=true;
    await btn("close").click();
    await open("blank");
    await btn("rect").tap();
    await edit("订单校验");
    assert.ok((await node("n1").boundingBox()).width>110);
    await port("bottom").tap();
    assert.ok(await palette.evaluate(el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth));
    const menuRect=await palette.boundingBox();
    const proposal=await board.locator(".draw-proposal g").boundingBox();
    assert.ok(menuRect.y+menuRect.height<=proposal.y || menuRect.y>=proposal.y+proposal.height);
    await shot("choose-mobile");
    await shape("diamond").tap();
    await compose(inline,"chufatuikuan","触发退款");
    assert.equal(await edges.count(),1);
    await btn("apply").tap();
    assert.equal(await page.evaluate(()=>window.saved.nodes[1].label),"触发退款");
    proof.ime=true;
    // Unsaved boards emit valid snapshots for encrypted storage independently
    // of applying them to a document. Selection and partial edits are private.
    const drafts=()=>page.evaluate(()=>window.drafts);
    await page.evaluate(()=>window.privateBoard("blank"));
    assert.deepEqual(await drafts(),[]);
    assert.equal(await btn("live").count(),0);
    assert.ok(await board.evaluate(el=>el.querySelector("header").scrollWidth<=el.clientWidth+1));
    await btn("rect").click();
    const initialDrafts=await drafts();
    assert.equal(initialDrafts.length,1);
    await cdp.send("Input.imeSetComposition",{text:"cao",selectionStart:3,selectionEnd:3});
    assert.equal(await inline.inputValue(),"cao");
    assert.deepEqual(await drafts(),initialDrafts);
    await cdp.send("Input.insertText",{text:"草稿"});
    await inline.press("Enter");
    const typed=await drafts();
    assert.equal(typed.length,2);
    assert.equal(typed[1].nodes[0].label,"草稿");
    assert.deepEqual(typed[0],initialDrafts[0]);
    const inspector=board.locator(".draw-label");
    await inspector.fill("");
    assert.deepEqual(await drafts(),typed);
    assert.deepEqual(await board.evaluate(el=>el.snapshot()),typed[1]);
    await inspector.press("Enter");
    assert.deepEqual(await drafts(),typed);
    await page.setViewportSize({width:1440,height:940});
    await btn("fit").click();
    const [mx,my]=await center(node("n1"));
    await page.mouse.move(mx,my);
    await page.mouse.down();
    await page.mouse.move(mx+65,my+50,{steps:8});
    assert.deepEqual(await drafts(),typed);
    await page.keyboard.press("Escape");
    await page.mouse.up();
    assert.deepEqual(await drafts(),typed);
    await drag([mx,my],[mx+65,my+50]);
    const movedDrafts=await drafts();
    assert.equal(movedDrafts.length,3);
    assert.notEqual(movedDrafts[2].nodes[0].x,typed[1].nodes[0].x);
    assert.equal(await page.evaluate(()=>window.applied),undefined);
    await btn("remove").click();
    assert.equal((await drafts()).at(-1),null);
    await btn("close").click();
    assert.deepEqual(await page.evaluate(()=>window.closedBoard),{applied:false});
    const resume=()=>page.evaluate(graph=>window.privateBoard("blank",graph),movedDrafts[2]);
    await resume();
    assert.deepEqual(await board.evaluate(el=>el.snapshot()),movedDrafts[2]);
    assert.deepEqual(await drafts(),[]);
    confirmDiscard=true;
    await btn("close").click();
    assert.equal(confirmDiscard,false);
    assert.equal(await page.evaluate(()=>window.applied),undefined);
    await resume();
    await btn("apply").click();
    assert.deepEqual(await page.evaluate(()=>window.applied),movedDrafts[2]);
    assert.deepEqual(await page.evaluate(()=>window.closedBoard),{applied:true});
    await page.evaluate(()=>window.privateBoard("storeV2"));
    assert.deepEqual(await drafts(),[await board.evaluate(el=>el.snapshot())]);
    await btn("close").click();
    proof.privateDraft=proof.resume=true;
    await cdp.detach();
    proof.touch=true;
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedRequests,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
