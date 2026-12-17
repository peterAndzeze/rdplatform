// Only raster pixels leave the browser. No file names, embedded profiles or remote URLs.
const limit = 1024 * 1024;
const png = "image/png";
const valid = id => typeof id === "string" && /^IMG-[A-F0-9]{32}$/.test(id);
const local = id => typeof id === "string" && /^LOCAL-[A-F0-9]{32}$/.test(id);
const reference = id => valid(id) || local(id);
const validPixels = data => typeof data==="string" && data.length<=Math.ceil(limit/3)*4 &&
  data.length%4===0 && /^iVBORw0KGgoAAAANSUhEUg[A-Za-z0-9+/]+={0,2}$/.test(data);
const imageRow = image => ({type:"image",image,text:"",width:100});

function sourceType(data) {
  if (data.startsWith("\x89PNG\r\n\x1a\n")) return png;
  if (data.startsWith("\xff\xd8\xff")) return "image/jpeg";
  if (data.startsWith("RIFF") && data.slice(8,12) === "WEBP") return "image/webp";
  return null;
}

async function encode(file) {
  if (!file?.size || file.size > 20*limit) throw new Error("图片不能为空，原图最多 20 MB");
  const data = String.fromCharCode(...new Uint8Array(await file.slice(0,12).arrayBuffer()));
  if (!sourceType(data) || file.type && sourceType(data) !== file.type)
    throw new Error("请插入本机 PNG、JPEG 或 WebP 图片");
  let bitmap;
  try { bitmap = await createImageBitmap(file); }
  catch { throw new Error("无法读取图片，请检查文件内容"); }
  try {
    const canvas = document.createElement("canvas");
    const scale = Math.min(1,2048 / Math.max(bitmap.width,bitmap.height));
    canvas.width = Math.max(1,Math.round(bitmap.width*scale));
    canvas.height = Math.max(1,Math.round(bitmap.height*scale));
    for (;;) {
      const ctx = canvas.getContext("2d");
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);
      const encoded = await new Promise(resolve => canvas.toBlob(resolve,png));
      if (!encoded) throw new Error("浏览器未能处理图片");
      if (encoded.size <= limit) {
        const bytes = new Uint8Array(await encoded.arrayBuffer());
        let binary = "";
        for (let i=0;i<bytes.length;i+=16384) binary += String.fromCharCode(...bytes.subarray(i,i+16384));
        return btoa(binary);
      }
      canvas.width = Math.max(1,Math.floor(canvas.width*.8));
      canvas.height = Math.max(1,Math.floor(canvas.height*.8));
    }
  } finally { bitmap.close(); }
}

async function upload(project,data,send) {
  const result = await send("upload_document_image",{project,data});
  if (!valid(result?.image) || result.type !== "image") throw new Error("未能保存图片");
  return result.image;
}

export async function uploadImage(file,project,api) {
  return imageRow(await upload(project,await encode(file),api));
}

export function imageHTML(row,i,editable,esc) {
  if (!reference(row.image)) throw new Error("图片标识无效");
  const sizes = [25,50,75,100].map(n =>
    '<button type="button" aria-pressed="'+(row.width===n)+'" data-image-width="'+n+'">'+n+'%</button>').join("");
  return '<div class="di-image" data-image="'+row.image+'"><div class="di-frame">'+
    '<button type="button" class="di-open" disabled aria-label="放大查看第 '+(i+1)+' 块图片">'+
    '<canvas width="1" height="1" role="img" aria-label="'+esc(row.text||"文档插图")+'"></canvas>'+
    '<span class="di-state" role="status">正在加载图片…</span></button>'+
    (editable ? '<div class="di-sizes" role="group" aria-label="图片宽度">'+sizes+'</div>' : "")+
    '</div>'+(local(row.image) ? '<span class="di-local">图片待上传</span>' : "")+
    '<textarea rows="1" class="docs-text" aria-label="第 '+(i+1)+' 块图注" '+
    (editable ? 'placeholder="添加图片说明…"' : "readonly")+'>'+"\n"+esc(row.text)+'</textarea></div>';
}

