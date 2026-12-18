// Per-tab ownership, with a durable encrypted manifest in this browser profile.
// No credentials, cleartext document content or permission tokens in Web Storage.
const name = "rd-doc-drafts-v1";
const lifetime = 8*60*60*1000;
const retention = 7*24*60*60*1000;
const mediaKeys = new Map();
let durable=false, seal;
const encoder = new TextEncoder();
let tab, key, db, channel, releaseLock, shell, closeOffline;
let queue = Promise.resolve(true);
const grants = new Map();
const failed = new Set();
const invalidated = new Set();

function enqueue(work) {
  queue = queue.then(work).catch(()=>false);
  return queue;
}

export async function flushDrafts() {
  let last;
  do {
    last = queue;
    await last;
  } while (last!==queue);
  return !failed.size;
}

function database() {
  return db ||= new Promise((resolve,reject)=>{
    const open = indexedDB.open(name,2);
    open.onupgradeneeded = ()=>{
      for (const store of ["drafts","devices","media"]) if (!open.result.objectStoreNames.contains(store))
        open.result.createObjectStore(store).createIndex("expires","expires");
    };
    open.onerror = ()=>reject(open.error);
    open.onsuccess = ()=>{
      const connection = open.result;
      durable=!!connection.objectStoreNames?.contains("devices");
      connection.onversionchange = ()=>{connection.close(); db = null;};
      resolve(connection);
    };
  }).catch(error=>{db=null; throw error;});
}

async function transaction(action,mode="readwrite",name="drafts") {
  const connection = await database();
  return new Promise((resolve,reject)=>{
    const tx = connection.transaction(name,mode);
    const request = action(tx.objectStore(name));
    tx.oncomplete = ()=>resolve(request?.result);
    tx.onabort = ()=>reject(tx.error);
  });
}

function prune(store) {
  // Clean expired drafts, browser keys and orphaned image data on startup.
  store.index("expires").openCursor(IDBKeyRange.upperBound(Date.now())).onsuccess = event=>{
    const row = event.target.result;
    if (row) {row.delete(); row.continue();}
  };
}

const owner = data=>JSON.stringify([data.workspace,data.actor.id,data.actor.role]);
const allowed = (data,id,project)=>data.document_projects?.includes(project) && !!data.projects?.[project] &&
  (local(id) || data.documents?.some(row=>row.id===id && row.project===project && row.can_edit));
const local=id=>/^LOCAL-[a-f0-9-]{36}$/.test(id);
const remember = ()=>sessionStorage.setItem(name,JSON.stringify(durable ? {id:tab.id} : tab));

function reset() {
  tab = key = seal = null;
  mediaKeys.clear();
  grants.clear();
  failed.clear();
  invalidated.clear();
  releaseLock?.();
  releaseLock = null;
  sessionStorage.removeItem(name);
}

async function forget(id,invalidate=false) {
  if (invalidate) invalidated.add(id);
  grants.delete(id);
  failed.delete(id);
  const entry = tab?.records[id];
  if (!entry) return;
  delete tab.records[id];
  remember();
  mediaKeys.delete(entry.slot);
  await commit({remove:entry.slot});
}

// Duplicate tabs can inherit the opener's sessionStorage. Do not let the copy
// read, overwrite or delete the original tab's working draft.
async function claim(id) {
  if (!navigator.locks) return true;
  return new Promise((resolve,reject)=>{
    navigator.locks.request(name+id,{ifAvailable:true},lock=>{
      resolve(!!lock);
      if (lock) return new Promise(release=>{
        releaseLock = release;
        // Retain ownership across back/forward cache suspension. The browser
        // releases locks on destruction, and reset() releases on sign-out.
      });
    }).catch(reject);
  });
}

function messages() {
  if (channel || !window.BroadcastChannel) return;
  channel = new BroadcastChannel(name);
  channel.onmessage = ({data})=>enqueue(async()=>{
    if (!tab) return;
    if (data.type==="logout" || data.type==="lock" || data.type==="login" && data.owner!==owner(tab)) {
      reset();
      closeOffline?.();
    } else if (data.type==="denied" && data.owner===owner(tab)) {
      await forget(data.id,true);
      closeOffline?.(data.id);
    }
  });
}

