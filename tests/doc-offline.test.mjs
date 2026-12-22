import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
import {webcrypto} from "node:crypto";

const project = "project-a", id = "DOC-0000000000000001";
const data = {workspace:"first",actor:{id:"actor",role:"editor"},projects:{[project]:{}},
  document_projects:[project],documents:[{id,project,can_edit:true}]};
const doc = {id,project,title:"机密标题",version:1,source:null,can_edit:true,blocks:[
  {type:"paragraph",text:"在线",marks:[{kind:"bold",start:0,end:2}]},
  {type:"table",text:"",rows:[["单元格"]]},
  {type:"drawing",text:"流程",drawing:{nodes:[{label:"节点"}],edges:[]}},
],block_ids:["a","b","c"],edit_token:"server-edit-proof",comments:[{text:"机密评论"}],history:["历史标题"]};

// A transaction stub lets us force disk failures. The browser suite checks
// encryption, reload and cross-tab behavior against the actual storage APIs.
function storage() {
  const records = new Map(), session = new Map();
  let fail = false;
  const store = {
    index:()=>({openCursor:()=>({})}),
    get:key=>({result:records.get(key)}),
    put:(value,key)=>{if (!fail) records.set(key,value);},
    delete:key=>records.delete(key),
    clear:()=>records.clear(),
  };
  const connection = {transaction(_name,mode){
    const tx = {objectStore:()=>store};
    queueMicrotask(()=>fail && mode==="readwrite" ? tx.onabort() : tx.oncomplete());
    return tx;
  }};
  const indexedDB = {open:()=>{
    const request = {result:connection};
    queueMicrotask(()=>request.onsuccess());
    return request;
  }};
  const sessionStorage = {
    getItem:key=>session.get(key) || null,
    setItem:(key,value)=>session.set(key,value),
    removeItem:key=>session.delete(key),
  };
  const globals = {indexedDB,sessionStorage,IDBKeyRange:{upperBound:x=>x},navigator:{},window:{},crypto:webcrypto};
  for (const [key,value] of Object.entries(globals)) Object.defineProperty(globalThis,key,{value,configurable:true});
  return {session,records,fail:value=>{fail=value;}};
}

test("Snapshots capture the editor and merge base immediately; only the last queued write wins",async()=>{
  const {session,records} = storage();
  const drafts = await import("../web/doc-offline.js?snapshot");
  assert.equal(await drafts.bindDrafts(data),true);
  const local = structuredClone(doc);
  const pending = {mutation_id:"once",title:doc.title,blocks:doc.blocks,block_ids:doc.block_ids,expected_version:1,
    document_proof:"secret-proof",edit_token:doc.edit_token};
  const state = {doc:local,base:doc,dirty:true,pending,automatic:true};
  local.blocks[0].text = "第一次";
  const first = drafts.saveDraft(data,state);
  local.blocks[0].text = "第二次🍧";
  const second = drafts.saveDraft(data,state);
  local.blocks[0].text = "还未排队";
  assert.deepEqual(await Promise.all([first,second,drafts.flushDrafts()]),[true,true,true]);
  assert.equal(records.size,1);
  const stored = [...records.values()][0];
  assert.deepEqual(Object.keys(stored).sort(),["body","expires","iv"]);
  const serialized = [...session.values()].join("")+new TextDecoder().decode(stored.body);
  assert.doesNotMatch(serialized,/机密标题|第二次|单元格|server-edit-proof|secret-proof|机密评论/);
  const reload = await import("../web/doc-offline.js?reload");
  await reload.bindDrafts(data);
  const restored = await reload.recoverDraft(data,id,doc.edit_token);
  assert.equal(restored.doc.blocks[0].text,"第二次🍧");
  assert.deepEqual(restored.base.blocks,doc.blocks);
  assert.deepEqual(restored.doc.blocks.slice(1),doc.blocks.slice(1));
  assert.equal(restored.automatic,true);
  assert.equal(restored.pending.mutation_id,"once");
  assert.doesNotMatch(JSON.stringify(restored),/server-edit-proof|secret-proof|机密评论|历史标题/);
  // Editing without a token must preserve the previous authorization fingerprint.
  restored.doc.title = "离线续写";
  assert.equal(await reload.saveDraft({...data,offline:true},restored),true);
  assert.equal((await reload.recoverDraft(data,id,doc.edit_token)).doc.title,"离线续写");
  assert.equal(await reload.recoverDraft(data,id,"revoked-then-regranted"),null);
  assert.equal(records.size,0);
});

