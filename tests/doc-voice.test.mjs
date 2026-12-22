import test from "node:test";
import assert from "node:assert/strict";
import * as voice from "../web/doc-voice.js";

function harness(availability="available") {
  const sessions=[], events=[], probes=[];
  class Recognition {
    static async available(options) {probes.push(options); return availability;}
    static async install(options) {probes.push(options); availability="available";return true;}
    start() {sessions.push(this); this.onstart();}
    stop() {this.stopped=true;}
    abort() {this.aborted=true;}
  }
  Recognition.prototype.processLocally=false;
  const engine=voice.localSpeech({isSecureContext:true,SpeechRecognition:Recognition},e=>events.push(e));
  return {engine,events,sessions,probes,Recognition,last:()=>events.at(-1)};
}
const result=(transcript,isFinal=true)=>Object.assign([{transcript}],{isFinal});

test("only installed local languages can open a microphone, never auto-install or auto-start after download",async()=>{
  const {engine,sessions,last,probes}=harness("downloadable");
  await engine.start("zh-CN");
  assert.equal(last().phase,"install");
  assert.equal(sessions.length,0);
  assert.equal(probes.length,1);
  await engine.install("zh-CN");
  assert.equal(last().phase,"ready");
  assert.equal(sessions.length,0);
  await engine.start("zh-CN");
  for(const options of probes) {
    assert.deepEqual(options.langs,["zh-CN"]);
    assert.equal(options.processLocally,true);
  }
  assert.equal(sessions.length,1);
  assert.ok(sessions[0].processLocally && sessions[0].continuous && sessions[0].interimResults);
  assert.equal(sessions[0].lang,"zh-CN");
  engine.cancel();
  assert.ok(sessions[0].aborted);
});
test("without local processing or a supported language the recognizer never starts",async()=>{
  for(const reason of ["unavailable","downloading","legacy","write-ignored","blocked"]){
    const {engine,sessions,Recognition,last}=harness(reason==="unavailable"||reason==="downloading"?reason:"available");
    if(reason==="legacy") delete Recognition.prototype.processLocally;
    if(reason==="write-ignored") Object.defineProperty(Recognition.prototype,"processLocally",{value:false,writable:false});
    if(reason==="blocked") Recognition.available=()=>Promise.reject(Error("policy"));
    await engine.start("zh-CN");
    assert.equal(sessions.length,0);
    assert.ok(last().message);
  }
});
test("cumulative interim results are replaced, final events after stop are retained exactly once",async()=>{
  const {engine,sessions,last}=harness();
  await engine.start("zh-CN");
  const r=sessions[0];
  r.onresult({results:[result("门店"),result("部",false)]});
  assert.equal(last().text,"门店部");
  r.onresult({results:[result("门店"),result("部分取消",false)]});
  engine.stop();
  assert.ok(r.stopped);
  assert.equal(last().phase,"stopping");
  const more=r.onresult;
  const update={results:[result("门店"),result("部分取消。")]};
  more(update);more(update);
  r.onend();
  more({results:[result("错误")]});
  assert.equal(last().text,"门店部分取消。");
  assert.equal(last().phase,"review");
});
test("an abandoned language probe cannot start after a newer request or cancel",async()=>{
  const {engine,sessions,Recognition}=harness();
  let finish;
  Recognition.available=()=>new Promise(resolve=>{finish=resolve;});
  const old=engine.start("zh-CN");
  engine.cancel();
  finish("available");
  await old;
  assert.equal(sessions.length,0);
});
test("microphone permission errors release the session and ignore stale callbacks",async()=>{
  const {engine,sessions,last}=harness();
  await engine.start("zh-CN");
  const r=sessions[0], late=r.onresult;
  r.onerror({error:"not-allowed"});
  assert.match(last().message,/麦克风/);
  assert.ok(r.aborted);
  await engine.start("en-US");
  late({results:[result("old")]});
  assert.equal(sessions.length,2);
  assert.equal(last().text,"");
  assert.equal(sessions[1].lang,"en-US");
  engine.cancel();
});
test("a stopped session cannot erase recognized words on no speech, failure or lost end",async t=>{
  t.mock.timers.enable({apis:["setTimeout"]});
  const {engine,sessions,last}=harness();
  await engine.start("zh-CN");
  const r=sessions[0];
  r.onresult({results:[result("校对",false)]});
  engine.stop();
  t.mock.timers.tick(10000);
  assert.ok(r.aborted);
  assert.equal(last().phase,"review");
  assert.equal(last().text,"校对");
  assert.ok(last().message);
});
const form=()=>({id:"D1",project:"A",title:"单据",can_edit:true,block_ids:["one","two"],
  blocks:[{type:"paragraph",text:"退款🛒条件",marks:[{kind:"bold",start:4,end:6}]},
    {type:"table",text:"",rows:[["验收","测试"]]}]});