// The manifest and its exact snapshot are updated in one IndexedDB transaction.
// Device keys are non-extractable. A signed-out or expired account cannot unlock
// via an offline page. Treat the browser profile itself as a personal device.
async function encode(value,cryptoKey,aad) {
  const iv=crypto.getRandomValues(new Uint8Array(12));
  const body=await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:encoder.encode(aad)},
    cryptoKey,encoder.encode(JSON.stringify(value)));
  return {iv,body};
}
async function decode(record,cryptoKey,aad) {
  const bytes=await crypto.subtle.decrypt({name:"AES-GCM",iv:record.iv,additionalData:encoder.encode(aad)},cryptoKey,record.body);
  return JSON.parse(new TextDecoder().decode(bytes));
}
const metadata=async (state,deviceKey)=>({
  id:state.id,seal:deviceKey,expires:Date.now()+retention,...await encode(state,deviceKey,state.id),
});
async function commit({remove,slot,record,media,state=tab,deviceKey=seal}={}) {
  if (!durable) return transaction(store=>remove ? store.delete(remove) : record && store.put(record,slot));
  const header=await metadata(state,deviceKey);
  const conn=await database();
  return new Promise((resolve,reject)=>{
    const tx=conn.transaction(["drafts","devices","media"],"readwrite");
    const devices=tx.objectStore("devices");
    const drafts=tx.objectStore("drafts");
    const assets=tx.objectStore("media");
    const persisted=devices.get(state.id);
    persisted.onsuccess=()=>{
      // A stale tab cannot recreate a key cleared by logout in a second tab.
      if (state.revision && !persisted.result) {tx.abort();return;}
      if (remove) for (const stale of [remove].flat()) {
        drafts.delete(stale);
        assets.delete(stale);
      }
      if (record) drafts.put(record,slot);
      if (media) assets.put(media,slot);
      devices.put(header,state.id);
    };
    tx.oncomplete=()=>{state.revision=true;resolve();};
    tx.onabort=()=>reject(tx.error);
  });
}

export function routeId(route=location.hash) {
  const parts=route.split("/");
  if (parts[0]!=="#documents") return;
  if (parts[1]==="new" && local(parts[2])) return parts[2];
  if (/^DOC-[A-F0-9]{16}$/.test(parts[1]) && (!parts[2] || parts[2]==="block")) return parts[1];
}
const requested=()=>typeof location!=="undefined" ? routeId() : undefined;
async function manifests() {
  if (!durable) return [];
  const raw=await transaction(store=>store.getAll(),"readonly","devices");
  const result=[];
  for (const entry of raw) {
    if (entry.expires<=Date.now()) continue;
    try {
      const state=await decode(entry,entry.seal,entry.id);
      if (state.id===entry.id) result.push({state,deviceKey:entry.seal});
    } catch { /* A damaged record must not break other drafts. */ }
  }
  return result.sort((a,b)=>(b.state.updated||0)-(a.state.updated||0));
}
async function deleteDevice(state) {
  const conn=await database();
  await new Promise((resolve,reject)=>{
    const tx=conn.transaction(["devices","drafts","media"],"readwrite");
    for (const {slot} of Object.values(state.records)) {
      tx.objectStore("drafts").delete(slot);
      tx.objectStore("media").delete(slot);
    }
    tx.objectStore("devices").delete(state.id);
    tx.oncomplete=resolve;
    tx.onabort=()=>reject(tx.error);
  });
}

