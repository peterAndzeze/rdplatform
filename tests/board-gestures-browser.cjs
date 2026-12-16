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
    page.on("dialog",dialog=>{proof.errors.push(dialog.message());void dialog.dismiss();});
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
        window.board();
        </script>`});
      for(const asset of ["styles.css","drawing.css","drawing.js"]) {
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
    await port("right").click();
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
    assert.deepEqual(result.edges,[{from:"n1",to:"n2",label:""},{from:"n2",to:"n1",label:"返回"}]);
    proof.edited=true;
    await open("blank",true);
    assert.equal(await board.locator("[data-port], .draw-inline, .draw-label").count(),0);
    await btn("zoomOut").click();
    await btn("close").click();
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
    await port("bottom").tap();
    await compose(inline,"chufatuikuan","触发退款");
    assert.equal(await edges.count(),1);
    await btn("apply").tap();
    assert.equal(await page.evaluate(()=>window.saved.nodes[1].label),"触发退款");
    proof.ime=true;
    await cdp.detach();
    proof.touch=true;
    assert.deepEqual(proof.errors,[]);
    assert.deepEqual(proof.unexpectedRequests,[]);
    console.log(JSON.stringify({...proof,passed:true}));
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
