// Only open, editable documents have drafts. IndexedDB contains opaque records,
// never credentials, readable content or the key. The ephemeral encryption key
// lives in the tab's sessionStorage and survives refresh, not a new login.
const name = "rd-doc-drafts-v1";
const lifetime = 8*60*60*1000;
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
    const open = indexedDB.open(name,1);
    open.onupgradeneeded = ()=>open.result.createObjectStore("drafts").createIndex("expires","expires");
    open.onerror = ()=>reject(open.error);
    open.onsuccess = ()=>{
      const connection = open.result;
      connection.onversionchange = ()=>{connection.close(); db = null;};
      resolve(connection);
    };
  }).catch(error=>{db=null; throw error;});
}

async function transaction(action,mode="readwrite") {
  const connection = await database();
  return new Promise((resolve,reject)=>{
    const tx = connection.transaction("drafts",mode);
    const request = action(tx.objectStore("drafts"));
    tx.oncomplete = ()=>resolve(request?.result);
    tx.onabort = ()=>reject(tx.error);
  });
}

function prune(store) {
  // Prune ciphertext left behind when a tab was closed or its storage was cleared.
  store.index("expires").openCursor(IDBKeyRange.upperBound(Date.now())).onsuccess = event=>{
    const row = event.target.result;
    if (row) {row.delete(); row.continue();}
  };
}

const owner = data=>JSON.stringify([data.workspace,data.actor.id,data.actor.role]);
const allowed = (data,id,project)=>data.document_projects?.includes(project) && !!data.projects?.[project] &&
  data.documents?.some(row=>row.id===id && row.project===project && row.can_edit);
const remember = ()=>sessionStorage.setItem(name,JSON.stringify(tab));

function reset() {
  tab = key = null;
  grants.clear();
  failed.clear();
  invalidated.clear();
  releaseLock?.();
  releaseLock = null;
  sessionStorage.removeItem(name);
}

function forget(id,invalidate=false) {
  if (invalidate) invalidated.add(id);
  grants.delete(id);
  failed.delete(id);
  const entry = tab?.records[id];
  if (!entry) return;
  delete tab.records[id];
  remember();
  return transaction(store=>store.delete(entry.slot));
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
        window.addEventListener("pagehide",release,{once:true});
      });
    }).catch(reject);
  });
}

function messages() {
  if (channel || !window.BroadcastChannel) return;
  channel = new BroadcastChannel(name);
  channel.onmessage = ({data})=>enqueue(async()=>{
    if (!tab) return;
    if (data.type==="logout" || data.type==="login" && data.owner!==owner(tab)) {
      reset();
      closeOffline?.();
    } else if (data.type==="denied" && data.owner===owner(tab)) {
      await forget(data.id,true);
      closeOffline?.(data.id);
    }
  });
}

async function init(data) {
  if (tab) return;
  messages();
  let stored;
  try { stored = JSON.parse(sessionStorage.getItem(name)); }
  catch { reset(); }
  const copied = window.opener && performance.getEntriesByType("navigation")[0]?.type==="navigate";
  if (stored && (copied || !(await claim(stored.id)))) {
    stored = null;
    reset();
  }
  if (!stored && !data) return;
  if (!stored) {
    const id = crypto.randomUUID();
    if (!(await claim(id))) return;
    stored = {id,secret:Array.from(crypto.getRandomValues(new Uint8Array(32))),
      workspace:data.workspace,actor:{id:data.actor.id,role:data.actor.role},records:{}};
  }
  key = await crypto.subtle.importKey("raw",new Uint8Array(stored.secret),"AES-GCM",false,["encrypt","decrypt"]);
  tab = stored;
  remember();
  // Cleanup failure must never prevent a new workspace from invalidating an old key.
  void transaction(prune).catch(()=>{});
}