async function init(data) {
  if (tab) return;
  messages();
  await database();
  let current;
  try { current=JSON.parse(sessionStorage.getItem(name)); } catch { reset(); }
  const copied=window.opener && performance.getEntriesByType("navigation")[0]?.type==="navigate";
  if (copied) current=null;
  let stored;
  const now=Date.now(), id=requested();
  const all=await manifests();
  const match=entry=>entry.state.id===current?.id ? 4 : entry.state.records[id]?.dirty ? 3 :
    entry.state.records[id] ? 2 : Object.values(entry.state.records).some(r=>r.dirty) ? 1 : 0;
  for (const entry of all.sort((a,b)=>match(b)-match(a))) {
    const {state}=entry;
    if (data && owner(data)!==owner(state)) { await deleteDevice(state);continue; }
    if (stored || copied || !navigator.locks && state.id!==current?.id) continue;
    if (!data && id && !state.records[id]) continue;
    if (!data && (state.until<=now || localStorage.getItem(name+"-locked"))) continue;
    if (!await claim(state.id)) {
      // If the newest copy is open, an older copy could later overwrite it.
      // Keep a second offline tab locked instead of silently falling back.
      if (!data && (state.records[id] || !id && !current)) return;
      continue;
    }
    stored=state;
    stored.revision=true;
    seal=entry.deviceKey;
  }
  // Upgrade a still-open pre-restart tab without changing its encryption key.
  if (!stored && current?.secret && await claim(current.id)) stored=current;
  if (!stored && !data) return;
  if (!stored) {
    const id=crypto.randomUUID();
    if (!await claim(id)) return;
    stored={id,secret:Array.from(crypto.getRandomValues(new Uint8Array(32))),workspace:data.workspace,
      actor:{id:data.actor.id,role:data.actor.role},records:{}};
  }
  if (durable && !seal) seal=await crypto.subtle.generateKey({name:"AES-GCM",length:256},false,["encrypt","decrypt"]);
  key=await crypto.subtle.importKey("raw",new Uint8Array(stored.secret),"AES-GCM",false,["encrypt","decrypt"]);
  tab=stored;
  remember();
  for (const store of durable ? ["drafts","devices","media"] : ["drafts"]) void transaction(prune,"readwrite",store).catch(()=>{});
}

// Closed tabs miss BroadcastChannel notifications. Re-check their projects
// and records under the same exclusive lock as a reopening editor.
async function reconcileClosed(data) {
  if (!navigator.locks) return;
  for (const {state} of await manifests()) {
    if (state.id===tab.id || owner(state)!==owner(tab)) continue;
    const denied=([id,entry])=>!allowed(data,id,entry.project) ||
      local(id) && entry.grant!==tab.projects[entry.project]?.grant;
    const obsolete=([project,scope])=>scope.grant!==tab.projects[project]?.grant;
    if (!Object.entries(state.records).some(denied) && !Object.entries(state.projects || {}).some(obsolete)) continue;
    await navigator.locks.request(name+state.id,{ifAvailable:true},async lock=>{
      if (!lock) return;
      const raw=await transaction(store=>store.get(state.id),"readonly","devices");
      if (!raw) return;
      const fresh=await decode(raw,raw.seal,state.id);
      if (owner(fresh)!==owner(tab)) return;
      const original={...fresh,records:{...fresh.records}};
      const remove=[];
      for (const [id,entry] of Object.entries(fresh.records)) {
        if (!denied([id,entry]) && !obsolete([entry.project,fresh.projects?.[entry.project] || {}])) continue;
        remove.push(entry.slot);
        delete fresh.records[id];
      }
      for (const pair of Object.entries(fresh.projects || {}))
        if (obsolete(pair)) delete fresh.projects[pair[0]];
      if (!Object.keys(fresh.records).length) return deleteDevice(original);
      fresh.revision=true;
      await commit({remove,state:fresh,deviceKey:raw.seal});
    });
  }
}

export function bindDrafts(data) {
  return enqueue(async()=>{
    if (!data?.workspace || !data.actor?.id || !globalThis.crypto?.subtle || !globalThis.indexedDB) return false;
    await init(data);
    if (!tab) return false;
    if (owner(tab)!==owner(data)) {
      const old=tab;
      reset();
      if (!durable) await transaction(store=>Object.values(old.records).forEach(({slot})=>store.delete(slot)));
      await init(data);
    }
    channel?.postMessage({type:"login",owner:owner(data)});
    tab.projects={};
    for (const project of data.document_projects || []) {
      const token=data.document_create_tokens?.[project];
      if (token) tab.projects[project]={name:data.projects[project]?.name || project,grant:await digest(token)};
    }
    tab.until=Date.now()+lifetime;
    for (const [id,entry] of Object.entries(tab.records)) {
      if (allowed(data,id,entry.project) && (!local(id) || entry.grant===tab.projects[entry.project]?.grant)) continue;
      channel?.postMessage({type:"denied",owner:owner(data),id});
      await forget(id,true);
    }
    if (durable) {
      await reconcileClosed(data);
      await commit();
      localStorage.removeItem(name+"-locked");
    }
    remember();
    return true;
  });
}

// Expiring a session locks pending work until authenticated again. Explicit
// logout also erases all encrypted copies from this origin.
export function purgeDrafts(lockOnly=false) {
  return enqueue(async()=>{
    messages();
    channel?.postMessage({type:lockOnly?"lock":"logout"});
    reset();
    if (globalThis.window?.localStorage) localStorage.setItem(name+"-locked","1");
    if (!globalThis.indexedDB || lockOnly) return true;
    await database();
    for (const store of durable ? ["devices","drafts","media"] : ["drafts"])
      await transaction(table=>table.clear(),"readwrite",store);
    return true;
  });
}

