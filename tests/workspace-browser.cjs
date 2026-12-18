// A project other than the demo must survive navigation through the workbench,
// requirement, AI team and delivery. Search must never trigger a write.
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const fs=require("node:fs"),path=require("node:path"),os=require("node:os");
const temp=fs.mkdtempSync(path.join(os.tmpdir(),"rd-workspace-"));
const server=spawn("python3",["-m","rdplatform.server","--port","0","--data-dir",temp],{
  cwd:path.resolve(__dirname,".."),stdio:["ignore","pipe","inherit"],
  env:{...process.env,AI_RD_USERS_JSON:"[]",AI_RD_MODELS_JSON:"[]"}});
const timeout=setTimeout(()=>server.kill(),15000);
async function ready(){
  let text="";
  for await(const part of server.stdout){
    text+=part;
    const match=text.match(/Local: (http[^\s]+)/);
    if(match)return match[1];
  }
  throw new Error("No isolated workspace");
}
let browser;
async function main(){
  const url=await ready();
  clearTimeout(timeout);
  browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE||undefined});
  const page=await browser.newPage({viewport:{width:1440,height:960}});
  page.setDefaultTimeout(5500);
  const errors=[],writes=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.on("request",r=>{if(r.method()!=="GET")writes.push(r.method());});
  await page.goto(url);
  await page.locator(".top").waitFor();
  assert.equal(await page.getByRole("button",{name:"快速查找",exact:true}).count(),1,"一个可发现的工作区查找入口");
  async function act(action,payload){
    const response=await page.request.post(url+"api/actions",{headers:{Origin:new URL(url).origin},data:{action,payload}});
    assert.ok(response.ok(),await response.text());
    return (await response.json()).result;
  }
  const project=await act("create_project",{name:"华南门店运营",mode:"new",repos:"orders,stock"});
  const req=await act("create_requirement",{project:project.id,title:"仓库盘库 <em>复核</em>",source:"# 业务规则\n冻结当日盘点。\n## 验收\n库存不为负数。"});
  await page.reload();
  const open=page.getByRole("button",{name:"快速查找",exact:true});
  await open.click();
  const box=page.getByRole("dialog",{name:"快速查找"});
  const query=box.getByRole("combobox");
  await query.fill("不存在的名称");
  await box.getByText(/没有找到/).waitFor();
  await page.keyboard.press("Escape");
  assert.ok(await open.evaluate(b=>b===document.activeElement));
  await page.keyboard.press("Control+k");
  await query.fill("华南 盘库");
  await box.getByRole("option").first().waitFor();
  assert.equal(await box.locator("em").count(),0);
  await query.press("Enter");
  await page.waitForURL("**/#requirements/"+req.id+"/1");
  await page.locator("#confirm-type").waitFor();
  assert.equal(writes.length,0);
  await page.locator('.top [data-action="ui:create"]').click();
  assert.equal(await page.locator("#dialog select[name=project]").inputValue(),project.id);
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"确认 v1",exact:true}).click();
  await page.getByRole("button",{name:"启动真实交付",exact:true}).click();
  await page.locator(".delivery-jumps").waitFor();
  const run=new URL(page.url()).hash.split("/")[1];
  await page.getByRole("button",{name:"专注当前环节"}).click();
  assert.equal(await page.locator(".delivery-block:visible").count(),1);
  await page.locator(".delivery-jumps").getByText("执行与联调").click();
  await page.locator('.delivery-block[id$="/section/workflow"]:visible').waitFor();
  assert.equal(await page.locator(".delivery-block:visible").count(),1);
  await page.getByRole("button",{name:"展开全部环节"}).click();
  assert.ok(await page.locator(".delivery-block:visible").count()>1);
  await open.click();
  await query.fill(req.id);
  await box.getByRole("option").filter({hasText:"交付"}).first().click();
  await page.waitForURL("**/#delivery/"+run);
  await page.locator('.nav [data-view="requirements"]').click();
  await page.waitForURL("**/#requirements/"+req.id+"/1");
  await page.locator('.nav [data-view="delivery"]').click();
  await page.waitForURL("**/#delivery/"+run);
  await page.getByRole("button",{name:"收起侧栏"}).click();
  assert.ok(await page.locator(".sidebar").evaluate(s=>s.offsetWidth<100));
  await page.getByRole("button",{name:"展开侧栏"}).click();
  for(const width of [768,390,320]){
    await page.setViewportSize({width,height:800});
    const overflow=()=>page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(await overflow()<=0,"delivery at "+width);
    if(width>760)continue;
    await page.getByRole("button",{name:"全部功能"}).click();
    await page.getByRole("dialog",{name:"全部功能"}).getByRole("link",{name:"AI 员工",exact:true}).click();
    await page.waitForURL("**/#employees");
    await page.locator("#people-query").fill("测试");
    assert.ok(await page.locator(".employee-profile:visible").count()>0);
    assert.ok(await overflow()<=0,"employees at "+width);
    await page.locator('.nav [href="#home"]').click();
    await page.waitForURL("**/#home");
    assert.ok(await overflow()<=0,"home at "+width);
    await open.click();
    await query.fill("盘库");
    await box.getByRole("option").filter({hasText:"需求"}).first().click();
    await page.waitForURL("**/#requirements/"+req.id+"/1");
    assert.ok(await overflow()<=0,"requirements at "+width);
    await page.getByRole("link",{name:"打开真实交付",exact:true}).click();
    await page.waitForURL("**/#delivery/"+run);
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({passed:true,search:true,projectContext:true,keyboard:true,focus:true,menu:true,widths:[1440,768,390,320]}));
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
  clearTimeout(timeout);
  await browser?.close();
  if(server.exitCode===null&&server.signalCode===null){const done=once(server,"exit");server.kill();await done;}
  fs.rmSync(temp,{force:true,recursive:true});
});
