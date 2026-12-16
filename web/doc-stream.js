// The stream carries invalidations only. Read the authorised delta once after
// every connection, even if we missed the final event while disconnected.
export function watchDocument(id,{status,change,workspace,denied}) {
  const events=new AbortController();
  const {signal}=events;
  let stream,retry,watchdog,delay=800;
  function disconnect() {
    clearTimeout(retry);
    clearTimeout(watchdog);
    stream?.close();
    stream=null;
  }
  function offline(){
    disconnect();
    status("offline");
  }
  function lost(probe=true){
    offline();
    if (navigator.onLine && !signal.aborted) {
      // A streaming handshake has no observable HTTP status. Verify access
      // through the normal API, which can distinguish logout from an outage.
      if (probe) change();
      retry=setTimeout(connect,delay);
      delay=Math.min(20000,delay*2);
    }
  }
  function connect(){
    disconnect();
    if (signal.aborted || !navigator.onLine) return offline();
    status("connecting");
    const source=stream=new EventSource("/api/document-events?document="+encodeURIComponent(id));
    watchdog=setTimeout(lost,25000);
    source.onerror=()=>{if (source===stream) lost();};
    source.onmessage=event=>{
      if (source!==stream) return;
      clearTimeout(watchdog);
      watchdog=setTimeout(lost,30000);
      const {kind}=JSON.parse(event.data);
      if (kind==="session" || kind==="revoked") {
        disconnect();
        denied(kind);
      } else if (kind==="ready") {
        delay=800;
        status("online");
        change();
        workspace();
      } else if (kind==="workspace") workspace();
      else if (kind==="change" || kind==="presence") change();
    };
  }
  window.addEventListener("offline",offline,{signal});
  window.addEventListener("online",connect,{signal});
  window.addEventListener("pagehide",disconnect,{signal});
  window.addEventListener("pageshow",event=>{if(event.persisted) connect();},{signal});
  connect();
  return {connect,retry:()=>lost(false),close(){events.abort();disconnect();}};
}

export function streamBadge(button,{state,dirty,stored,conflict,writable}) {
  if (!button) return;
  const mode=conflict ? "conflict" : state;
  const offline=mode==="offline";
  const text=conflict ? "待合并" : offline ?
    (!writable ? "已离线" : stored===false ? "仅此页面" : dirty && stored ? "已存本机" : "离线续写") :
    mode==="online" ? "实时同步" : "连接中";
  button.dataset.state=mode;
  if (button.textContent!==text) button.textContent=text;
  button.disabled=!offline && !conflict;
  button.title=conflict ? "对照服务器版本与当前草稿" : offline ?
    "点击重新连接。"+(stored===false ? "无法写入本机，请先复制或下载草稿。" : "请保持此标签页打开，恢复后核对权限再合并。") :
    mode==="online" ? (stored===true ? "实时连接正常 · 可在本标签页离线续写" : "实时连接正常") : "正在核对服务器版本";
}