// Bind only from a successful authenticated workspace response.
export function bindDrafts(data) {
  return enqueue(async()=>{
    if (!data?.workspace || !data.actor?.id || !globalThis.crypto?.subtle || !globalThis.indexedDB) return false;
    await init(data);
    if (!tab) return false;
    if (owner(tab)!==owner(data)) {
      const entries = Object.values(tab.records);
      reset();
      await init(data);
      void transaction(store=>entries.forEach(({slot})=>store.delete(slot))).catch(()=>{});
    }
    channel?.postMessage({type:"login",owner:owner(data)});
    for (const [id,entry] of Object.entries(tab.records)) {
      if (allowed(data,id,entry.project)) continue;
      channel?.postMessage({type:"denied",owner:owner(data),id});
      await forget(id,true);
    }
    return true;
  });
}

export function purgeDrafts() {
  return enqueue(async()=>{
    messages();
    channel?.postMessage({type:"logout"});
    reset();
    if (globalThis.indexedDB) await transaction(store=>store.clear());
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

// Whitelist the editable model, never workspace responses, history, comments,
// edit_token, document_proof, image bytes or authentication material.
const content = ({id,project,source,title,version,blocks,block_ids,can_edit})=>
  ({id,project,source,title,version,blocks,block_ids,can_edit});
const mutation = ({mutation_id,title,blocks,block_ids,expected_version})=>
  ({mutation_id,title,blocks,block_ids,expected_version});
async function digest(token) {
  const bytes = await crypto.subtle.digest("SHA-256",encoder.encode(token));
  return btoa(String.fromCharCode(...new Uint8Array(bytes)));
}
function parameters(id,entry,iv) {
  return {name:"AES-GCM",iv,additionalData:encoder.encode(JSON.stringify([owner(tab),tab.id,id,entry.project,entry.slot]))};
}

function prepareShell() {
  if (!shell && navigator.serviceWorker) {
    shell = navigator.serviceWorker.register("/doc-worker.js",{scope:"/",updateViaCache:"none"}).catch(()=>{shell=null;});
  }
}

export function saveDraft(data,{doc,base,dirty,pending,automatic}) {
  const {id,project} = doc;
  if (!id || !doc.can_edit || id!==base?.id || project!==base.project || !allowed(data,id,project))
    return Promise.resolve(false);
  // Capture synchronously. Network acknowledgements and a later keystroke may
  // both modify these objects before either encryption or storage can finish.
  const snapshot = JSON.stringify({doc:content(doc),base:content(base),dirty:!!dirty,
    pending:pending ? mutation(pending) : null,automatic:!!automatic});
  const token = base.edit_token || doc.edit_token;
  return enqueue(async()=>{
    if (!tab || owner(tab)!==owner(data) || invalidated.has(id) || !allowed(data,id,project)) return false;
    failed.add(id);
    const grant = data.offline ? grants.get(id) : token && await digest(token);
    if (!grant) return false;
    if (!data.offline) prepareShell();
    const entry = {project,slot:tab.records[id]?.slot || crypto.randomUUID(),dirty:!!dirty || !!pending};
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const body = await crypto.subtle.encrypt(parameters(id,entry,iv),key,encoder.encode(JSON.stringify([grant,snapshot])));
    await transaction(store=>store.put({iv,body,expires:Date.now()+lifetime},entry.slot));
    tab.records[id] = entry;
    remember();
    grants.set(id,grant);
    failed.delete(id);
    // Keep the latest open document plus any still-unsent edits in this tab.
    for (const [other,record] of Object.entries(tab.records))
      if (other!==id && !record.dirty) await forget(other);
    return true;
  });
}

async function read(id,token,offline) {
  const entry = tab?.records[id];
  if (!entry) return null;
  const record = await transaction(store=>store.get(entry.slot),"readonly");
  if (!record || record.expires<=Date.now()) {await forget(id); return null;}
  const bytes = await crypto.subtle.decrypt(parameters(id,entry,record.iv),key,record.body);
  const [grant,snapshot] = JSON.parse(new TextDecoder().decode(bytes));
  if (!offline && (!token || grant!==await digest(token))) {await forget(id); return null;}
  grants.set(id,grant);
  return JSON.parse(snapshot);
}

export async function recoverDraft(data,id,editToken) {
  const result = await enqueue(async()=>{
    if (!tab || owner(tab)!==owner(data) || !editToken) return null;
    const project = tab.records[id]?.project || data.documents?.find(row=>row.id===id)?.project;
    if (!allowed(data,id,project)) {await forget(id,true); return null;}
    // A fresh, authorized get_document is the only way to reopen a discarded draft.
    invalidated.delete(id);
    return read(id,editToken,false);
  });
  return result || null;
}

// Called only for transport failure on boot. This is deliberately a one-document
// editor, not a cached workspace. No API call can be sent with the offline data.
export async function mountOfflineDocument(app,{mountDocuments,resetDocuments,esc,time,notify,boot}) {
  const route = location.hash;
  if (!/^#documents(?:\/|$)/.test(route)) return false;
  const id = /^#documents\/(DOC-[A-F0-9]{16})(?:\/block\/[0-9a-f]{32})?$/.exec(route)?.[1];
  const offline = id && await enqueue(async()=>{
    await init();
    return read(id,null,true);
  });
  if (route!==location.hash) return false;
  const events = new AbortController();
  const {signal} = events;
  let connecting = false, composing = false, timer, delay = 1000;
  app.setAttribute("aria-busy","false");
  app.innerHTML = `<header class="doc-offline-bar">
    <strong>${offline ? "离线编辑" : "当前离线"}</strong>
    <span role="status">${offline ? "草稿仅限本标签页恢复。请保持页面打开，联网后将重新核对权限。" :
      "仅能恢复在本标签页打开过的可编辑文档。请联网后重试。"}</span>
    <button type="button" class="btn small">重新连接</button></header>
    <main id="documents" class="doc-offline"></main>`;
  const root = app.querySelector("#documents");
  const retry = app.querySelector(".doc-offline-bar button");
  const status = app.querySelector(".doc-offline-bar span");

  function close() {
    events.abort();
    clearTimeout(timer);
    closeOffline = null;
    resetDocuments();
  }
  closeOffline = denied=>{
    if (denied && id!==denied) return;
    close();
    app.innerHTML = '<main class="loading">登录或文档权限已变更。请联网后重新打开。</main>';
  };

  if (offline && tab) {
    const {project,title,version} = offline.doc;
    const unavailable = ()=>notify("请联网后再使用此功能",true);
    const data = {offline:true,workspace:tab.workspace,actor:{...tab.actor},
      projects:{[project]:{id:project,name:project}},document_projects:[project],requirements:{},
      documents:[{id,project,title,version,can_edit:true}]};
    mountDocuments(root,{data,offline,esc,time,notify,expire:closeOffline,openRequirement:unavailable,
      api:async()=>{throw Error("离线期间无法连接工作区");}});
    root.addEventListener("compositionstart",()=>{composing=true;},{signal});
    root.addEventListener("compositionend",()=>{composing=false;},{signal});
    window.addEventListener("hashchange",()=>{
      history.replaceState(null,"",route);
      unavailable();
    },{signal});
  }

  async function reconnect() {
    if (connecting || signal.aborted || !root.isConnected) return;
    clearTimeout(timer);
    if (!navigator.onLine) {
      status.textContent = offline ? "仍处于离线状态。请保持此标签页打开，可继续编辑。" : "仍处于离线状态，请检查网络。";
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
        await purgeDrafts();
        await boot();
        return;
      }
      if (!workspace?.actor?.id || !workspace.workspace) throw Error();
      if (offline && (!tab || owner(tab)!==owner(workspace) || !allowed(workspace,id,offline.doc.project))) {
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