export function dropDraft(data,id) {
  return enqueue(async()=>{
    if (!tab || owner(tab)!==owner(data)) return false;
    await forget(id,true);
    return true;
  });
}

const content=({id,local_id,project,source,title,version,blocks,block_ids,can_edit,parentRef,pendingCatalog})=>
  ({id,local_id,project,source,title,version,blocks,block_ids,can_edit,parentRef,pendingCatalog});
const mutation=({mutation_id,title,blocks,block_ids,expected_version})=>
  ({mutation_id,title,blocks,block_ids,expected_version});
async function digest(token) {
  const bytes=await crypto.subtle.digest("SHA-256",encoder.encode(token));
  return btoa(String.fromCharCode(...new Uint8Array(bytes)));
}
const binding=(id,entry)=>JSON.stringify([owner(tab),tab.id,id,entry.project,entry.slot]);

export function prepareShell() {
  if (!shell && navigator.serviceWorker) {
    shell=navigator.serviceWorker.register("/doc-worker.js",{scope:"/",updateViaCache:"none"}).catch(()=>{shell=null;});
  }
}

// Raster bytes are immutable and stored separately. Typing only rewrites the
// small document and the upload mapping. The first write commits both stores.
export function saveDraft(data,{doc,base,dirty,pending,automatic,media=[],board=null,publish=false,conflict=false}) {
  const {project}=doc, id=doc.id || doc.local_id;
  if (!id || !doc.can_edit || !base || (doc.id && (doc.id!==base.id || project!==base.project)) ||
      !allowed(data,id,project)) return Promise.resolve(false);
  const payload=JSON.stringify({doc:content(doc),base:content(local(id) ? doc : base),dirty:!!dirty,publish:!!publish,conflict:!!conflict,
    pending:pending ? mutation(pending) : null,automatic:!!automatic,board,
    media:media.map(({image,uploaded,repair})=>({image,uploaded,repair}))});
  const token=local(id) ? data.document_create_tokens?.[project] : base.edit_token || doc.edit_token;
  const parent=doc.parentToken;
  const title=doc.title;
  const refs=media.map(({image,data})=>({image,data}));
  return enqueue(async()=>{
    if (!tab || owner(tab)!==owner(data) || invalidated.has(id) || !allowed(data,id,project)) return false;
    failed.add(id);
    const grant=data.offline ? local(id) ? tab.projects?.[project]?.grant : grants.get(id) : token && await digest(token);
    if (!grant) return false;
    if (!data.offline) prepareShell();
    const previous=tab.records[id];
    const entry={project,slot:previous?.slot || crypto.randomUUID(),dirty:!!dirty || !!pending || !!board,
      updated:Date.now(),grant,parent:parent ? await digest(parent) : previous?.parent};
    if (durable) entry.title=title.slice(0,100);
    const aad=binding(id,entry), expires=Date.now()+(entry.dirty?retention:lifetime);
    const record={...await encode([grant,payload],key,aad),expires};
    const signature=JSON.stringify([project,Math.floor(Date.now()/86400000),...refs.map(ref=>ref.image)]);
    const rewrite=mediaKeys.get(entry.slot)!==signature;
    const assets=durable && rewrite ? {...await encode(refs,key,aad+"/media"),expires:Date.now()+retention+86400000} : undefined;
    const next={...tab,records:{...tab.records,[id]:entry},updated:entry.updated};
    await commit({slot:entry.slot,record,media:assets,state:next});
    tab=next;
    remember();
    grants.set(id,grant);
    mediaKeys.set(entry.slot,signature);
    failed.delete(id);
    for (const [other,record] of Object.entries(tab.records))
      if (other!==id && !record.dirty) await forget(other);
    return true;
  });
}