export function bindImages(root,{getRow,getProject,api,canEdit,onChange,onFocus,notify,
  offline=()=>false,onMedia=()=>{},history}) {
  const controller = new AbortController();
  const {signal} = controller;
  // Bytes stay in this editor. Only the draft vault persists a snapshot. Replacing
  // the maps invalidates late decodes, reads and uploads even in the same project.
  let media = new Map(), pending = new Map();
  const index = item => Number(item.closest(".docs-block").dataset.index);
  let preview;
  function close() {
    preview?.close();
    preview?.remove();
    preview = null;
  }
  function reset() {
    close();
    media = new Map();
    pending = new Map();
  }
  function guard(scope,project) {
    if (signal.aborted || scope!==media || project!==getProject()) throw new Error("编辑页面已变更");
  }
  function restore(entries,project) {
    reset();
    if (!Array.isArray(entries)) return;
    for (const entry of entries) {
      if (entry?.project!==project || !reference(entry.image) || !validPixels(entry.data)) continue;
      const {image,data,uploaded,repair}=entry;
      const item={project,image,data};
      if (valid(image) && ["check","sent","failed"].includes(repair)) item.repair=repair;
      media.set(image,item);
      if ((local(image) || item.repair==="check") && valid(uploaded)) {
        item.uploaded=uploaded;
        media.set(uploaded,{project,image:uploaded,data,...(item.repair ? {repair:"sent"} : {})});
      }
    }
  }
  function snapshot(...models) {
    if (!media.size) return [];
    const project=getProject(), used=new Set();
    const include=model=>{
      if (model?.project && model.project!==project) return;
      for (const row of model?.blocks || []) if (row.type==="image") used.add(row.image);
    };
    models.forEach(include);
    const entries=[];
    for (const id of used) {
      const item=media.get(id);
      if (item?.project===project) entries.push({...item});
    }
    // Never persist undo history, but keep its pixels usable in this page.
    if (history && media.size>entries.length) {
      history().forEach(include);
      for (const id of used) if (media.get(id)?.uploaded) used.add(media.get(id).uploaded);
      for (const id of media.keys()) if (!used.has(id)) media.delete(id);
    }
    return entries;
  }
  async function add(file) {
    const scope=media, project=getProject(), data=await encode(file);
    guard(scope,project);
    for (const item of media.values()) {
      const image=item.uploaded || item.image;
      if (item.project===project && item.data===data && media.get(image)?.repair!=="failed") return imageRow(image);
    }
    let image;
    if (!offline()) {
      try {image=await upload(project,data,api);}
      catch (error) {
        // An explicit rejection must not be converted into a queued upload.
        if (!(error instanceof TypeError || error.name==="TimeoutError" || error.status>=500)) throw error;
      }
      guard(scope,project);
    }
    if (!image) image="LOCAL-"+crypto.randomUUID().replaceAll("-","").toUpperCase();
    media.set(image,{project,image,data});
    return imageRow(image);
  }
  function once(id,start) {
    const requests=pending;
    if (!requests.has(id)) requests.set(id,start().finally(()=>requests.delete(id)));
    return requests.get(id);
  }
  // A save's 404 does not identify the missing resource. Never re-upload
  // published assets or trust an old reference without checking it first.
  function checkStaged(sent,blocks) {
    const published=new Set(blocks.map(row=>row.image));
    let check=false;
    for (const {image} of sent.blocks) {
      const item=media.get(image);
      if (!valid(image) || published.has(image) || item?.project!==sent.project) continue;
      if (item.repair==="sent") item.repair="failed";
      item.repair ||= "check";
      if (item.repair==="check") check=true;
    }
    return check;
  }
  const needsRepair = model => model.blocks.some(row=>row.type==="image" && media.get(row.image)?.repair==="check");
  const needsUpload = model => needsRepair(model) || model.blocks.some(row=>row.type==="image" && local(row.image));
  async function resolve(payload,send) {
    // Keep the original mutation stable until every reference has resolved. The
    // caller supplies the uploader only after revalidating this editing scope.
    const sent=structuredClone(payload), {project}=sent, scope=media;
    for (const row of sent.blocks) {
      if (row.type!=="image") continue;
      const item=scope.get(row.image);
      if (valid(row.image) && item?.repair!=="check") continue;
      guard(scope,project);
      if (!reference(row.image) || item?.project!==project)
        throw Object.assign(new Error("本机图片已丢失，请重新插入"),{status:400});
      if (!item.uploaded) {
        if (typeof send!=="function" || offline()) throw new Error("请联网后确认图片上传权限");
        await once(item.image,async()=>{
          if (item.repair==="check") {
            try {
              await api("get_document_image",{project,image:item.image});
              guard(scope,project);
              delete item.repair;
              return;
            } catch (error) {
              if (error.status!==404) throw error;
              guard(scope,project);
            }
          }
          const image=await upload(project,item.data,send);
          guard(scope,project);
          item.uploaded=image;
          media.set(image,{project,image,data:item.data,...(item.repair ? {repair:"sent"} : {})});
          onMedia();
        });
        guard(scope,project);
      }
      row.image=item.uploaded || row.image;
    }
    return sent;
  }
  function apply(doc) {
    if (signal.aborted || doc.project!==getProject()) return;
    const uploaded=id=>{
      const item=media.get(id);
      return item?.project===doc.project && item.uploaded;
    };
    // An undo after a successful save must restore the server reference too.
    for (const model of [doc,...(history?.() || [])]) {
      if (needsUpload(model)) model.blocks=model.blocks.map(row=>{
        const image=uploaded(row.image);
        return image ? {...row,image} : row;
      });
    }
    for (const item of root.querySelectorAll(".di-image")) {
      const image=uploaded(item.dataset.image);
      if (!image) continue;
      item.dataset.image=image;
      item.querySelector(".di-local")?.remove();
      if (!item.querySelector(".di-state").hidden) void load(item,doc.project);
    }
  }
  function show(item,caption) {
    close();
    const dialog = preview = document.createElement("dialog");
    dialog.className = "di-preview";
    dialog.setAttribute("aria-label","查看原图");
    const control = document.createElement("button");
    control.type = "button";
    control.textContent = "×";
    control.setAttribute("aria-label","关闭图片");
    control.onclick = close;
    const image = item.querySelector("canvas");
    const canvas = image.cloneNode(false);
    canvas.getContext("2d").drawImage(image,0,0);
    canvas.title = "点击切换原始尺寸";
    canvas.onclick = () => canvas.classList.toggle("di-actual");
    const label = document.createElement("p");
    label.textContent = caption;
    dialog.append(control,canvas,label);
    dialog.oncancel = event => {event.preventDefault();close();};
    dialog.onclick = event => {if (event.target === dialog) close();};
    root.append(dialog);
    dialog.showModal();
  }
  async function load(item,project) {
    const image = item.dataset.image, scope=media;
    const current = () => scope===media && !signal.aborted && root.contains(item) &&
      project===getProject() && image===item.dataset.image;
    const canvas = item.querySelector("canvas");
    const status = item.querySelector(".di-state");
    const button = item.querySelector(".di-open");
    button.disabled = true;
    status.textContent = "正在加载图片…";
    try {
      let entry=media.get(image);
      if (entry?.project!==project) {
        if (!valid(image) || offline()) throw new Error("本机没有此图片");
        const reply=await once(project+"/"+image,()=>api("get_document_image",{project,image}));
        if (!current()) return;
        if (reply.image!==image || !validPixels(reply.data)) throw new Error("图片版本不匹配");
        entry={project,image,data:reply.data};
      }
      const bytes = Uint8Array.fromBase64 ? Uint8Array.fromBase64(entry.data) :
        Uint8Array.from(atob(entry.data),c=>c.charCodeAt(0));
      const bitmap = await createImageBitmap(new Blob([bytes],{type:png}));
      try {
        if (!current()) return;
        canvas.width=bitmap.width;
        canvas.height=bitmap.height;
        canvas.getContext("2d").drawImage(bitmap,0,0);
        button.disabled = false;
        status.hidden = true;
        if (!media.has(image)) {
          media.set(image,entry);
          onMedia();
        }
      } finally {bitmap.close();}
    } catch (error) {
      if (!current()) return;
      status.textContent = local(image) ? "本机图片已丢失，请重新插入" :
        offline() ? "本机暂无此图 · 联网后点击重试" : "图片暂不可用 · 点击重试";
      button.disabled = false;
      if ([401,403,404].includes(error?.status)) notify("图片不存在或无权读取",true);
    }
  }
  root.addEventListener("click",event => {
    const button = event.target.closest(".di-open,[data-image-width]");
    if (!button) return;
    const item = button.closest(".di-image"), i = index(item), row = getRow(i);
    if (!row || row.image !== item.dataset.image) return;
    onFocus(i);
    if (button.classList.contains("di-open")) {
      if (!item.querySelector(".di-state").hidden) void load(item,getProject());
      else show(item,row.text);
      return;
    }
    const width = Number(button.dataset.imageWidth);
    if (!canEdit(i) || width === row.width) return;
    onChange(i,{...row,width});
    item.querySelector(".di-frame").style.width = width+"%";
    for (const option of item.querySelectorAll("[data-image-width]"))
      option.setAttribute("aria-pressed",String(option === button));
  },{signal});
  function refresh() {
    close();
    for (const item of root.querySelectorAll(".di-image")) {
      item.querySelector(".di-frame").style.width = getRow(index(item)).width+"%";
      void load(item,getProject());
    }
  }
  return {add,snapshot,restore,checkStaged,needsRepair,needsUpload,resolve,apply,reset,refresh,unbind() {controller.abort();reset();}};
}
