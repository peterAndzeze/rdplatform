import test from "node:test";
import assert from "node:assert/strict";
import {selectDevices, prepare, classify} from "./doc-android.cjs";

const phone="QA_PHONE_1",tablet="QA_TABLET_2";
const env={RD_QA_PHONE:phone,RD_QA_TABLET:tablet,RD_QA_DISPOSABLE_CHROME:"yes"};
const list="List of devices attached\n"+phone+" device usb:1-1 model:testA\n"+tablet+" device usb:1-2 model:testB\n";
const url="http://127.0.0.1:37970";

test("只允许明确指定且已授权的两台 USB 测试终端，不用模拟器或其他设备替补",()=>{
  assert.deepEqual(selectDevices(list,env),[phone,tablet]);
  for (const settings of [{}, {...env,RD_QA_TABLET:phone}, {...env,RD_QA_DISPOSABLE_CHROME:"no"}])
    assert.throws(()=>selectDevices(list,settings));
  for (const text of [list.replace("device usb","offline usb"),list.replace("device usb","unauthorized usb"),
    list.replace("usb:1-1","transport_id:5"),""])
    assert.throws(()=>selectDevices(text,env));
  assert.throws(()=>selectDevices(list.replace(phone,"emulator-5554"),{...env,RD_QA_PHONE:"emulator-5554"}));
});

test("按物理分辨率及密度校验设备类别，拒绝模拟器和不完整回执",()=>{
  assert.equal(classify("Physical size: 1080x2400\nOverride size: 768x1200","Physical density: 420","0"),"phone");
  assert.equal(classify("Physical size: 2560x1600","Physical density: 320",""),"tablet");
  assert.throws(()=>classify("Physical size: 1080x2400","Physical density: 400","1"));
  assert.throws(()=>classify("","Physical density: 440","0"));
  assert.throws(()=>classify("Physical size: 1080x2400","Physical density: 0","0"));
});

function fixture({busy=false,fail=false}={}) {
  const events=[];
  const adb=async (...args)=>{
    if (args[0]==="devices") return list;
    const [,id,...parts]=args;
    assert.ok(id===phone || id===tablet);
    const cmd=parts.join(" ");
    events.push([id,cmd]);
    if (cmd==="shell pidof com.android.chrome") return busy && id===tablet ? "82" : "";
    if (cmd==="shell wm size") return id===phone?"Physical size: 1080x2400":"Physical size: 1600x2560";
    if (cmd==="shell wm density") return "Physical density: 380";
    if (cmd==="shell getprop ro.kernel.qemu") return "0";
    if (cmd==="shell getprop ro.product.model") return "device";
    if (cmd==="shell pm path com.android.chrome") return "package:/data/chrome.apk";
    if (cmd.startsWith("reverse --no-rebind") && id===tablet && fail) throw Error("busy");
    return "";
  };
  return {events,options:{env,adb}};
}

test("预检失败不启动或关闭 Chrome，也不改动转发",async()=>{
  const {events,options}=fixture({busy:true});
  await assert.rejects(prepare(url,{},options));
  assert.ok(events.length);
  assert.ok(!events.some(([,cmd])=>/reverse|am |forward/.test(cmd)));
  await assert.rejects(prepare("https://example.invalid",{},options));
});

test("转发中断时只撤销本次成功建立的映射，保留其他端口",async()=>{
  const {events,options}=fixture({fail:true});
  await assert.rejects(prepare(url,{},options));
  assert.deepEqual(events.filter(([,cmd])=>cmd.includes("--remove")),[[phone,"reverse --remove tcp:37970"]]);
});

test("报告只存设备类型和型号，不写入个人设备标识",async()=>{
  const {events,options}=fixture();
  const clients={};
  const runner=await prepare(url,clients,options);
  assert.equal(clients.phone.kind,"phone");
  assert.equal(clients.tablet.kind,"tablet");
  assert.equal(JSON.stringify(clients).includes(phone),false);
  await runner.dispose();
  assert.equal(events.filter(([,cmd])=>cmd==="reverse --remove tcp:37970").length,2);
});

test("重开浏览器先断开测试站点，离线模式生效后才恢复映射",async()=>{
  const {events,options}=fixture();
  const run=options.adb;
  options.adb=async(...args)=>{
    const value=await run(...args);
    return args.includes("forward") && args.includes("tcp:0") ? "30878" : value;
  };
  const page={url:()=>url+"/#documents",goto:async()=>{}};
  options.connect=async endpoint=>{
    assert.equal(endpoint,"http://127.0.0.1:30878");
    return {contexts:()=>[{pages:()=>[page],setOffline:async off=>events.push([phone,"offline "+off])}],
      close:async()=>{}};
  };
  const clients={};
  const runner=await prepare(url,clients,options);
  const first=await runner.open(1);
  await first.close();
  await first.close();
  const second=await runner.open(1);
  await second.close();
  await runner.dispose();
  const lifecycle=events.filter(([id])=>id===phone).map(([,cmd])=>cmd);
  assert.equal(lifecycle.filter(x=>x==="shell am force-stop com.android.chrome").length,2);
  assert.equal(lifecycle.filter(x=>x==="forward --remove tcp:30878").length,2);
  assert.ok(lifecycle.indexOf("reverse --remove tcp:37970") < lifecycle.indexOf("offline true"));
  assert.ok(lifecycle.indexOf("offline true") < lifecycle.lastIndexOf("reverse --no-rebind tcp:37970 tcp:37970"));
  assert.equal(clients.phone.launches,2);
});