async function read(id,token,offline) {
  const entry=tab?.records[id];
  if (!entry) return null;
  const record=await transaction(store=>store.get(entry.slot),"readonly");
  if (!record || record.expires<=Date.now()) {await forget(id);return null;}
  const aad=binding(id,entry);
  const [grant,body]=await decode(record,key,aad);
  if (!offline && (!token || grant!==await digest(token))) {await forget(id);return null;}
  grants.set(id,grant);
  const result=JSON.parse(body);
  if (result.media?.length) {
    const assets=await transaction(store=>store.get(entry.slot),"readonly","media");
    const pixels=new Map((assets ? await decode(assets,key,aad+"/media") : []).map(row=>[row.image,row.data]));
    result.media=result.media.map(row=>({...row,project:entry.project,data:pixels.get(row.image)}));
  }
  result.parentGrant=entry.parent;
  return result;
}

export async function recoverDraft(data,id,editToken) {
  const result=await enqueue(async()=>{
    if (!tab || owner(tab)!==owner(data) || !editToken) return null;
    const project=tab.records[id]?.project || data.documents?.find(row=>row.id===id)?.project;
    if (!allowed(data,id,project)) {await forget(id,true); return null;}
    invalidated.delete(id);
    return read(id,editToken,false);
  });
  return result || null;
}

export function localProject(id) { return tab?.records[id]?.project; }

export function draftList(data) {
  if (!tab || owner(tab)!==owner(data)) return [];
  return Object.entries(tab.records).filter(([id,e])=>allowed(data,id,e.project) && e.dirty)
    .map(([id,e])=>({id,title:e.title || "未命名文档",updated:e.updated,project:e.project}))
    .sort((a,b)=>b.updated-a.updated);
}
// Reopen a closed tab's vault without copying its records into this tab.
// The lock is checked again by init() after navigation.
export async function availableDrafts(data) {
  const rows=draftList(data);
  if (!tab || !durable || !navigator.locks?.query || owner(tab)!==owner(data)) return rows;
  const current=tab;
  const held=new Set((await navigator.locks.query()).held.map(lock=>lock.name));
  for (const {state} of await manifests()) {
    if (tab!==current) return [];
    if (state.id===tab.id || held.has(name+state.id) || owner(state)!==owner(tab)) continue;
    if (data.offline && state.until<=Date.now()) continue;
    for (const [id,entry] of Object.entries(state.records)) {
      const {project,title,updated}=entry;
      const grant=tab.projects?.[project]?.grant;
      if (!entry.dirty || updated+retention<=Date.now() || !grant ||
          grant!==state.projects?.[project]?.grant || !data.offline && !allowed(data,id,project)) continue;
      rows.push({id,title:title || "未命名文档",updated,project,device:state.id});
    }
  }
  return rows.sort((a,b)=>b.updated-a.updated);
}

export function selectDevice(id) {
  if (id && durable && tab && id!==tab.id) sessionStorage.setItem(name,JSON.stringify({id}));
}

export function newDraftKey() { return "LOCAL-"+crypto.randomUUID(); }
export const draftRoute=id=>"#documents/"+(local(id) ? "new/" : "")+id;
export const matchesGrant=async (token,grant)=>!!token && grant===await digest(token);