test("insert after selection, follow the stable block through a move, preserve marks and source",()=>{
  const doc=form(), target=voice.voiceTarget(doc,0,[2,4]);
  const moved=structuredClone(doc);
  moved.blocks.reverse(); moved.block_ids.reverse();
  const edit=voice.placeVoice(moved,target,"核对",10);
  assert.equal(edit.index,1);
  assert.equal(edit.caret,6);
  assert.equal(edit.block.text,"退款🛒核对条件");
  assert.deepEqual(edit.block.marks,[{kind:"bold",start:6,end:8}]);
  assert.equal(moved.blocks[1].text,"退款🛒条件");
});
test("block deletion, concurrent text changes, document switch and revoked access all block insertion",()=>{
  const doc=form(), target=voice.voiceTarget(doc,0,[2,2]);
  for(const change of [{block_ids:["other","two"]},{blocks:[{type:"paragraph",text:"退款新条件"}]},
    {id:"D2"},{project:"B"},{can_edit:false}]){
    assert.throws(()=>voice.placeVoice({...doc,...change},target,"添加",8));
  }
});
test("voice can target a title or cell, enforcing per field and total document limits",()=>{
  const doc=form();
  const cell=voice.voiceTarget(doc,1,[1,1],{r:0,c:1});
  const title=voice.voiceTarget(doc,-1,[2,2]);
  assert.equal(voice.placeVoice(doc,title,"流程",40000).title,"单据流程");
  assert.throws(()=>voice.placeVoice(doc,title,"过".repeat(99),1),/100/);
  assert.deepEqual(voice.placeVoice(doc,cell,"验",10).block.rows,[["验收","测验试"]]);
  assert.throws(()=>voice.placeVoice(doc,cell,"验",40000),/40,000/);
  assert.throws(()=>voice.placeVoice(doc,cell,"验".repeat(1999),10),/2,000/);
  doc.blocks[1].rows.unshift(["验收","测试"]);
  assert.throws(()=>voice.placeVoice(doc,cell,"错位",10));
});
test("draft block identity, Unicode boundaries, whitespace and plain text are checked before insertion",()=>{
  const doc=form();delete doc.block_ids;delete doc.id;
  const target=voice.voiceTarget(doc,0,[4,4]);
  assert.throws(()=>voice.voiceTarget(doc,0,[3,3]));
  assert.throws(()=>voice.placeVoice(doc,target," \n ",1));
  assert.throws(()=>voice.placeVoice(doc,target,"\u0000",1));
  assert.equal(voice.placeVoice(doc,target,"<img>",1).block.text,"退款🛒<img>条件");
  doc.blocks[0]=structuredClone(doc.blocks[0]);
  assert.throws(()=>voice.placeVoice(doc,target,"误写",1));
});
test("single-line fields reject tabs and an unnumbered title cannot cross to another draft",()=>{
  const draft={title:"",project:"A",can_edit:true,blocks:[{type:"image",text:"图注"}]};
  const title=voice.voiceTarget(draft,-1,[0,0]);
  const caption=voice.voiceTarget(draft,0,[1,1]);
  for (const target of [title,caption]) assert.throws(()=>voice.placeVoice(draft,target,"门店\t订单",8));
  assert.throws(()=>voice.placeVoice(structuredClone(draft),title,"另一篇",0));
});

