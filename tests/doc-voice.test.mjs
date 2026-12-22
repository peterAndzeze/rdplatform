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

// Permission, capture and cancellation use the same segmenter as the browser.
import * as local from "../web/doc-voice-qwen.js";
import {segmenter} from "../web/doc-voice-audio.js";
const after=()=>new Promise(resolve=>setImmediate(resolve));
const response=body=>({ok:true,json:async()=>body});
function qwenDevice() {
  const record={calls:[],events:[],releases:0,items:[],probes:0,closed:0,terms:[]};
  const env={
    location:{hostname:"127.0.0.1"},isSecureContext:true,btoa,
    async fetch(url,opts) {
      record.calls.push({url,...opts,body:JSON.parse(opts.body)});
      if (!opts.body.includes('"pcm"')) return response({available:true,terms:["门店订单"],can_organize:true});
      return record.recognize?.() ?? response({text:"门店退款"});
    },
    AudioContext:class {
      constructor(options){
        this.sampleRate=options.sampleRate;
        this.audioWorklet={addModule:async path=>assert.equal(path,"/doc-voice-audio.js")};
      }
      async resume(){this.state="running";}
      async close(){record.closed++;}
      createMediaStreamSource(){return {connect(){},disconnect(){}};}
    },
    AudioWorkletNode:class {
      constructor(){
        record.items.push(this);
        this.audio=segmenter(data=>this.port.onmessage?.({data}));
        this.port={postMessage:()=>queueMicrotask(()=>{
          this.audio.finish();
          this.port.onmessage?.({data:null});
        }),close(){}};
      }
      connect(){}
      disconnect(){}
    },
    navigator:{mediaDevices:{async getUserMedia(){
      record.probes++;
      return {getTracks:()=>[{stop(){record.releases++;}}]};
    }}},
  };
  const scope={project:"P-01",create_token:"abc"};
  const engine=local.qwenSpeech(env,()=>scope,e=>record.events.push(e),()=>record.terms);
  const speak=(value=.5,seconds=1)=>record.items.at(-1).audio.push(new Float32Array(seconds*16000).fill(value));
  const phrase=()=>{speak();speak(0);};
  return {env,record,scope,engine,last:()=>record.events.at(-1),speak,phrase};
}
test("local Qwen verifies project scope, releases the microphone and sends only same-origin PCM",async()=>{
  const {engine,record,scope,last,speak}=qwenDevice();
  await engine.start();
  speak();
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
  assert.deepEqual(record.calls[0].body,{...scope,mode:"continuous"});
  assert.equal(record.calls[1].body.mode,"continuous");
  const bytes=Buffer.from(record.calls[1].body.pcm,"base64");
  assert.equal(bytes.length,32000);
  assert.equal(bytes.readInt16LE(),16384);
  assert.equal(last().text,"门店退款");
  assert.equal(last().phase,"review");
});
test("nonloopback, missing engine, refused authority and cancel prevent Qwen capture or submission",async()=>{
  for(const scenario of ["external","missing","denied","cancel","changed"]){
    const {engine,env,record,scope,speak}=qwenDevice();
    if(scenario==="external") env.location.hostname="platform.example";
    if(scenario==="missing") env.fetch=async()=>({ok:true,json:async()=>({available:false})});
    if(scenario==="denied") env.fetch=async()=>({ok:false,status:403});
    await engine.start();
    if(record.probes) speak();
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
  const {engine,record,last,speak}=qwenDevice();
  await engine.start();
  speak(0);
  engine.stop();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(record.calls.length,1);
  assert.equal(record.releases,1);
  assert.match(last().message,/声音/);
});

test("continuous Qwen freezes terms, drains in order and positions later advice by Unicode code point",async()=>{
  const {engine,last,record,phrase,speak}=qwenDevice();
  record.terms=["零件总成"];
  let resolve;
  record.recognize=()=>new Promise(r=>{resolve=r;});
  await engine.start();
  assert.deepEqual(last().terms,["门店订单"]);
  assert.ok(last().can_organize);
  record.terms[0]="另一个业务线";
  phrase();
  speak();
  engine.stop();
  await after();
  assert.equal(last().phase,"transcribing");
  assert.equal(record.releases,1);
  assert.equal(record.calls.length,2,"second phrase must wait");
  assert.equal(last().pending,2);
  resolve(response({text:"退款🛒。"}));
  await after();
  assert.equal(last().text,"退款🛒。");
  assert.equal(record.calls.length,3);
  for(const call of record.calls.slice(1)) assert.deepEqual(call.body.custom_terms,["零件总成"]);
  resolve(response({text:"零件。",suggestions:[{original:"零件",suggested:"门店",start:0,end:2}]}));
  await after();
  assert.equal(last().text,"退款🛒。零件。");
  assert.deepEqual(last().suggestions,[{original:"零件",suggested:"门店",start:4,end:6}]);
  assert.equal(last().segments,2);
  assert.equal(last().phase,"review");
  assert.equal(record.closed,1);
});

test("pause drains the last samples and releases the microphone, resume rechecks permission",async()=>{
  const {engine,last,record,speak}=qwenDevice();
  await engine.start();
  speak();
  engine.pause();
  await after();
  assert.equal(record.releases,1);
  assert.equal(last().phase,"paused");
  assert.equal(last().segments,1);
  await engine.resume();
  assert.equal(record.probes,2);
  assert.equal(record.calls.length,3);
  assert.ok(!record.calls.at(-1).body.pcm);
  speak();
  engine.stop();
  await after();
  assert.equal(last().text,"门店退款门店退款");
  assert.equal(record.releases,2);
  assert.equal(record.closed,2);
});

test("a backlog pauses capture before the model queue grows unbounded, retaining all accepted phrases",async()=>{
  const {engine,last,record,phrase}=qwenDevice();
  let resolve;
  record.recognize=()=>new Promise(r=>{resolve=r;});
  await engine.start();
  for (let i=0;i<4;i++) phrase();
  await after();
  assert.equal(last().phase,"paused");
  assert.equal(record.releases,1);
  assert.equal(last().pending,4);
  assert.match(last().message,/暂停/);
  engine.stop();
  for(let i=1;i<=4;i++){
    assert.equal(record.calls.length,i+1);
    resolve(response({text:String(i)}));
    await after();
  }
  assert.equal(last().phase,"review");
  assert.equal(last().text,"1234");
  assert.equal(last().pending,0);
});

test("cancel, lost authorization and changed document reject late transcriptions and never forward queued phrases",async()=>{
  for(const scenario of ["cancel","revoked","switched"]) {
    const {engine,record,scope,phrase,last}=qwenDevice();
    let resolve;
    record.recognize=()=>new Promise(r=>{resolve=r;});
    await engine.start();
    phrase();phrase();
    await after();
    if(scenario==="cancel") engine.cancel();
    if(scenario==="switched") scope.project="P-02";
    resolve(scenario==="revoked"?{ok:false,status:409}:response({text:"已失效"}));
    await after();
    assert.equal(record.releases,1);
    assert.equal(record.calls.length,2);
    assert.equal(last().text,"");
    assert.ok(record.calls[1].signal.aborted);
  }
});

test("a failed later phrase preserves the first transcription and explicitly identifies the interruption",async()=>{
  const {engine,record,phrase,last}=qwenDevice();
  await engine.start();
  phrase();
  await after();
  assert.equal(last().text,"门店退款");
  record.recognize=()=>({ok:false,status:503});
  phrase();
  await after();
  assert.equal(record.releases,1);
  assert.equal(last().phase,"review");
  assert.equal(last().text,"门店退款");
  assert.match(last().message,/第 2 段/);
});

test("an offline transition stops capture and retains only the already confirmed words",async()=>{
  const {engine,env,record,phrase,last}=qwenDevice();
  await engine.start();
  phrase();
  await after();
  assert.equal(last().text,"门店退款");
  env.navigator.onLine=false;
  phrase();
  await after();
  assert.equal(record.releases,1);
  assert.equal(record.calls.length,2);
  assert.equal(last().phase,"review");
  assert.equal(last().text,"门店退款");
  assert.match(last().message,/断开/);
});

test("a busy refusal retries the exact phrase once service resumes, without duplicate insertion",async t=>{
  t.mock.timers.enable({apis:["setTimeout"]});
  const {engine,record,phrase,last}=qwenDevice();
  record.recognize=()=>({ok:false,status:429});
  await engine.start();
  phrase();
  engine.stop();
  await after();
  assert.equal(last().pending,1);
  assert.equal(last().text,"");
  record.recognize=()=>response({text:"单次转写。"});
  t.mock.timers.tick(900);
  await after();
  assert.equal(last().phase,"review");
  assert.equal(last().text,"单次转写。");
  assert.equal(last().segments,1);
  assert.equal(record.calls.length,3);
  assert.deepEqual(record.calls[1].body,record.calls[2].body);
});

import {draftPlan, applySuggestion, glossary} from "../web/doc-voice-outline.js";

test("voice draft inserts real heading and list blocks without overwriting the current selection",()=>{
  const draft={model:"local-qwen",title:"到店自提",sections:[{heading:"业务规则",items:["核销一次。","不重复扣款。"]}]};
  const doc={title:"",blocks:[{type:"paragraph",text:""}]};
  assert.deepEqual(draftPlan(doc,0,draft,0),{at:0,remove:1,title:"到店自提",rows:[
    {type:"heading1",text:"业务规则"},{type:"bullet",text:"核销一次。"},{type:"bullet",text:"不重复扣款。"}]});
  doc.title="已确认标题";
  doc.blocks[0].text="既有内容";
  const insertion=draftPlan(doc,0,draft,4);
  assert.equal(insertion.at,1);
  assert.equal(insertion.remove,0);
  assert.equal(insertion.title,doc.title);
  assert.equal(insertion.rows[0].text,"到店自提");
  assert.equal(doc.blocks[0].text,"既有内容");
  assert.throws(()=>draftPlan(doc,0,draft,39999));
  assert.throws(()=>draftPlan({...doc,blocks:Array(200).fill(doc.blocks[0])},0,draft,1));
  assert.throws(()=>draftPlan(doc,0,{...draft,model:"cloud"},0));
});
test("typed glossary and offset-bound correction preserve emoji and unrelated occurrences",()=>{
  assert.deepEqual(glossary(" 会员、AC-01,会员，扫码核销"),["会员","AC-01","扫码核销"]);
  const text="🎫零件订单。另一次零件订单。";
  const cue={original:"零件订单",suggested:"门店订单",start:1,end:5};
  assert.equal(applySuggestion(text,cue),"🎫门店订单。另一次零件订单。");
  assert.throws(()=>applySuggestion("已调整"+text,cue));
});

test("a continuous transcript exceeding a paragraph preserves formatted boundaries and caret",()=>{
  const row={type:"paragraph",text:"原文后缀",marks:[{kind:"bold",start:2,end:4}]};
  const doc={id:"a",project:"p",can_edit:true,blocks:[row]};
  const target=voice.voiceTarget(doc,0,[2,2]);
  const speech="时限是24小时。".repeat(310)+"🚲";
  const result=voice.placeVoice(doc,target,speech,4);
  assert.ok(result.rows.length>=2);
  assert.ok(result.rows.every(b=>Array.from(b.text).length<=2000));
  assert.equal(result.rows.map(b=>b.text).join(""),"原文"+speech+"后缀");
  assert.equal(result.rows.at(-1).text.slice(result.caret),"后缀");
  assert.deepEqual(result.rows.at(-1).marks,[{kind:"bold",start:result.caret,end:result.caret+2}]);
  assert.throws(()=>voice.placeVoice({...doc,blocks:Array(200).fill(row)},target,speech,4),/200/);
});