export async function mountOfflineDocument(app,{mountDocuments,resetDocuments,esc,time,notify,boot}) {
  if (location.hash && !/^#documents(?:\/|$)/.test(location.hash)) return false;
  const route=location.hash;
  const id=routeId(route);
  const projectDraft=/^#documents\/project\/[^/]+\/new$/.test(route);
  const session=await enqueue(async()=>{
    await init();
    if (!tab || !tab.until || tab.until<=Date.now() || localStorage.getItem(name+"-locked")) return null;
    const blank=route==="#documents/new" || route==="#documents/board" || projectDraft;
    const target=id || (!blank && Object.keys(tab.records).sort((a,b)=>tab.records[b].updated-tab.records[a].updated)[0]);
    const draft=target && await read(target,null,true);
    if (!draft && (id || !Object.keys(tab.projects || {}).length)) return null;
    if (route && !id && !blank && route!=="#documents" && route!=="#documents/") return null;
    const documents=Object.entries(tab.records).filter(([key])=>!local(key)).map(([id,item])=>
      ({id,project:item.project,title:item.title,can_edit:true}));
    const projects=Object.fromEntries(Object.entries(tab.projects).map(([id,item])=>[id,{name:item.name}]));
    const data={offline:true,workspace:tab.workspace,actor:{...tab.actor},projects,document_projects:Object.keys(projects),
      requirements:{},documents};
    return {draft,data};
  });
  if (route!==location.hash) return false;
  const offline=session?.draft;
  if (session && !id && !projectDraft && route!=="#documents/board")
    history.replaceState(null,"",offline ? draftRoute(offline.doc.id || offline.doc.local_id) : "#documents/new");
  const events=new AbortController();
  const {signal}=events;
  let connecting=false, composing=false, timer, delay=1000;
  app.setAttribute("aria-busy","false");
  app.innerHTML=`<header class="doc-offline-bar">
    <strong>${session ? "离线编辑" : "当前离线"}</strong>
    <span role="status">${session ? "更改保存在此浏览器，重连后将核对权限。" :
      "此页没有可用的离线副本，或正在其他标签页编辑。请联网后重试。"}</span>
    ${session ? '<button type="button" data-local="drafts" class="btn small">草稿</button><button type="button" data-local="new" class="btn small">＋ 新建</button>' : ""}
    <button type="button" class="btn small" data-local="retry">重新连接</button></header>
    <main id="documents" class="doc-offline"></main>`;
  const root=app.querySelector("#documents");
  const retry=app.querySelector('[data-local="retry"]');
  for (const el of app.querySelectorAll('[data-local]:not([data-local="retry"])'))
    el.onclick=()=>root.querySelector('[data-doc="'+el.dataset.local+'"]')?.click();
  const status=app.querySelector(".doc-offline-bar span");

  function close() {
    events.abort();
    clearTimeout(timer);
    closeOffline=null;
    resetDocuments();
  }
  closeOffline=denied=>{
    if (denied && routeId()!==denied) return;
    close();
    app.innerHTML='<main class="loading">登录或文档权限已变更。请联网后重新打开。</main>';
  };

  if (session) {
    const unavailable=()=>notify("请联网后再使用此功能",true);
    mountDocuments(root,{data:session.data,offline,esc,time,notify,expire:closeOffline,openRequirement:unavailable,
      api:async()=>{throw Error("离线期间无法连接工作区");}});
    root.addEventListener("compositionstart",()=>{composing=true;},{signal});
    root.addEventListener("compositionend",()=>{composing=false;},{signal});
    window.addEventListener("hashchange",async()=>{
      if (await flushDrafts()) location.reload();
    },{signal});
  }
  async function reconnect() {
    if (connecting || signal.aborted || !root.isConnected) return;
    clearTimeout(timer);
    if (!navigator.onLine) {
      status.textContent = offline ? "仍处于离线状态。可继续编辑本机草稿。" : "仍处于离线状态，请检查网络。";
      return;
    }
    if (composing || root.querySelector("dialog[open]")) {
      status.textContent = "网络已恢复。完成当前操作后将重新连接。";
      timer = setTimeout(reconnect,1000);
      return;
    }
    retry.disabled = connecting = true;
    status.textContent = "正在核对工作区权限…";
    try {
      const response = await fetch("/api/workspace",{cache:"no-store",signal:AbortSignal.timeout(10000)});
      if (!response.ok && ![401,403,404].includes(response.status)) throw Error();
      const workspace = response.ok ? await response.json() : undefined;
      if (signal.aborted || !root.isConnected) return;
      if (!response.ok) {
        close();
        // A failed workspace probe cannot attest to any individual grant.
        // Lock every tab until a fresh authenticated snapshot reconciles it.
        await purgeDrafts(true);
        await boot();
        return;
      }
      if (!workspace?.actor?.id || !workspace.workspace) throw Error();
      if (session && (!tab || owner(tab)!==owner(workspace))) {
        close();
        await boot(workspace);
        return;
      }
      if (composing || root.querySelector("dialog[open]")) {
        timer = setTimeout(reconnect,1000);
        return;
      }
      root.inert = true;
      if (!await flushDrafts()) {
        root.inert = false;
        status.textContent = "本机空间不足或浏览器禁止存储。请先复制或下载文档，再尝试重连。";
        return;
      }
      if (signal.aborted) return;
      close();
      await boot(workspace);
    } catch {
      if (signal.aborted) return;
      root.inert = false;
      status.textContent = offline ? "工作区暂时不可用。可继续编辑，稍后自动重试。" : "工作区暂时不可用，稍后自动重试。";
      delay = Math.min(30000,delay*2);
      timer = setTimeout(reconnect,delay);
    } finally {
      retry.disabled = connecting = false;
    }
  }
  window.addEventListener("online",reconnect,{signal});
  retry.addEventListener("click",reconnect,{signal});
  if (navigator.onLine) timer = setTimeout(reconnect,delay);
  return true;
}