// The optional local Qwen path must never request audio before a successful scope check.
import * as local from "../web/doc-voice-qwen.js";
function qwenDevice() {
  const record={calls:[],events:[],releases:0,items:[],probes:0};
  const env={
    location:{hostname:"127.0.0.1"},isSecureContext:true,btoa,
    async fetch(url,opts) {
      record.calls.push({url,...opts,body:JSON.parse(opts.body)});
      return {ok:true,json:async()=>opts.body.includes('"pcm"')?{text:"门店退款"}:{available:true}};
    },
    MediaRecorder:class {
      constructor() {record.items.push(this);}
      start() {this.state="recording";}
      stop() {
        this.state="inactive";
        this.ondataavailable?.({data:new Blob(["Audio"])});
        queueMicrotask(()=>this.onstop?.());
      }
    },
    navigator:{mediaDevices:{async getUserMedia(){
      record.probes++;
      return {getTracks:()=>[{stop(){record.releases++;}}]};
    }}},
    OfflineAudioContext:class {
      async decodeAudioData(){
        return {sampleRate:16000,numberOfChannels:1,length:16000,
          getChannelData:()=>new Float32Array(16000).fill(.5)};
      }
    }
  };
  const scope={project:"P-01",create_token:"abc"};
  const engine=local.qwenSpeech(env,()=>scope,e=>record.events.push(e));
  return {env,record,scope,engine,last:()=>record.events.at(-1)};
}
test("local Qwen verifies project scope, releases the microphone and sends only same-origin PCM",async()=>{
  const {engine,record,scope,last}=qwenDevice();
  await engine.start();
  assert.equal(record.probes,1);
  assert.equal(last().phase,"recording");
  engine.stop();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(record.releases,1);
  assert.equal(record.calls.length,2);
  for (const call of record.calls) {
    assert.equal(call.url,"/api/documents/voice");
    assert.equal(call.redirect,"error");
    assert.equal(call.mode,"same-origin");
  }
  assert.deepEqual(record.calls[0].body,scope);
  const bytes=Buffer.from(record.calls[1].body.pcm,"base64");
  assert.equal(bytes.length,32000);
  assert.equal(bytes.readInt16LE(),16384);
  assert.equal(last().text,"门店退款");
  assert.equal(last().phase,"review");
});
test("nonloopback, missing engine, refused authority and cancel prevent Qwen capture or submission",async()=>{
  for(const scenario of ["external","missing","denied","cancel","changed"]){
    const {engine,env,record,scope}=qwenDevice();
    if(scenario==="external") env.location.hostname="platform.example";
    if(scenario==="missing") env.fetch=async()=>({ok:true,json:async()=>({available:false})});
    if(scenario==="denied") env.fetch=async()=>({ok:false,status:403});
    await engine.start();
    if(scenario==="changed") {scope.project="P-02";engine.stop();}
    else engine.cancel();
    await new Promise(resolve=>setImmediate(resolve));
    assert.ok(record.calls.every(r=>!r.body.pcm));
    assert.equal(record.probes,["cancel","changed"].includes(scenario)?1:0);
    assert.equal(record.releases,record.probes);
  }
});
test("a cancelled permission prompt cannot leave a microphone or a late transcription active",async()=>{
  const {engine,env,record}=qwenDevice();
  let grant;
  env.navigator.mediaDevices.getUserMedia=()=>new Promise(resolve=>{grant=resolve;});
  const pending=engine.start();
  await new Promise(resolve=>setImmediate(resolve));
  engine.cancel();
  grant({getTracks:()=>[{stop(){record.releases++;}}]});
  await pending;
  assert.equal(record.releases,1);
  assert.equal(record.items.length,0);
  assert.equal(record.calls.length,1);
});
test("silent Qwen audio does not get submitted and failures never switch providers",async()=>{
  const {engine,env,record,last}=qwenDevice();
  env.OfflineAudioContext.prototype.decodeAudioData=async()=>({
    sampleRate:16000,numberOfChannels:1,length:16000,getChannelData:()=>new Float32Array(16000)});
  await engine.start();
  engine.stop();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(record.calls.length,1);
  assert.equal(record.releases,1);
  assert.match(last().message,/声音/);
});