test("Cannot revive another actor's draft, a denied project, or an expired or modified record",async()=>{
  const {records,session} = storage();
  const drafts = await import("../web/doc-offline.js?permissions");
  await drafts.bindDrafts(data);
  const save = ()=>drafts.saveDraft(data,{doc,base:doc,dirty:true});
  const recover = ()=>drafts.recoverDraft(data,id,doc.edit_token);
  assert.equal(await drafts.saveDraft(data,{doc:{...doc,can_edit:false},base:doc}),false);
  assert.equal(await drafts.saveDraft(data,{doc:{...doc,id:null},base:doc}),false);
  assert.equal(await save(),true);
  for (const other of [{...data,workspace:"other"},{...data,actor:{...data.actor,id:"someone"}}]) {
    assert.equal(await drafts.recoverDraft(other,id,doc.edit_token),null);
    assert.equal(await drafts.saveDraft(other,{doc,base:doc,dirty:true}),false);
  }
  assert.ok(await recover());
  await drafts.bindDrafts({...data,document_projects:[]});
  assert.equal(await save(),false,"a stale callback cannot recreate a revoked draft");
  assert.equal(await recover(),null);
  assert.equal(records.size,0);
  await drafts.bindDrafts(data);
  await save();
  const row = [...records.values()][0];
  new Uint8Array(row.body)[0] ^= 1;
  assert.equal(await recover(),null);
  await save();
  [...records.values()][0].expires = Date.now()-100;
  assert.equal(await recover(),null);
  await save();
  await drafts.bindDrafts({...data,actor:{...data.actor,id:"other-user"}});
  assert.equal(records.size,0);
  assert.equal(await recover(),null);
  await drafts.purgeDrafts();
  assert.equal(session.size,0);
});

test("A failed write cannot claim persistence or clobber the previous snapshot",async()=>{
  const {fail,records} = storage();
  const drafts = await import("../web/doc-offline.js?quota");
  await drafts.bindDrafts(data);
  const save = title=>drafts.saveDraft(data,{doc:{...doc,title},base:doc,dirty:true});
  await save("上次成功");
  fail(true);
  assert.equal(await save("本机已满"),false);
  assert.equal(await drafts.flushDrafts(),false);
  assert.equal((await drafts.recoverDraft(data,id,doc.edit_token)).doc.title,"上次成功");
  fail(false);
  await save("重试");
  assert.equal(await drafts.flushDrafts(),true);
  await drafts.dropDraft(data,id);
  assert.equal(records.size,0);
  assert.equal(await save("已放弃的草稿"),false);
  await drafts.recoverDraft(data,id,doc.edit_token);
  assert.equal(await save("登出前最后一次"),true);
  await drafts.purgeDrafts();
  assert.equal(records.size,0);
});

test("Worker caches the public shell only, bypasses requests with user data, and never masks a server response",async()=>{
  const listeners = {}, urls = [], origin = "https://workspace.test";
  let online = true;
  runInNewContext(readFileSync(new URL("../web/doc-worker.js",import.meta.url),"utf8"),{
    URL,Request:class {constructor(path,options){this.path=path;this.options=options;}},
    self:{location:{origin},addEventListener:(name,handler)=>{listeners[name]=handler;},skipWaiting(){}},
    caches:{open:async()=>({addAll:list=>urls.push(...list)}),match:async path=>path},
    fetch:async request=>{if (!online) throw Error("offline");return {status:403};},
  });
  let done;
  listeners.install({waitUntil:p=>{done=p;}});
  await done;
  const names = new Set(urls.map(item=>item.path));
  const required = new Set(["/doc-shell.html"]);
  for (const path of required) {
    const filename = path==="/doc-shell.html" ? "/index.html" : path;
    const source = readFileSync(new URL("../web"+filename,import.meta.url),"utf8");
    for (const [,asset] of source.matchAll(/(?:src=|href=|from\s+|audioWorklet\.addModule\()["']\.?(\/[a-z-]+\.(?:js|css|svg))["']/g))
      required.add(asset);
  }
  assert.deepEqual(names,required,"the worker needs precisely the public editor dependency graph");
  for (const {path,options} of urls) {
    assert.match(path,/^\/[a-z-]+\.(?:js|css|svg|html)$/);
    assert.equal(options.credentials,"omit");
    assert.equal(options.redirect,"error");
  }
  function fetch(path,method="GET",mode="same-origin") {
    let response;
    listeners.fetch({request:{url:new URL(path,origin).href,method,mode,headers:new Headers()},
      respondWith:value=>{response=value;}});
    return response;
  }
  for (const path of ["/api/actions","/api/workspace","/api/documents/stream","/api/session",
    "/api/documents/voice","https://other.test/app.js","/app.js?token=123","/?code=abc","/unknown.js","/"])
    assert.equal(fetch(path),undefined,path);
  assert.equal(fetch("/app.js","POST"),undefined);
  assert.equal(fetch("/api/documents/voice","POST"),undefined);
  assert.equal((await fetch("/app.js")).status,403);
  online = false;
  assert.equal(await fetch("/","GET","navigate"),"/doc-shell.html");
  assert.equal(await fetch("/documents.js"),"/documents.js");
  assert.equal(await fetch("/doc-voice-audio.js"),"/doc-voice-audio.js");
});
