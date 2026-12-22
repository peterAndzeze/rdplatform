// Only the public editor shell can be served without a network connection.
// In particular, the regular "/" response may establish a session. Never store it.
const shell = "/doc-shell.html";
const prefix = "rd-doc-shell-";
const cacheName = prefix + "39";
const assets = new Set([
  shell, "/mark.svg", "/app.js", "/styles.css",
  ...["access","decision-graph","project-repair","case-knowledge","case-requirement","document-collaboration","document-origin",
    "doc-pages","doc-selection","doc-tools","doc-voice-audio","doc-voice-outline","doc-voice-qwen","drawing-live","drawing-routes","drawing-shapes",
    "drawing-workspace","improvement-events","knowledge-evolution","maintenance","navigation",
    "order-board","recovery","requirement-design","template-improvements"].map(name=>"/"+name+".js"),
  ...["case-delivery","cross-retest","delivery-metrics","doc-catalog","doc-image","doc-library",
    "doc-voice","doc-live","doc-mentions","doc-offline","doc-outline","doc-stream","doc-table","doc-version-diff",
    "documents","drawing","manual-completion","release-evidence","rich-text","service-catalog",
    "service-map","workbench","teams","workspace","journey","product-space","business-gate","acceptance-review","assistance"].flatMap(name=>["/"+name+".js","/"+name+".css"]),
]);

self.addEventListener("install",event=>event.waitUntil((async()=>{
  const cache = await caches.open(cacheName);
  // One batch. Failed, redirected or partial installs cannot replace a working shell.
  await cache.addAll([...assets].map(path=>new Request(path,{
    credentials:"omit",mode:"same-origin",cache:"no-store",redirect:"error",
  })));
  await self.skipWaiting();
})()));

self.addEventListener("activate",event=>event.waitUntil((async()=>{
  const names = await caches.keys();
  await Promise.all(names.filter(name=>name.startsWith(prefix) && name!==cacheName).map(name=>caches.delete(name)));
  await self.clients.claim();
})()));

self.addEventListener("fetch",event=>{
  const {request} = event;
  if (request.method!=="GET" || request.headers.has("Range")) return;
  const url = new URL(request.url);
  if (url.origin!==self.location.origin || url.search) return;
  const path = request.mode==="navigate" && url.pathname==="/" ? shell : url.pathname;
  if (!assets.has(path)) return;
  // HTTP errors (including explicit denials) are authoritative. Only a transport
  // failure can fall back to a static asset. API and event streams bypass us.
  event.respondWith(fetch(request).catch(async error=>{
    const cached = await caches.match(path,{cacheName});
    if (!cached) throw error;
    return cached;
  }));
});
