// Optional USB-only transport for doc-soak-browser. Use dedicated, disposable
// QA devices with Chrome's first-run setup finished and the app already closed.
// Never clear app data, bind a LAN port, log serials, or replace a forwarding rule.
const {execFile}=require("node:child_process");
const {promisify}=require("node:util");
const {setTimeout:wait}=require("node:timers/promises");
const execute=promisify(execFile);
const pkg="com.android.chrome";

function ids(env) {
  const selected=[env.RD_QA_PHONE,env.RD_QA_TABLET];
  if (env.RD_QA_DISPOSABLE_CHROME!=="yes" || selected[0]===selected[1] ||
      !selected.every(x=>x && /^[a-zA-Z0-9_.-]+$/.test(x) && !x.startsWith("emulator-")))
    throw Error("需要两台不同的专用 USB 测试终端和可重启的独立 Chrome 配置，未开始真机验收。");
  return selected;
}

function selectDevices(list,env) {
  const selected=ids(env);
  for (const id of selected) {
    const entries=list.split(/\r?\n/).map(line=>line.trim().split(/\s+/)).filter(parts=>parts[0]===id);
    if (entries.length!==1 || entries[0][1]!=="device" || !entries[0].some(x=>x.startsWith("usb:")))
      throw Error("指定终端未以已授权 USB 设备连接。");
  }
  return selected;
}

function classify(size,density,qemu) {
  const [,x,y]=size.match(/Physical size:\s*(\d+)x(\d+)/) || [];
  const dpi=Number(density.match(/Physical density:\s*(\d+)/)?.[1]);
  if (!Number(x) || !Number(y) || !dpi || (qemu && qemu!=="0")) throw Error("无法核实物理屏幕或检测到模拟器。");
  return Math.min(Number(x),Number(y))*160/dpi>=600 ? "tablet" : "phone";
}

async function command(...args) {
  try {
    return (await execute("adb",args,{timeout:15000,maxBuffer:128*1024})).stdout.trim();
  } catch (e) {
    if (args.at(-2)==="pidof" && e.code===1 && !e.stderr && !e.stdout) return "";
    throw Error(e.code==="ENOENT" ? "未安装 adb，无法启动真机验收。" : "USB 测试命令执行失败，请检查连接和端口占用。");
  }
}

async function prepare(origin,clients,{env=process.env,adb=command,connect}={}) {
  const {hostname,protocol,port}=new URL(origin);
  if (hostname!=="127.0.0.1" || protocol!=="http:" || !port || Number(port)<1024 || port==="8789")
    throw Error("真机验收仅允许临时的本地回环服务。");
  ids(env);
  const selected=selectDevices(await adb("devices","-l"),env);
  const endpoints=selected.map(id=>(...args)=>adb("-s",id,...args));
  const mapping="tcp:"+port;
  const installed=[];
  for (const [i,run] of endpoints.entries()) {
    const shell=(...args)=>run("shell",...args);
    const kind=classify(await shell("wm","size"),await shell("wm","density"),await shell("getprop","ro.kernel.qemu"));
    if (kind!==["phone","tablet"][i]) throw Error("设备物理尺寸与指定角色不符。");
    if (!(await shell("pm","path",pkg)).includes("package:") || await shell("pidof",pkg))
      throw Error("两台测试终端均需安装 Chrome，完成首次启动并关闭进程。");
    clients[kind]={kind,model:await shell("getprop","ro.product.model"),transport:"USB",launches:0};
  }

  async function dispose() {
    const errors=[];
    for (const run of installed.splice(0)) {
      try {await run("reverse","--remove",mapping);} catch (error) {errors.push(error);}
    }
    if (errors.length) throw Error("未能确认本次 USB 映射已清理。");
  }
  try {
    for (const run of endpoints) {
      await run("reverse","--no-rebind",mapping,mapping);
      installed.push(run);
    }
  } catch (e) {await dispose();throw e;}

  async function open(index) {
    const run=endpoints[index-1], client=clients[index===1?"phone":"tablet"];
    if (!run || !installed.includes(run)) throw Error("终端未就绪。");
    let browser,local,owned=false;
    async function close() {
      if (!owned) return;
      owned=false;
      try {
        // Only stop the dedicated browser instance started by this run.
        await run("shell","am","force-stop",pkg);
      } finally {
        if (local) await run("forward","--remove","tcp:"+local);
        if (browser) await browser.close().catch(()=>{});
      }
    }
    if (await run("shell","pidof",pkg)) throw Error("终端的 Chrome 正在使用，不能接管。");
    try {
      // A restored tab must not see the server before the offline state is set.
      const restarting=client.launches>0;
      if (restarting) {
        await run("reverse","--remove",mapping);
        installed.splice(installed.indexOf(run),1);
      }
      await run("shell","am","start","-W","-n",pkg+"/com.google.android.apps.chrome.Main",
        "-a","android.intent.action.VIEW","-d","about:blank");
      owned=true;
      local=await run("forward","tcp:0","localabstract:chrome_devtools_remote");
      if (!/^\d+$/.test(local)) {local=null;throw Error("无法取得调试端口。");}
      const attach=connect || ((url,opts)=>require("playwright").chromium.connectOverCDP(url,opts));
      for (let n=0;n<15 && !browser;n++) {
        try {browser=await attach("http://127.0.0.1:"+local,{timeout:2000});}
        catch {await wait(400);}
      }
      if (!browser) throw Error("测试终端的 Chrome 未就绪。");
      const [context]=browser.contexts();
      if (!context) throw Error("没有持久 Chrome 上下文。");
      if (restarting) await context.setOffline(true);
      // Work only with the disposable profile and its restored test origin.
      const tabs=context.pages();
      if (tabs.some(p=>!p.url().startsWith(origin+"/") && !/^(about:blank|chrome:\/\/(newtab|new-tab-page)\/?)$/.test(p.url())))
        throw Error("存在非测试页面，停止验收。");
      const p=tabs.find(t=>t.url().startsWith(origin+"/")) || tabs[0] || await context.newPage();
      for (const tab of tabs) if (tab!==p) await tab.close();
      await p.goto("about:blank");
      if (restarting) {
        await run("reverse","--no-rebind",mapping,mapping);
        installed.push(run);
      }
      client.launches++;
      return {context,p,close};
    } catch (e) {await close();throw e;}
  }
  return {open,dispose};
}

module.exports={prepare,selectDevices,classify};
